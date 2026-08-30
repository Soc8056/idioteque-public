#!/usr/bin/env python3
"""One-time WHOOP authorisation. Run on a machine with a browser.

    python3 tools/whoop_authorize.py <client_id> <client_secret>

WHOOP requires the redirect URI to be registered on the app ahead of time, so
unlike the Google flow this cannot grab a random free port — it must be
exactly the URI you registered. Default below; override with --port.

The `offline` scope is the one that matters: without it WHOOP returns an
access token that dies in an hour and no refresh token, and the connector
has nothing to renew with.
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import secrets
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

AUTH_URL = "https://api.prod.whoop.com/oauth/oauth2/auth"
TOKEN_URL = "https://api.prod.whoop.com/oauth/oauth2/token"
# NB: the scope is read:cycleS. The API path is /cycle, singular — they
# differ, and the plural is the one the dashboard lists.
# `offline` has no checkbox in the dashboard; it is requested here, at
# authorisation time, and is what makes a refresh token come back.
SCOPES = "read:recovery read:sleep read:cycles offline"
DEFAULT_PORT = 8788
HEADERS = {
    "User-Agent": "idioteque/1.0 (+https://github.com/Soc8056/idioteque-public)",
    "Content-Type": "application/x-www-form-urlencoded",
    "Accept": "application/json",
}

PAGE = (b"<!doctype html><meta charset=utf-8>"
        b"<style>body{font:16px -apple-system,sans-serif;padding:60px;"
        b"background:#faf9f6;color:#1a1a1a}</style>"
        b"<h2>Done.</h2><p>Close this tab and go back to the terminal.</p>")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("client_id", nargs="?", default=os.environ.get("WHOOP_CLIENT_ID"))
    ap.add_argument("client_secret", nargs="?", default=os.environ.get("WHOOP_CLIENT_SECRET"))
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    a = ap.parse_args()
    if not a.client_id or not a.client_secret:
        sys.exit("need the client id and secret from developer.whoop.com")

    redirect = f"http://localhost:{a.port}"
    state = secrets.token_urlsafe(16)          # WHOOP requires >= 8 characters
    got, done = {}, threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [None])[0] == state:
                got["code"] = q.get("code", [None])[0]
                got["error"] = q.get("error_description", q.get("error", [None]))[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(PAGE)
            done.set()

        def log_message(self, *_):
            pass

    try:
        srv = http.server.HTTPServer(("127.0.0.1", a.port), Handler)
    except OSError as e:
        sys.exit(f"can't listen on port {a.port}: {e}")
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": a.client_id, "redirect_uri": redirect,
        "response_type": "code", "scope": SCOPES, "state": state})

    print(f"\nRedirect URI in use: {redirect}")
    print("It must match what you registered on the app EXACTLY.\n")
    print("Opening your browser. If it doesn't open, paste this:\n")
    print(url, "\n")
    webbrowser.open(url)

    if not done.wait(timeout=300):
        sys.exit("timed out waiting for the browser")
    srv.shutdown()
    if got.get("error") or not got.get("code"):
        sys.exit(f"authorisation failed: {got.get('error') or 'no code returned'}")

    data = urllib.parse.urlencode({
        "grant_type": "authorization_code", "code": got["code"],
        "client_id": a.client_id, "client_secret": a.client_secret,
        "redirect_uri": redirect}).encode()
    # Cloudflare sits in front of WHOOP's token endpoint and returns
    # "403 error code: 1010" to urllib's default User-Agent. It looks like a
    # rejected credential and isn't one — the request never reaches WHOOP.
    req = urllib.request.Request(TOKEN_URL, data=data, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            tok = json.loads(r.read())
    except urllib.error.HTTPError as e:
        sys.exit(f"token exchange failed ({e.code}): {e.read().decode()[:300]}")

    if "refresh_token" not in tok:
        sys.exit("WHOOP returned no refresh token — the app is missing the "
                 "'offline' scope. Add it and run this again.")

    path = os.path.expanduser("~/.idioteque-whoop-tokens.json")
    with open(path, "w") as f:
        json.dump(tok, f)
    os.chmod(path, 0o600)
    print("Authorised.\n")
    print(f"  tokens written to {path}")
    print(f"  scopes granted: {tok.get('scope','?')}\n")


if __name__ == "__main__":
    main()
