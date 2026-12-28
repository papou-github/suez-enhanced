"""Bounded SUEZ requests and safe cleanup, including failed login."""
import asyncio
import logging

from pysuez.suez_client import TelemetryMode

_LOGGER = logging.getLogger(__name__)


async def async_close_client(client):
    """Always close the session, without masking the original request error."""
    try:
        await client.close_session()
    except Exception as exc:
        _LOGGER.warning("SUEZ session cleanup failed: %s", type(exc).__name__)


async def async_fetch_daily(client, start, end):
    """Close connections on success, failed authentication and cancellation."""
    try:
        async with asyncio.timeout(60):
            await client._connect()
            return await client.fetch_telemetry(TelemetryMode.DAILY, start, end)
    finally:
        await async_close_client(client)


def api_error_reason(exc):
    """Return a safe diagnostic without URLs, response content or credentials."""
    if str(exc) == "Token not found in query":
        return "authentication_token_missing"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, (ValueError, TypeError)):
        return "invalid_telemetry"
    return type(exc).__name__
