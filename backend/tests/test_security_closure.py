"""Phase 1.2: health exhaustion, slow clients, durable limits, production config."""

import asyncio
import socket
import sys
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from datetime import date, timedelta

import pytest
import uvicorn
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.ai.chat_message import ChatMessage
from app.ai.exceptions import AIGatewayError
from app.ai.providers.groq import GroqProvider
from app.ai.settings import ProviderConfig
from app.core.config import Settings
from app.core.dependencies import get_db_probe, get_readiness_probe
from app.core.exceptions import RateLimitException
from app.core.quota import AbuseGuard
from app.core.readiness import ReadinessProbe
from app.core.usage import RETENTION_DAYS, DatabaseUsageStore, UsageStoreError
from app.main import app
from app.middleware.body_limit import BodyLimitMiddleware
from app.middleware.write_deadline import WriteDeadlineMiddleware
from tests.ai.conftest import FakeProvider
from tests.test_deployment_hardening import SlowProvider, _gateway, _request, _use

client = TestClient(app)


@pytest.fixture(autouse=True)
def _clear_overrides() -> Iterator[None]:
    yield
    app.dependency_overrides.clear()


# --- Readiness -------------------------------------------------------------


class Probe:
    def __init__(self, result: bool | Exception = True, delay: float = 0.0) -> None:
        self.result, self.delay, self.calls = result, delay, 0

    async def __call__(self) -> bool:
        self.calls += 1
        await asyncio.sleep(self.delay)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_repeated_readiness_requests_probe_the_database_once() -> None:
    probe = Probe()
    state = ReadinessProbe(ttl_seconds=3600, timeout_seconds=1)  # no expiry on a slow runner
    app.dependency_overrides[get_db_probe] = lambda: probe
    app.dependency_overrides[get_readiness_probe] = lambda: state

    codes = {client.get("/health/ready").status_code for _ in range(100)}

    assert codes == {200}
    assert probe.calls == 1


@pytest.mark.asyncio
async def test_concurrent_callers_share_one_bounded_probe() -> None:
    probe = Probe(delay=60)
    state = ReadinessProbe(ttl_seconds=5, timeout_seconds=0.1)
    loop = asyncio.get_running_loop()

    started = loop.time()
    results = await asyncio.gather(*(state.check(probe) for _ in range(50)))

    assert results == [False] * 50
    assert probe.calls == 1
    assert loop.time() - started < 1


@pytest.mark.asyncio
async def test_readiness_recovers_after_the_cache_period() -> None:
    now = [0.0]
    probe = Probe(OSError("postgresql://user:secret@host"))
    state = ReadinessProbe(ttl_seconds=5, timeout_seconds=1, clock=lambda: now[0])

    assert await state.check(probe) is False
    probe.result = True
    assert await state.check(probe) is False  # still cached
    now[0] = 5
    assert await state.check(probe) is True


def test_database_failure_leaks_nothing() -> None:
    probe = Probe(OSError("postgresql://user:secret@db.internal"))
    app.dependency_overrides[get_db_probe] = lambda: probe

    response = client.get("/health/ready")

    assert response.status_code == 503
    assert "secret" not in response.text
    assert "db.internal" not in response.text
    assert client.get("/health").status_code == 200  # liveness does not depend on it


# --- Read and write deadlines ----------------------------------------------


@pytest.mark.asyncio
async def test_stalled_request_body_is_refused() -> None:
    sent: list[dict] = []
    chunks = iter([{"type": "http.request", "body": b"{", "more_body": True}])

    async def receive() -> dict:
        for chunk in chunks:
            return chunk
        await asyncio.sleep(60)
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent.append(message)

    async def never(scope: dict, receive: Callable, send: Callable) -> None:
        raise AssertionError("must not reach the app")

    middleware = BodyLimitMiddleware(never, max_bytes=100, timeout_seconds=0.05)
    async with asyncio.timeout(2):
        await middleware({"type": "http", "method": "POST", "headers": []}, receive, send)

    assert sent[0]["status"] == 408


@pytest.mark.asyncio
async def test_blocked_write_is_cut_off() -> None:
    async def chatty(scope: dict, receive: Callable, send: Callable) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def stuck(message: dict) -> None:
        await asyncio.sleep(60)

    async def receive() -> dict:
        return {"type": "http.disconnect"}

    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(5):
            await WriteDeadlineMiddleware(chatty, 0.05)({"type": "http"}, receive, stuck)
    assert loop.time() - started < 1  # the middleware fired, not the guard above


class Firehose(FakeProvider):
    """Streams large tokens for as long as it is read."""

    def __init__(self) -> None:
        super().__init__("a")
        self.started = asyncio.Event()
        self.closed = 0

    async def stream_chat(
        self, messages: list, system: str | None, temperature: float
    ) -> AsyncGenerator[str, None]:
        self.calls += 1
        self.started.set()
        try:
            while True:
                yield "x" * 65_536
                await asyncio.sleep(0)
        finally:
            self.closed += 1


@asynccontextmanager
async def _serving(asgi: Callable) -> AsyncGenerator[int, None]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            asgi,
            host="127.0.0.1",
            port=port,
            lifespan="off",
            log_level="critical",
            timeout_graceful_shutdown=2,
        )
    )
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            await asyncio.sleep(0.01)
        yield port
    finally:
        server.should_exit = True
        await task


def _post(path: str) -> bytes:
    body = b'{"message": "hi"}'
    return (
        f"POST {path} HTTP/1.1\r\nHost: testserver\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    ).encode() + body


@pytest.mark.asyncio
@pytest.mark.parametrize("deadline", ["write", "total"])
async def test_reader_that_stops_reading_frees_every_slot(deadline: str) -> None:
    """A real socket that never reads, against the real app."""
    provider = Firehose()
    gateway = _gateway(provider)
    overrides: dict[str, object] = {"allowed_hosts": "testserver"}
    if deadline == "total":
        # Only the stream's own deadline can fire: the write deadline is 10 s.
        overrides |= {"ai_request_deadline_seconds": 0.3, "http_write_timeout_seconds": 0.2}
    guard = _use(gateway, **overrides)
    target = app if deadline == "total" else WriteDeadlineMiddleware(app, 0.3)

    async with _serving(target) as port:
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
        sock.setblocking(False)
        loop = asyncio.get_running_loop()
        await loop.sock_connect(sock, ("127.0.0.1", port))
        await loop.sock_sendall(sock, _post("/api/v1/ai/chat/stream"))
        try:
            await asyncio.wait_for(provider.started.wait(), 5)
            async with asyncio.timeout(8):
                while provider.closed == 0 or guard._active or gateway._in_flight["a"]:
                    await asyncio.sleep(0.05)
        finally:
            sock.close()


@pytest.mark.asyncio
async def test_concurrent_disconnects_leave_no_slot_behind() -> None:
    providers = [SlowProvider("a", timeout=30, first="one ")]
    gateway = _gateway(*providers, ai_provider_max_concurrency=4)
    guard = _use(
        gateway,
        allowed_hosts="testserver",
        ai_max_concurrent_requests=4,
        ai_ip_max_concurrent_requests=4,
    )

    async with _serving(app) as port:
        writers = []
        for _ in range(4):
            _, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(_post("/api/v1/ai/chat/stream"))
            await writer.drain()
            writers.append(writer)
        async with asyncio.timeout(5):
            while providers[0].calls < 4:
                await asyncio.sleep(0.02)
        for writer in writers:
            writer.close()
        async with asyncio.timeout(5):
            while providers[0].closed < 4 or guard._active or gateway._in_flight["a"]:
                await asyncio.sleep(0.02)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["cancel", "close", "deadline"])
async def test_upstream_http_connection_is_closed(how: str) -> None:
    """Cancellation reaches the provider's socket, not only our coroutines."""
    upstream_closed = asyncio.Event()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        chunk = b'data: {"choices":[{"delta":{"content":"one"}}]}\n\n'
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n"
            + f"{len(chunk):x}".encode()
            + b"\r\n"
            + chunk
            + b"\r\n"
        )
        await writer.drain()
        try:
            while await reader.read(65_536):  # ends when the client closes
                pass
        except ConnectionError:
            pass
        upstream_closed.set()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    config = ProviderConfig("groq", "Groq", "k", "m", f"http://127.0.0.1:{port}")
    gateway = _gateway(
        GroqProvider(config),
        ai_request_deadline_seconds=3 if how == "deadline" else 30,
    )
    stream = gateway.stream_chat([ChatMessage.user("hi")])
    try:
        assert await anext(stream) == "one"
        if how == "close":
            await stream.aclose()
        elif how == "cancel":
            waiting = asyncio.create_task(anext(stream))
            await asyncio.sleep(0.05)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
        else:
            # Which of the two depends on how much of the deadline connecting used.
            with pytest.raises((TimeoutError, AIGatewayError)):
                await anext(stream)

        await asyncio.wait_for(upstream_closed.wait(), 5)
        assert gateway._in_flight["groq"] == 0
    finally:
        server.close()


def test_one_address_cannot_hold_every_slot() -> None:
    guard = AbuseGuard(Settings(ai_max_concurrent_requests=4, ai_ip_max_concurrent_requests=2))
    guard.acquire("a")
    guard.acquire("a")
    with pytest.raises(RateLimitException) as refused:
        guard.acquire("a")
    assert refused.value.details[0]["scope"] == "ip_concurrency"

    guard.acquire("b")
    guard.release("a")
    guard.acquire("a")


@pytest.mark.asyncio
async def test_non_reading_client_closes_the_upstream_connection() -> None:
    """Real upstream socket, real client socket, through the whole app."""
    upstream_closed = asyncio.Event()

    async def upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        event = b'data: {"choices":[{"delta":{"content":"' + b"x" * 65_536 + b'"}}]}\n\n'
        chunk = f"{len(event):x}".encode() + b"\r\n" + event + b"\r\n"
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n"
        )
        try:
            while not writer.is_closing():
                writer.write(chunk)
                await writer.drain()
        except ConnectionError:
            pass
        upstream_closed.set()
        writer.close()

    server = await asyncio.start_server(upstream, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    gateway = _gateway(GroqProvider(ProviderConfig("groq", "Groq", "k", "m", url)))
    guard = _use(gateway, allowed_hosts="testserver")
    try:
        async with _serving(WriteDeadlineMiddleware(app, 0.3)) as port:
            sock = socket.socket()
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
            sock.setblocking(False)
            loop = asyncio.get_running_loop()
            await loop.sock_connect(sock, ("127.0.0.1", port))
            await loop.sock_sendall(sock, _post("/api/v1/ai/chat/stream"))
            try:
                await asyncio.wait_for(upstream_closed.wait(), 8)
                async with asyncio.timeout(3):
                    while guard._active or gateway._in_flight["groq"]:
                        await asyncio.sleep(0.05)
            finally:
                sock.close()
    finally:
        server.close()


# --- Client identity and provider secrecy ----------------------------------


def test_repeated_ip_header_is_not_trusted(monkeypatch) -> None:
    from starlette.requests import Request

    from app.middleware.rate_limit import UNVERIFIED_CLIENT, client_ip

    settings = Settings(client_ip_header="CF-Connecting-IP")
    monkeypatch.setattr("app.middleware.rate_limit.get_settings", lambda: settings)
    headers = [(b"cf-connecting-ip", b"203.0.113.7"), (b"cf-connecting-ip", b"203.0.113.8")]

    assert client_ip(Request({"type": "http", "headers": headers})) == UNVERIFIED_CLIENT
    assert client_ip(_request({"CF-Connecting-IP": "203.0.113.7"})) == "203.0.113.7"


@pytest.mark.parametrize("path", ["/api/v1/ai/chat", "/api/v1/ai/chat/stream"])
def test_chat_responses_never_name_the_provider(path: str) -> None:
    _use(_gateway(FakeProvider("secretvendor", response="ok")))

    response = client.post(path, json={"message": "hi"})

    assert response.status_code == 200
    seen = response.text + str(dict(response.headers))
    assert "secretvendor" not in seen.lower()
    assert "provider" not in seen.lower()


# --- Production configuration ----------------------------------------------

_PRODUCTION = {
    "backend_env": "production",
    "secret_key": "a-sufficiently-long-real-secret-key",
    "allowed_origins": "https://app.example.com",
}


@pytest.mark.parametrize(
    "header", ["", "   ", "X-Forwarded-For", "Forwarded", "True-Client-IP", "CF-Connecting-IP,X"]
)
def test_production_refuses_to_start_without_a_trusted_ip_header(header: str) -> None:
    with pytest.raises(ValueError, match="CLIENT_IP_HEADER"):
        Settings(**_PRODUCTION, client_ip_header=header)


def test_refused_start_prints_no_secret() -> None:
    with pytest.raises(ValueError) as refused:
        Settings(**_PRODUCTION, groq_api_key="gsk-should-not-appear")

    assert "CLIENT_IP_HEADER" in str(refused.value)
    assert "a-sufficiently-long" not in str(refused.value)
    assert "should-not-appear" not in str(refused.value)


def test_on_render_only_the_cloudflare_header_is_accepted(monkeypatch) -> None:
    monkeypatch.setenv("RENDER", "true")

    with pytest.raises(ValueError, match="CLIENT_IP_HEADER"):
        Settings(**_PRODUCTION, client_ip_header="X-Real-IP")
    assert Settings(**_PRODUCTION, client_ip_header="cf-connecting-ip").quota_store == "database"


def test_production_refuses_in_memory_budgets() -> None:
    with pytest.raises(ValueError, match="QUOTA_STORE"):
        Settings(**_PRODUCTION, client_ip_header="CF-Connecting-IP", quota_store="memory")
    assert Settings().quota_store == "memory"


# --- PostgreSQL ------------------------------------------------------------


def _on_database(url: str, scenario: Callable[..., Awaitable[None]]) -> None:
    async def run() -> None:
        engines = [create_async_engine(url, pool_size=10) for _ in range(2)]
        try:
            await scenario(*engines)
        finally:
            for engine in engines:
                await engine.dispose()

    # psycopg cannot run on Windows' default Proactor loop.
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(run())


def _store(engine, **kwargs: object) -> DatabaseUsageStore:
    return DatabaseUsageStore(engine=lambda: engine, **kwargs)


def test_database_limits_hold_across_instances_and_restarts(database_url: str) -> None:
    run_id = uuid.uuid4().hex
    address, session, shared = (f"{kind}:{run_id}" for kind in ("ip", "session", "requests"))
    counters = [(address, 5), (session, 8), (shared, 100)]

    async def scenario(one, two) -> None:
        instances = [_store(one), _store(two)]
        results = await asyncio.gather(*(instances[i % 2].take_all(counters) for i in range(40)))
        assert results.count(None) == 5
        assert set(results) == {None, address}

        restarted = _store(two)
        assert await restarted.take_all(counters) == address
        # Refusals rolled back: only the 5 granted requests were counted.
        async with one.connect() as conn:
            rows = await conn.execute(
                text("SELECT scope, used FROM ai_usage_daily WHERE scope LIKE :p"),
                {"p": f"%{run_id}"},
            )
            assert dict(rows.all()) == {address: 5, session: 5, shared: 5}
        assert await restarted.take_all([(f"ip:other-{run_id}", 5), (shared, 5)]) == shared
        assert await restarted.take(f"zero:{run_id}", 0) is False

    _on_database(database_url, scenario)


def test_database_day_rollover_and_retention(database_url: str) -> None:
    scope = f"ip:{uuid.uuid4().hex}"
    today = date(2001, 3, 10)

    async def scenario(one, two) -> None:
        assert await _store(one, today=lambda: today).take(scope, 1) is True
        assert await _store(one, today=lambda: today).take(scope, 1) is False
        later = today + timedelta(days=1)
        assert await _store(two, today=lambda: later).take(scope, 1) is True

        much_later = today + timedelta(days=RETENTION_DAYS + 2)
        await _store(two, today=lambda: much_later).take(scope, 1)
        async with one.connect() as conn:
            days = await conn.execute(
                text("SELECT day FROM ai_usage_daily WHERE scope = :s"), {"s": scope}
            )
            assert [row[0] for row in days] == [much_later]

    _on_database(database_url, scenario)


def test_database_without_an_injected_date_uses_its_own_utc_day(database_url: str) -> None:
    scope = f"ip:{uuid.uuid4().hex}"

    async def scenario(one, two) -> None:
        assert await _store(one).take(scope, 1) is True
        async with two.connect() as conn:
            matches = await conn.execute(
                text(
                    "SELECT day = (now() AT TIME ZONE 'utc')::date FROM ai_usage_daily"
                    " WHERE scope = :s"
                ),
                {"s": scope},
            )
            assert matches.scalar_one() is True

    _on_database(database_url, scenario)


def test_database_that_stops_answering_fails_closed(database_url: str) -> None:
    scope = f"ip:{uuid.uuid4().hex}"

    async def scenario(one, two) -> None:
        store = _store(one, timeout_seconds=0.5)
        assert await store.take(scope, 5) is True
        async with two.connect() as blocker:  # holds the table so nothing can write
            await blocker.execute(text("LOCK TABLE ai_usage_daily IN ACCESS EXCLUSIVE MODE"))
            with pytest.raises(UsageStoreError):
                await store.take(scope, 5)
            await blocker.rollback()
        assert await store.take(scope, 5) is True

    _on_database(database_url, scenario)


def test_unreachable_database_fails_closed() -> None:
    async def scenario() -> None:
        engine = create_async_engine(
            "postgresql+psycopg://u:p@127.0.0.1:1/none", connect_args={"connect_timeout": 2}
        )
        with pytest.raises(UsageStoreError):
            await _store(engine).take("ip:x", 5)
        await engine.dispose()

    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(scenario())


def test_guard_forgets_idle_addresses_when_full(monkeypatch) -> None:
    monkeypatch.setattr("app.core.quota._MAX_TRACKED_ADDRESSES", 2)
    now = [0.0]
    guard = AbuseGuard(Settings(), clock=lambda: now[0])
    for address in ("a", "b"):
        guard.acquire(address)
        guard.release(address)
    now[0] = 61
    guard.acquire("c")

    assert list(guard._ip_recent) == ["c"]
