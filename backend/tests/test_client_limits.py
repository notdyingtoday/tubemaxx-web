"""Tests for aggregated, trusted client identity used by abuse quotas."""

from __future__ import annotations

from app.core.client import client_limit_key, resolve_client_key, resolve_client_ip


def test_ipv4_limit_key_is_exact() -> None:
    assert client_limit_key("203.0.113.7", 64) == "v4:203.0.113.7"


def test_ipv6_limit_key_groups_same_64() -> None:
    first = client_limit_key("2001:db8:1:2::1", 64)
    second = client_limit_key("2001:db8:1:2:ffff::9", 64)

    assert first == second
    assert first.startswith("v6:2001:db8:1:2::/64")


def test_ipv6_limit_key_separates_different_64() -> None:
    first = client_limit_key("2001:db8:1:2::1", 64)
    second = client_limit_key("2001:db8:1:3::1", 64)

    assert first != second


def test_ipv6_prefix_length_is_configurable() -> None:
    first = client_limit_key("2001:db8:1:2::1", 56)
    second = client_limit_key("2001:db8:1:3::1", 56)

    assert first == second
    assert first.startswith("v6:2001:db8:1::/56")


def test_ipv4_mapped_ipv6_normalizes_to_ipv4() -> None:
    assert client_limit_key("::ffff:203.0.113.7", 64) == "v4:203.0.113.7"


def test_non_ip_peer_key_is_namespaced() -> None:
    assert client_limit_key("TestClient", 64) == "name:testclient"


def test_resolve_client_key_uses_trusted_proxy_resolution() -> None:
    scope = {
        "type": "http",
        "client": ("127.0.0.1", 1234),
        "headers": [(b"x-real-ip", b"2001:db8:1:2::1")],
    }

    assert resolve_client_key(scope, ["127.0.0.1"], 64).startswith(
        "v6:2001:db8:1:2::/64"
    )


def test_untrusted_peer_cannot_spoof_limit_key() -> None:
    scope = {
        "type": "http",
        "client": ("203.0.113.9", 1234),
        "headers": [(b"x-real-ip", b"2001:db8:1:2::1")],
    }

    assert resolve_client_key(scope, ["127.0.0.1"], 64) == "v4:203.0.113.9"
    assert resolve_client_ip(scope, ["127.0.0.1"]) == "203.0.113.9"
