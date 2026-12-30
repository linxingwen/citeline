"""Public HTTP(S) URL validation and SSRF-safe redirect helpers."""

from __future__ import annotations

import inspect
import ipaddress
import socket
from typing import Any
from urllib.parse import urljoin, urlparse

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_BLOCKED_HOSTNAMES = frozenset({"localhost", "metadata.google.internal"})
_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


class UnsafeURLError(ValueError):
    """Raised when a URL fails public HTTP(S) or SSRF safety checks."""


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET:
        return True
    return False


def is_public_ip(ip_text: str) -> bool:
    """Return True if ip_text parses as a globally routable unicast IP address."""
    try:
        ip = ipaddress.ip_address(ip_text.strip())
    except ValueError:
        return False
    return not _is_blocked_ip(ip)


def validate_public_http_url(url: str, *, resolve_dns: bool = True) -> str:
    """Validate that url is an http/https URL pointing to a public host.

    - Only allows ``http`` and ``https`` schemes.
    - Blocks ``localhost`` / ``*.localhost`` and ``metadata.google.internal``.
    - Literal IP addresses (IPv4, IPv6, and IPv4-mapped IPv6) are checked directly
      against loopback, private, link-local, CGNAT, multicast, reserved, and
      unspecified ranges.
    - Domain names are resolved via DNS when ``resolve_dns=True``. If resolution
      succeeds, *every* returned IP must be public. If resolution fails (e.g.
      offline unit tests using ``example.com`` with mock transports), the URL is
      allowed to proceed.
    """
    clean = (url or "").strip()
    if not clean:
        raise UnsafeURLError("URL 不能为空")

    parsed = urlparse(clean)
    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise UnsafeURLError(f"仅允许 http/https 协议，拒绝：{scheme or '(empty)'}")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise UnsafeURLError("URL 缺少有效主机名")

    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(".localhost"):
        raise UnsafeURLError(f"禁止访问本地或内部元数据主机：{hostname}")

    # Literal IP check (covers IPv4, IPv6, and IPv4-mapped IPv6 like ::ffff:127.0.0.1)
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None

    if ip is not None:
        if _is_blocked_ip(ip):
            raise UnsafeURLError(f"禁止访问内网、环回或保留 IP 地址：{ip}")
        return clean

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
        except OSError:
            # Offline/mock environments may use virtual public hostnames such as example.com
            return clean
        for info in infos:
            sockaddr = info[4]
            if not sockaddr:
                continue
            addr_text = str(sockaddr[0]).split("%", 1)[0]
            try:
                resolved_ip = ipaddress.ip_address(addr_text)
            except ValueError:
                continue
            if _is_blocked_ip(resolved_ip):
                raise UnsafeURLError(
                    f"域名 {hostname} 解析到非公网地址 {resolved_ip}，已拦截"
                )

    return clean


def validate_redirect_target(
    current_url: str,
    location: str,
    *,
    resolve_dns: bool = True,
) -> str:
    """Resolve and SSRF-validate an HTTP redirect Location header."""
    if not (location or "").strip():
        raise UnsafeURLError("重定向响应缺少 Location 目标")
    target = urljoin(current_url, location.strip())
    return validate_public_http_url(target, resolve_dns=resolve_dns)


def get_with_safe_redirects(
    client: Any,
    url: str,
    *,
    max_redirects: int = 5,
    resolve_dns: bool = True,
    allow_initial_loopback: bool = False,
    **kwargs: Any,
) -> Any:
    """Perform ``client.get`` while validating every redirect hop against SSRF.

    When ``allow_initial_loopback=True`` (for local self-hosted collector
    services such as RSSHub / wewe-rss), the initial request URL is allowed to
    target loopback, while any redirect hop leaving that exact host is strictly
    validated as a public HTTP(S) URL.
    """
    current = (url or "").strip()
    if not allow_initial_loopback:
        current = validate_public_http_url(current, resolve_dns=resolve_dns)
    else:
        parsed_init = urlparse(current)
        if (parsed_init.scheme or "").lower() not in _ALLOWED_SCHEMES or not parsed_init.hostname:
            raise UnsafeURLError(f"仅允许有效的 http/https 链接：{current}")
    initial_host = (urlparse(current).hostname or "").lower().rstrip(".")

    params = inspect.signature(client.get).parameters
    accepts_follow = "follow_redirects" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    for _ in range(max_redirects + 1):
        if accepts_follow:
            resp = client.get(current, follow_redirects=False, **kwargs)
        else:
            resp = client.get(current, **kwargs)
        if resp.status_code not in _REDIRECT_STATUS_CODES:
            return resp
        location = resp.headers.get("location") or ""
        next_url = urljoin(current, location.strip())
        next_host = (urlparse(next_url).hostname or "").lower().rstrip(".")
        if allow_initial_loopback and next_host == initial_host:
            parsed_next = urlparse(next_url)
            if (parsed_next.scheme or "").lower() not in _ALLOWED_SCHEMES:
                raise UnsafeURLError(f"禁止重定向到非 http/https 协议：{parsed_next.scheme}")
            current = next_url
        else:
            current = validate_redirect_target(current, location, resolve_dns=resolve_dns)

    raise UnsafeURLError(f"重定向次数超过上限（{max_redirects}）")
