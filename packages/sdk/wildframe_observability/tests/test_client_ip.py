"""Tests for client_ip: the gateway's X-Real-IP is believed only from a trusted proxy address."""

from starlette.requests import Request
from wildframe_observability.client_ip import client_ip


def test_an_ipv4_mapped_peer_matches_an_ipv4_trusted_range():
    request = Request(
        {
            "type": "http",
            "client": ("::ffff:10.0.1.5", 1),
            "headers": [(b"x-real-ip", b"198.51.100.1")],
        }
    )

    assert client_ip(request, "10.0.0.0/16") == "198.51.100.1"
