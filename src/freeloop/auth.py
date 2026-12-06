"""Sign in with ChatGPT: OpenAI's token sharing for open-source, locally run apps.

The flow follows developers.openai.com/siwc/token-sharing-open-source:
  - the first sign-in registers this install with client_id=dynamic_agent_client and agent_name_hint; the callback
    returns the issued client id (oaiapp_...), which is saved and used from then on
  - authorization code with PKCE (S256), state and nonce, redirected to a loopback listener on 127.0.0.1
  - the code is exchanged at the token endpoint without a client secret; the ID token comes straight from that
    endpoint over TLS, so its claims (iss, aud, exp, nonce) are checked and its signature is not (OIDC Core 3.1.3.7)
  - access tokens last an hour and are renewed three minutes early; refresh tokens rotate and are saved together
    with the new access token; refreshes are serialized across processes with a file lock
  - sign-out revokes the refresh token and clears the tokens, keeping the issued client id and host id
Tokens are stored in ~/.freeloop/auth.json with mode 0600 and never logged.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import queue
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
DIRECT_SCOPE = "chatgpt.tokens.use.direct"
DYNAMIC_CLIENT = "dynamic_agent_client"
AGENT_NAME = "freeloop"
CALLBACK_HOST, CALLBACK_PORT, CALLBACK_PATH = "127.0.0.1", 1455, "/auth/callback"
REFRESH_MARGIN_S = 180
USAGE_URL = "https://chatgpt.com/settings/usage"
RELOGIN = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
           "refresh_token_invalidated", "refresh_token_reused"}


class AuthError(Exception):
    """status/retryable let the HTTP client turn this into an APIError."""

    def __init__(self, message: str, status: int = 0, retryable: bool = False) -> None:
        super().__init__(message)
        self.status, self.retryable = status, retryable


class NeedLogin(AuthError):
    def __init__(self, message: str = "not signed in to ChatGPT; run /login (or `freeloop login`)") -> None:
        super().__init__(message, status=401, retryable=False)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def jwt_claims(token: str) -> dict[str, Any]:
    try:
        payload = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError, json.JSONDecodeError):
        return {}


PAGE = """<!doctype html><meta charset="utf-8"><title>freeloop</title>
<style>body{{font:16px/1.5 -apple-system,system-ui,sans-serif;background:#f6f4ff;color:#1e1b26;display:grid;
place-items:center;height:100vh;margin:0}}main{{text-align:center;padding:2.5rem 3rem;background:#fff;
border-radius:18px;box-shadow:0 8px 30px #b7c1ef55}}.face{{font-size:44px;margin-bottom:.4rem}}</style>
<main><div class="face">{face}</div><h2>{title}</h2><p>{body}</p></main>"""


class _Callback(HTTPServer):
    results: "queue.Queue[dict[str, str]]"


class _Handler(BaseHTTPRequestHandler):
    server: _Callback

    def log_message(self, *a: Any) -> None:
        pass

    def do_GET(self) -> None:
        url = urllib.parse.urlsplit(self.path)
        if url.path != CALLBACK_PATH:
            self.send_response(404)
            self.end_headers()
            return
        params = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        ok = "code" in params and "error" not in params
        page = PAGE.format(face="(◕‿◕)♡" if ok else "(╥﹏╥)",
                           title="You're signed in!" if ok else "Sign-in didn't finish",
                           body="freeloop has your ChatGPT sign-in. You can close this tab."
                           if ok else "Go back to your terminal for details.")
        data = page.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        self.server.results.put(params)


class Login:
    """One sign-in attempt: a listener on the loopback, the URL to open, and the values to check on return."""

    def __init__(self, auth: ChatGPTAuth, client_id: str, host_id: str) -> None:
        self.auth, self.client_id, self.host_id = auth, client_id, host_id
        self.state, self.nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.verifier = secrets.token_urlsafe(64)
        self.manual: "queue.Queue[str]" = queue.Queue()
        server: _Callback | None = None
        for port in (CALLBACK_PORT, 0):              # 1455 is preferred; only the port may vary
            try:
                server = _Callback((CALLBACK_HOST, port), _Handler)
                break
            except OSError:
                continue
        if server is None:
            raise AuthError("could not open a local port for the sign-in callback")
        server.results = queue.Queue()
        self.server = server
        self.redirect_uri = f"http://{CALLBACK_HOST}:{server.server_address[1]}{CALLBACK_PATH}"
        self.thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
        self.thread.start()
        params = {"response_type": "code", "client_id": client_id, "redirect_uri": self.redirect_uri,
                  "scope": SCOPE, "resource": auth.resource, "state": self.state, "nonce": self.nonce,
                  "code_challenge": _b64url(hashlib.sha256(self.verifier.encode()).digest()),
                  "code_challenge_method": "S256", "ext_agent_host_id": host_id}
        if client_id == DYNAMIC_CLIENT:
            params["agent_name_hint"] = AGENT_NAME
        self.url = auth.authorize_url + "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)

    def submit(self, text: str) -> None:
        """The callback URL pasted by hand (a browser on another machine, or a blocked port)."""
        self.manual.put(text)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _parse_manual(self, text: str) -> dict[str, str]:
        url = urllib.parse.urlsplit(text.strip())
        if url.hostname != CALLBACK_HOST or url.path != CALLBACK_PATH:
            raise AuthError(f"paste the whole address the browser ended on (it starts with "
                            f"http://{CALLBACK_HOST}:…{CALLBACK_PATH})")
        return {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}

    def wait(self, cancelled: Callable[[], bool] = lambda: False, timeout_s: float = 600) -> dict[str, Any]:
        """Block until the browser comes back (or a pasted URL), then exchange the code. Returns the account."""
        deadline = time.monotonic() + timeout_s
        try:
            while True:
                if cancelled():
                    raise AuthError("sign-in cancelled")
                if time.monotonic() > deadline:
                    raise AuthError("sign-in timed out; try again")
                try:
                    params = self.server.results.get(timeout=0.2)
                except queue.Empty:
                    try:
                        params = self._parse_manual(self.manual.get_nowait())
                    except queue.Empty:
                        continue
                if params.get("state") != self.state:
                    raise AuthError("the sign-in reply did not match this attempt (state mismatch); try again")
                if params.get("error"):
                    raise AuthError("sign-in was declined" if params["error"] == "access_denied"
                                    else f"sign-in failed: {params['error']} {params.get('error_description', '')}")
                if not params.get("code"):
                    raise AuthError("the sign-in reply had no authorization code")
                return self.auth._finish(self, params)
        finally:
            self.close()


class ChatGPTAuth:
    def __init__(self, root: Path, issuer: str = ISSUER, resource: str = RESOURCE) -> None:
        self.path, self.lock_path = root / "auth.json", root / "auth.lock"
        self.issuer, self.resource = issuer.rstrip("/"), resource
        self.authorize_url = self.issuer + "/api/accounts/authorize"
        self.token_url = self.issuer + "/api/accounts/oauth/token"

    # ---- storage ------------------------------------------------------------------------------------------------- #
    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def record(self) -> dict[str, Any]:
        return dict(self._read().get("chatgpt") or {})

    def _save(self, rec: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = self._read()
        data["chatgpt"] = rec
        tmp = self.path.with_name(f"auth.json.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        if fcntl is None:
            yield
            return
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def account(self) -> dict[str, Any] | None:
        rec = self.record()
        if not rec.get("refresh_token") and not rec.get("access_token"):
            return None
        return {"email": rec.get("email"), "expires_at": rec.get("expires_at")}

    # ---- sign-in ------------------------------------------------------------------------------------------------- #
    def begin(self) -> Login:
        rec = self.record()
        host_id = rec.get("host_id") or f"urn:uuid:{uuid.uuid4()}"
        if not rec.get("host_id"):
            rec["host_id"] = host_id
            with self._locked():
                self._save(rec)
        return Login(self, rec.get("client_id") or DYNAMIC_CLIENT, host_id)

    def _post_form(self, url: str, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode(), method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded",
                                              "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                status = resp.status
        except urllib.error.HTTPError as exc:
            raw, status = exc.read(), exc.code
        except (urllib.error.URLError, OSError) as exc:
            raise AuthError(f"could not reach {urllib.parse.urlsplit(url).netloc}: {getattr(exc, 'reason', exc)}",
                            retryable=True) from None
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            body = {"error": "invalid_response", "error_description": raw[:300].decode("utf-8", "replace")}
        return status, body if isinstance(body, dict) else {}

    def _finish(self, login: Login, params: dict[str, str]) -> dict[str, Any]:
        returned = params.get("client_id")
        if login.client_id == DYNAMIC_CLIENT:
            if not returned:
                raise AuthError("the sign-in reply did not include the registered client id")
            client_id = returned
        else:
            if returned and returned != login.client_id:
                raise AuthError("the sign-in reply named a different client; try again")
            client_id = login.client_id
        status, tok = self._post_form(self.token_url, {
            "grant_type": "authorization_code", "client_id": client_id, "code": params["code"],
            "code_verifier": login.verifier, "redirect_uri": login.redirect_uri, "resource": self.resource})
        if status != 200 or not tok.get("access_token"):
            raise AuthError(f"the code exchange failed (HTTP {status}): "
                            f"{tok.get('error_description') or tok.get('error') or tok}")
        claims = jwt_claims(str(tok.get("id_token") or ""))
        aud = claims.get("aud")
        if (claims.get("iss") != self.issuer or client_id not in (aud if isinstance(aud, list) else [aud])
                or claims.get("nonce") != login.nonce or float(claims.get("exp") or 0) < time.time() - 60):
            raise AuthError("the ID token from the sign-in did not check out (issuer, audience, nonce or expiry)")
        scopes = str(tok.get("scope") or "").split()
        if DIRECT_SCOPE not in scopes:
            raise AuthError("the sign-in did not grant plan usage (chatgpt.tokens.use.direct); your account or "
                            "workspace may not allow it")
        # Unlike refresh, sign-in establishes a new grant (possibly a different account). An
        # omitted refresh token must never leave the old account's refresh token paired with it.
        rec = {"client_id": client_id, "host_id": login.host_id, "email": claims.get("email"),
               "subject": claims.get("sub"), "issuer": self.issuer, "scopes": scopes, "saved_at": time.time()}
        self._store_tokens(rec, tok)
        with self._locked():
            self._save(rec)
        return {"email": rec.get("email")}

    @staticmethod
    def _store_tokens(rec: dict[str, Any], tok: dict[str, Any]) -> None:
        rec["access_token"] = tok["access_token"]
        if tok.get("refresh_token"):
            rec["refresh_token"] = tok["refresh_token"]
        if tok.get("id_token"):
            rec["id_token"] = tok["id_token"]
        if tok.get("scope"):
            rec["scopes"] = str(tok["scope"]).split()
        rec["expires_at"] = time.time() + float(tok.get("expires_in") or 3600)

    # ---- tokens -------------------------------------------------------------------------------------------------- #
    def token(self, force: bool = False) -> str:
        """A valid access token, renewed when it is close to expiring (or when force: the service rejected it)."""
        rec = self.record()
        if not rec.get("access_token") and not rec.get("refresh_token"):
            raise NeedLogin()
        stale = rec.get("access_token")
        if not force and rec.get("access_token") and float(rec.get("expires_at") or 0) - time.time() > REFRESH_MARGIN_S:
            return rec["access_token"]
        with self._locked():
            rec = self.record()                       # another process may have renewed it while this one waited
            fresh = float(rec.get("expires_at") or 0) - time.time() > REFRESH_MARGIN_S
            if rec.get("access_token") and fresh and (not force or rec["access_token"] != stale):
                return rec["access_token"]
            if not rec.get("refresh_token"):
                raise NeedLogin("the ChatGPT sign-in has expired; run /login again")
            status, tok = self._post_form(self.token_url, {
                "grant_type": "refresh_token", "client_id": rec["client_id"], "refresh_token": rec["refresh_token"],
                "resource": self.resource})
            if status == 200 and tok.get("access_token"):
                self._store_tokens(rec, tok)
                self._save(rec)
                return rec["access_token"]
            code = str(tok.get("error") or "")
            if code in RELOGIN or status in (400, 401):
                for k in ("access_token", "refresh_token", "id_token", "expires_at"):
                    rec.pop(k, None)
                self._save(rec)
                raise NeedLogin(f"the ChatGPT sign-in ended ({code or status}); run /login again")
            raise AuthError(f"could not renew the ChatGPT sign-in (HTTP {status}: {code})", retryable=status >= 500)

    def logout(self) -> bool:
        """Revoke and forget the tokens. Returns whether the service confirmed the revocation."""
        with self._locked():
            rec = self.record()
            confirmed = False
            if rec.get("refresh_token") and rec.get("client_id"):
                try:
                    with urllib.request.urlopen(self.issuer + "/.well-known/openid-configuration", timeout=15) as r:
                        endpoint = json.loads(r.read()).get("revocation_endpoint")
                    if endpoint:
                        status, _ = self._post_form(endpoint, {"token": rec["refresh_token"],
                                                               "token_type_hint": "refresh_token",
                                                               "client_id": rec["client_id"]})
                        confirmed = status == 200
                except (AuthError, urllib.error.URLError, OSError, ValueError):
                    confirmed = False
            for k in ("access_token", "refresh_token", "id_token", "expires_at", "scopes"):
                rec.pop(k, None)
            self._save(rec)
        return confirmed
