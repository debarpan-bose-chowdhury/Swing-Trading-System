"""The network guard (tests/netguard.py) holds where the live code reaches the network through yfinance: a download under the
guard fails its test, though yfinance swallows the refusal (TB-2)."""

import socket

import pytest

from tests.netguard import NetworkBlocked


def test_a_yfinance_download_under_the_guard_fails_the_test(pytester):
    pytester.makeconftest("from tests.netguard import block_network  # noqa: F401\n")
    pytester.makepyfile(
        """
        import yfinance as yf


        def test_download():
            frame = yf.download(["RELIANCE.NS"], period="5d", progress=False, threads=False)  # swallows the refusal
            assert frame.empty
        """
    )
    result = pytester.runpytest_inprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(["*blocked network attempts*curl_cffi Curl.perform*"])


def test_a_lookup_or_a_datagram_to_another_machine_is_refused():
    with pytest.raises(NetworkBlocked):
        socket.gethostbyname("example.com")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s, pytest.raises(NetworkBlocked):
        s.sendto(b"x", ("192.0.2.1", 9))
