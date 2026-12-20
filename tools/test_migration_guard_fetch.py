#!/usr/bin/env python3
"""How migration_guard reads main's checksums list, tested against real local servers.

No GitHub, no database. A throwaway certificate authority (made with the openssl command) signs a
certificate for 127.0.0.1; local HTTPS, plain HTTP and proxy listeners stand in for GitHub, a
downgrade target and an attacker's proxy. The same file runs in the public repository and in the
house runner's copy (both keep the guard at lib/migration_guard.py beside this file).

Each check below fails if the guard piece it names is removed:
  - SSL_CERT_FILE / SSL_CERT_DIR naming a home-made certificate do not make it trusted
  - any redirect is refused (to plain http, or to another address over https)
  - an answer from another address than the one asked is refused
  - environment proxy variables are ignored
  - a list larger than the size cap is refused

Run: python3 tools/test_migration_guard_fetch.py
"""
from __future__ import annotations

import http.server
import importlib.util
import os
import socket
import ssl
import subprocess
import tempfile
import threading
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("migration_guard", HERE / "lib" / "migration_guard.py")
mg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mg)

FAILS = []
LIST = b"0" * 64 + b"  001_a.sql\n"


def check(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    if not cond:
        FAILS.append(label)


def refuses(fn) -> tuple[bool, str]:
    """(True, message) when fn raises anything (a refusal); (False, '') when it returns."""
    try:
        fn()
        return False, ""
    except Exception as e:  # noqa: BLE001 - every exception is a refusal to read the list
        return True, f"{type(e).__name__}: {e}"


def openssl(*args, cwd):
    subprocess.run(["openssl", *args], cwd=cwd, check=True, capture_output=True)


def make_certs(d: Path) -> None:
    """ca.pem (a home-made authority) and server.pem/server.key for 127.0.0.1, signed by it."""
    ec = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes"]
    openssl("req", "-x509", *ec, "-keyout", "ca.key", "-out", "ca.pem", "-days", "2",
            "-subj", "/CN=migration-guard-test-fake-ca", "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign", cwd=d)
    openssl("req", *ec, "-keyout", "server.key", "-out", "server.csr", "-subj", "/CN=127.0.0.1", cwd=d)
    (d / "ext.cnf").write_text("subjectAltName=IP:127.0.0.1,DNS:localhost\nbasicConstraints=CA:FALSE\n"
                              "keyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n"
                              "authorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\n")
    openssl("x509", "-req", "-in", "server.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial",
            "-out", "server.pem", "-days", "2", "-extfile", "ext.cnf", cwd=d)
    (d / "cadir").mkdir()
    (d / "cadir" / "ca.pem").write_bytes((d / "ca.pem").read_bytes())
    openssl("rehash", "cadir", cwd=d)


class Handler(http.server.BaseHTTPRequestHandler):
    plain_port = 0
    tls_port = 0

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/list":
            body = LIST
        elif self.path == "/big":
            body = b"#" * (mg.MAX_LIST_BYTES + 1)
        elif self.path == "/to-http":
            return self._redirect(f"http://127.0.0.1:{Handler.plain_port}/list")
        elif self.path == "/to-other":
            return self._redirect(f"https://127.0.0.1:{Handler.tls_port}/list")
        else:
            self.send_response(404); self.end_headers(); return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, where):
        self.send_response(302)
        self.send_header("Location", where)
        self.send_header("Content-Length", "0")
        self.end_headers()


def start(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class CountingProxy:
    """Accepts connections, counts them, closes them. A request that reaches it never succeeds."""
    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port, self.hits = self.sock.getsockname()[1], 0
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            self.hits += 1
            c.close()


def with_env(env: dict, fn):
    keys = set(env) | {"NO_PROXY", "no_proxy"}
    saved = {k: os.environ.get(k) for k in keys}
    for k in ("NO_PROXY", "no_proxy"):
        os.environ.pop(k, None)
    os.environ.update(env)
    try:
        return fn()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def main() -> int:
    real_tls_context = mg.tls_context
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        make_certs(d)
        plain = start(http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        Handler.plain_port = plain.server_address[1]
        tls = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        sctx.load_cert_chain(d / "server.pem", d / "server.key")
        tls.socket = sctx.wrap_socket(tls.socket, server_side=True)
        start(tls)
        Handler.tls_port = tls.server_address[1]
        base = f"https://127.0.0.1:{Handler.tls_port}"

        trusting = ssl.create_default_context(cafile=str(d / "ca.pem"))
        with urllib.request.urlopen(base + "/list", context=trusting, timeout=10) as r:
            check("control: a client that trusts the home-made authority reads the fake server", r.read() == LIST)

        # 1. the environment cannot add a trusted certificate
        names = [dict(x[0] for x in c["subject"]).get("commonName") for c in mg.tls_context().get_ca_certs()]
        check("control: the OpenSSL store has certificates", len(names) > 0 or
              bool(ssl.get_default_verify_paths().openssl_capath))
        ctx_names = with_env({"SSL_CERT_FILE": str(d / "ca.pem")},
                             lambda: [dict(x[0] for x in c["subject"]).get("commonName")
                                      for c in mg.tls_context().get_ca_certs()])
        check("tls_context ignores SSL_CERT_FILE (the home-made authority is not loaded)",
              "migration-guard-test-fake-ca" not in ctx_names)
        ok, why = with_env({"SSL_CERT_FILE": str(d / "ca.pem")}, lambda: refuses(lambda: mg._read_url(base + "/list")))
        check("SSL_CERT_FILE naming a home-made authority: the fake server is refused", ok and "CERTIFICATE" in why.upper())
        ok, why = with_env({"SSL_CERT_DIR": str(d / "cadir"), "SSL_CERT_FILE": str(d / "missing.pem")},
                           lambda: refuses(lambda: mg._read_url(base + "/list")))
        check("SSL_CERT_DIR naming a home-made authority: the fake server is refused", ok and "CERTIFICATE" in why.upper())

        # From here the fake server stands in for GitHub itself (its certificate is trusted), to show
        # what the guard does with a trusted server's answers.
        mg.tls_context = lambda: trusting
        try:
            check("a trusted server's list is read", mg._read_url(base + "/list") == LIST)

            # 2. redirects
            ok, why = refuses(lambda: mg._read_url(base + "/to-http"))
            check("a redirect to plain http is refused", ok and "redirect" in why)
            ok, why = refuses(lambda: mg._read_url(base + "/to-other"))
            check("a redirect to another address over https is refused", ok and "redirect" in why)
            check("the opener has no redirect handler that follows",
                  all(isinstance(h, mg._RefuseRedirect) for h in mg.opener().handlers
                      if isinstance(h, urllib.request.HTTPRedirectHandler)))

            # 3. size cap
            ok, why = refuses(lambda: mg._read_url(base + "/big"))
            check("a list larger than the size cap is refused", ok and "larger than" in why)

            # 4. proxies from the environment are ignored
            proxy = CountingProxy()
            purl = f"http://127.0.0.1:{proxy.port}"
            got = with_env({"HTTPS_PROXY": purl, "https_proxy": purl, "ALL_PROXY": purl, "all_proxy": purl,
                            "HTTP_PROXY": purl, "http_proxy": purl},
                           lambda: refuses(lambda: mg._read_url(base + "/list")))
            check("proxy variables are ignored: the list is read directly, nothing reaches the proxy",
                  got == (False, "") and proxy.hits == 0)
            # (an empty ProxyHandler registers no methods, so it is absent from .handlers by design)
            proxies = with_env({"HTTPS_PROXY": purl, "https_proxy": purl},
                               lambda: [h.proxies for h in mg.opener().handlers
                                        if isinstance(h, urllib.request.ProxyHandler) and h.proxies])
            check("the opener holds no proxy, even with proxy variables set", proxies == [])
        finally:
            mg.tls_context = real_tls_context

        # 5. an answer from a different address than the one asked is refused
        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def geturl(self): return "https://example.invalid/other"
            def read(self, n): return LIST

        real_opener = mg.opener
        mg.opener = lambda: type("O", (), {"open": lambda self, url, timeout=30: Resp()})()
        try:
            ok, why = refuses(lambda: mg._read_url(mg.MAIN_CHECKSUMS_URL))
            check("an answer from another address than the one asked is refused", ok and "answered from" in why)
        finally:
            mg.opener = real_opener

        ok, why = refuses(lambda: mg._read_url(f"http://127.0.0.1:{Handler.plain_port}/list"))
        check("a plain http address is refused before any request", ok and "non-HTTPS" in why)
        plain.shutdown(); tls.shutdown()

    print("FAILED" if FAILS else "all passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
