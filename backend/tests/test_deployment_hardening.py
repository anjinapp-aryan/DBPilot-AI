"""Phase 1.1: public exposure, client identity, budgets, slow providers."""

import asyncio
import os
import socket
import sys
import uuid
from collections.abc import AsyncGenerator

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.requests import Request

from app.ai.chat_message import ChatMessage
from app.ai.circuit_breaker import CircuitState
from app.ai.exceptions import AIBusyError, AIGatewayError, AIQuotaExhaustedError
from app.ai.service import AIGatewayService
from app.api.ai import ChatRequest, ai_chat_stream
from app.core.config import Settings
from app.core.dependencies import (
    get_abuse_guard,
    get_config,
    get_llm_gateway,
    get_usage_store,
)
from app.core.quota import AbuseGuard
from app.core.usage import DatabaseUsageStore, MemoryUsageStore, UsageStoreError
from app.main import app
from app.middleware.rate_limit import UNVERIFIED_CLIENT, client_ip
from tests.ai.conftest import FakeProvider

client = TestClient(app)


class SlowProvider(FakeProvider):
    """Waits ``delay`` before answering; streams ``first`` immediately if set."""

    def __init__(
        self, key: str, delay: float = 60.0, timeout: float = 5.0, first: str = ""
    ) -> None:
        super().__init__(key, response="late")
        self.delay, self.timeout, self.first = delay, timeout, first
        self.started = asyncio.Event()
        self.closed = 0

    @property
    def timeout_seconds(self) -> float:
        return self.timeout

    async def chat(self, messages: list, system: str | None, temperature: float) -> str:
        self.calls += 1
        self.started.set()
        try:
            await asyncio.sleep(self.delay)
            return "late"
        finally:
            self.closed += 1

    async def stream_chat(
        self, messages: list, system: str | None, temperature: float
    ) -> AsyncGenerator[str, None]:
        self.calls += 1
        self.started.set()
        try:
            if self.first:
                yield self.first
            await asyncio.sleep(self.delay)
            yield "late"
        finally:
            self.closed += 1


class BrokenStore:
    async def take(self, scope: str, limit: int) -> bool:
        raise UsageStoreError("down")


def _gateway(*providers: FakeProvider, store=None, **overrides: object) -> AIGatewayService:
    order = ",".join(p.name for p in providers)
    settings = Settings(primary_provider=providers[0].name, ai_provider_order=order, **overrides)
    return AIGatewayService({p.name: p for p in providers}, settings, usage_store=store)


def _use(gateway: AIGatewayService, store=None, **overrides: object) -> AbuseGuard:
    settings = Settings(**overrides)
    guard = AbuseGuard(settings)
    usage = store or MemoryUsageStore()
    app.dependency_overrides[get_llm_gateway] = lambda: gateway
    app.dependency_overrides[get_config] = lambda: settings
    app.dependency_overrides[get_abuse_guard] = lambda: guard
    app.dependency_overrides[get_usage_store] = lambda: usage
    return guard


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.clear()


async def _collect(gateway: AIGatewayService) -> str:
    return "".join([t async for t in gateway.stream_chat([ChatMessage.user("hi")])])


async def _ask(gateway: AIGatewayService) -> str:
    return await gateway.chat([ChatMessage.user("hi")])


# --- Public exposure -------------------------------------------------------


def test_public_health_names_no_provider() -> None:
    _use(_gateway(FakeProvider("secretvendor", response="ok")), backend_env="staging")

    response = client.get("/api/v1/ai/health")

    assert response.json()["data"] == {"status": "UP"}
    assert client.get("/api/v1/ai/providers").status_code == 404
    assert client.get("/api/v1/ai/stats").status_code == 404


@pytest.mark.parametrize("error", [RuntimeError("boom"), None])
def test_outage_response_names_no_provider(error: Exception | None) -> None:
    _use(_gateway(FakeProvider("secretvendor", error=error, configured=error is not None)))

    response = client.post("/api/v1/ai/chat", json={"message": "hi"})

    assert response.status_code == 503
    assert "secretvendor" not in response.text.lower()
    assert "configured" not in response.text


# --- Client identity -------------------------------------------------------


def _request(headers: dict[str, str], peer: str = "10.0.0.9") -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "headers": raw, "client": (peer, 1)})


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"CF-Connecting-IP": "203.0.113.7"}, "203.0.113.7"),
        ({"CF-Connecting-IP": "2001:db8:1:2:3:4:5:6"}, "2001:db8:1:2::/64"),
        ({"CF-Connecting-IP": "::ffff:203.0.113.7"}, "203.0.113.7"),
        ({"CF-Connecting-IP": "not-an-ip"}, UNVERIFIED_CLIENT),
        ({"CF-Connecting-IP": "fe80::1%eth0"}, "fe80::/64"),
        ({"CF-Connecting-IP": "203.0.113.7, 198.51.100.1"}, UNVERIFIED_CLIENT),
        ({"X-Forwarded-For": "203.0.113.7"}, UNVERIFIED_CLIENT),
        ({}, UNVERIFIED_CLIENT),
    ],
)
def test_client_identity_behind_proxy(monkeypatch, headers, expected) -> None:
    settings = Settings(client_ip_header="CF-Connecting-IP")
    monkeypatch.setattr("app.middleware.rate_limit.get_settings", lambda: settings)

    assert client_ip(_request(headers)) == expected


def test_forwarding_headers_ignored_without_a_configured_proxy(monkeypatch) -> None:
    monkeypatch.setattr("app.middleware.rate_limit.get_settings", lambda: Settings())
    spoofed = {"CF-Connecting-IP": "203.0.113.7", "X-Forwarded-For": "203.0.113.8"}

    assert client_ip(_request(spoofed)) == "10.0.0.9"


# --- Durable budgets -------------------------------------------------------


@pytest.mark.parametrize("path", ["/api/v1/ai/chat", "/api/v1/ai/chat/stream"])
def test_unreachable_budget_store_spends_nothing(path: str) -> None:
    provider = FakeProvider("a", response="ok")
    guard = _use(_gateway(provider), store=BrokenStore(), ai_max_concurrent_requests=1)

    codes = [client.post(path, json={"message": "hi"}).status_code for _ in range(3)]

    assert codes == [503, 503, 503]
    assert provider.calls == 0
    assert guard._active == 0


@pytest.mark.parametrize("path", ["/api/v1/ai/chat", "/api/v1/ai/chat/stream"])
def test_global_budget_comes_from_the_store(path: str) -> None:
    provider = FakeProvider("a", response="ok")
    store = MemoryUsageStore()
    _use(_gateway(provider), store=store, ai_daily_request_budget=1)

    codes = [client.post(path, json={"message": "hi"}).status_code for _ in range(2)]

    assert codes == [200, 429]
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_gateway_fails_closed_without_penalising_the_provider() -> None:
    provider = FakeProvider("a", response="ok")
    gateway = _gateway(provider, store=BrokenStore())

    for call in (_ask, _collect):
        with pytest.raises(AIGatewayError, match="cannot verify"):
            await call(gateway)

    assert provider.calls == 0
    assert gateway.stats()["providers"]["a"]["failures"] == 0  # type: ignore[index]


@pytest.mark.asyncio
async def test_database_store_fails_closed_when_unreachable() -> None:
    def engine():
        raise OSError("postgresql://user:secret@host")

    with pytest.raises(UsageStoreError) as error:
        await DatabaseUsageStore(engine=engine).take("upstream", 5)

    assert "secret" not in str(error.value)


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="needs a PostgreSQL server")
def test_database_budget_survives_restart_and_concurrency() -> None:
    url = os.environ["TEST_DATABASE_URL"]
    scope = f"test-{uuid.uuid4()}"

    async def run() -> None:
        engines = [create_async_engine(url) for _ in range(2)]
        first = DatabaseUsageStore(engine=lambda: engines[0])
        await first.take(f"{scope}-setup", 1)
        granted = await asyncio.gather(*(first.take(scope, 5) for _ in range(20)))
        assert sum(granted) == 5
        restarted = DatabaseUsageStore(engine=lambda: engines[1])
        assert await restarted.take(scope, 5) is False
        assert await restarted.take(scope, 6) is True
        assert await restarted.take(f"{scope}-zero", 0) is False
        for engine in engines:
            await engine.dispose()

    # psycopg cannot run on Windows' default Proactor loop.
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(run())


# --- Slow providers --------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_ask, _collect])
async def test_slow_provider_times_out_and_fails_over(call) -> None:
    slow = SlowProvider("a", timeout=0.05)
    gateway = _gateway(slow, FakeProvider("b", response="ok"))

    assert (await call(gateway)).strip() == "ok"
    assert slow.calls == 1  # a slow provider is not retried
    assert slow.closed == 1
    assert gateway.stats()["providers"]["a"]["failures"] == 1  # type: ignore[index]


@pytest.mark.asyncio
async def test_stalled_stream_after_first_token_is_cut_off() -> None:
    slow = SlowProvider("a", timeout=0.05, first="partial ")
    backup = FakeProvider("b", response="ok")
    gateway = _gateway(slow, backup)

    with pytest.raises(TimeoutError):
        await _collect(gateway)

    assert backup.calls == 0
    assert slow.closed == 1
    assert gateway._in_flight["a"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_ask, _collect])
async def test_request_deadline_bounds_the_whole_chain(call) -> None:
    a = SlowProvider("a", timeout=0.2)
    b = SlowProvider("b", timeout=0.2)
    gateway = _gateway(a, b, ai_request_deadline_seconds=0.25)

    started = asyncio.get_running_loop().time()
    with pytest.raises(AIGatewayError, match="too long"):
        await call(gateway)

    assert asyncio.get_running_loop().time() - started < 1
    # b only had the leftover time, so it is not blamed.
    assert gateway.stats()["providers"]["b"]["failures"] == 0  # type: ignore[index]


@pytest.mark.asyncio
async def test_deadline_alone_still_counts_against_the_first_provider() -> None:
    slow = SlowProvider("a", timeout=30)
    gateway = _gateway(slow, ai_request_deadline_seconds=0.05)

    with pytest.raises(AIGatewayError):
        await _ask(gateway)

    assert gateway.stats()["providers"]["a"]["failures"] == 1  # type: ignore[index]


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_ask, _collect])
async def test_saturated_provider_is_skipped_without_penalty(call) -> None:
    slow = SlowProvider("a")
    backup = FakeProvider("b", response="ok")
    gateway = _gateway(slow, backup, ai_provider_max_concurrency=1)
    holder = asyncio.create_task(_ask(gateway))
    await slow.started.wait()

    assert (await call(gateway)).strip() == "ok"
    assert slow.calls == 1
    assert gateway.stats()["providers"]["a"]["failures"] == 0  # type: ignore[index]

    holder.cancel()
    with pytest.raises(asyncio.CancelledError):
        await holder
    assert gateway._in_flight == {"a": 0, "b": 0}
    assert slow.closed == 1


@pytest.mark.asyncio
async def test_all_providers_saturated_is_reported_as_busy() -> None:
    slow = SlowProvider("a")
    gateway = _gateway(slow, ai_provider_max_concurrency=1)
    holder = asyncio.create_task(_ask(gateway))
    await slow.started.wait()

    for call in (_ask, _collect):
        with pytest.raises(AIBusyError):
            await call(gateway)
    holder.cancel()


@pytest.mark.asyncio
async def test_busy_provider_keeps_its_half_open_trial() -> None:
    provider = SlowProvider("a")
    gateway = _gateway(provider, ai_provider_max_concurrency=1)
    breaker = gateway._breakers["a"]
    breaker._state = CircuitState.HALF_OPEN
    gateway._in_flight["a"] = 1

    with pytest.raises(AIBusyError):
        await _ask(gateway)

    assert breaker.allow_request() is True


@pytest.mark.asyncio
async def test_closing_a_stream_releases_trial_and_provider() -> None:
    provider = SlowProvider("a", first="one ")
    gateway = _gateway(provider)
    breaker = gateway._breakers["a"]
    breaker._state = CircuitState.HALF_OPEN
    stream = gateway.stream_chat([ChatMessage.user("hi")])

    await anext(stream)
    await stream.aclose()

    assert provider.closed == 1
    assert gateway._in_flight["a"] == 0
    assert breaker.allow_request() is True


@pytest.mark.asyncio
async def test_upstream_budget_error_is_still_a_quota_error() -> None:
    gateway = _gateway(FakeProvider("a", response="ok"), ai_daily_upstream_budget=0)

    with pytest.raises(AIQuotaExhaustedError):
        await _ask(gateway)


# --- Client disconnect, through a real server ------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "first"),
    [("/api/v1/ai/chat", ""), ("/api/v1/ai/chat/stream", "one "), ("/api/v1/ai/chat/stream", "")],
)
async def test_disconnect_cancels_the_provider_and_frees_slots(path: str, first: str) -> None:
    provider = SlowProvider("a", timeout=30, first=first)
    gateway = _gateway(provider)
    guard = _use(gateway, allowed_hosts="testserver")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_level="error")
    )
    serving = asyncio.create_task(server.serve())
    try:
        while not server.started:
            await asyncio.sleep(0.01)

        body = b'{"message": "hi"}'
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(
            f"POST {path} HTTP/1.1\r\nHost: testserver\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n\r\n".encode() + body
        )
        await writer.drain()
        await asyncio.wait_for(provider.started.wait(), 5)
        writer.close()

        async with asyncio.timeout(5):
            while provider.closed == 0 or guard._active or gateway._in_flight["a"]:
                await asyncio.sleep(0.02)
        assert gateway.stats()["providers"]["a"]["failures"] == 0  # type: ignore[index]
    finally:
        server.should_exit = True
        await serving


@pytest.mark.asyncio
async def test_stream_cleanup_closes_a_generator_left_at_yield() -> None:
    provider = SlowProvider("a", first="one ")
    gateway = _gateway(provider)
    settings = Settings()
    guard = AbuseGuard(settings)
    response = await ai_chat_stream(
        ChatRequest(message="hi"), _request({}), gateway, settings, guard, MemoryUsageStore()
    )
    await anext(response.body_iterator)  # type: ignore[arg-type]

    await response.background()  # type: ignore[misc]

    assert provider.closed == 1
    assert gateway._in_flight["a"] == 0
    assert guard._active == 0


def test_trial_slot_outlasts_the_longest_call(monkeypatch) -> None:
    now = [0.0]
    monkeypatch.setattr("app.ai.circuit_breaker.time.monotonic", lambda: now[0])
    breaker = _gateway(FakeProvider("a"))._breakers["a"]
    breaker._state = CircuitState.HALF_OPEN

    assert breaker.allow_request() is True
    now[0] = 45  # past the reset timeout, inside the request deadline
    assert breaker.allow_request() is False


def test_production_defaults_to_durable_budgets() -> None:
    production = {
        "backend_env": "production",
        "secret_key": "a-sufficiently-long-real-secret-key",
        "allowed_origins": "https://app.example.com",
    }
    assert Settings(**production).quota_store == "database"
    assert Settings(**production, quota_store="memory").quota_store == "memory"
    assert Settings().quota_store == "memory"


def test_httpx_timeout_is_still_retried_once() -> None:
    provider = FakeProvider("a", error=httpx.ReadTimeout("slow"))

    with pytest.raises(AIGatewayError):
        asyncio.run(_ask(_gateway(provider)))

    assert provider.calls == 2
