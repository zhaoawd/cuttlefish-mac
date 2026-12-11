#!/usr/bin/env python3
"""供回环浏览器回归使用的身份源，支持授权码、PKCE S256、UserInfo 和登出页。"""
import argparse
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import json
import secrets
from urllib.parse import parse_qs, urlencode, urlparse

CODES = {}
TOKENS = {}


def pkce_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class OIDCHandler(BaseHTTPRequestHandler):
    issuer = ""

    def log_message(self, fmt, *args):
        return

    def send_json(self, code: int, payload: dict):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def send_html(self, code: int, body: str):
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/.well-known/openid-configuration":
            self.send_json(200, {
                "issuer": self.issuer,
                "authorization_endpoint": f"{self.issuer}/authorize",
                "token_endpoint": f"{self.issuer}/token",
                "userinfo_endpoint": f"{self.issuer}/userinfo",
                "end_session_endpoint": f"{self.issuer}/ended",
            })
            return
        if parsed.path == "/authorize":
            q = parse_qs(parsed.query)
            fields = "".join(
                f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v[0])}">'
                for k, v in q.items() if v
            )
            self.send_html(200, (
                '<!doctype html><html><meta charset="utf-8"><title>Team IdP Login</title>'
                '<form id="idp-login" method="POST" action="/authorize">'
                f"{fields}"
                '<input name="username" id="idp-username" required>'
                '<button id="idp-submit" type="submit">Sign In</button>'
                "</form></html>"
            ))
            return
        if parsed.path == "/userinfo":
            auth = self.headers.get("Authorization", "")
            tok = auth.removeprefix("Bearer ").strip()
            user = TOKENS.get(tok)
            if not user:
                self.send_json(401, {"error": "invalid_token"})
                return
            self.send_json(200, {
                "sub": f"uid-{user}",
                "preferred_username": user,
                "email": f"{user}@team.internal",
            })
            return
        if parsed.path == "/ended":
            self.send_html(200, '<!doctype html><html><p id="idp-ended">Signed out of Team IdP</p></html>')
            return
        self.send_json(404, {"error": "not_found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        form = {k: v[0] for k, v in parse_qs(body).items() if v}
        if parsed.path == "/authorize":
            user = form.get("username", "").strip()
            redirect_uri = form.get("redirect_uri", "")
            state = form.get("state", "")
            challenge = form.get("code_challenge", "")
            if (not user or not state or not challenge or form.get("code_challenge_method") != "S256"
                    or form.get("client_id") != "cf-web"
                    or redirect_uri != "http://127.0.0.1:8943/auth/callback"):
                self.send_json(400, {"error": "invalid_request"})
                return
            code = secrets.token_urlsafe(24)
            CODES[code] = (user, challenge, redirect_uri)
            sep = "&" if "?" in redirect_uri else "?"
            target = f"{redirect_uri}{sep}{urlencode({'code': code, 'state': state})}"
            self.send_response(302)
            self.send_header("Location", target)
            self.end_headers()
            return
        if parsed.path == "/token":
            code = form.get("code", "")
            verifier = form.get("code_verifier", "")
            redirect_uri = form.get("redirect_uri", "")
            entry = CODES.pop(code, None)
            if not entry or entry[2] != redirect_uri or pkce_s256(verifier) != entry[1]:
                self.send_json(400, {"error": "invalid_grant"})
                return
            tok = secrets.token_urlsafe(24)
            TOKENS[tok] = entry[0]
            self.send_json(200, {"access_token": tok, "token_type": "Bearer", "expires_in": 3600})
            return
        self.send_json(404, {"error": "not_found"})


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8910)
    p.add_argument("--issuer", default="")
    args = p.parse_args()
    OIDCHandler.issuer = args.issuer or f"http://{args.host}:{args.port}"
    srv = ThreadingHTTPServer((args.host, args.port), OIDCHandler)
    srv.serve_forever()


if __name__ == "__main__":
    main()
