"""Probe a running Caddy -> Next.js -> Flask stack using only the Python stdlib.

Run ONLY against fresh, isolated test data: this creates an administrator account.
It does not upload documents, invoke Ollama, or download/transcribe speech models.
Container and test-volume creation/removal belong to the calling test harness.
"""

import argparse
import http.cookiejar
import json
import re
import secrets
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(opener, url, *, method="GET", data=None, headers=None, expected=200):
    payload = None if data is None else json.dumps(data).encode("utf-8")
    request_headers = dict(headers or {})
    if payload is not None:
        request_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=payload, headers=request_headers, method=method)
    try:
        response = opener.open(req, timeout=30)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        body = response.read()
        status = response.status
        response_headers = response.headers
    allowed = (expected,) if isinstance(expected, int) else expected
    if status not in allowed:
        path = urllib.parse.urlsplit(url).path or "/"
        raise AssertionError(f"{method} {path}: expected HTTP {allowed}, got {status}")
    return response_headers, body


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="https://localhost:18443")
    parser.add_argument("--origin", help="Browser origin; defaults to --base-url")
    parser.add_argument("--http-url", default="http://localhost:18080")
    parser.add_argument("--insecure", action="store_true", help="Allow a self-signed test TLS certificate")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    origin = (args.origin or base).rstrip("/")
    if urllib.parse.urlsplit(base).scheme != "https":
        parser.error("--base-url must use HTTPS to exercise secure cookies")
    if urllib.parse.urlsplit(args.http_url).scheme != "http":
        parser.error("--http-url must use HTTP to exercise the HTTPS redirect")

    tls = ssl._create_unverified_context() if args.insecure else ssl.create_default_context()
    cookies = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=tls),
        urllib.request.HTTPCookieProcessor(cookies),
    )
    redirect_probe = urllib.request.build_opener(NoRedirect())
    headers, _ = request(redirect_probe, args.http_url, expected=(301, 302, 307, 308))
    redirect = urllib.parse.urlsplit(headers.get("Location", ""))
    assert redirect.scheme == "https", "HTTP did not redirect to HTTPS"
    assert redirect.hostname == urllib.parse.urlsplit(base).hostname, "HTTPS redirect changed hostname"
    print("PASS: Caddy HTTP-to-HTTPS redirect")

    headers, body = request(opener, base + "/")
    assert "text/html" in headers.get("Content-Type", ""), "Homepage is not HTML"
    assert b"<html" in body.lower(), "Homepage HTML is missing"
    stylesheet = re.search(rb'href="(/_next/static/[^"]+\.css)"', body)
    assert stylesheet, "Homepage is missing the Next.js stylesheet"
    headers, css = request(opener, base + stylesheet[1].decode("ascii"))
    assert "text/css" in headers.get("Content-Type", "") and css, "Stylesheet was not served"
    headers, body = request(opener, base + "/icon.png")
    assert body.startswith(b"\x89PNG\r\n\x1a\n"), "Static icon was not served"
    print("PASS: HTTPS homepage and static asset")

    identity = {"X-Tab-ID": str(uuid.uuid4()), "Origin": origin}
    _, body = request(opener, base + "/api/chat/spelling", method="POST", headers=identity,
                      data={"text": "steel zzzzqqqq"})
    assert [s["start"] for s in json.loads(body)["spans"]] == [6], "Spelling dictionary unavailable"
    print("PASS: Next.js spelling route and packaged dictionary")

    request(opener, base + "/api/documents", headers=identity, expected=401)
    headers, _ = request(opener, base + "/users/session", method="POST", headers=identity, expected=204)
    cookie_headers = headers.get_all("Set-Cookie", [])
    assert any("secure" in value.lower() and "httponly" in value.lower() for value in cookie_headers), (
        "Session cookie is missing Secure or HttpOnly"
    )
    assert list(cookies), "Browser cookie was not stored"
    print("PASS: session bootstrap and secure HttpOnly cookie")

    username = f"smoke-{uuid.uuid4().hex}@example.invalid"
    password = secrets.token_urlsafe(32)
    _, body = request(opener, base + "/users/register", method="POST", headers=identity, expected=201, data={
        "username": username,
        "password": password,
        "full_name": "Isolated Startup Test",
        "role": "Admin",
    })
    assert json.loads(body)["verification_status"] == "VERIFIED", (
        "First administrator was not verified; use a fresh isolated account database"
    )
    request(opener, base + "/users/logout", method="POST", headers=identity, expected=204)
    request(opener, base + "/users/login", method="POST", headers=identity, data={
        "username": username, "password": password,
    })
    _, body = request(opener, base + "/api/documents", headers=identity)
    assert isinstance(json.loads(body).get("documents"), list), "Document proxy response is invalid"
    print("PASS: registration, login, and authenticated document proxy")

    request(opener, base + "/api/chat", method="POST", data={}, expected=403,
            headers={**identity, "Origin": "https://foreign.example.invalid"})
    _, body = request(opener, base + "/api/chat", method="POST", headers=identity, data={}, expected=400)
    assert json.loads(body).get("error") == "Message cannot be empty", "Chat did not reach Flask /chat"
    print("PASS: origin rejection and /api/chat-to-/chat routing")

    request(opener, base + "/users/logout", method="POST", headers=identity, expected=204)
    request(opener, base + "/api/documents", headers=identity, expected=401)
    print("PASS: logout revokes authenticated access")
    print("Startup smoke checks passed. Remove the isolated test data when finished.")


if __name__ == "__main__":
    try:
        main()
    except (AssertionError, KeyError, ValueError, urllib.error.URLError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        sys.exit(1)
