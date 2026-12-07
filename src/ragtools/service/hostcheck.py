"""Host and Origin validation for the loopback HTTP API (#24).

The API binds to loopback and has no authentication. Loopback is a network
location, not an authorization: a web page the user visits can reach it from
their own browser.

* **Host.** A page on ``evil.example`` that re-points its DNS name at 127.0.0.1
  (DNS rebinding) is same-origin with this service as far as the browser is
  concerned, and reads every response. Its requests still carry
  ``Host: evil.example:21420`` — so a request whose Host is not a loopback name
  is refused.
* **Origin.** A cross-site form or ``fetch`` POST needs no rebinding at all; it
  arrives with the right Host and the attacker's ``Origin``. On a mutating
  method, an ``Origin`` that is not this service's own is refused.

Non-browser clients (the CLI, the MCP proxy, the tray, external HTTP clients)
send ``Host: 127.0.0.1:<port>`` and no ``Origin``, and are unaffected.

This is not authentication: any local process can still call the API. Per-client
authorization is separate work.
"""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

logger = logging.getLogger("ragtools.service")

#: Names a loopback listener is legitimately addressed by.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def hostname_of(host_header: str) -> str:
    """The lower-cased host name in a ``Host`` header, without its port.

    Handles ``name``, ``name:port``, ``[v6]`` and ``[v6]:port``. An unparseable
    value comes back as-is, so it simply fails the allow-list.
    """
    value = (host_header or "").strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end != -1 else value
    if value.count(":") == 1:
        return value.rsplit(":", 1)[0]
    return value


def host_allowed(host_header: str, extra: frozenset[str] = frozenset()) -> bool:
    name = hostname_of(host_header)
    return bool(name) and (name in LOOPBACK_HOSTS or name in extra)


def origin_allowed(origin: str, host_header: str) -> bool:
    """Whether ``origin`` is this service's own origin.

    Same-origin means the Origin's ``host[:port]`` is exactly the ``Host`` the
    request was sent to. ``null`` (a sandboxed frame, a ``file://`` page) and
    anything unparseable are not.
    """
    try:
        parts = urlsplit(origin.strip())
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return False
    return parts.netloc.lower() == (host_header or "").strip().lower()


def _extra_hosts() -> frozenset[str]:
    """Extra allowed host names from settings (``allowed_hosts``), plus the
    configured bind host — someone who bound the service to another address
    did so on purpose and must still be able to reach it."""
    try:
        from ragtools.service.app import get_settings

        settings = get_settings()
    except Exception:  # noqa: BLE001 — before the lifespan, or in a bare test app
        settings = _fallback_settings()
    names = {str(h).strip().lower() for h in getattr(settings, "allowed_hosts", []) if h}
    bind = str(getattr(settings, "service_host", "") or "").strip().lower()
    if bind and bind not in ("0.0.0.0", "::"):
        names.add(bind)
    return frozenset(names)


_fallback = None


def _fallback_settings():
    """Settings read once, for requests that arrive before the service has
    its own. Reading the config file on every such request would be wasteful."""
    global _fallback
    if _fallback is None:
        from ragtools.config import Settings

        _fallback = Settings()
    return _fallback


def _refuse(code: str, message: str):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=403, content={"error": message, "code": code})


def install_host_checks(app) -> None:
    """Refuse a non-loopback ``Host``, and a foreign ``Origin`` on writes."""
    from fastapi import Request

    @app.middleware("http")
    async def _host_and_origin(request: Request, call_next):
        host = request.headers.get("host", "")
        if not host_allowed(host, _extra_hosts()):
            logger.warning("Refused a request with Host %r from %s", host[:100],
                           request.client.host if request.client else "?")
            return _refuse(
                "HOST_NOT_ALLOWED",
                "This service answers only to a loopback host name "
                "(127.0.0.1, localhost or [::1]).")
        if request.method in _MUTATING:
            origin = request.headers.get("origin")
            if origin is not None and not origin_allowed(origin, host):
                logger.warning("Refused %s %s with Origin %r", request.method,
                               request.url.path, origin[:100])
                return _refuse(
                    "ORIGIN_NOT_ALLOWED",
                    "This request came from another web origin and was refused.")
        return await call_next(request)
