import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit


class UnsafeURLError(ValueError):
    pass


async def resolve_public_url(url: str) -> tuple[str, str]:
    """Validate a user-supplied URL; return (hostname, a public IP to connect to).

    Connect to the returned IP (sending the hostname in the Host header / SNI),
    so a second DNS lookup can't swap in an internal address (DNS rebinding).
    """
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise UnsafeURLError("only https URLs are allowed")
    if not parts.hostname or parts.username or parts.password:
        raise UnsafeURLError("invalid host")
    if parts.port not in (None, 443):
        raise UnsafeURLError("port not allowed")

    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(parts.hostname, 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise UnsafeURLError("host does not resolve") from None

    ips = {ipaddress.ip_address(info[4][0]) for info in infos}
    for ip in ips:
        # is_global is False for loopback, private, link-local (169.254.x.x,
        # the cloud metadata service), reserved and shared address space
        if not ip.is_global:
            raise UnsafeURLError(f"address {ip} is not public")
    return parts.hostname, str(sorted(ips, key=str)[0])
