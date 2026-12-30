import base64
import hashlib
import io
import json
import logging
import os
import shutil
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from app import APP_FULL_NAME, APP_NAME, APP_VERSION
from app.config import (
    ALLOWED_REGIONS,
    VERTEX_MODEL_CATALOG,
    check_for_updates,
    get_active_branch,
    get_secret,
    has_secret,
    load_config,
    load_global_rules,
    load_personal_rules,
    mask_secret,
    save_config,
    scan_consultant_folder,
    set_secret,
)
from app.crm_auth import (
    CRM_TOKEN_KEY,
    CRMLoginSession,
    clear_crm_session,
    get_crm_token,
    get_crm_user_info,
    get_iap_client_secret,
    get_iap_email,
    has_iap_client_secret,
    has_iap_session,
    load_iap_oauth_client_json,
    normalize_crm_base_url,
    save_iap_client_secret,
)
from app.learning import (
    decide_global_proposal,
    delete_personal_rule,
    list_global_proposals,
    propose_rule_globally,
    save_rule_to_personal_style,
)

log = logging.getLogger("ghostwriter")
SUPPORTED_EXTS = {".pdf", ".docx", ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".txt", ".md"}


class GhostwriterAPI:
    """
    Bridge exposed to the desktop WebView UI via window.pywebview.api.
    Every internal attribute starts with '_' so pywebview never serializes Python handles to JS.
    """

    def __init__(self, assets_dir: Path):
        self._assets_dir = assets_dir
        self._window = None
        self._temp_dir = Path(tempfile.mkdtemp(prefix="nw_gw2_session_"))
        self._scanned_files: List[Dict[str, Any]] = []
        self._current_dossier: Optional[Dict[str, Any]] = None
        self._dossier_history: List[Dict[str, Any]] = []
        self._current_photo: Dict[str, Any] = {"found": False, "path": None, "stage": "", "data_url": ""}
        self._use_photo: bool = True
        self._merge_candidates: List[Dict[str, Any]] = []
        self._selected_merge_path: str = ""
        self._filing_result: Optional[Dict[str, Any]] = None
        self._original_docx_lines: List[str] = []
        self._last_pdf_path: str = ""
        self._last_model_probe: Optional[Dict[str, Any]] = None
        self._crm_login = CRMLoginSession()
        self._files_lock = threading.Lock()

    def _attach_window(self, window):
        self._window = window

    def _cleanup(self):
        self._crm_login.cancel()
        shutil.rmtree(self._temp_dir, ignore_errors=True)

    def _asset_data_url(self, filename: str) -> str:
        p = self._assets_dir / filename
        if not p.exists():
            return ""
        mime = "image/svg+xml" if p.suffix.lower() == ".svg" else "image/png"
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{b64}"

    # ---------- Bootstrap & Settings ----------

    def get_initial_state(self) -> Dict[str, Any]:
        log.info("get_initial_state() called")
        cfg = load_config()
        branch = get_active_branch(cfg)

        from app.docx_builder import detect_template_placeholders
        try:
            tpl_info = detect_template_placeholders(branch.get("template_path") or "")
        except Exception as exc:
            log.warning("detect_template_placeholders failed: %s", exc)
            tpl_info = {"exists": False, "placeholders": [], "includes_contact": False}

        try:
            proposals_info = list_global_proposals(cfg)
        except Exception as exc:
            log.warning("list_global_proposals failed: %s", exc)
            proposals_info = {"can_admin": False, "proposals": []}

        try:
            update_info = check_for_updates(cfg)
        except Exception as exc:
            log.warning("check_for_updates failed: %s", exc)
            update_info = {"current_version": APP_VERSION, "update_available": False, "latest_version": APP_VERSION, "release_path": "", "notes": ""}

        return {
            "app_name": APP_NAME,
            "app_full_name": APP_FULL_NAME,
            "app_version": APP_VERSION,
            "logo_dark_url": self._asset_data_url("brand_logo_dark.svg"),
            "logo_light_url": self._asset_data_url("brand_logo_light.svg"),
            "official_logo_light_url": self._asset_data_url("nextwork_logo_official.svg"),
            "official_x_url": self._asset_data_url("nextwork_x_red.svg"),
            "config": cfg,
            "allowed_regions": ALLOWED_REGIONS,
            "model_catalog": VERTEX_MODEL_CATALOG,
            "last_model_probe": self._last_model_probe,
            "active_branch": branch,
            "template_info": tpl_info,
            "secrets": {
                "has_crm_token": bool(get_crm_token()),
                "crm_token_masked": mask_secret(get_crm_token()),
                "crm_user": get_crm_user_info(),
                "has_iap_client_secret": has_iap_client_secret(),
                "iap_client_secret_masked": mask_secret(get_iap_client_secret()),
                "has_iap_session": has_iap_session(),
                "iap_email": get_iap_email(),
                "has_vertex_api_key": has_secret("vertex_api_key"),
                "vertex_api_key_masked": mask_secret(get_secret("vertex_api_key")),
                "has_vertex_sa_json": has_secret("vertex_service_account_json"),
            },
            "global_rules": load_global_rules(cfg),
            "personal_rules": load_personal_rules(),
            "proposals": proposals_info["proposals"],
            "can_admin": proposals_info["can_admin"],
            "update": update_info,
        }

    def set_active_branch(self, branch_id: str) -> Dict[str, Any]:
        from app.docx_builder import detect_template_placeholders
        cfg = load_config()
        cfg["active_branch_id"] = branch_id
        save_config(cfg)
        branch = get_active_branch(cfg)
        tpl_info = detect_template_placeholders(branch.get("template_path") or "")
        return {"ok": True, "active_branch": branch, "template_info": tpl_info}

    def save_settings(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        cfg = load_config()
        for key in (
            "region", "vertex_project", "vertex_model", "vertex_auth_mode",
            "crm_base_url", "iap_oauth_client_id", "shared_root", "pdf_filename_pattern", "branches", "active_branch_id",
        ):
            if key in payload:
                cfg[key] = payload[key]

        if payload.get("vertex_api_key_new"):
            set_secret("vertex_api_key", str(payload["vertex_api_key_new"]).strip())
        if payload.get("iap_client_secret_new"):
            save_iap_client_secret(str(payload["iap_client_secret_new"]).strip())

        try:
            save_config(cfg)
            return {"ok": True, "state": self.get_initial_state()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def pick_service_account_json(self) -> Dict[str, Any]:
        if not self._window:
            return {"ok": False, "error": "Fenster nicht initialisiert."}
        import webview
        files = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=False,
            file_types=("Google Service Account JSON (*.json)",),
        )
        if not files:
            return {"ok": False, "cancelled": True}
        fpath = Path(files[0])
        raw = fpath.read_text(encoding="utf-8")
        info = json.loads(raw)
        if "private_key" not in info or "client_email" not in info:
            return {"ok": False, "error": "Ungültige Google Service-Account JSON-Datei."}
        set_secret("vertex_service_account_json", raw)
        cfg = load_config()
        cfg["vertex_auth_mode"] = "service_account"
        if info.get("project_id"):
            cfg["vertex_project"] = info["project_id"]
        save_config(cfg)
        return {
            "ok": True,
            "project_id": info.get("project_id", ""),
            "client_email": info.get("client_email", ""),
        }

    def pick_iap_oauth_json(self) -> Dict[str, Any]:
        if not self._window:
            return {"ok": False, "error": "Fenster nicht initialisiert."}
        import webview
        files = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=False,
            file_types=("Google OAuth JSON (*.json)",),
        )
        if not files:
            return {"ok": False, "cancelled": True}
        try:
            raw = Path(files[0]).read_text(encoding="utf-8")
            parsed = load_iap_oauth_client_json(raw)
            cfg = load_config()
            cfg["iap_oauth_client_id"] = parsed["client_id"]
            cfg["vertex_auth_mode"] = "crm_proxy"
            save_config(cfg)
            return {
                "ok": True,
                "client_id": parsed["client_id"],
                "state": self.get_initial_state(),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def start_crm_login(self, crm_base_url: str = "", iap_client_secret_new: str = "") -> Dict[str, Any]:
        cfg = load_config()
        raw_url = (crm_base_url or cfg.get("crm_base_url") or "").strip()
        try:
            clean_url = normalize_crm_base_url(raw_url)
            if not clean_url:
                return {"ok": False, "error": "Bitte zuerst die neXt Match CRM-Adresse eintragen."}
            if iap_client_secret_new and iap_client_secret_new.strip():
                save_iap_client_secret(iap_client_secret_new.strip())
            cfg["crm_base_url"] = clean_url
            cfg["vertex_auth_mode"] = "crm_proxy"
            save_config(cfg)
            res = self._crm_login.start(clean_url, cfg=cfg, timeout_s=180, open_browser=True)
            return {
                "ok": True,
                "status": res["status"],
                "step_label": res.get("step_label", ""),
                "uses_iap": res.get("uses_iap", False),
                "crm_base_url": clean_url,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _auto_select_branch_from_user(self, user: Dict[str, Any]) -> None:
        branch_txt = (user.get("branch") or "").strip().lower()
        if not branch_txt:
            return
        cfg = load_config()
        branches = cfg.get("branches") or []
        match_id = ""
        for b in branches:
            b_name = (b.get("name") or "").strip().lower()
            b_id = (b.get("id") or "").strip().lower()
            if branch_txt in b_name or b_name in branch_txt or branch_txt == b_id:
                match_id = b["id"]
                break
            if ("zür" in branch_txt or "zuer" in branch_txt) and b_id == "zuerich":
                match_id = b["id"]
                break
        if match_id and cfg.get("active_branch_id") != match_id:
            cfg["active_branch_id"] = match_id
            save_config(cfg)

    def get_crm_login_status(self) -> Dict[str, Any]:
        st = self._crm_login.get_status()
        if st.get("status") == "success":
            self._auto_select_branch_from_user(st.get("user") or {})
            st["state"] = self.get_initial_state()
        return st

    def cancel_crm_login(self) -> Dict[str, Any]:
        self._crm_login.cancel()
        return {"ok": True}

    def logout_crm(self) -> Dict[str, Any]:
        self._crm_login.cancel()
        clear_crm_session()
        return {"ok": True, "state": self.get_initial_state()}

    def test_connection(self, draft_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        from app.vertex_client import test_ai_connection
        cfg = load_config()
        if draft_override:
            for k in ("region", "vertex_project", "vertex_model", "vertex_auth_mode", "crm_base_url"):
                if draft_override.get(k):
                    cfg[k] = draft_override[k]
        try:
            res = test_ai_connection(cfg)
            return {
                "ok": True,
                "detail": f"Verbindung OK · {res['model']} in {res['region']} ({res['latency_ms']} ms).",
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def probe_models(self, draft_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        from app.vertex_client import check_available_models
        cfg = load_config()
        if draft_override:
            for k in ("region", "vertex_project", "vertex_auth_mode", "crm_base_url"):
                if draft_override.get(k):
                    cfg[k] = draft_override[k]
        try:
            res = check_available_models(cfg)
            self._last_model_probe = res
            return res
        except Exception as exc:
            return {"ok": False, "error": str(exc), "models": []}

    def pick_folder_dialog(self) -> Dict[str, Any]:
        if not self._window:
            return {"ok": False}
        import webview
        res = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if not res:
            return {"ok": False, "cancelled": True}
        folder = str(res[0])
        scan = scan_consultant_folder(folder)
        return {"ok": True, "path": folder, "scan": scan}

    def pick_template_dialog(self) -> Dict[str, Any]:
        if not self._window:
            return {"ok": False}
        import webview
        from app.docx_builder import detect_template_placeholders
        res = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=False,
            file_types=("Word-Vorlage (*.docx)",),
        )
        if not res:
            return {"ok": False, "cancelled": True}
        tpl = str(res[0])
        info = detect_template_placeholders(tpl)
        return {"ok": True, "path": tpl, "template_info": info}

    def scan_folder(self, base_path: str) -> Dict[str, Any]:
        return scan_consultant_folder(base_path)

    def inspect_template(self, template_path: str) -> Dict[str, Any]:
        from app.docx_builder import detect_template_placeholders
        return detect_template_placeholders(template_path)

    # ---------- Step 1: Drop & Offline Scan ----------

    def reset_session(self) -> Dict[str, Any]:
        self._scanned_files = []
        self._current_dossier = None
        self._dossier_history = []
        self._current_photo = {"found": False, "path": None, "stage": "", "data_url": ""}
        self._use_photo = True
        self._merge_candidates = []
        self._selected_merge_path = ""
        self._filing_result = None
        self._original_docx_lines = []
        self._last_pdf_path = ""
        shutil.rmtree(self._temp_dir, ignore_errors=True)
        self._temp_dir = Path(tempfile.mkdtemp(prefix="nw_gw2_session_"))
        return {"ok": True}

    def pick_candidate_files(self) -> Dict[str, Any]:
        if not self._window:
            return {"ok": False, "files": []}
        import webview
        res = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=True,
            file_types=("Bewerbungsunterlagen (*.pdf;*.docx;*.jpg;*.jpeg;*.png;*.webp;*.txt;*.md)", "Alle Dateien (*.*)"),
        )
        if not res:
            return {"ok": False, "cancelled": True, "files": self._public_scanned_files()}
        return self.add_paths(list(res))

    def pick_candidate_folder(self) -> Dict[str, Any]:
        if not self._window:
            return {"ok": False, "files": []}
        import webview
        res = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if not res:
            return {"ok": False, "cancelled": True, "files": self._public_scanned_files()}
        return self.add_paths([str(res[0])])

    def _file_sha256(self, fp: Path) -> str:
        h = hashlib.sha256()
        with open(fp, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    def add_paths(self, paths: List[str]) -> Dict[str, Any]:
        from app.pii_scanner import classify_document_offline
        expanded: List[Path] = []
        for raw in paths:
            p = Path(raw)
            if p.is_dir():
                for child in sorted(p.rglob("*")):
                    if child.is_file() and child.suffix.lower() in SUPPORTED_EXTS:
                        expanded.append(child)
            elif p.is_file() and p.suffix.lower() in SUPPORTED_EXTS:
                expanded.append(p)

        with self._files_lock:
            existing_paths = {os.path.normcase(str(Path(f["path"]).resolve())) for f in self._scanned_files}
            existing_hashes = {f.get("_sha256") for f in self._scanned_files if f.get("_sha256")}
            for fp in expanded:
                resolved = fp.resolve()
                norm_p = os.path.normcase(str(resolved))
                if norm_p in existing_paths:
                    continue
                try:
                    digest = self._file_sha256(resolved)
                except Exception:
                    digest = ""
                if digest and digest in existing_hashes:
                    continue
                info = classify_document_offline(str(resolved))
                info["_sha256"] = digest
                self._scanned_files.append(info)
                existing_paths.add(norm_p)
                if digest:
                    existing_hashes.add(digest)

        return {"ok": True, "files": self._public_scanned_files()}

    def add_uploaded_file_bytes(self, filename: str, b64_content: str) -> Dict[str, Any]:
        raw_bytes = base64.b64decode(b64_content)
        digest = hashlib.sha256(raw_bytes).hexdigest()
        with self._files_lock:
            if any(f.get("_sha256") == digest for f in self._scanned_files):
                return {"ok": True, "files": self._public_scanned_files(), "duplicate": True}
        safe_name = Path(filename).name
        dest_dir = self._temp_dir / "dropped"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / safe_name
        if dest.exists():
            dest = dest_dir / f"{uuid.uuid4().hex[:6]}_{safe_name}"
        dest.write_bytes(raw_bytes)
        return self.add_paths([str(dest)])

    def toggle_file_ai(self, index: int, force_override: bool = False) -> Dict[str, Any]:
        """Toggle whether a file is sent to Vertex AI. Requires explicit override for sensitive docs."""
        idx = int(index)
        if not (0 <= idx < len(self._scanned_files)):
            return {"ok": False, "files": self._public_scanned_files()}

        f = self._scanned_files[idx]
        want_send = not f.get("send_to_ai")

        if want_send and f.get("original_sensitive") and not force_override:
            return {
                "ok": False,
                "needs_confirm": True,
                "file_name": f.get("name"),
                "reason": f.get("original_reason"),
                "files": self._public_scanned_files(),
            }

        f["send_to_ai"] = want_send
        if want_send and f.get("original_sensitive"):
            f["user_override"] = True
            f["reason"] = "⚠ Manuell vom Berater für KI freigegeben (ursprünglich: " + f.get("label", "sensibel") + ")"
        elif not want_send:
            f["user_override"] = False
            f["reason"] = f.get("original_reason") or "Lokal gestoppt"
        return {"ok": True, "files": self._public_scanned_files()}

    def remove_file(self, index: int) -> Dict[str, Any]:
        idx = int(index)
        if 0 <= idx < len(self._scanned_files):
            self._scanned_files.pop(idx)
        return {"ok": True, "files": self._public_scanned_files()}

    def _public_scanned_files(self) -> List[Dict[str, Any]]:
        return [{k: v for k, v in f.items() if k != "extracted_text"} for f in self._scanned_files]

    # ---------- Step 2: AI Analysis, Inline Edit, Merge Check & DOCX Creation ----------

    def run_analysis(self, interview_notes: str) -> Dict[str, Any]:
        from app.docx_builder import detect_template_placeholders
        from app.drive_manager import search_existing_candidate_folders
        from app.photo_extractor import extract_candidate_photo
        from app.vertex_client import extract_dossier_with_ai

        cfg = load_config()
        branch = get_active_branch(cfg)
        tpl_info = detect_template_placeholders(branch.get("template_path") or "")

        try:
            dossier = extract_dossier_with_ai(
                self._scanned_files,
                interview_notes or "",
                tpl_info.get("placeholders") or [],
                cfg,
            )
            self._current_dossier = dossier
            self._dossier_history = []

            self._current_photo = extract_candidate_photo(self._scanned_files, self._temp_dir / "photo")
            self._use_photo = bool(self._current_photo.get("found"))

            pers = dossier.get("personalien") or {}
            self._merge_candidates = search_existing_candidate_folders(
                branch.get("base_path") or "",
                pers.get("nachname") or "",
                pers.get("vorname") or "",
            )
            exact = [m for m in self._merge_candidates if m.get("exact_match")]
            self._selected_merge_path = exact[0]["path"] if len(exact) == 1 else ""

            suggested_docx, suggested_pdf = self._compute_suggested_filenames(branch, cfg, dossier)
            return {
                "ok": True,
                "dossier": dossier,
                "photo": self._current_photo,
                "use_photo": self._use_photo,
                "merge_candidates": self._merge_candidates,
                "selected_merge_path": self._selected_merge_path,
                "template_info": tpl_info,
                "suggested_docx_name": suggested_docx,
                "suggested_pdf_name": suggested_pdf,
            }
        except Exception as exc:
            log.exception("run_analysis failed")
            return {"ok": False, "error": str(exc)}

    def update_dossier(self, updated: Dict[str, Any]) -> Dict[str, Any]:
        """Accept consultant inline edits from Step 2 and re-apply Swiss spelling & cleanliness."""
        from app.vertex_client import sanitize_dossier_json
        if not updated:
            return {"ok": False, "error": "Leere Daten."}
        cfg = load_config()
        # Preserve original berater_check if not edited
        if "berater_check" not in updated and self._current_dossier:
            updated["berater_check"] = self._current_dossier.get("berater_check") or {}
        self._current_dossier = sanitize_dossier_json(updated, cfg)
        return {"ok": True, "dossier": self._current_dossier}

    def set_photo_enabled(self, enabled: bool) -> Dict[str, Any]:
        self._use_photo = bool(enabled)
        return {"ok": True, "use_photo": self._use_photo}

    def pick_custom_photo(self) -> Dict[str, Any]:
        if not self._window:
            return {"ok": False}
        import webview
        from PIL import Image, ImageOps
        res = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=False,
            file_types=("Bilddateien (*.jpg;*.jpeg;*.png;*.webp)",),
        )
        if not res:
            return {"ok": False, "cancelled": True}
        src = Path(res[0])
        out = self._temp_dir / "photo" / "custom_photo.jpg"
        out.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(str(src)) as raw:
            img = ImageOps.exif_transpose(raw).convert("RGB")
        img.save(str(out), format="JPEG", quality=92)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=88)
        data_url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        self._current_photo = {
            "found": True,
            "stage": "Manuell gewähltes Foto",
            "path": str(out),
            "source": src.name,
            "data_url": data_url,
        }
        self._use_photo = True
        return {"ok": True, "photo": self._current_photo, "use_photo": True}

    def set_merge_source(self, path: str) -> Dict[str, Any]:
        self._selected_merge_path = path or ""
        return {"ok": True, "selected_merge_path": self._selected_merge_path}

    def _compute_suggested_filenames(self, branch: Dict[str, Any], cfg: Dict[str, Any], dossier: Dict[str, Any]):
        from app.drive_manager import normalize_filename_part
        import re as _re
        pers = dossier.get("personalien") or {}
        n_clean = normalize_filename_part(pers.get("nachname") or "Kandidat")
        v_clean = normalize_filename_part(pers.get("vorname") or "")
        b_clean = normalize_filename_part((dossier.get("berufstitel") or "Fachkraft")[:40])

        docx_pat = (branch.get("docx_filename_pattern") or "CV_{NACHNAME}_{VORNAME}.docx").strip()
        pdf_pat = (branch.get("pdf_filename_pattern") or cfg.get("pdf_filename_pattern") or "Dossier_{NACHNAME}_{VORNAME}.pdf").strip()

        dx = docx_pat.replace("{NACHNAME}", n_clean).replace("{VORNAME}", v_clean).replace("{BERUF}", b_clean)
        pf = pdf_pat.replace("{NACHNAME}", n_clean).replace("{VORNAME}", v_clean).replace("{BERUF}", b_clean)
        dx = _re.sub(r'[\\/:*?"<>|]+', "_", dx).strip(" ._")
        pf = _re.sub(r'[\\/:*?"<>|]+', "_", pf).strip(" ._")
        if not dx.lower().endswith(".docx"):
            dx += ".docx"
        if not pf.lower().endswith(".pdf"):
            pf += ".pdf"
        return dx, pf

    def refine_dossier(self, instruction: str, latest_dossier: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Adjust the current dossier using a short natural-language prompt via Gemini 4 (EU)."""
        if latest_dossier:
            self._current_dossier = latest_dossier
        if not self._current_dossier:
            return {"ok": False, "error": "Bitte zuerst die Analyse ausführen."}
        from app.vertex_client import refine_dossier_with_ai
        cfg = load_config()
        branch = get_active_branch(cfg)
        try:
            prev = json.loads(json.dumps(self._current_dossier))
            refined = refine_dossier_with_ai(self._current_dossier, instruction, cfg)
            self._dossier_history.append(prev)
            self._current_dossier = refined
            dx, pf = self._compute_suggested_filenames(branch, cfg, refined)
            return {
                "ok": True,
                "dossier": refined,
                "can_undo": len(self._dossier_history) > 0,
                "suggested_docx_name": dx,
                "suggested_pdf_name": pf,
            }
        except Exception as exc:
            log.exception("refine_dossier failed")
            return {"ok": False, "error": str(exc)}

    def undo_dossier_edit(self) -> Dict[str, Any]:
        if not self._dossier_history:
            return {"ok": False, "error": "Keine frühere Version vorhanden."}
        prev = self._dossier_history.pop()
        self._current_dossier = prev
        cfg = load_config()
        branch = get_active_branch(cfg)
        dx, pf = self._compute_suggested_filenames(branch, cfg, prev)
        return {
            "ok": True,
            "dossier": prev,
            "can_undo": len(self._dossier_history) > 0,
            "suggested_docx_name": dx,
            "suggested_pdf_name": pf,
        }

    def generate_folder_and_docx(
        self,
        latest_dossier: Optional[Dict[str, Any]] = None,
        custom_docx_filename: str = "",
    ) -> Dict[str, Any]:
        if latest_dossier:
            self.update_dossier(latest_dossier)
        if not self._current_dossier:
            return {"ok": False, "error": "Bitte zuerst die Analyse ausführen."}

        from app.docx_builder import build_dossier_docx
        from app.drive_manager import prepare_candidate_folder_and_merge
        from app.learning import _extract_docx_lines

        cfg = load_config()
        branch = get_active_branch(cfg)
        tpl_path = branch.get("template_path") or ""
        if not Path(tpl_path).exists():
            return {"ok": False, "error": f"Word-Vorlage nicht gefunden: {tpl_path}. Bitte unter ⚙ Einstellungen prüfen."}

        pers = self._current_dossier.get("personalien") or {}
        nachname = pers.get("nachname") or "Kandidat"
        vorname = pers.get("vorname") or ""
        beruf = self._current_dossier.get("berufstitel") or "Fachkraft"

        try:
            filing = prepare_candidate_folder_and_merge(
                branch=branch,
                nachname=nachname,
                vorname=vorname,
                berufstitel=beruf,
                scanned_files=self._scanned_files,
                merge_source_path=self._selected_merge_path or None,
                custom_docx_filename=custom_docx_filename or "",
            )
            photo_path = self._current_photo.get("path") if (self._use_photo and self._current_photo.get("found")) else None
            build_info = build_dossier_docx(
                template_path=tpl_path,
                output_path=filing["cv_path"],
                dossier=self._current_dossier,
                photo_path=photo_path,
                advisor_info=get_crm_user_info(),
            )
            self._filing_result = filing
            self._original_docx_lines = _extract_docx_lines(filing["cv_path"])

            _, suggested_pdf = self._compute_suggested_filenames(branch, cfg, self._current_dossier)
            pdf_items = self._build_pdf_candidate_list(filing["target_dir"], filing["cv_path"])
            return {
                "ok": True,
                "filing": filing,
                "verification": build_info.get("verification"),
                "pdf_items": pdf_items,
                "suggested_pdf_name": suggested_pdf,
            }
        except Exception as exc:
            log.exception("generate_folder_and_docx failed")
            return {"ok": False, "error": str(exc)}

    def open_docx_in_word(self) -> Dict[str, Any]:
        if not self._filing_result or not Path(self._filing_result["cv_path"]).exists():
            return {"ok": False, "error": "Noch kein Dossier erzeugt."}
        os.startfile(self._filing_result["cv_path"])
        return {"ok": True}

    def open_target_folder(self) -> Dict[str, Any]:
        if not self._filing_result or not Path(self._filing_result["target_dir"]).exists():
            return {"ok": False, "error": "Zielordner existiert noch nicht."}
        os.startfile(self._filing_result["target_dir"])
        return {"ok": True}

    def open_last_pdf(self) -> Dict[str, Any]:
        if not self._last_pdf_path or not Path(self._last_pdf_path).exists():
            return {"ok": False, "error": "Noch kein Versand-PDF erzeugt."}
        os.startfile(self._last_pdf_path)
        return {"ok": True}

    # ---------- Step 3: Quittieren, Diff-Learning & Customer PDF ----------

    def _build_pdf_candidate_list(self, target_dir: str, cv_path: str) -> List[Dict[str, Any]]:
        tdir = Path(target_dir)
        cv_resolved = Path(cv_path).resolve()
        items: List[Dict[str, Any]] = [{
            "path": str(cv_resolved),
            "name": cv_resolved.name,
            "category": "neXt work Dossier (Pflicht)",
            "checked": True,
            "sensitive": False,
            "locked": True,
            "order_rank": 0,
            "size_mb": round(cv_resolved.stat().st_size / (1024 * 1024), 2) if cv_resolved.exists() else 0.1,
        }]

        for f in sorted(tdir.iterdir()):
            if not f.is_file() or f.resolve() == cv_resolved:
                continue
            ext = f.suffix.lower()
            if ext not in {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".docx"}:
                continue
            nl = f.name.lower()
            if nl.startswith("~$") or nl.startswith("dossier_"):
                continue

            size_mb = max(round(f.stat().st_size / (1024 * 1024), 2), 0.05)

            if any(w in nl for w in ("ahv_karte", "bankkarte", "iban", "ausweis_bewilligung", "fuehrerausweis", "dokument_intern", "pass")):
                cat, checked, sensitive, rank = "Sensibel (Ausweis/AHV/Bank)", False, True, 90
            elif any(w in nl for w in ("cv_original", "archiv_cv", "lebenslauf", "foto_")):
                cat, checked, sensitive, rank = "Intern / Original-CV / Foto", False, True, 80
            elif "zeugnis" in nl:
                cat, checked, sensitive, rank = "Arbeitszeugnis", True, False, 10
            elif any(w in nl for w in ("diplom", "efz", "eba", "abschluss")):
                cat, checked, sensitive, rank = "Diplom / Abschluss", True, False, 20
            elif any(w in nl for w in ("zertifikat", "kurs", "stapler", "kran", "suva", "schweiss")):
                cat, checked, sensitive, rank = "Zertifikat / Kurs", True, False, 30
            else:
                cat, checked, sensitive, rank = "Zusatzdokument", True, False, 40

            items.append({
                "path": str(f.resolve()),
                "name": f.name,
                "category": cat,
                "checked": checked,
                "sensitive": sensitive,
                "locked": False,
                "order_rank": rank,
                "size_mb": size_mb,
            })

        items.sort(key=lambda x: (x["order_rank"], x["name"].lower()))
        return items

    def refresh_pdf_items_and_check_edits(self) -> Dict[str, Any]:
        if not self._filing_result:
            return {"ok": False, "error": "Noch kein Dossier erzeugt."}
        from app.learning import analyze_word_edits
        items = self._build_pdf_candidate_list(self._filing_result["target_dir"], self._filing_result["cv_path"])
        cand_name = (self._current_dossier or {}).get("name_vollstaendig") or ""
        suggestions = analyze_word_edits(self._original_docx_lines, self._filing_result["cv_path"], cand_name)
        return {"ok": True, "pdf_items": items, "learning_suggestions": suggestions}

    def finalize_and_build_pdf(
        self,
        ordered_paths: List[str],
        custom_pdf_filename: str = "",
    ) -> Dict[str, Any]:
        if not self._filing_result or not self._current_dossier:
            return {"ok": False, "error": "Noch kein Dossier erzeugt."}

        import re as _re
        from app.learning import analyze_word_edits
        from app.pdf_builder import build_customer_pdf

        cfg = load_config()
        branch = get_active_branch(cfg)
        raw_custom = (custom_pdf_filename or "").strip()
        if raw_custom:
            safe_stem = _re.sub(r'[\\/:*?"<>|]+', "_", Path(raw_custom).stem).strip(" ._")
            pdf_name = f"{safe_stem or 'Dossier'}.pdf"
        else:
            _, pdf_name = self._compute_suggested_filenames(branch, cfg, self._current_dossier)

        out_pdf = str(Path(self._filing_result["target_dir"]) / pdf_name)
        cand_name = self._current_dossier.get("name_vollstaendig") or ""
        suggestions = analyze_word_edits(self._original_docx_lines, self._filing_result["cv_path"], cand_name)

        try:
            res = build_customer_pdf(ordered_paths, out_pdf)
            self._last_pdf_path = res["output_path"]
            return {"ok": True, "pdf": res, "learning_suggestions": suggestions}
        except Exception as exc:
            log.exception("finalize_and_build_pdf failed")
            return {"ok": False, "error": str(exc)}

    # ---------- 3-Layer Learning Rules ----------

    def save_personal_rule(self, rule: Dict[str, Any]) -> Dict[str, Any]:
        personal = save_rule_to_personal_style(rule)
        return {"ok": True, "personal_rules": personal}

    def remove_personal_rule(self, kind: str, index: int) -> Dict[str, Any]:
        personal = delete_personal_rule(kind, int(index))
        return {"ok": True, "personal_rules": personal}

    def propose_global_rule(self, rule: Dict[str, Any]) -> Dict[str, Any]:
        cfg = load_config()
        branch = get_active_branch(cfg)
        try:
            res = propose_rule_globally(cfg, rule, branch.get("name") or "Unbekannt")
            props = list_global_proposals(cfg)
            return {"ok": True, "result": res, "proposals": props["proposals"]}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def handle_proposal(self, filename: str, approve: bool) -> Dict[str, Any]:
        cfg = load_config()
        try:
            res = decide_global_proposal(cfg, filename, bool(approve))
            props = list_global_proposals(cfg)
            return {
                "ok": res.get("ok", False),
                "global_rules": load_global_rules(cfg),
                "proposals": props["proposals"],
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def launch_update(self, release_path: str) -> Dict[str, Any]:
        p = Path(release_path)
        if not p.exists():
            return {"ok": False, "error": f"Update-Datei nicht gefunden: {release_path}"}
        os.startfile(str(p))
        return {"ok": True}
