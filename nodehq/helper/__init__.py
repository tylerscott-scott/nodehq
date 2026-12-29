"""Read-only NodeHQ metrics helper. Keep this package standard-library only."""

from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network

# Derive the shared IPv4 /10 from the repository's documentation subnet.
TAILNET = (ip_network("100.64.10.0/10", strict=False), ip_network("fd7a:115c:a1e0::/48"))
PORT = 8841


def address(host: str) -> IPv4Address | IPv6Address:
    # Pin localhost to an IP too. Never resolve a name or accept an IPv6 zone.
    if "%" in host:
        raise ValueError("Use an unscoped IP address")
    return ip_address("127.0.0.1" if host == "localhost" else host)


def allowed(ip: IPv4Address | IPv6Address) -> bool:
    return ip.is_loopback or any(ip in network for network in TAILNET)


def listed_ips(node: dict) -> set[IPv4Address | IPv6Address]:
    """Only literal, unscoped addresses from the daemon's device record."""
    values = node.get("TailscaleIPs")
    ips = set()
    if isinstance(values, list):
        for value in values:
            if isinstance(value, str) and "%" not in value:
                try:
                    ips.add(ip_address(value))
                except ValueError:
                    continue
    return ips


def valid_token(value: object) -> bool:
    return (isinstance(value, str) and 32 <= len(value) <= 256
            and value.isascii() and value.isprintable() and " " not in value)
