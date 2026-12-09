"""SSRF-safe page fetcher: public hosts only, http/https on 80/443, redirects re-validated on every hop.

DNS rebinding: the address that passed the check is the address connected to. `PinnedBackend` (an httpcore network
backend) dials the vetted IP for each host and refuses hosts that were not vetted, while TLS SNI, certificate
verification and the `Host` header keep using the hostname. URLs are parsed with httpx's own parser, so the host that
is vetted is exactly the host httpx would dial. The whole fetch (every hop) has one `FETCH_DEADLINE`.
"""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Iterable
from urllib.parse import urljoin

import httpcore
import httpx

FETCH_TIMEOUT = 10.0
FETCH_DEADLINE = 15.0
MAX_FETCH_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 5
USER_AGENT = "Mozilla/5.0 (compatible; ShoppingList/1.0)"
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}

Resolver = Callable[[str], Awaitable[list[str]]]

_NAT64 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))


class UnsafeURL(ValueError):
    """The URL points somewhere the server must not fetch from."""


async def system_resolver(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


async def _public_resolver(_host: str) -> list[str]:
    return ["93.184.216.34"]  # used only when a test transport is injected and no resolver is given


def _embedded_ipv4(addr: ipaddress.IPv6Address) -> Iterable[ipaddress.IPv4Address]:
    if addr.ipv4_mapped is not None:
        yield addr.ipv4_mapped
    if addr.sixtofour is not None:
        yield addr.sixtofour
    if addr.teredo is not None:
        yield from addr.teredo
    if any(addr in net for net in _NAT64):
        yield ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)


def _is_public(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or not addr.is_global
    )


def _check_address(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    addr = ipaddress.ip_address(raw.split("%", 1)[0])
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [addr]
    if isinstance(addr, ipaddress.IPv6Address):
        candidates += list(_embedded_ipv4(addr))
    if not all(_is_public(a) for a in candidates):
        raise UnsafeURL("Refusing to fetch from a non-public address")
    return addr.ipv4_mapped if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped else addr


async def vet_url(url: str, resolver: Resolver) -> tuple[str, str]:
    """Checks `url` and returns `(host, ip)`: the host exactly as httpx will dial it, and the public address to use.

    Every resolved address must be public (one private answer fails the URL); IPv4 is preferred for the connection.
    """
    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, ValueError) as exc:
        raise UnsafeURL("Invalid URL") from exc
    if parsed.scheme not in ("http", "https"):
        raise UnsafeURL("Only http and https URLs are allowed")
    host = parsed.raw_host.decode("ascii").lower()
    if not host:
        raise UnsafeURL("URL has no host")
    if parsed.port not in (None, 80, 443):
        raise UnsafeURL("Only ports 80 and 443 are allowed")
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        try:
            addresses = await resolver(host)
        except OSError as exc:
            raise UnsafeURL("Could not resolve the host") from exc
    if not addresses:
        raise UnsafeURL("Could not resolve the host")
    vetted = [_check_address(a) for a in addresses]
    vetted.sort(key=lambda a: a.version)  # IPv4 first
    return host, str(vetted[0])


async def ensure_public_url(url: str, resolver: Resolver) -> None:
    await vet_url(url, resolver)


class PinnedBackend(httpcore.AsyncNetworkBackend):
    """Connects each host to the address it was vetted with (`pin`); refuses any other host."""

    def __init__(self, inner: httpcore.AsyncNetworkBackend | None = None) -> None:
        self._inner = inner or httpcore.AnyIOBackend()
        self._pins: dict[str, str] = {}

    def pin(self, host: str, ip: str) -> None:
        self._pins[host.lower()] = ip

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        ip = self._pins.get(host.lower())
        if ip is None:
            raise httpcore.ConnectError("Host was not vetted")
        return await self._inner.connect_tcp(
            ip, port, timeout=timeout, local_address=local_address, socket_options=socket_options
        )

    async def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None
    ) -> httpcore.AsyncNetworkStream:
        raise httpcore.ConnectError("Unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class PinnedTransport(httpx.AsyncHTTPTransport):
    """`httpx.AsyncHTTPTransport` whose connection pool dials through a `PinnedBackend` (no proxies, no env)."""

    def __init__(self, backend: PinnedBackend) -> None:
        super().__init__(trust_env=False)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(trust_env=False),
            max_connections=4,
            max_keepalive_connections=0,
            network_backend=backend,
        )


async def safe_fetch(
    url: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: Resolver | None = None,
    backend: PinnedBackend | None = None,
) -> str:
    """GET ``url`` (10 s per step, 15 s overall, 2 MB cap, up to 5 manually followed redirects) and return the body.

    ``transport`` replaces the pinned transport (tests); ``backend`` replaces the network backend under it.
    """
    if resolver is None:
        resolver = _public_resolver if transport is not None else system_resolver
    pinned = backend or PinnedBackend()
    async with (
        asyncio.timeout(FETCH_DEADLINE),
        httpx.AsyncClient(
            timeout=FETCH_TIMEOUT,
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT},
            transport=transport or PinnedTransport(pinned),
            trust_env=False,
        ) as client,
    ):
        current = url
        for _hop in range(MAX_REDIRECTS + 1):
            host, ip = await vet_url(current, resolver)
            pinned.pin(host, ip)
            async with client.stream("GET", current) as response:
                if response.status_code in _REDIRECT_STATUSES and (location := response.headers.get("location")):
                    current = urljoin(current, location)
                    continue
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) >= MAX_FETCH_BYTES:
                        del body[MAX_FETCH_BYTES:]
                        break
                return bytes(body).decode(response.encoding or "utf-8", errors="replace")
        raise UnsafeURL("Too many redirects")
