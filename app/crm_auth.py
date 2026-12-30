"""Dual-lock auth for neXt Match CRM behind Google Cloud Run IAP.

Lock 1 (Google IAP door):
  Google OAuth 2.0 loopback + PKCE (openid email) -> id_token + refresh_token.
  Sent as `Proxy-Authorization: Bearer <google_id_token>` with silent auto-refresh.

Lock 2 (CRM backend):
  CRM PKCE loopback (/ghostwriter/connect -> /api/ghostwriter/token) -> gw_... Bearer token.
  Sent as `Authorization: Bearer <crm_ghostwriter_token>`.

Strict 1:1 email binding between Google IAP identity and CRM account is enforced.
For local loopback dev URLs (http://127.0.0.1 / http://localhost), Google IAP is optional.
"""
import base64
import hashlib
import hmac
import http.server
import json
import logging
import os
import secrets
import threading
import time
import urllib.parse
import webbrowser
from typing import Any, Dict, Optional, Tuple

import requests

from app import APP_VERSION
from app.config import DEFAULT_IAP_CLIENT_ID, get_secret, set_secret

log = logging.getLogger("ghostwriter")

CRM_TOKEN_KEY = "crm_auth_token"
CRM_USER_KEY = "crm_user_info"

IAP_CLIENT_SECRET_KEY = "iap_oauth_client_secret"
IAP_ID_TOKEN_KEY = "iap_google_id_token"
IAP_REFRESH_TOKEN_KEY = "iap_google_refresh_token"
IAP_ID_TOKEN_EXP_KEY = "iap_google_id_token_exp"
IAP_EMAIL_KEY = "iap_google_email"

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
IAP_SCOPES = "openid email"
IAP_EXPIRY_SKEW_S = 120

_refresh_lock = threading.Lock()


def is_loopback_url(raw_url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(raw_url or "").hostname or "").lower()
        return host in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


def normalize_crm_base_url(raw_url: str) -> str:
    """Validate and normalize CRM base URL. Enforces HTTPS except for loopback dev hosts."""
    url = (raw_url or "").strip().rstrip("/")
    if not url:
        return ""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise ValueError("Ungültige CRM-Adresse. Beispiel: https://crm.nextwork.ch")
    if parsed.scheme == "http" and not is_loopback_url(url):
        raise ValueError("Aus Sicherheitsgründen muss die CRM-Adresse mit https:// beginnen.")
    clean_path = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{clean_path}"


def generate_pkce_pair() -> Tuple[str, str]:
    """Return (code_verifier, code_challenge_S256)."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def decode_jwt_payload(jwt_token: str) -> Dict[str, Any]:
    """Decode JWT payload segment without verifying signature (for exp/email reading)."""
    parts = (jwt_token or "").split(".")
    if len(parts) < 2:
        return {}
    seg = parts[1]
    seg += "=" * (-len(seg) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(seg.encode("ascii")).decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


# ---------- Keyring Storage Helpers ----------

def get_iap_client_id(cfg: Optional[Dict[str, Any]] = None) -> str:
    env_id = os.environ.get("NEXT_GHOSTWRITER_IAP_CLIENT_ID", "").strip()
    if env_id:
        return env_id
    cfg_id = str((cfg or {}).get("iap_oauth_client_id") or "").strip()
    return cfg_id or DEFAULT_IAP_CLIENT_ID


def get_iap_client_secret() -> str:
    env_sec = os.environ.get("NEXT_GHOSTWRITER_IAP_CLIENT_SECRET", "").strip()
    if env_sec:
        return env_sec
    return get_secret(IAP_CLIENT_SECRET_KEY).strip()


def save_iap_client_secret(client_secret: str) -> None:
    set_secret(IAP_CLIENT_SECRET_KEY, (client_secret or "").strip())


def load_iap_oauth_client_json(raw_json: str) -> Dict[str, str]:
    """Parse Google Cloud Desktop OAuth client_secret_*.json and save secret to keyring."""
    data = json.loads(raw_json)
    section = data.get("installed") or data.get("web") or data
    if not isinstance(section, dict):
        raise ValueError("Ungültiges Google OAuth JSON-Format.")
    client_id = str(section.get("client_id") or "").strip()
    client_secret = str(section.get("client_secret") or "").strip()
    if not client_id or not client_secret:
        raise ValueError("In der JSON-Datei fehlen 'client_id' oder 'client_secret'.")
    save_iap_client_secret(client_secret)
    return {"client_id": client_id, "client_secret_saved": "true"}


def has_iap_client_secret() -> bool:
    return bool(get_iap_client_secret())


def save_iap_tokens(id_token: str, refresh_token: str = "", expires_in: int = 3600) -> Dict[str, Any]:
    payload = decode_jwt_payload(id_token)
    exp = int(payload.get("exp") or (time.time() + max(60, int(expires_in or 3600))))
    email = str(payload.get("email") or "").strip().lower()
    set_secret(IAP_ID_TOKEN_KEY, (id_token or "").strip())
    set_secret(IAP_ID_TOKEN_EXP_KEY, str(exp))
    if refresh_token:
        set_secret(IAP_REFRESH_TOKEN_KEY, refresh_token.strip())
    if email:
        set_secret(IAP_EMAIL_KEY, email)
    return {"exp": exp, "email": email}


def clear_iap_tokens() -> None:
    """Clear user session tokens while keeping the configured OAuth Client-Secret intact."""
    set_secret(IAP_ID_TOKEN_KEY, "")
    set_secret(IAP_REFRESH_TOKEN_KEY, "")
    set_secret(IAP_ID_TOKEN_EXP_KEY, "")
    set_secret(IAP_EMAIL_KEY, "")


def get_iap_email() -> str:
    return get_secret(IAP_EMAIL_KEY).strip().lower()


def has_iap_session() -> bool:
    return bool(get_secret(IAP_ID_TOKEN_KEY).strip() or get_secret(IAP_REFRESH_TOKEN_KEY).strip())


def save_crm_session(token: str, user: Optional[Dict[str, Any]] = None) -> None:
    set_secret(CRM_TOKEN_KEY, (token or "").strip())
    if user:
        clean = {
            "name": str(user.get("name") or "").strip(),
            "email": str(user.get("email") or "").strip(),
            "branch": str(user.get("branch") or "").strip(),
            "role": str(user.get("role") or "").strip(),
        }
        set_secret(CRM_USER_KEY, json.dumps(clean, ensure_ascii=False))


def clear_crm_session() -> None:
    set_secret(CRM_TOKEN_KEY, "")
    set_secret(CRM_USER_KEY, "")
    clear_iap_tokens()


def get_crm_token() -> str:
    return get_secret(CRM_TOKEN_KEY).strip()


def get_crm_user_info() -> Dict[str, str]:
    raw = get_secret(CRM_USER_KEY)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return {k: str(v or "") for k, v in data.items()}
    except Exception:
        pass
    return {}


# ---------- Google IAP Token Refresh & Header Builder ----------

def refresh_google_iap_id_token(cfg: Optional[Dict[str, Any]] = None, timeout_s: int = 20) -> str:
    """Silently exchange refresh_token for a fresh Google OIDC id_token."""
    refresh_tok = get_secret(IAP_REFRESH_TOKEN_KEY).strip()
    if not refresh_tok:
        raise PermissionError("Google-IAP-Sitzung abgelaufen – bitte neu anmelden.")
    client_id = get_iap_client_id(cfg)
    client_secret = get_iap_client_secret()
    if not client_secret:
        raise ValueError("Google IAP Client-Secret fehlt. Bitte in den Einstellungen eintragen.")

    resp = requests.post(
        GOOGLE_TOKEN_URL,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_tok,
            "grant_type": "refresh_token",
        },
        headers={"Accept": "application/json"},
        timeout=timeout_s,
    )
    if resp.status_code >= 400:
        raise PermissionError(
            f"Google-IAP-Token konnte nicht erneuert werden (HTTP {resp.status_code}) – bitte neu anmelden."
        )
    data = resp.json()
    new_id_token = str(data.get("id_token") or "").strip()
    if not new_id_token:
        raise PermissionError("Google lieferte kein neues ID-Token – bitte neu anmelden.")
    new_refresh = str(data.get("refresh_token") or "").strip()
    expires_in = int(data.get("expires_in") or 3600)
    save_iap_tokens(new_id_token, refresh_token=new_refresh, expires_in=expires_in)
    return new_id_token


def get_valid_iap_id_token(
    cfg: Optional[Dict[str, Any]] = None,
    force_refresh: bool = False,
) -> str:
    """Return a valid Google OIDC id_token, refreshing silently before expiry."""
    with _refresh_lock:
        if not force_refresh:
            id_tok = get_secret(IAP_ID_TOKEN_KEY).strip()
            exp_raw = get_secret(IAP_ID_TOKEN_EXP_KEY).strip()
            exp = 0
            if exp_raw.isdigit():
                exp = int(exp_raw)
            elif id_tok:
                exp = int(decode_jwt_payload(id_tok).get("exp") or 0)
            if id_tok and exp > (time.time() + IAP_EXPIRY_SKEW_S):
                return id_tok
        return refresh_google_iap_id_token(cfg=cfg)


def build_crm_headers(
    crm_base_url: str,
    cfg: Optional[Dict[str, Any]] = None,
    include_auth: bool = True,
    include_content_type: bool = False,
    require_iap: bool = True,
    force_iap_refresh: bool = False,
    iap_id_token_override: str = "",
) -> Dict[str, str]:
    """Build clean desktop headers without browser Origin / Sec-Fetch-Site headers."""
    headers: Dict[str, str] = {
        "Accept": "application/json",
        "User-Agent": f"neXtGhostwriter/{APP_VERSION}",
    }
    if include_content_type:
        headers["Content-Type"] = "application/json"

    if not is_loopback_url(crm_base_url):
        if iap_id_token_override:
            headers["Proxy-Authorization"] = f"Bearer {iap_id_token_override}"
        else:
            try:
                iap_tok = get_valid_iap_id_token(cfg=cfg, force_refresh=force_iap_refresh)
                headers["Proxy-Authorization"] = f"Bearer {iap_tok}"
            except Exception:
                if require_iap:
                    raise

    if include_auth:
        crm_tok = get_crm_token()
        if not crm_tok:
            raise ValueError("Nicht beim neXt Match CRM angemeldet. Bitte in den Einstellungen anmelden.")
        headers["Authorization"] = f"Bearer {crm_tok}"

    return headers


def is_iap_auth_failure(resp: requests.Response) -> bool:
    """Detect whether a 401/403/redirect response came from Google IAP instead of the CRM JSON API."""
    if resp.status_code in (301, 302, 303, 307, 308):
        loc = (resp.headers.get("Location") or "").lower()
        return "accounts.google.com" in loc or "iap" in loc
    if resp.status_code not in (401, 403):
        return False
    ctype = (resp.headers.get("Content-Type") or "").lower()
    txt = (resp.text or "")[:300].lower()
    return ("html" in ctype and "json" not in ctype) or "invalid iap" in txt or "iap credentials" in txt


def _crm_request(
    method: str,
    url: str,
    crm_base_url: str,
    cfg: Optional[Dict[str, Any]] = None,
    include_auth: bool = True,
    json_body: Optional[Dict[str, Any]] = None,
    params: Optional[Dict[str, Any]] = None,
    timeout_s: int = 20,
    iap_id_token_override: str = "",
) -> requests.Response:
    """Perform a CRM request with automatic one-time silent Google IAP token refresh."""
    has_json = json_body is not None
    headers = build_crm_headers(
        crm_base_url,
        cfg=cfg,
        include_auth=include_auth,
        include_content_type=has_json,
        require_iap=True,
        force_iap_refresh=False,
        iap_id_token_override=iap_id_token_override,
    )
    resp = requests.request(
        method,
        url,
        headers=headers,
        json=json_body,
        params=params,
        timeout=timeout_s,
        allow_redirects=False,
    )
    if (
        not is_loopback_url(crm_base_url)
        and not iap_id_token_override
        and is_iap_auth_failure(resp)
    ):
        headers = build_crm_headers(
            crm_base_url,
            cfg=cfg,
            include_auth=include_auth,
            include_content_type=has_json,
            require_iap=True,
            force_iap_refresh=True,
        )
        resp = requests.request(
            method,
            url,
            headers=headers,
            json=json_body,
            params=params,
            timeout=timeout_s,
            allow_redirects=False,
        )
        if is_iap_auth_failure(resp):
            raise PermissionError("Google-IAP-Zugriff abgelehnt oder abgelaufen – bitte neu anmelden.")
    return resp


def exchange_google_code_for_tokens(
    code: str,
    code_verifier: str,
    redirect_uri: str,
    cfg: Optional[Dict[str, Any]] = None,
    timeout_s: int = 20,
) -> Dict[str, Any]:
    client_id = get_iap_client_id(cfg)
    client_secret = get_iap_client_secret()
    if not client_secret:
        raise ValueError("Google IAP Client-Secret fehlt. Bitte in den Einstellungen eintragen.")

    resp = requests.post(
        GOOGLE_TOKEN_URL,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        headers={"Accept": "application/json"},
        timeout=timeout_s,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"Google OAuth Token-Austausch fehlgeschlagen (HTTP {resp.status_code}): {resp.text[:260]}")
    data = resp.json()
    id_token = str(data.get("id_token") or "").strip()
    if not id_token:
        raise RuntimeError("Google hat kein ID-Token zurückgegeben (Scope 'openid email' prüfen).")
    refresh_token = str(data.get("refresh_token") or "").strip()
    expires_in = int(data.get("expires_in") or 3600)
    meta = save_iap_tokens(id_token, refresh_token=refresh_token, expires_in=expires_in)
    return {"id_token": id_token, "refresh_token": refresh_token, "email": meta["email"], "exp": meta["exp"]}


def exchange_code_for_token(
    crm_base_url: str,
    code: str,
    code_verifier: str,
    redirect_uri: str,
    cfg: Optional[Dict[str, Any]] = None,
    iap_id_token_override: str = "",
    timeout_s: int = 20,
) -> Dict[str, Any]:
    base = normalize_crm_base_url(crm_base_url)
    url = f"{base}/api/ghostwriter/token"
    resp = _crm_request(
        "POST",
        url,
        crm_base_url=base,
        cfg=cfg,
        include_auth=False,
        json_body={
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
        },
        timeout_s=timeout_s,
        iap_id_token_override=iap_id_token_override,
    )
    if resp.status_code >= 400:
        if resp.status_code == 403:
            raise PermissionError("Kein Ghostwriter-Zugriff in deinem neXt Match CRM Konto freigeschaltet.")
        raise RuntimeError(f"CRM Token-Austausch fehlgeschlagen (HTTP {resp.status_code}): {resp.text[:260]}")
    data = resp.json()
    token = str(data.get("token") or data.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("Das neXt Match CRM hat kein gültiges Zugriffstoken zurückgegeben.")
    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    return {"token": token, "user": user}


def verify_email_binding(iap_email: str, crm_email: str) -> None:
    """Enforce strict 1:1 email binding between Google IAP identity and CRM account."""
    g_mail = (iap_email or "").strip().lower()
    c_mail = (crm_email or "").strip().lower()
    if g_mail and c_mail and g_mail != c_mail:
        raise PermissionError(
            f"Konto-Abweichung: Google IAP ist mit «{g_mail}» angemeldet, "
            f"das CRM-Konto jedoch mit «{c_mail}». Bitte mit demselben Google-Konto anmelden."
        )


def _result_html(ok: bool, title: str, message: str) -> bytes:
    accent = "#16a34a" if ok else "#dc2626"
    icon = "&#10003;" if ok else "!"
    body = f"""<!DOCTYPE html>
<html lang="de-CH">
<head>
<meta charset="utf-8" />
<title>{title} · neXt Ghostwriter</title>
<style>
  body {{
    margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
    background: #f5f3ef; font-family: "Segoe UI Variable", "Segoe UI", system-ui, sans-serif; color: #111827;
  }}
  .card {{
    background: #fff; padding: 36px 40px; border-radius: 22px; max-width: 440px; width: 90%;
    text-align: center; box-shadow: 0 20px 50px -12px rgba(15,23,42,0.14); border: 1px solid rgba(15,23,42,0.06);
  }}
  .badge {{
    width: 56px; height: 56px; margin: 0 auto 18px; border-radius: 50%;
    background: {accent}; color: #fff; font-size: 28px; font-weight: 700;
    display: flex; align-items: center; justify-content: center;
  }}
  h1 {{ margin: 0 0 8px; font-size: 21px; letter-spacing: -0.02em; }}
  p {{ margin: 0; font-size: 14px; color: #6b7280; line-height: 1.5; }}
</style>
</head>
<body>
  <div class="card">
    <div class="badge">{icon}</div>
    <h1>{title}</h1>
    <p>{message}</p>
  </div>
</body>
</html>"""
    return body.encode("utf-8")


def _run_loopback_step(
    build_url_fn,
    timeout_s: int,
    cancel_event: threading.Event,
    register_server_fn,
    open_browser: bool,
    success_title: str,
    success_msg: str,
) -> Dict[str, Any]:
    """Run one RFC 8252 loopback OAuth callback step and return the captured result dict."""
    expected_state = secrets.token_urlsafe(32)
    code_verifier, code_challenge = generate_pkce_pair()
    result_holder: Dict[str, Any] = {}
    done_event = threading.Event()

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass  # Never log auth codes or query strings

        def _send_html(self, status_code: int, payload: bytes):
            self.send_response(status_code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _finish(self, ok: bool, title: str, msg: str, err: str = "", code: str = "", token: str = "", user: Optional[dict] = None):
            result_holder.update({"ok": ok, "error": err, "code": code, "token": token, "user": user or {}})
            self._send_html(200 if ok else 400, _result_html(ok, title, msg))
            done_event.set()

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            got_state = (qs.get("state") or [""])[0]
            if not hmac.compare_digest(got_state, expected_state):
                self._finish(False, "Anmeldung abgelehnt", "Sicherheitsprüfung (State) fehlgeschlagen.", err="Ungültiger Sicherheits-State.")
                return
            got_error = (qs.get("error_description") or qs.get("error") or [""])[0]
            if got_error:
                self._finish(False, "Anmeldung nicht abgeschlossen", got_error, err=got_error)
                return
            code = (qs.get("code") or [""])[0]
            if not code:
                self._finish(False, "Fehlender Anmeldecode", "Kein Anmeldecode übergeben.", err="Kein Authorization-Code erhalten.")
                return
            self._finish(True, success_title, success_msg, code=code)

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(min(length, 65536))
            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception:
                self._finish(False, "Ungültige Antwort", "Konnte Antwort nicht lesen.", err="Ungültiges JSON.")
                return
            got_state = str(data.get("state") or "")
            if not hmac.compare_digest(got_state, expected_state):
                self._finish(False, "Anmeldung abgelehnt", "Sicherheitsprüfung fehlgeschlagen.", err="Ungültiger State.")
                return
            code = str(data.get("code") or "").strip()
            token = str(data.get("token") or data.get("access_token") or "").strip()
            user = data.get("user") if isinstance(data.get("user"), dict) else {}
            if code or token:
                self._finish(True, success_title, success_msg, code=code, token=token, user=user)
            else:
                err = str(data.get("error") or "Weder Code noch Token erhalten.")
                self._finish(False, "Anmeldung fehlgeschlagen", err, err=err)

    server = http.server.HTTPServer(("127.0.0.1", 0), CallbackHandler)
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    auth_url = build_url_fn(redirect_uri, expected_state, code_challenge)
    register_server_fn(server)

    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    try:
        if open_browser:
            webbrowser.open(auth_url)

        waited = 0.0
        while not done_event.is_set() and not cancel_event.is_set() and waited < timeout_s:
            done_event.wait(0.25)
            waited += 0.25

        if cancel_event.is_set():
            return {"cancelled": True}
        if not done_event.is_set():
            raise TimeoutError("Zeitüberschreitung – bitte erneut auf «Mit neXt CRM anmelden» klicken.")
        if not result_holder.get("ok"):
            raise RuntimeError(result_holder.get("error") or "Anmeldung fehlgeschlagen.")

        return {
            **result_holder,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
            "state": expected_state,
            "auth_url": auth_url,
        }
    finally:
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
        register_server_fn(None)


class CRMLoginSession:
    """Orchestrates the 2-step dual-lock login: (1) Google OIDC for IAP -> (2) CRM Ghostwriter PKCE."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._server: Optional[http.server.HTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._state: str = "idle"  # idle | waiting_iap | waiting_crm | success | error | cancelled
        self._step_label: str = ""
        self._error: str = ""
        self._user: Dict[str, Any] = {}
        self._cancel_event = threading.Event()

    def _set_server(self, srv: Optional[http.server.HTTPServer]) -> None:
        with self._lock:
            self._server = srv

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "status": self._state,
                "step_label": self._step_label,
                "error": self._error,
                "user": dict(self._user),
            }

    def cancel(self) -> None:
        self._cancel_event.set()
        with self._lock:
            if self._state in ("waiting_iap", "waiting_crm"):
                self._state = "cancelled"
                self._step_label = ""
                self._error = "Anmeldung abgebrochen."
            srv = self._server
            self._server = None
        if srv:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass

    def start(
        self,
        crm_base_url: str,
        cfg: Optional[Dict[str, Any]] = None,
        timeout_s: int = 180,
        open_browser: bool = True,
        require_iap: Optional[bool] = None,
        login_hint: str = "",
    ) -> Dict[str, Any]:
        self.cancel()
        base = normalize_crm_base_url(crm_base_url)
        if not base:
            raise ValueError("Bitte zuerst die neXt Match CRM-Adresse eintragen.")

        use_iap = (not is_loopback_url(base)) if require_iap is None else bool(require_iap)
        if use_iap and not get_iap_client_secret():
            raise ValueError(
                "Bitte zuerst das Google IAP Client-Secret in den Einstellungen hinterlegen "
                "(oder als Umgebungsvariable NEXT_GHOSTWRITER_IAP_CLIENT_SECRET setzen)."
            )

        self._cancel_event.clear()
        hint_email = (login_hint or get_crm_user_info().get("email") or get_iap_email() or "").strip()
        initial_state = "waiting_iap" if use_iap else "waiting_crm"
        initial_label = (
            "Schritt 1/2: Bitte im Browser mit deinem Google-Konto anmelden…"
            if use_iap
            else "Bitte Verbindung im Browser bestätigen…"
        )
        with self._lock:
            self._state = initial_state
            self._step_label = initial_label
            self._error = ""
            self._user = {}

        def _worker():
            try:
                iap_id_token = ""
                iap_email = ""

                # Step 1: Google OIDC for IAP (skipped for local loopback dev)
                if use_iap:
                    client_id = get_iap_client_id(cfg)

                    def _build_google_url(redirect_uri: str, state: str, challenge: str) -> str:
                        params = {
                            "client_id": client_id,
                            "redirect_uri": redirect_uri,
                            "response_type": "code",
                            "scope": IAP_SCOPES,
                            "access_type": "offline",
                            "prompt": "select_account consent",
                            "code_challenge": challenge,
                            "code_challenge_method": "S256",
                            "state": state,
                        }
                        if hint_email:
                            params["login_hint"] = hint_email
                        return f"{GOOGLE_AUTH_URL}?{urllib.parse.urlencode(params)}"

                    g_res = _run_loopback_step(
                        build_url_fn=_build_google_url,
                        timeout_s=timeout_s,
                        cancel_event=self._cancel_event,
                        register_server_fn=self._set_server,
                        open_browser=open_browser,
                        success_title="Google-Schutz aktiv",
                        success_msg="Schritt 1/2 fertig – der zweite Schritt für neXt Match CRM öffnet sich sofort.",
                    )
                    if g_res.get("cancelled"):
                        return

                    tok_info = exchange_google_code_for_tokens(
                        code=g_res["code"],
                        code_verifier=g_res["code_verifier"],
                        redirect_uri=g_res["redirect_uri"],
                        cfg=cfg,
                    )
                    iap_id_token = tok_info["id_token"]
                    iap_email = tok_info["email"]

                    with self._lock:
                        self._state = "waiting_crm"
                        self._step_label = f"Schritt 2/2: Bitte neXt CRM im Browser bestätigen ({iap_email or 'gleiches Konto'})…"

                # Step 2: CRM Ghostwriter PKCE flow
                crm_hint = iap_email or hint_email

                def _build_crm_url(redirect_uri: str, state: str, challenge: str) -> str:
                    params = {
                        "callback": redirect_uri,
                        "state": state,
                        "code_challenge": challenge,
                        "code_challenge_method": "S256",
                        "app": "next-ghostwriter",
                    }
                    if crm_hint:
                        params["login_hint"] = crm_hint
                    return f"{base}/ghostwriter/connect?{urllib.parse.urlencode(params)}"

                c_res = _run_loopback_step(
                    build_url_fn=_build_crm_url,
                    timeout_s=timeout_s,
                    cancel_event=self._cancel_event,
                    register_server_fn=self._set_server,
                    open_browser=open_browser,
                    success_title="Angemeldet",
                    success_msg="Du bist sicher mit neXt Match CRM verbunden. Du kannst dieses Fenster jetzt schliessen.",
                )
                if c_res.get("cancelled"):
                    return

                if c_res.get("token"):
                    crm_token = c_res["token"]
                    crm_user = c_res.get("user") or {}
                else:
                    exchanged = exchange_code_for_token(
                        crm_base_url=base,
                        code=c_res["code"],
                        code_verifier=c_res["code_verifier"],
                        redirect_uri=c_res["redirect_uri"],
                        cfg=cfg,
                        iap_id_token_override=iap_id_token,
                    )
                    crm_token = exchanged["token"]
                    crm_user = exchanged.get("user") or {}

                # Enforce strict 1:1 email binding between Google IAP and CRM user
                verify_email_binding(iap_email, str(crm_user.get("email") or ""))

                save_crm_session(crm_token, crm_user)
                with self._lock:
                    self._state = "success"
                    self._step_label = ""
                    self._user = crm_user
                    self._error = ""
            except Exception as exc:
                log.warning("CRM dual-lock login failed: %s", exc)
                with self._lock:
                    self._state = "error"
                    self._step_label = ""
                    self._error = str(exc)

        self._thread = threading.Thread(target=_worker, daemon=True)
        self._thread.start()

        return {
            "ok": True,
            "status": initial_state,
            "step_label": initial_label,
            "uses_iap": use_iap,
        }
