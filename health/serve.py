"""The HTTPS health server (`python -m health serve`, decision 7): answers GET /health with {"status": "ok"} and nothing else, as CI/CD's
service image, staging, the security scan and production expect. Moved here from app/__main__.py unchanged in behaviour; it reports
that the service is up, not the layers' health (that is `python -m health`)."""


import json
import os
import ssl
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

SECURITY_HEADERS = {
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "Content-Security-Policy": "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


class ApplicationHandler(BaseHTTPRequestHandler):
    timeout = 10  # seconds a connection may sit idle, the TLS handshake included (it runs here, not in accept())

    def version_string(self) -> str:
        return "app"  # do not leak server/Python versions

    def end_headers(self) -> None:
        for name, value in SECURITY_HEADERS.items():  # applies to every response, incl. errors
            self.send_header(name, value)
        super().end_headers()

    def do_GET(self) -> None:
        if urlparse(self.path).path == "/health":
            body = json.dumps({"status": "ok"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(404)


def serve(environ: dict[str, str] | None = None) -> None:
    env = os.environ if environ is None else environ
    port = int(env.get("PORT", "8080"))
    certfile = env.get("TLS_CERTFILE")
    keyfile = env.get("TLS_KEYFILE")

    if not certfile or not keyfile:
        sys.exit("python -m health serve is the HTTPS health server (GET /health): set TLS_CERTFILE and TLS_KEYFILE to its certificate and "
                 "key files")

    tls_server(("0.0.0.0", port), certfile, keyfile).serve_forever()


def tls_server(address: tuple[str, int], certfile: str, keyfile: str) -> ThreadingHTTPServer:
    """The HTTPS server. The handshake is left to each connection's thread (do_handshake_on_connect=False), so a client that
    connects and sends nothing holds only its own thread, for at most ApplicationHandler.timeout, and not accept()."""
    server = ThreadingHTTPServer(address, ApplicationHandler)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=certfile, keyfile=keyfile)
    server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    return server


