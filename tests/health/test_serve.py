"""The HTTPS health server, moved from app/__main__.py with its tests (decision 7): GET /health answers ok with the security headers;
TLS is required; an idle client neither blocks /health nor holds its thread past the timeout."""

import json
import os
import runpy
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

import health.serve as server_module
from health.serve import ApplicationHandler


class HealthEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ApplicationHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def test_health_endpoint_returns_ok(self) -> None:
        with urlopen(f"{self.url}/health", timeout=2) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(json.load(response), {"status": "ok"})
            self.assertEqual(response.headers.get("Strict-Transport-Security"), "max-age=31536000; includeSubDomains")

    def test_unknown_endpoint_returns_not_found(self) -> None:
        with self.assertRaises(HTTPError) as error:
            urlopen(f"{self.url}/unknown")

        self.assertEqual(error.exception.code, 404)
        self.assert_security_headers(error.exception.headers)

    def assert_security_headers(self, headers) -> None:
        for name, value in server_module.SECURITY_HEADERS.items():
            self.assertEqual(headers.get(name), value, name)
        self.assertEqual(headers.get("Server"), "app")

    def test_health_response_has_security_headers(self) -> None:
        with urlopen(f"{self.url}/health", timeout=2) as response:
            self.assert_security_headers(response.headers)

    def test_main_requires_tls_cert_and_key(self) -> None:
        """N03: a RuntimeError traceback; now one line on stderr saying what the command is and what to set, exit 1."""
        env = {k: v for k, v in os.environ.items() if k not in ("TLS_CERTFILE", "TLS_KEYFILE")}
        for given in ({}, {"TLS_CERTFILE": "cert.pem"}, {"TLS_KEYFILE": "key.pem"}):
            with self.subTest(given):
                done = subprocess.run([sys.executable, "-m", "health", "serve"], env=env | given, capture_output=True, text=True, timeout=60, check=False,
                                      cwd=Path(server_module.__file__).resolve().parents[1])
                self.assertEqual((done.returncode, done.stdout), (1, ""))
                (line,) = done.stderr.splitlines()
                self.assertRegex(line, "^python -m health serve is the HTTPS health server.*set TLS_CERTFILE and TLS_KEYFILE")

    @patch("health.serve.ssl.create_default_context")
    @patch("health.serve.ThreadingHTTPServer")
    def test_main_uses_default_port_when_not_configured(self, mock_server, mock_create_context) -> None:
        server = Mock()
        original_socket = object()
        server.socket = original_socket
        wrapped_socket = object()
        mock_server.return_value = server
        context = Mock()
        context.options = 0
        context.wrap_socket.return_value = wrapped_socket
        mock_create_context.return_value = context

        with patch.dict(os.environ, {"TLS_CERTFILE": "cert.pem", "TLS_KEYFILE": "key.pem"}, clear=True):
            server_module.serve()

        mock_server.assert_called_once_with(("0.0.0.0", 8080), ApplicationHandler)
        mock_create_context.assert_called_once_with(server_module.ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain.assert_called_once_with(certfile="cert.pem", keyfile="key.pem")
        self.assertEqual(context.minimum_version, server_module.ssl.TLSVersion.TLSv1_2)
        self.assertEqual(context.options, 0)
        context.wrap_socket.assert_called_once_with(original_socket, server_side=True, do_handshake_on_connect=False)
        self.assertIs(server.socket, wrapped_socket)
        server.serve_forever.assert_called_once_with()

    @patch("health.serve.ssl.create_default_context")
    @patch("health.serve.ThreadingHTTPServer")
    def test_main_uses_configured_port(self, mock_server, mock_create_context) -> None:
        server = Mock()
        original_socket = object()
        server.socket = original_socket
        wrapped_socket = object()
        mock_server.return_value = server
        context = Mock()
        context.options = 0
        context.wrap_socket.return_value = wrapped_socket
        mock_create_context.return_value = context

        with patch.dict(os.environ, {"PORT": "9000", "TLS_CERTFILE": "cert.pem", "TLS_KEYFILE": "key.pem"}, clear=True):
            server_module.serve()

        mock_server.assert_called_once_with(("0.0.0.0", 9000), ApplicationHandler)
        mock_create_context.assert_called_once_with(server_module.ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain.assert_called_once_with(certfile="cert.pem", keyfile="key.pem")
        self.assertEqual(context.minimum_version, server_module.ssl.TLSVersion.TLSv1_2)
        self.assertEqual(context.options, 0)
        context.wrap_socket.assert_called_once_with(original_socket, server_side=True, do_handshake_on_connect=False)
        self.assertIs(server.socket, wrapped_socket)
        server.serve_forever.assert_called_once_with()

    @patch("health.serve.ThreadingHTTPServer")
    @patch("health.serve.ssl.create_default_context")
    def test_module_run_executes_main_entrypoint(self, mock_create_context, mock_server) -> None:
        server = Mock()
        original_socket = object()
        server.socket = original_socket
        wrapped_socket = object()
        mock_server.return_value = server
        context = Mock()
        context.options = 0
        context.wrap_socket.return_value = wrapped_socket
        mock_create_context.return_value = context

        with patch.dict(os.environ, {"PORT": "7000", "TLS_CERTFILE": "cert.pem", "TLS_KEYFILE": "key.pem"}, clear=True), \
                patch.object(sys, "argv", ["health", "serve"]), self.assertRaises(SystemExit):
            runpy.run_module("health", run_name="__main__")

        self.assertEqual(mock_server.call_args.args[0], ("0.0.0.0", 7000))
        self.assertEqual(mock_server.call_args.args[1].__name__, "ApplicationHandler")
        mock_create_context.assert_called_once_with(server_module.ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain.assert_called_once_with(certfile="cert.pem", keyfile="key.pem")
        self.assertEqual(context.minimum_version, server_module.ssl.TLSVersion.TLSv1_2)
        self.assertEqual(context.options, 0)
        context.wrap_socket.assert_called_once_with(original_socket, server_side=True, do_handshake_on_connect=False)
        self.assertIs(server.socket, wrapped_socket)
        server.serve_forever.assert_called_once_with()



@pytest.fixture
def tls_port(tmp_path):
    """(port, certificate) of server_module.tls_server on loopback, with a throwaway self-signed certificate for 127.0.0.1."""
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("needs the openssl command to make a throwaway certificate")
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    server = server_module.tls_server(("127.0.0.1", 0), str(cert), str(key))
    server.handle_error = lambda request, address: None  # an idle client's handshake ends in an error when it closes
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_port, cert
    server.shutdown()
    thread.join()
    server.server_close()


def test_an_idle_client_does_not_stop_health(tls_port) -> None:
    """B-9: the TLS handshake ran inside accept(), so one client that connected and sent nothing stopped /health for everyone."""
    port, cert = tls_port
    with socket.create_connection(("127.0.0.1", port)):
        client = ssl.create_default_context(cafile=str(cert))  # verifies the throwaway certificate, host name included
        with urlopen(f"https://127.0.0.1:{port}/health", timeout=5, context=client) as response:
            assert (response.status, json.load(response)) == (200, {"status": "ok"})


def test_an_idle_client_is_dropped_after_the_timeout(tls_port) -> None:
    """B-9: the handler's timeout covers the handshake, so an idle client holds its thread for that long only."""
    assert ApplicationHandler.timeout == 10  # seconds; shortened below so the test is quick
    port, _ = tls_port
    with patch.object(ApplicationHandler, "timeout", 0.2), socket.create_connection(("127.0.0.1", port)) as idle:
        idle.settimeout(5)
        assert idle.recv(1) == b""  # the server gave up and closed the connection
