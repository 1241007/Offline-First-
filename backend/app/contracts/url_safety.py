"""Framework-neutral SSRF-safe public HTTPS URL validation and DNS pinning utility."""

from __future__ import annotations

import ipaddress
import socket
from typing import List, Optional, Tuple
from urllib.parse import urlparse

ALLOWED_PORTS = {443}
BLOCKED_PLACEHOLDER_HOSTS = {"example.com", "example.org", "docs.edunova.app", "localhost"}
CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


def _is_forbidden_ip(ip_str: str) -> bool:
    """Reject loopback, private, link-local, CGNAT, multicast, reserved, and IPv4-mapped IPv6."""
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return True

    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
        if _is_forbidden_ip(str(ip_obj.ipv4_mapped)):
            return True

    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or (isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in CGNAT_NET)
    )


def validate_and_pin_public_url(
    url: str,
    resolver=socket.getaddrinfo,
) -> Tuple[bool, Optional[str], Optional[str], str]:
    """
    Validates URL syntax, enforces HTTPS + port 443, blocks placeholder/IP-literal hosts,
    and resolves DNS immediately to pin a safe public IP (stopping DNS rebinding).
    Returns: (is_safe, pinned_ip, host, reason)
    """
    if not url or not isinstance(url, str):
        return False, None, None, "Blank URL"

    parsed = urlparse(url.strip())
    if parsed.scheme.lower() != "https":
        return False, None, None, f"Only HTTPS scheme permitted (got {parsed.scheme!r})"

    host = parsed.hostname
    if not host:
        return False, None, None, "Missing hostname"

    host_l = host.lower().strip(".")
    if host_l in BLOCKED_PLACEHOLDER_HOSTS or host_l.endswith(".local") or host_l.endswith(".internal"):
        return False, None, host_l, f"Forbidden hostname: {host_l}"

    if parsed.port is not None and parsed.port not in ALLOWED_PORTS:
        return False, None, host_l, f"Unusual port {parsed.port} not permitted"

    try:
        ipaddress.ip_address(host_l)
        return False, None, host_l, "Raw IP literal URLs are not allowed"
    except ValueError:
        pass

    try:
        addr_info = resolver(host_l, 443, type=socket.SOCK_STREAM)
    except Exception as exc:
        return False, None, host_l, f"DNS resolution failed: {exc}"

    resolved_ips: List[str] = []
    for _, _, _, _, sockaddr in addr_info:
        ip_candidate = sockaddr[0]
        if _is_forbidden_ip(ip_candidate):
            return False, None, host_l, f"Resolved to forbidden IP address: {ip_candidate}"
        if ip_candidate not in resolved_ips:
            resolved_ips.append(ip_candidate)

    if not resolved_ips:
        return False, None, host_l, "No valid public IP resolved"

    return True, resolved_ips[0], host_l, "OK"
