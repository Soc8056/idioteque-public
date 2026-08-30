#!/usr/bin/env python3
"""One-time Google authorisation. Run this on a machine with a browser.

    python3 tools/gcal_authorize.py ~/Downloads/client_secret_*.json

Opens your browser, you click Allow, and it prints the tokens to install on
the server. Uses the loopback flow with PKCE — the copy-paste flow Google
used to offer was shut off in 2022, so a browser on this machine is required.
Nothing here talks to the server; you move the result yourself.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import socket
import sys
import threading
import urllib.parse
import urllib.request
import webbrowser

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPES = ("https://www.googleapis.com/auth/calendar.readonly "
          "https://www.googleapis.com/auth/calendar.app.created")

PAGE = (b"<!doctype html><meta charset=utf-8>"
        b"<style>body{font:16px -apple-system,sans-serif;padding:60px;"
        b"background:#faf9f6;color:#1a1a1a}</style>"
        b"<h2>Done.</h2><p>Close this tab and go back to the terminal.</p>")


def load_client(path: str | None) -> tuple[str, str]:
    if path:
        d = json.loads(open(os.path.expanduser(path)).read())
        d = d.get("installed") or d.get("web") or d
        return d["client_id"], d["client_secret"]
    cid, sec = os.environ.get("GOOGLE_CLIENT_ID"), os.environ.get("GOOGLE_CLIENT_SECRET")
    if not cid or not sec:
        sys.exit("pass the client_secret JSON you downloaded, or set "
                 "GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET")
    return cid, sec


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def main():
    cid, sec = load_client(sys.argv[1] if len(sys.argv) > 1 else None)

    verifier = base64.urlsafe_b64encode(secrets.token_bytes(64)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)

    port = free_port()
    redirect = f"http://127.0.0.1:{port}/"
    got: dict = {}
    done = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [None])[0] == state:
                got["code"] = q.get("code", [None])[0]
                got["error"] = q.get("error", [None])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(PAGE)
            done.set()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": cid, "redirect_uri": redirect, "response_type": "code",
        "scope": SCOPES, "access_type": "offline", "prompt": "consent",
        "state": state, "code_challenge": challenge,
        "code_challenge_method": "S256"})

    print("\nOpening your browser. If it doesn't open, paste this:\n")
    print(url, "\n")
    print("Google will warn that the app isn't verified — that's expected,")
    print("it's your own app. Click Advanced, then continue.\n")
    webbrowser.open(url)

    if not done.wait(timeout=300):
        sys.exit("timed out waiting for the browser")
    srv.shutdown()

    if got.get("error") or not got.get("code"):
        sys.exit(f"authorisation failed: {got.get('error') or 'no code returned'}")

    data = urllib.parse.urlencode({
        "client_id": cid, "client_secret": sec, "code": got["code"],
        "code_verifier": verifier, "grant_type": "authorization_code",
        "redirect_uri": redirect}).encode()
    req = urllib.request.Request(TOKEN_URL, data=data,
                                 headers={"Content-Type":
                                          "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=30) as r:
        tok = json.loads(r.read())

    if "refresh_token" not in tok:
        sys.exit("Google returned no refresh token. Revoke the app at "
                 "myaccount.google.com/permissions and run this again.")

    out = {"refresh_token": tok["refresh_token"]}
    path = os.path.expanduser("~/.idioteque-gcal-tokens.json")
    with open(path, "w") as f:
        json.dump(out, f)
    os.chmod(path, 0o600)

    print("Authorised.\n")
    print(f"  tokens written to {path}")
    print("  install them on the server, then delete the local copy.\n")


if __name__ == "__main__":
    main()
