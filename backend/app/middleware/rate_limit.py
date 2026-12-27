"""Rate limiting (slowapi).

In-memory storage by default — fine for a single-process deployment.
Swap `storage_uri` to a Redis URI for multi-worker deployments without
touching call sites, same "start simple behind an interface" approach as
app/core/cache.py.

The global default limit applies to every route automatically via
SlowAPIMiddleware (wired in app/main.py) — routes that shouldn't be
rate-limited at all (health checks, hit frequently by orchestrators) are
marked with @limiter.exempt, not given a higher limit.
"""

from ipaddress import IPv6Address, ip_address, ip_network

from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.requests import Request

from app.core.config import get_settings
from app.core.logging import get_logger

log = get_logger(__name__)

# Shared by every request that should carry the proxy header but does not.
UNVERIFIED_CLIENT = "unverified"


def client_ip(request: Request) -> str:
    """Identity used for per-client limits.

    With CLIENT_IP_HEADER set, only that header is read. A missing or invalid
    value means the request did not come through the trusted proxy as expected,
    so it goes into one shared bucket and is logged. Behind a proxy the socket
    peer is the proxy itself and would be shared by everyone anyway.
    """
    header = get_settings().client_ip_header
    if not header:
        return get_remote_address(request)
    values = request.headers.getlist(header)
    # A trusted proxy sends exactly one; more means something else added one.
    value = values[0].strip() if len(values) == 1 else ""
    try:
        address = ip_address(value)
    except ValueError:
        log.warning("client_ip_header_unusable", header=header, present=bool(values))
        return UNVERIFIED_CLIENT
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        # One subscriber usually holds a whole /64.
        return str(ip_network((int(address), 64), strict=False))
    return str(address)


limiter = Limiter(key_func=client_ip, default_limits=[get_settings().rate_limit_default])
