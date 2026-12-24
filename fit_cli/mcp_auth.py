"""Self-contained single-user OAuth 2.1 + static Bearer auth for fit-cli MCP server."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    TokenError,
    TokenVerifier,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

SCOPES = ["fit:read", "fit:sync"]
ACCESS_TOKEN_TTL_S = 24 * 3600
REFRESH_TOKEN_TTL_S = 90 * 24 * 3600
AUTH_CODE_TTL_S = 300
PENDING_AUTH_TTL_S = 600
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_WINDOW_S = 60


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    padded = text + "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


@dataclass
class _PendingAuth:
    client_id: str
    client_name: str
    params: AuthorizationParams
    csrf_token: str
    expires_at: float


class StaticTokenVerifier(TokenVerifier):
    """Bearer-only verifier when only FIT_MCP_TOKEN is configured (no OAuth)."""

    def __init__(self, static_token: str, resource_url: Optional[str] = None):
        self._static_token = static_token
        self._resource_url = resource_url

    async def verify_token(self, token: str) -> AccessToken | None:
        if not token or not hmac.compare_digest(token, self._static_token):
            return None
        return AccessToken(
            token=token,
            client_id="static-bearer",
            scopes=list(SCOPES),
            resource=self._resource_url,
            subject="owner",
        )


class SingleUserOAuthProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    """Single-user OAuth 2.1 provider with PKCE, DCR, persisted state, and optional Bearer token."""

    def __init__(
        self,
        *,
        password: str,
        state_path: Path,
        issuer_url: str,
        resource_url: str,
        static_token: Optional[str] = None,
    ):
        self._password = password
        self._state_path = state_path
        self._issuer_url = issuer_url.rstrip("/")
        self._resource_url = resource_url
        self._static_token = static_token

        self._secret: str = ""
        self._clients: dict[str, dict[str, Any]] = {}
        self._refresh_tokens: dict[str, dict[str, Any]] = {}
        self._revoked_jtis: dict[str, float] = {}

        # Short-lived in-memory flows
        self._pending: dict[str, _PendingAuth] = {}
        self._auth_codes: dict[str, AuthorizationCode] = {}
        self._failed_attempts: dict[str, list[float]] = {}

        self._load_state()

    def _load_state(self) -> None:
        if self._state_path.exists():
            try:
                data = json.loads(self._state_path.read_text(encoding="utf-8"))
                self._secret = data.get("secret") or ""
                self._clients = data.get("clients") or {}
                self._refresh_tokens = data.get("refresh_tokens") or {}
                self._revoked_jtis = data.get("revoked_jtis") or {}
            except Exception:
                pass
        if not self._secret:
            self._secret = secrets.token_urlsafe(48)
            self._save_state()

    def _save_state(self) -> None:
        now = time.time()
        # Prune expired refresh tokens and revoked JTIs before persisting
        self._refresh_tokens = {
            k: v
            for k, v in self._refresh_tokens.items()
            if (v.get("expires_at") or float("inf")) > now
        }
        self._revoked_jtis = {k: exp for k, exp in self._revoked_jtis.items() if exp > now}

        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._state_path.with_suffix(".tmp")
        payload = {
            "secret": self._secret,
            "clients": self._clients,
            "refresh_tokens": self._refresh_tokens,
            "revoked_jtis": self._revoked_jtis,
        }
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self._state_path)

    def _sign_access_token(
        self,
        *,
        client_id: str,
        scopes: list[str],
        resource: Optional[str],
        ttl_s: int = ACCESS_TOKEN_TTL_S,
    ) -> tuple[str, int]:
        now = int(time.time())
        exp = now + ttl_s
        header = {"alg": "HS256", "typ": "JWT"}
        payload = {
            "iss": self._issuer_url,
            "sub": "owner",
            "cid": client_id,
            "scp": scopes,
            "aud": resource or self._resource_url,
            "iat": now,
            "exp": exp,
            "jti": secrets.token_urlsafe(16),
        }
        h_b64 = _b64u_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        p_b64 = _b64u_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        signing_input = f"{h_b64}.{p_b64}".encode("ascii")
        sig = hmac.new(self._secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
        return f"{h_b64}.{p_b64}.{_b64u_encode(sig)}", exp

    def _verify_access_token(self, token: str) -> Optional[dict[str, Any]]:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        h_b64, p_b64, s_b64 = parts
        signing_input = f"{h_b64}.{p_b64}".encode("ascii")
        expected = hmac.new(self._secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
        try:
            actual = _b64u_decode(s_b64)
        except Exception:
            return None
        if not hmac.compare_digest(expected, actual):
            return None
        try:
            payload = json.loads(_b64u_decode(p_b64))
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        exp = payload.get("exp")
        if not isinstance(exp, (int, float)) or time.time() >= exp:
            return None
        jti = payload.get("jti")
        if isinstance(jti, str) and jti in self._revoked_jtis:
            return None
        return payload

    def _prune_ephemeral(self) -> None:
        now = time.time()
        self._pending = {k: v for k, v in self._pending.items() if v.expires_at > now}
        self._auth_codes = {k: v for k, v in self._auth_codes.items() if v.expires_at > now}

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        raw = self._clients.get(client_id)
        if not raw:
            return None
        return OAuthClientInformationFull.model_validate(raw)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        # Allow our personal scopes on any dynamically registered client
        updated = client_info.model_copy(update={"scope": " ".join(SCOPES)})
        if not updated.client_id:
            return
        self._clients[updated.client_id] = updated.model_dump(mode="json")
        self._save_state()

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        self._prune_ephemeral()
        req_id = secrets.token_urlsafe(24)
        csrf = secrets.token_urlsafe(24)
        self._pending[req_id] = _PendingAuth(
            client_id=client.client_id or "unknown",
            client_name=client.client_name or client.client_id or "MCP Client",
            params=params,
            csrf_token=csrf,
            expires_at=time.time() + PENDING_AUTH_TTL_S,
        )
        return f"{self._issuer_url}/login?{urlencode({'req': req_id})}"

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        self._prune_ephemeral()
        code_obj = self._auth_codes.get(authorization_code)
        if not code_obj or code_obj.client_id != client.client_id:
            return None
        return code_obj

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        stored = self._auth_codes.pop(authorization_code.code, None)
        if not stored or stored.expires_at < time.time():
            raise TokenError(error="invalid_grant", error_description="Authorization code expired")

        scopes = stored.scopes or list(SCOPES)
        resource = stored.resource or self._resource_url
        access_tok, _ = self._sign_access_token(
            client_id=client.client_id or stored.client_id,
            scopes=scopes,
            resource=resource,
        )
        refresh_tok = secrets.token_urlsafe(32)
        self._refresh_tokens[refresh_tok] = {
            "token": refresh_tok,
            "client_id": client.client_id or stored.client_id,
            "scopes": scopes,
            "expires_at": int(time.time()) + REFRESH_TOKEN_TTL_S,
            "resource": resource,
            "subject": "owner",
        }
        self._save_state()

        return OAuthToken(
            access_token=access_tok,
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_TTL_S,
            scope=" ".join(scopes),
            refresh_token=refresh_tok,
        )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        raw = self._refresh_tokens.get(refresh_token)
        if not raw or raw.get("client_id") != client.client_id:
            return None
        if raw.get("expires_at") and time.time() >= raw["expires_at"]:
            self._refresh_tokens.pop(refresh_token, None)
            self._save_state()
            return None
        return RefreshToken(**raw)

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        if refresh_token.token not in self._refresh_tokens:
            raise TokenError(error="invalid_grant", error_description="Invalid refresh token")

        # Rotate refresh token
        self._refresh_tokens.pop(refresh_token.token, None)
        final_scopes = scopes or refresh_token.scopes or list(SCOPES)
        resource = refresh_token.resource or self._resource_url

        access_tok, _ = self._sign_access_token(
            client_id=client.client_id or refresh_token.client_id,
            scopes=final_scopes,
            resource=resource,
        )
        new_refresh = secrets.token_urlsafe(32)
        self._refresh_tokens[new_refresh] = {
            "token": new_refresh,
            "client_id": client.client_id or refresh_token.client_id,
            "scopes": final_scopes,
            "expires_at": int(time.time()) + REFRESH_TOKEN_TTL_S,
            "resource": resource,
            "subject": "owner",
        }
        self._save_state()

        return OAuthToken(
            access_token=access_tok,
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_TTL_S,
            scope=" ".join(final_scopes),
            refresh_token=new_refresh,
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        if not token:
            return None
        if self._static_token and hmac.compare_digest(token, self._static_token):
            return AccessToken(
                token=token,
                client_id="static-bearer",
                scopes=list(SCOPES),
                resource=self._resource_url,
                subject="owner",
            )
        payload = self._verify_access_token(token)
        if not payload:
            return None
        return AccessToken(
            token=token,
            client_id=str(payload.get("cid") or "oauth-client"),
            scopes=list(payload.get("scp") or SCOPES),
            expires_at=int(payload["exp"]),
            resource=payload.get("aud") or self._resource_url,
            subject=str(payload.get("sub") or "owner"),
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        changed = False
        if isinstance(token, RefreshToken):
            if self._refresh_tokens.pop(token.token, None) is not None:
                changed = True
        elif isinstance(token, AccessToken):
            payload = self._verify_access_token(token.token)
            if payload and isinstance(payload.get("jti"), str):
                self._revoked_jtis[payload["jti"]] = float(payload.get("exp") or time.time() + 3600)
                changed = True
        if changed:
            self._save_state()

    # --- Login UI handlers for GET/POST /login ---

    def _client_ip(self, request: Request) -> str:
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    def _is_rate_limited(self, ip: str) -> bool:
        now = time.time()
        attempts = [t for t in self._failed_attempts.get(ip, []) if now - t < LOCKOUT_WINDOW_S]
        self._failed_attempts[ip] = attempts
        return len(attempts) >= MAX_FAILED_ATTEMPTS

    def _record_failure(self, ip: str) -> None:
        now = time.time()
        attempts = [t for t in self._failed_attempts.get(ip, []) if now - t < LOCKOUT_WINDOW_S]
        attempts.append(now)
        self._failed_attempts[ip] = attempts

    def _render_login_html(
        self,
        *,
        req_id: str,
        client_name: str,
        csrf_token: str,
        error: Optional[str] = None,
    ) -> str:
        err_html = (
            f'<p style="color:#ef4444;font-size:14px;margin:0 0 12px">{html.escape(error)}</p>'
            if error
            else ""
        )
        safe_client = html.escape(client_name)
        return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Authorize fit-cli MCP</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, sans-serif; background:#0f172a; color:#f8fafc;
            display:flex; align-items:center; justify-content:center; min-height:100vh; margin:0; padding:16px; }}
    .card {{ background:#1e293b; border:1px solid #334155; border-radius:12px; padding:28px; width:100%; max-width:360px; }}
    h1 {{ font-size:20px; margin:0 0 8px; }}
    p {{ color:#94a3b8; font-size:14px; line-height:1.5; margin:0 0 18px; }}
    input[type=password] {{ width:100%; box-sizing:border-box; padding:10px 12px; border-radius:8px;
            border:1px solid #475569; background:#0f172a; color:#f8fafc; font-size:15px; margin-bottom:14px; }}
    button {{ width:100%; padding:10px 14px; border:0; border-radius:8px; background:#38bdf8;
              color:#0f172a; font-weight:600; font-size:15px; cursor:pointer; }}
    button:hover {{ background:#7dd3fc; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>fit-cli Personal MCP</h1>
    <p>Authorize <strong>{safe_client}</strong> to access your Garmin Connect database.</p>
    {err_html}
    <form method="post" action="/login">
      <input type="hidden" name="req" value="{html.escape(req_id)}" />
      <input type="hidden" name="csrf" value="{html.escape(csrf_token)}" />
      <input type="password" name="password" placeholder="Passphrase (FIT_MCP_PASSWORD)" autofocus required />
      <button type="submit">Authorize</button>
    </form>
  </div>
</body>
</html>"""

    async def handle_login_get(self, request: Request) -> Response:
        self._prune_ephemeral()
        req_id = request.query_params.get("req", "")
        pending = self._pending.get(req_id)
        if not pending:
            return HTMLResponse(
                "<h3>Authorization request expired or invalid. Please retry from your AI app.</h3>",
                status_code=400,
            )
        return HTMLResponse(
            self._render_login_html(
                req_id=req_id,
                client_name=pending.client_name,
                csrf_token=pending.csrf_token,
            )
        )

    async def handle_login_post(self, request: Request) -> Response:
        self._prune_ephemeral()
        form = await request.form()
        req_id = str(form.get("req", ""))
        csrf = str(form.get("csrf", ""))
        password = str(form.get("password", ""))

        pending = self._pending.get(req_id)
        if not pending or not hmac.compare_digest(csrf, pending.csrf_token):
            return HTMLResponse(
                "<h3>Authorization request expired or invalid. Please retry from your AI app.</h3>",
                status_code=400,
            )

        ip = self._client_ip(request)
        if self._is_rate_limited(ip):
            return HTMLResponse(
                self._render_login_html(
                    req_id=req_id,
                    client_name=pending.client_name,
                    csrf_token=pending.csrf_token,
                    error="Too many failed attempts. Wait 60 seconds and try again.",
                ),
                status_code=429,
            )

        if not hmac.compare_digest(password, self._password):
            self._record_failure(ip)
            return HTMLResponse(
                self._render_login_html(
                    req_id=req_id,
                    client_name=pending.client_name,
                    csrf_token=pending.csrf_token,
                    error="Invalid passphrase.",
                ),
                status_code=401,
            )

        # Success: issue single-use authorization code and redirect back to client
        self._pending.pop(req_id, None)
        code = secrets.token_urlsafe(32)
        scopes = pending.params.scopes or list(SCOPES)
        self._auth_codes[code] = AuthorizationCode(
            code=code,
            scopes=scopes,
            expires_at=time.time() + AUTH_CODE_TTL_S,
            client_id=pending.client_id,
            code_challenge=pending.params.code_challenge,
            redirect_uri=pending.params.redirect_uri,
            redirect_uri_provided_explicitly=pending.params.redirect_uri_provided_explicitly,
            resource=pending.params.resource or self._resource_url,
            subject="owner",
        )
        redirect_url = construct_redirect_uri(
            str(pending.params.redirect_uri),
            code=code,
            state=pending.params.state,
        )
        return RedirectResponse(redirect_url, status_code=302)
