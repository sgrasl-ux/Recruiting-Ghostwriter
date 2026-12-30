"""Browser-based login (RFC 8252 loopback + PKCE) for neXt Match CRM Proxy."""
import base64
import hashlib
import hmac
import http.server
import json
import logging
import secrets
import threading
import time
import urllib.parse
import webbrowser
from typing import Any, Dict, Optional, Tuple

import requests

from app.config import get_secret, set_secret

log = logging.getLogger("ghostwriter")

CRM_TOKEN_KEY = "crm_auth_token"
CRM_USER_KEY = "crm_user_info"


def normalize_crm_base_url(raw_url: str) -> str:
    """Validate and normalize CRM base URL. Enforces HTTPS except for loopback dev hosts."""
    url = (raw_url or "").strip().rstrip("/")
    if not url:
        return ""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise ValueError("Ungültige CRM-Adresse. Beispiel: https://crm.nextwork.ch")
    host = (parsed.hostname or "").lower()
    is_loopback = host in ("127.0.0.1", "localhost", "::1")
    if parsed.scheme == "http" and not is_loopback:
        raise ValueError("Aus Sicherheitsgründen muss die CRM-Adresse mit https:// beginnen.")
    # Keep scheme + netloc + optional base path (no query/fragment)
    clean_path = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{clean_path}"


def generate_pkce_pair() -> Tuple[str, str]:
    """Return (code_verifier, code_challenge_S256)."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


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


def exchange_code_for_token(
    crm_base_url: str,
    code: str,
    code_verifier: str,
    redirect_uri: str,
    timeout_s: int = 20,
) -> Dict[str, Any]:
    base = normalize_crm_base_url(crm_base_url)
    url = f"{base}/api/ghostwriter/token"
    resp = requests.post(
        url,
        json={
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
        },
        timeout=timeout_s,
    )
    if resp.status_code >= 400:
        msg = resp.text[:260]
        if resp.status_code == 403:
            raise PermissionError("Kein Ghostwriter-Zugriff in deinem neXt Match CRM Konto freigeschaltet.")
        raise RuntimeError(f"CRM Token-Austausch fehlgeschlagen (HTTP {resp.status_code}): {msg}")
    data = resp.json()
    token = str(data.get("token") or data.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("Das neXt Match CRM hat kein gültiges Zugriffstoken zurückgegeben.")
    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    return {"token": token, "user": user}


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
    background: #fff; padding: 36px 40px; border-radius: 22px; max-width: 420px; width: 90%;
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


class CRMLoginSession:
    """Manages a single loopback browser login attempt with CSRF state and PKCE."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._server: Optional[http.server.HTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._state: str = "idle"  # idle | waiting | success | error | cancelled
        self._error: str = ""
        self._user: Dict[str, Any] = {}
        self._cancel_event = threading.Event()

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "status": self._state,
                "error": self._error,
                "user": dict(self._user),
            }

    def cancel(self) -> None:
        self._cancel_event.set()
        with self._lock:
            if self._state == "waiting":
                self._state = "cancelled"
                self._error = "Anmeldung abgebrochen."
            srv = self._server
            self._server = None
        if srv:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass

    def start(self, crm_base_url: str, timeout_s: int = 180, open_browser: bool = True) -> Dict[str, Any]:
        self.cancel()
        base = normalize_crm_base_url(crm_base_url)
        if not base:
            raise ValueError("Bitte zuerst die neXt Match CRM-Adresse eintragen.")

        expected_state = secrets.token_urlsafe(32)
        code_verifier, code_challenge = generate_pkce_pair()
        self._cancel_event.clear()

        result_holder: Dict[str, Any] = {}
        done_event = threading.Event()
        parent = self

        class CallbackHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass  # Never log auth query strings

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
                    self._finish(
                        False,
                        "Anmeldung abgelehnt",
                        "Sicherheitsprüfung (State) fehlgeschlagen. Bitte starte die Anmeldung erneut in der App.",
                        err="Ungültiger Sicherheits-State.",
                    )
                    return
                got_error = (qs.get("error_description") or qs.get("error") or [""])[0]
                if got_error:
                    self._finish(False, "Anmeldung nicht abgeschlossen", got_error, err=got_error)
                    return
                code = (qs.get("code") or [""])[0]
                if not code:
                    self._finish(
                        False,
                        "Fehlender Anmeldecode",
                        "Das CRM hat keinen Anmeldecode übergeben. Bitte versuche es erneut.",
                        err="Kein Authorization-Code erhalten.",
                    )
                    return
                self._finish(
                    True,
                    "Angemeldet",
                    "Du bist erfolgreich mit neXt Match CRM verbunden. Du kannst dieses Fenster jetzt schliessen.",
                    code=code,
                )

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
                    self._finish(False, "Ungültige Antwort", "Konnte die Antwort des CRMs nicht lesen.", err="Ungültiges JSON.")
                    return
                got_state = str(data.get("state") or "")
                if not hmac.compare_digest(got_state, expected_state):
                    self._finish(False, "Anmeldung abgelehnt", "Sicherheitsprüfung fehlgeschlagen.", err="Ungültiger State.")
                    return
                code = str(data.get("code") or "").strip()
                token = str(data.get("token") or data.get("access_token") or "").strip()
                user = data.get("user") if isinstance(data.get("user"), dict) else {}
                if code or token:
                    self._finish(
                        True,
                        "Angemeldet",
                        "Du bist erfolgreich mit neXt Match CRM verbunden. Du kannst dieses Fenster jetzt schliessen.",
                        code=code,
                        token=token,
                        user=user,
                    )
                else:
                    err = str(data.get("error") or "Weder Code noch Token erhalten.")
                    self._finish(False, "Anmeldung fehlgeschlagen", err, err=err)

        server = http.server.HTTPServer(("127.0.0.1", 0), CallbackHandler)
        port = server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{port}/callback"

        connect_query = urllib.parse.urlencode({
            "callback": redirect_uri,
            "state": expected_state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "app": "next-ghostwriter",
        })
        auth_url = f"{base}/ghostwriter/connect?{connect_query}"

        with self._lock:
            self._server = server
            self._state = "waiting"
            self._error = ""
            self._user = {}

        def _serve_and_exchange():
            srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
            srv_thread.start()
            try:
                waited = 0.0
                while not done_event.is_set() and not parent._cancel_event.is_set() and waited < timeout_s:
                    done_event.wait(0.25)
                    waited += 0.25

                if parent._cancel_event.is_set():
                    return

                if not done_event.is_set():
                    with parent._lock:
                        parent._state = "error"
                        parent._error = "Zeitüberschreitung – bitte erneut auf «Mit neXt CRM anmelden» klicken."
                    return

                if not result_holder.get("ok"):
                    with parent._lock:
                        parent._state = "error"
                        parent._error = result_holder.get("error") or "Anmeldung fehlgeschlagen."
                    return

                if result_holder.get("token"):
                    token = result_holder["token"]
                    user = result_holder.get("user") or {}
                else:
                    exchanged = exchange_code_for_token(
                        base,
                        result_holder["code"],
                        code_verifier,
                        redirect_uri,
                    )
                    token = exchanged["token"]
                    user = exchanged.get("user") or {}

                save_crm_session(token, user)
                with parent._lock:
                    parent._state = "success"
                    parent._user = user
                    parent._error = ""
            except Exception as exc:
                log.warning("CRM login failed: %s", exc)
                with parent._lock:
                    parent._state = "error"
                    parent._error = str(exc)
            finally:
                try:
                    server.shutdown()
                    server.server_close()
                except Exception:
                    pass
                with parent._lock:
                    if parent._server is server:
                        parent._server = None

        self._thread = threading.Thread(target=_serve_and_exchange, daemon=True)
        self._thread.start()

        if open_browser:
            webbrowser.open(auth_url)

        return {
            "ok": True,
            "status": "waiting",
            "auth_url": auth_url,
            "redirect_uri": redirect_uri,
            "state": expected_state,
        }
