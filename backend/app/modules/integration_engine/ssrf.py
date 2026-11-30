from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

from app.core.config import get_settings
from app.core.errors import RCHError


class SSRFBlockedError(RCHError):
    def __init__(self, message: str, *, details: dict | None = None) -> None:
        super().__init__(
            status_code=400,
            error_category="ssrf_blocked",
            code="outbound_destination_blocked",
            message=message,
            remediation="Configure a public HTTPS endpoint approved for outbound integration.",
            details=details,
        )


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_outbound_url(
    url: str,
    *,
    allow_test_provider_host: bool = False,
    resolve_dns: bool = True,
) -> str:
    """Validate an outbound URL against SSRF, scheme, IP, and DNS rules."""
    if not url or len(url) > 2048:
        raise SSRFBlockedError("Outbound URL is empty or exceeds maximum length (2048).")

    parsed = urlparse(url.strip())
    scheme = (parsed.scheme or "").lower()
    hostname = (parsed.hostname or "").lower()

    if not hostname:
        raise SSRFBlockedError("Outbound URL must include a valid hostname.")

    if parsed.username or parsed.password:
        raise SSRFBlockedError(
            "Embedded credentials in URLs are prohibited; use the Authentication Manager."
        )

    settings = get_settings()
    test_host_allowed = (
        allow_test_provider_host
        and settings.rch_allow_loopback_test_provider
        and hostname in settings.allowed_test_hosts_set
    )

    if scheme == "https":
        pass
    elif scheme == "http" and test_host_allowed:
        pass
    else:
        raise SSRFBlockedError(
            f"URL scheme '{scheme}' is not permitted for outbound host '{hostname}'. Only HTTPS is allowed.",
            details={"scheme": scheme, "hostname": hostname},
        )

    # Reject literal IP addresses in private/reserved/metadata ranges unless test allowlisted
    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_forbidden_ip(literal_ip) and not test_host_allowed:
            raise SSRFBlockedError(
                f"Outbound destination IP '{literal_ip}' is in a private, loopback, or reserved network range.",
                details={"ip": str(literal_ip)},
            )
        return url.strip()

    # Block obvious metadata hostnames
    if hostname in {"metadata.google.internal", "metadata", "instance-data"}:
        raise SSRFBlockedError(f"Cloud metadata hostname '{hostname}' is strictly blocked.")

    if not resolve_dns:
        return url.strip()

    # Reject RFC 2606 / documentation / placeholder hostnames before attempting DNS
    placeholder_exact = {
        "example.com",
        "example.org",
        "example.net",
        "your-company.erpnext.com",
        "api.your-service.com",
    }
    if (
        hostname in placeholder_exact
        or hostname.endswith(".example.com")
        or hostname.endswith(".example.org")
        or hostname.endswith(".example.net")
        or hostname.endswith(".invalid")
    ):
        raise SSRFBlockedError(
            f"Placeholder hostname '{hostname}' cannot be used as an outbound integration endpoint. Configure your real system's HTTPS URL.",
            details={"hostname": hostname, "reason": "placeholder_endpoint"},
        )

    try:
        addr_infos = socket.getaddrinfo(hostname, parsed.port or (443 if scheme == "https" else 80))
    except socket.gaierror as exc:
        raise SSRFBlockedError(
            f"DNS resolution failed for outbound host '{hostname}'.",
            details={"hostname": hostname},
        ) from exc

    resolved_ips: set[str] = set()
    for info in addr_infos:
        ip_str = info[4][0]
        resolved_ips.add(ip_str)
        ip_obj = ipaddress.ip_address(ip_str)
        if _is_forbidden_ip(ip_obj) and not test_host_allowed:
            raise SSRFBlockedError(
                f"Outbound host '{hostname}' resolved to blocked private/reserved IP '{ip_str}'.",
                details={"hostname": hostname, "resolved_ip": ip_str},
            )

    if not resolved_ips:
        raise SSRFBlockedError(f"Outbound host '{hostname}' resolved to no IP addresses.")

    return url.strip()
