import asyncio
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_fixed

from app.ai.chat_message import ChatMessage
from app.ai.circuit_breaker import CircuitBreaker, CircuitState
from app.ai.exceptions import (
    AIBusyError,
    AIGatewayError,
    AIQuotaExhaustedError,
    QuotaExceededError,
)
from app.ai.health import ProviderHealthTracker
from app.ai.metrics import AIMetrics
from app.ai.providers.base import LlmProvider
from app.core.config import Settings
from app.core.logging import get_logger
from app.core.usage import MemoryUsageStore, UsageStore, UsageStoreError

log = get_logger(__name__)

_RETRYABLE_EXCEPTIONS = (httpx.TransportError, httpx.TimeoutException)


def _is_quota(error: Exception) -> bool:
    return isinstance(error, QuotaExceededError) or "429" in str(error)


def _is_timeout(error: Exception) -> bool:
    return (
        isinstance(error, httpx.TimeoutException | TimeoutError) or "timeout" in str(error).lower()
    )


def _exhausted(chain: list[LlmProvider], quota_failures: int, busy: int = 0) -> AIGatewayError:
    names = [p.display_name for p in chain]
    if busy:
        return AIBusyError("The demo is busy. Please try again shortly.", names)
    if quota_failures == len(chain):
        return AIQuotaExhaustedError("The free AI quota is used up. Please try again later.", names)
    return AIGatewayError("All AI providers are unavailable", names)


class _Refused(AIGatewayError):
    """Our own limit, not a provider failure: never fail over or penalise."""


class _BudgetSpent(_Refused, AIQuotaExhaustedError):
    """The upstream call budget for today is used up."""


class _BudgetUnverified(_Refused):
    """The budget store is unreachable."""


class _DeadlinePassed(_Refused):
    """The request ran out of time."""


def _deadline_error() -> _DeadlinePassed:
    return _DeadlinePassed("The AI request took too long. Please try again.")


class AIGatewayService:
    """Single entry point for all LLM calls in DBPilot AI.

    Business services depend on this — never on a concrete provider. Routes
    every call through the configured provider order (``AI_PROVIDER_ORDER``)
    with automatic failover, per-provider retry + circuit breaking, health
    tracking, and call metrics. As long as one configured provider succeeds,
    the caller gets a response instead of a raw provider exception.
    """

    def __init__(
        self,
        providers: dict[str, LlmProvider],
        settings: Settings,
        health_tracker: ProviderHealthTracker | None = None,
        metrics: AIMetrics | None = None,
        usage_store: UsageStore | None = None,
    ) -> None:
        self._providers = providers
        self._settings = settings
        self._health = health_tracker or ProviderHealthTracker()
        self._metrics = metrics or AIMetrics()
        self._breakers: dict[str, CircuitBreaker] = {
            key: CircuitBreaker(trial_timeout_seconds=settings.ai_request_deadline_seconds)
            for key in providers
        }
        self._last_used_provider: str | None = None
        self._usage = usage_store or MemoryUsageStore()
        self._in_flight: dict[str, int] = dict.fromkeys(providers, 0)
        log.info(
            "ai_gateway_initialized",
            order=settings.ai_provider_order_list,
            configured=self._configured_keys(),
            primary=settings.primary_provider,
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def chat(
        self,
        messages: list[ChatMessage],
        system: str | None = None,
        temperature: float | None = None,
        preferred_providers: list[str] | None = None,
    ) -> str:
        chain = self._ordered_configured(preferred_providers)
        temp = self._resolve_temperature(temperature)
        result = await self._execute("chat", chain, lambda p: p.chat(messages, system, temp))
        return result

    def stream_chat(
        self,
        messages: list[ChatMessage],
        system: str | None = None,
        temperature: float | None = None,
    ) -> AsyncGenerator[str, None]:
        chain = self._ordered_configured(None)
        temp = self._resolve_temperature(temperature)
        return self._stream(chain, messages, system, temp)

    @property
    def last_used_provider(self) -> str | None:
        return self._last_used_provider

    def _resolve_temperature(self, temperature: float | None) -> float:
        if temperature is not None:
            return temperature
        return self._settings.ai_gateway_default_temperature

    # ------------------------------------------------------------------
    # Limits shared by both paths
    # ------------------------------------------------------------------

    def _new_deadline(self) -> float:
        return asyncio.get_running_loop().time() + self._settings.ai_request_deadline_seconds

    def _time_left(self, deadline: float) -> float:
        left = deadline - asyncio.get_running_loop().time()
        if left <= 0:
            raise _deadline_error()
        return left

    def _cut_short(self, provider: LlmProvider, granted: float) -> bool:
        """True when the request deadline, not the provider, ended the wait."""
        full = min(provider.timeout_seconds, self._settings.ai_request_deadline_seconds)
        # Tolerance for the time that passes between setting the deadline and using it.
        return granted < full * 0.95

    def _is_busy(self, provider: LlmProvider) -> bool:
        if self._in_flight[provider.name] < self._settings.ai_provider_max_concurrency:
            return False
        log.warning("ai_gateway_provider_skipped", provider=provider.display_name, reason="BUSY")
        return True

    async def _spend_upstream_call(self) -> None:
        try:
            allowed = await self._usage.take("upstream", self._settings.ai_daily_upstream_budget)
        except UsageStoreError as exc:
            raise _BudgetUnverified("The demo cannot verify its daily AI budget.") from exc
        if not allowed:
            raise _BudgetSpent("The demo's daily AI budget is used up. Please try again tomorrow.")

    # ------------------------------------------------------------------
    # Blocking (non-streaming) failover core
    # ------------------------------------------------------------------

    async def _execute(
        self,
        op: str,
        chain: list[LlmProvider],
        call: Callable[[LlmProvider], Awaitable[str]],
    ) -> str:
        if not chain:
            raise AIGatewayError("No AI provider is configured", [])

        deadline = self._new_deadline()
        last_error: Exception | None = None
        quota_failures = 0
        busy = 0
        for i, provider in enumerate(chain):
            has_next = i < len(chain) - 1
            breaker = self._breakers[provider.name]

            # Before the breaker, so a busy provider cannot consume its trial slot.
            if self._is_busy(provider):
                busy += 1
                continue

            if not breaker.allow_request():
                self._metrics.record_circuit_open(provider.name)
                log.warning(
                    "ai_gateway_provider_skipped",
                    provider=provider.display_name,
                    reason="CIRCUIT_OPEN",
                    depth=i,
                )
                if has_next:
                    self._metrics.record_fallback()
                continue

            is_trial = breaker.state == CircuitState.HALF_OPEN
            self._in_flight[provider.name] += 1
            try:
                log.info(
                    "ai_gateway_provider_attempt", op=op, provider=provider.display_name, depth=i
                )
                self._metrics.record_call(provider.name)
                start = time.monotonic()
                result = await self._call_with_retry(call, provider, deadline)
                elapsed_ms = int((time.monotonic() - start) * 1000)

                if not result.strip():
                    last_error = AIGatewayError(
                        f"{provider.display_name} returned an empty response"
                    )
                    self._metrics.record_failure(provider.name)
                    self._health.record_failure(provider.name, "empty response")
                    breaker.record_failure()
                    log.warning(
                        "ai_gateway_provider_failed",
                        provider=provider.display_name,
                        reason="EMPTY_RESPONSE",
                        depth=i,
                    )
                    if has_next:
                        self._metrics.record_fallback()
                    continue

                self._last_used_provider = provider.name
                self._metrics.record_success(provider.name)
                self._metrics.record_latency(provider.name, elapsed_ms)
                self._health.record_success(provider.name)
                breaker.record_success()
                log.info(
                    "ai_gateway_provider_success",
                    provider=provider.display_name,
                    latency_ms=elapsed_ms,
                    depth=i,
                )
                return result
            except (asyncio.CancelledError, _Refused):
                if is_trial:
                    breaker.release_trial()
                raise
            except Exception as e:  # noqa: BLE001 - any provider failure triggers failover
                last_error = e
                quota_failures += _is_quota(e)
                reason = self._record_failure(provider, e)
                breaker.record_failure()
                if has_next:
                    self._metrics.record_fallback()
                    log.warning(
                        "ai_gateway_provider_failed",
                        provider=provider.display_name,
                        reason=reason,
                        fallback=chain[i + 1].display_name,
                        depth=i,
                    )
                else:
                    log.error(
                        "ai_gateway_provider_failed",
                        provider=provider.display_name,
                        reason=reason,
                        fallback=None,
                        depth=i,
                        chain_length=len(chain),
                        op=op,
                    )
            finally:
                self._in_flight[provider.name] -= 1

        raise _exhausted(chain, quota_failures, busy) from last_error

    async def _call_with_retry(
        self,
        call: Callable[[LlmProvider], Awaitable[str]],
        provider: LlmProvider,
        deadline: float,
    ) -> str:
        @retry(
            reraise=True,
            stop=stop_after_attempt(2),
            wait=wait_fixed(0.5),
            retry=retry_if_exception_type(_RETRYABLE_EXCEPTIONS),
        )
        async def _attempt() -> str:
            await self._spend_upstream_call()
            granted = min(provider.timeout_seconds, self._time_left(deadline))
            try:
                # Total time for the attempt; httpx only bounds each read.
                async with asyncio.timeout(granted):
                    return await call(provider)
            except TimeoutError:
                if self._cut_short(provider, granted):
                    raise _deadline_error() from None
                raise

        return await _attempt()

    def _record_failure(self, provider: LlmProvider, error: Exception) -> str:
        self._metrics.record_failure(provider.name)
        if _is_quota(error):
            self._metrics.record_rate_limit(provider.name)
            self._health.record_quota_exceeded(provider.name)
            return "RATE_LIMIT"
        if _is_timeout(error):
            self._metrics.record_timeout(provider.name)
            self._health.record_failure(provider.name, "timeout")
            return "TIMEOUT"
        self._health.record_failure(provider.name, str(error))
        return "ERROR"

    # ------------------------------------------------------------------
    # Streaming failover core (fails over only before the first token)
    # ------------------------------------------------------------------

    async def _stream(
        self,
        chain: list[LlmProvider],
        messages: list[ChatMessage],
        system: str | None,
        temperature: float,
    ) -> AsyncGenerator[str, None]:
        if not chain:
            raise AIGatewayError("No AI provider is configured", [])

        deadline = self._new_deadline()
        quota_failures = 0
        busy = 0
        for idx, provider in enumerate(chain):
            has_next = idx < len(chain) - 1
            breaker = self._breakers[provider.name]

            if self._is_busy(provider):
                busy += 1
                continue

            if not breaker.allow_request():
                self._metrics.record_circuit_open(provider.name)
                log.warning(
                    "ai_gateway_provider_skipped",
                    provider=provider.display_name,
                    reason="CIRCUIT_OPEN",
                    depth=idx,
                    stream=True,
                )
                if has_next:
                    self._metrics.record_fallback()
                continue

            is_trial = breaker.state == CircuitState.HALF_OPEN
            self._in_flight[provider.name] += 1
            emitted = False
            try:
                await self._spend_upstream_call()
                self._metrics.record_call(provider.name)
                start = time.monotonic()
                async with aclosing(provider.stream_chat(messages, system, temperature)) as stream:
                    while True:
                        # Bounds the wait for each token, within the request deadline.
                        granted = min(provider.timeout_seconds, self._time_left(deadline))
                        try:
                            async with asyncio.timeout(granted):
                                token = await anext(stream)
                        except StopAsyncIteration:
                            break
                        except TimeoutError:
                            if self._cut_short(provider, granted):
                                raise _deadline_error() from None
                            raise
                        emitted = emitted or bool(token.strip())
                        yield token
                if not emitted:
                    raise AIGatewayError(f"{provider.display_name} returned an empty response")
            except (asyncio.CancelledError, GeneratorExit, _Refused):
                if is_trial:
                    breaker.release_trial()
                raise
            except Exception as e:  # noqa: BLE001 - any provider failure triggers failover
                reason = self._record_failure(provider, e)
                breaker.record_failure()
                quota_failures += _is_quota(e)
                if emitted:
                    # Tokens already streamed to the client, so no transparent failover.
                    log.error(
                        "ai_gateway_provider_failed",
                        provider=provider.display_name,
                        reason=reason,
                        fallback="NONE_MID_STREAM",
                        depth=idx,
                        stream=True,
                    )
                    raise
                if has_next:
                    self._metrics.record_fallback()
                log.warning(
                    "ai_gateway_provider_failed",
                    provider=provider.display_name,
                    reason=reason,
                    fallback=chain[idx + 1].display_name if has_next else None,
                    depth=idx,
                    stream=True,
                )
                continue
            finally:
                self._in_flight[provider.name] -= 1

            elapsed_ms = int((time.monotonic() - start) * 1000)
            self._last_used_provider = provider.name
            self._metrics.record_success(provider.name)
            self._metrics.record_latency(provider.name, elapsed_ms)
            self._health.record_success(provider.name)
            breaker.record_success()
            log.info(
                "ai_gateway_provider_success",
                provider=provider.display_name,
                latency_ms=elapsed_ms,
                depth=idx,
                stream=True,
            )
            return

        raise _exhausted(chain, quota_failures, busy)

    # ------------------------------------------------------------------
    # Health / stats
    # ------------------------------------------------------------------

    def health(self) -> dict[str, str]:
        """Provider status keyed by name: UP | DOWN | NOT_CONFIGURED, plus "primary"."""
        out: dict[str, str] = {}
        for key in self._settings.ai_provider_order_list:
            provider = self._providers.get(key)
            if provider is None or not provider.is_configured():
                out[key] = "NOT_CONFIGURED"
            else:
                state = self._breakers[key].state
                out[key] = "DOWN" if state == CircuitState.OPEN else "UP"
        out["primary"] = self._settings.primary_provider
        return out

    def available(self) -> bool:
        """True when at least one configured provider's circuit is not open."""
        return any(self._breakers[p.name].state != CircuitState.OPEN for p in self._default_chain())

    def stats(self) -> dict[str, object]:
        return self._metrics.snapshot(self._settings.ai_provider_order_list)

    def provider_statuses(self) -> list[dict[str, object]]:
        """Per-provider status in failover order — backs GET /api/v1/ai/providers."""
        out: list[dict[str, object]] = []
        for key in self._settings.ai_provider_order_list:
            provider = self._providers.get(key)
            configured = provider is not None and provider.is_configured()
            state = self._breakers[key].state if key in self._breakers else CircuitState.CLOSED
            status = (
                "NOT_CONFIGURED"
                if not configured
                else ("DOWN" if state == CircuitState.OPEN else "UP")
            )
            out.append(
                {
                    "name": key,
                    "displayName": provider.display_name if provider else key,
                    "configured": configured,
                    "status": status,
                    "circuitState": state.value,
                    "health": self._health.get_status(key).value,
                }
            )
        return out

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _default_chain(self) -> list[LlmProvider]:
        chain = []
        for key in self._settings.ai_provider_order_list:
            provider = self._providers.get(key)
            if provider is not None and provider.is_configured():
                chain.append(provider)
        return chain

    def _ordered_configured(self, preferred: list[str] | None) -> list[LlmProvider]:
        """Configured providers with ``preferred`` pulled to the front, then the
        rest of the default chain appended for failover. Unknown/unconfigured
        preferences are skipped; a falsy preference yields the default order.
        """
        if not preferred:
            return self._default_chain()
        chain: list[LlmProvider] = []
        for key in preferred:
            provider = self._providers.get(key)
            if provider is not None and provider.is_configured() and provider not in chain:
                chain.append(provider)
        for provider in self._default_chain():
            if provider not in chain:
                chain.append(provider)
        return chain

    def _configured_keys(self) -> list[str]:
        return [p.name for p in self._default_chain()]
