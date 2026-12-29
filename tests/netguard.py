"""No test reaches the network: block_network, an autouse fixture that each suite's conftest.py imports, refuses any name
lookup or socket connect that leaves the machine (loopback, such as the /health tests' own server, is allowed), clears the
proxy variables, since a proxy on loopback would carry a request out, and stops curl_cffi (yfinance's HTTP client, which does
its own lookups and sockets in C). A refused call raises NetworkBlocked, which is not an OSError, so no retry loop can swallow
it; a curl_cffi attempt also fails the test at teardown, because yfinance swallows every exception of a download."""

import ipaddress
import socket

import pytest

try:
    from curl_cffi.curl import Curl
except ImportError:  # an environment without curl_cffi has nothing of it to stop
    Curl = None

PROXY_VARIABLES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


class NetworkBlocked(RuntimeError):
    """A test tried to reach another machine."""


def _local(host) -> bool:
    if host in (None, "", "localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:  # a host name other than localhost
        return False


def _guarded_send(sendto):
    def guarded(sock: socket.socket, data, *args):  # sendto(data, address) or sendto(data, flags, address)
        if isinstance(args[-1], tuple) and not _local(args[-1][0]):
            raise NetworkBlocked(f"a test tried to send to {args[-1]!r}; tests run offline (tests/netguard.py)")
        return sendto(sock, data, *args)

    return guarded


def _guarded_connect(connect):
    def guarded(sock: socket.socket, address):
        if isinstance(address, tuple) and not _local(address[0]):  # not a tuple: an AF_UNIX path
            raise NetworkBlocked(f"a test tried to connect to {address!r}; tests run offline (tests/netguard.py)")
        return connect(sock, address)

    return guarded


def _guarded_lookup(lookup):
    def guarded(host, *args, **kwargs):
        if not _local(host.decode() if isinstance(host, bytes) else host):
            raise NetworkBlocked(f"a test tried to look up {host!r}; tests run offline (tests/netguard.py)")
        return lookup(host, *args, **kwargs)

    return guarded


def _blocked_perform(attempts: list):
    def perform(curl, *args, **kwargs):
        attempts.append("curl_cffi Curl.perform")
        raise NetworkBlocked("a test tried to reach the network through curl_cffi; tests run offline (tests/netguard.py)")

    return perform


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    """Refuse every name lookup and socket connect that leaves the machine for the test, use no proxy, stop curl_cffi, and
    fail the test at teardown if it tried curl_cffi, even when the caller swallowed the refusal."""
    for name in PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        monkeypatch.setattr(socket, name, _guarded_lookup(getattr(socket, name)))
    monkeypatch.setattr(socket.socket, "sendto", _guarded_send(socket.socket.sendto))
    monkeypatch.setattr(socket.socket, "connect", _guarded_connect(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", _guarded_connect(socket.socket.connect_ex))
    attempts = []
    if Curl is not None:
        monkeypatch.setattr(Curl, "perform", _blocked_perform(attempts))
    yield
    if attempts:
        pytest.fail(f"blocked network attempts (the caller may have swallowed the refusal): {attempts}", pytrace=False)
