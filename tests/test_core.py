"""Comprehensive automated tests for neXt Ghostwriter v2.0 bug fixes."""
import shutil
import tempfile
from pathlib import Path

import docx
import fitz
from PIL import Image, ImageDraw

from app.config import default_config, save_config
from app.docx_builder import build_dossier_docx, detect_template_placeholders, verify_generated_docx
from app.drive_manager import (
    _extract_year_from_path,
    normalize_filename_part,
    prepare_candidate_folder_and_merge,
    search_existing_candidate_folders,
)
from app.learning import _contains_pii, _extract_docx_lines, analyze_word_edits
from app.pdf_builder import build_customer_pdf
from app.pii_scanner import classify_document_offline
from app.vertex_client import build_extraction_prompt, sanitize_dossier_json, validate_eu_region


def test_eu_region_lock():
    cfg = default_config()
    assert validate_eu_region(cfg) == "europe-west6"
    assert all(b.get("id") != "sargans_fl" and "fl" not in (b.get("name") or "").lower() for b in cfg["branches"]), cfg["branches"]
    from app.config import ALLOWED_MODEL_IDS
    assert all(mid.startswith("gemini-4-") for mid in ALLOWED_MODEL_IDS), ALLOWED_MODEL_IDS
    for ok_reg in ("europe-west6", "eu", "europe-west3", "europe-west4", "europe-west1", "europe-west9"):
        cfg["region"] = ok_reg
        assert validate_eu_region(cfg) == ok_reg
    for bad_reg in ("us-central1", "us-east4", "global", "asia-east1"):
        cfg["region"] = bad_reg
        try:
            validate_eu_region(cfg)
            raise AssertionError(f"Should have blocked {bad_reg}")
        except ValueError:
            pass
    print("PASS: test_eu_region_lock")


def test_pii_scanner_hardened():
    tmp = Path(tempfile.mkdtemp(prefix="nw2_pii_"))
    try:
        # 1. AHV blocked
        ahv = tmp / "scan001.txt"
        ahv.write_text("Versichertenkarte 756.1234.5678.90 Lukas Muster", encoding="utf-8")
        r = classify_document_offline(str(ahv))
        assert r["status"] == "blocked" and r["original_sensitive"] is True and not r["send_to_ai"], r

        # 2. IBAN blocked
        bank = tmp / "IMG_4821.txt"
        bank.write_text("PostFinance Konto CH93 0076 2011 6238 5295 7", encoding="utf-8")
        r = classify_document_offline(str(bank))
        assert r["status"] == "blocked" and not r["send_to_ai"], r

        # 3. MRZ ID blocked
        mrz = tmp / "WhatsApp_02.txt"
        mrz.write_text("IDCHE123456789<<<<<<<<<<<<<<<<\n9405141M3005147CHE<<<<<<<<<<<4", encoding="utf-8")
        r = classify_document_offline(str(mrz))
        assert r["status"] == "blocked" and not r["send_to_ai"], r

        # 4. FALSE POSITIVE FIX: "anpassung.txt" and "vid_01.txt" must NOT trigger "pass" / "id"
        fp1 = tmp / "anpassung.txt"
        fp1.write_text("Arbeitszeugnis: Anpassung der Produktionsanlagen. Für die Zukunft alles Gute.", encoding="utf-8")
        r1 = classify_document_offline(str(fp1))
        assert r1["status"] == "ok" and r1["send_to_ai"] is True and r1["doc_type"] == "arbeitszeugnis", r1

        fp2 = tmp / "vid_notes.txt"
        fp2.write_text("Lebenslauf Lukas Muster Berufserfahrung als Polymechaniker EFZ seit 2018.", encoding="utf-8")
        r2 = classify_document_offline(str(fp2))
        assert r2["status"] == "ok" and r2["send_to_ai"] is True and r2["doc_type"] == "cv", r2

        # 5. MULTI-PAGE PDF FIX: Sensitive page on page 5 MUST be caught!
        pdf_path = tmp / "paket_9_seiten.pdf"
        doc = fitz.open()
        for i in range(6):
            pg = doc.new_page()
            if i == 4:
                pg.insert_text((72, 72), "Versichertenkarte AHV 756.9876.5432.10", fontsize=12)
            else:
                pg.insert_text((72, 72), f"Seite {i + 1}: Berufserfahrung Metallbauer EFZ", fontsize=12)
        doc.save(str(pdf_path))
        doc.close()
        rp = classify_document_offline(str(pdf_path))
        assert rp["status"] == "blocked" and 5 in rp["sensitive_pages"], rp

        print("PASS: test_pii_scanner_hardened")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_drive_manager_fixes():
    tmp = Path(tempfile.mkdtemp(prefix="nw2_drv_"))
    try:
        # 1. Double first names preserved
        assert normalize_filename_part("Hans Peter") == "Hans-Peter"
        assert normalize_filename_part("Müller") == "Mueller"
        assert normalize_filename_part("Cédric") == "Cedric"

        # 2. Token-based merge search must NOT match Eder in Leder or Jan in Benjamin
        (tmp / "2025" / "01_Verfügbar" / "Leder Benjamin - Schlosser").mkdir(parents=True)
        (tmp / "2024" / "02_Im Einsatz" / "Eder Jan - Automatiker").mkdir(parents=True)
        (tmp / "2024" / "02_Im Einsatz" / "Eder Jan - Automatiker" / "Zeugnis_2023.pdf").write_bytes(b"%PDF-1.4 old")
        (tmp / "2024" / "02_Im Einsatz" / "Eder Jan - Automatiker" / "Dossier_Eder_Jan.pdf").write_bytes(b"%PDF-1.4 olddossier")
        (tmp / "2024" / "02_Im Einsatz" / "Eder Jan - Automatiker" / "CV_Eder_Jan.docx").write_bytes(b"oldcv")

        hits = search_existing_candidate_folders(str(tmp), "Eder", "Jan")
        assert len(hits) == 1 and hits[0]["folder_name"] == "Eder Jan - Automatiker", hits
        assert hits[0]["exact_match"] is True

        # 3. Year extraction must use folder segment, not random 20xx in folder name
        weird = tmp / "2024" / "01_Verfügbar" / "Muster Max - Planer 2029"
        assert _extract_year_from_path(weird, tmp) == "2024"

        # 4. Merge skips old Dossier_*.pdf & archives old CV_*.docx with correct year
        branch = {"base_path": str(tmp), "status_available": "01_Verfügbar"}
        res = prepare_candidate_folder_and_merge(
            branch=branch,
            nachname="Eder",
            vorname="Jan",
            berufstitel="Automatiker",
            scanned_files=[],
            merge_source_path=str(tmp / "2024" / "02_Im Einsatz" / "Eder Jan - Automatiker"),
        )
        assert "Dossier_Eder_Jan.pdf" in res["skipped_old_dossiers"], res
        assert "Archiv_CV_Eder_Jan_2024.docx" in res["archived_cvs"], res
        assert "Zeugnis_2023.pdf" in res["merged_files"], res

        print("PASS: test_drive_manager_fixes")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_sanitizer_and_truncation_warning():
    cfg = default_config()
    cfg["max_chars_per_doc"] = 100
    prompt, warnings = build_extraction_prompt(
        [{"name": "lang.pdf", "label": "CV", "extracted_text": "A" * 250}],
        "",
        ["{{NACHNAME}}"],
        cfg,
    )
    assert len(warnings) == 1 and "gekürzt" in warnings[0], warnings

    raw = {
        "name_vollstaendig": "Hans-Peter Müller",
        "berufstitel": "Anlagenbauer EFZ",
        "personalien": {"nachname": "Müller", "vorname": "Hans-Peter"},
        "berufserfahrung": [{
            "zeitraum": "01.2022 – heute",
            "titel": "Anlagenbauer",
            "firma": "Alpenbau AG, Mels",
            "taetigkeiten": [
                "Eigenverantwortliche Schweißarbeiten [1]",
                "Montage gemäß Zeichnung ⚠️ [PRÜFEN: Datum]",
            ],
        }],
        "ausbildung": [],
        "sprachkenntnisse": [{"sprache": "Deutsch:", "niveau": "fließend"}],
        "kompetenzen": ["TIG-Schweißen"],
        "berater_check": {},
    }
    clean = sanitize_dossier_json(raw, cfg, extra_hints=warnings)
    assert "ß" not in str(clean), clean
    assert "eigenverantwortlich" not in clean["berufserfahrung"][0]["taetigkeiten"][0].lower()
    assert "[1]" not in clean["berufserfahrung"][0]["taetigkeiten"][0]
    assert "⚠️" not in clean["berufserfahrung"][0]["taetigkeiten"][1]
    assert clean["berater_check"]["hinweise"] == warnings
    print("PASS: test_sanitizer_and_truncation_warning")


def test_docx_learning_and_pdf_synthetic():
    tmp = Path(tempfile.mkdtemp(prefix="nw2_doc_"))
    try:
        # Build minimal Vorlage_CV.docx template with rPrDefault = 12pt (24 half-pts)
        tpl = tmp / "Vorlage_CV.docx"
        tdoc = docx.Document()
        tdoc.add_paragraph("{{NAME_VOLLSTAENDIG}}")
        tdoc.add_paragraph("{{FOTO}}")
        tdoc.add_paragraph("{{BERUFSTITEL}}")
        tdoc.add_paragraph("Name\t{{NACHNAME}}")
        tdoc.add_paragraph("Vorname\t{{VORNAME}}")
        tdoc.add_paragraph("{{BERUFSERFAHRUNG}}")
        tdoc.add_paragraph("{{AUSBILDUNG}}")
        tdoc.add_paragraph("{{SPRACHKENNTNISSE}}")
        tdoc.add_paragraph("{{KOMPETENZEN}}")
        tdoc.save(str(tpl))

        info = detect_template_placeholders(str(tpl))
        assert info["exists"] and "{{BERUFSERFAHRUNG}}" in info["placeholders"]

        # Tall portrait photo test (height clamping)
        photo = tmp / "tall_photo.jpg"
        Image.new("RGB", (300, 900), (120, 140, 180)).save(str(photo))

        out_docx = tmp / "CV_Mueller_Hans-Peter.docx"
        dossier = {
            "name_vollstaendig": "Hans-Peter Müller",
            "berufstitel": "Automatiker EFZ",
            "personalien": {"nachname": "Müller", "vorname": "Hans-Peter"},
            "berufserfahrung": [{
                "zeitraum": "03.2022 – heute",
                "titel": "Automatiker",
                "firma": "Alpenbau AG, Mels",
                "taetigkeiten": ["TIG-Schweissarbeiten"],
            }],
            "ausbildung": [{
                "zeitraum": "2010 – 2014",
                "titel": "Automatiker EFZ",
                "institution": "Berufsschule Sargans",
                "schwerpunkte": [],
            }],
            "sprachkenntnisse": [{"sprache": "Deutsch", "niveau": "Muttersprache"}],
            "kompetenzen": ["SPS"],
        }
        res = build_dossier_docx(str(tpl), str(out_docx), dossier, photo_path=str(photo))
        assert res["verification"]["ok"] is True, res

        # Stricter PII filter in learning.py (zip & street blocked)
        assert _contains_pii("7320 Sargans", []) is True
        assert _contains_pii("Bahnhofstrasse 12", []) is True
        assert _contains_pii("Hans-Peter", ["Hans-Peter", "Müller"]) is True

        orig_lines = _extract_docx_lines(str(out_docx))
        d2 = docx.Document(str(out_docx))
        for p in d2.paragraphs:
            if "TIG-Schweissarbeiten" in p.text:
                p.text = "WIG-Schweissarbeiten"
        d2.save(str(out_docx))
        sugs = analyze_word_edits(orig_lines, str(out_docx), "Hans-Peter Müller")
        assert any(s.get("from") == "TIG-Schweissarbeiten" and s.get("to") == "WIG-Schweissarbeiten" for s in sugs), sugs

        # Resilient PDF merge (corrupted PDF skipped cleanly instead of crashing!)
        bad_pdf = tmp / "broken.pdf"
        bad_pdf.write_bytes(b"NOT_A_REAL_PDF")
        img_scan = tmp / "scan.jpg"
        im = Image.new("RGB", (600, 800), (240, 240, 240))
        ImageDraw.Draw(im).text((40, 40), "DIPLOM", fill=(0, 0, 0))
        im.save(str(img_scan))

        out_pdf = tmp / "Dossier_Mueller_Hans-Peter.pdf"
        pres = build_customer_pdf([str(out_docx), str(bad_pdf), str(img_scan)], str(out_pdf))
        assert out_pdf.exists() and pres["pages"] >= 2
        assert len(pres["skipped_errors"]) == 1 and pres["skipped_errors"][0]["file"] == "broken.pdf", pres

        print("PASS: test_docx_learning_and_pdf_synthetic", pres)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_crm_proxy_and_pkce_login():
    import base64
    import hashlib
    import http.server
    import json
    import threading
    import urllib.parse
    from unittest import mock
    import requests as rq

    from app.crm_auth import CRMLoginSession, normalize_crm_base_url
    from app.vertex_client import check_available_models, extract_dossier_with_ai, test_ai_connection

    # 1. HTTPS enforcement (loopback allowed for dev)
    assert normalize_crm_base_url("https://crm.nextwork.ch/") == "https://crm.nextwork.ch"
    assert normalize_crm_base_url("http://127.0.0.1:8080/") == "http://127.0.0.1:8080"
    try:
        normalize_crm_base_url("http://crm.nextwork.ch")
        raise AssertionError("Should reject non-loopback HTTP CRM URL")
    except ValueError:
        pass

    # 2. Local mock neXt Match CRM server with PKCE verification
    stored_codes = {}
    valid_token = "crm_test_bearer_token_999"
    deny_extract = {"flag": False}

    class MockCRMHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _json(self, code, data):
            raw = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            ln = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(ln).decode("utf-8"))
            if self.path == "/api/ghostwriter/token":
                rec = stored_codes.pop(body.get("code"), None)
                assert rec is not None, "Missing code"
                calc = base64.urlsafe_b64encode(hashlib.sha256(body["code_verifier"].encode("ascii")).digest()).rstrip(b"=").decode("ascii")
                assert calc == rec["challenge"] and body["redirect_uri"] == rec["callback"]
                self._json(200, {"token": valid_token, "user": {"name": "Stefan Grasl", "email": "s.grasl@nextwork.ch", "branch": "Sargans"}})
                return
            if self.path == "/api/ghostwriter/extract":
                assert self.headers.get("Authorization") == f"Bearer {valid_token}"
                if deny_extract["flag"]:
                    self._json(403, {"error": "no permission"})
                    return
                assert body["region"] == "europe-west6" and body["model"].startswith("gemini-4-")
                dossier_json = {
                    "name_vollstaendig": "Anna Beispiel",
                    "berufstitel": "Polymechanikerin EFZ",
                    "personalien": {"nachname": "Beispiel", "vorname": "Anna"},
                    "berufserfahrung": [],
                    "ausbildung": [],
                    "sprachkenntnisse": [],
                    "kompetenzen": ["CNC"],
                    "berater_check": {},
                }
                self._json(200, {"ok": True, "text": json.dumps(dossier_json), "model": body["model"], "region": body["region"]})
                return
            self._json(404, {"error": "not found"})

        def do_GET(self):
            p = urllib.parse.urlparse(self.path)
            if p.path == "/api/ghostwriter/health":
                assert self.headers.get("Authorization") == f"Bearer {valid_token}"
                self._json(200, {"ok": True, "region": "europe-west6", "model": "gemini-4-hydrogen"})
                return
            if p.path == "/api/ghostwriter/models":
                assert self.headers.get("Authorization") == f"Bearer {valid_token}"
                self._json(200, {"models": [
                    {"id": "gemini-4-hydrogen", "available": True, "latency_ms": 310},
                    {"id": "gemini-2.5-pro", "available": True, "latency_ms": 150},
                ]})
                return
            self._json(404, {"error": "not found"})

    srv = http.server.HTTPServer(("127.0.0.1", 0), MockCRMHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    mem_secrets = {}
    def _mock_save(tok, usr=None):
        mem_secrets["token"] = tok
        mem_secrets["user"] = usr or {}
    def _mock_get():
        return mem_secrets.get("token", "")

    try:
        base_url = f"http://127.0.0.1:{port}"
        with mock.patch("app.crm_auth.save_crm_session", side_effect=_mock_save), \
             mock.patch("app.crm_auth.get_crm_token", side_effect=_mock_get):
            # PKCE browser login simulation
            login = CRMLoginSession()
            started = login.start(base_url, timeout_s=10, open_browser=False)
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(started["auth_url"]).query)
            code = "onetime_code_123"
            stored_codes[code] = {"challenge": qs["code_challenge"][0], "callback": qs["callback"][0]}
            # Simulate CRM redirecting browser to local loopback callback
            cb = rq.get(qs["callback"][0], params={"code": code, "state": qs["state"][0]}, timeout=5)
            assert cb.status_code == 200
            for _ in range(40):
                st = login.get_status()
                if st["status"] != "waiting":
                    break
                threading.Event().wait(0.05)
            assert st["status"] == "success" and mem_secrets["token"] == valid_token, st
            assert mem_secrets["user"]["name"] == "Stefan Grasl"

            cfg = default_config()
            cfg["vertex_auth_mode"] = "crm_proxy"
            cfg["crm_base_url"] = base_url
            cfg["region"] = "europe-west6"
            cfg["vertex_model"] = "gemini-4-hydrogen"

            # Health check
            h = test_ai_connection(cfg)
            assert h["ok"] is True and h["region"] == "europe-west6", h

            # Model check filters out gemini-2.5-pro!
            m = check_available_models(cfg)
            assert all(x["id"].startswith("gemini-4-") for x in m["models"]), m
            assert m["available_ids"] == ["gemini-4-hydrogen"], m

            # Extraction works end-to-end
            res = extract_dossier_with_ai([], "Testnotiz", [], cfg)
            assert res["name_vollstaendig"] == "Anna Beispiel", res

            # 403 PermissionError handled cleanly
            deny_extract["flag"] = True
            try:
                extract_dossier_with_ai([], "Testnotiz", [], cfg)
                raise AssertionError("Should have raised PermissionError on 403")
            except PermissionError:
                pass

        print("PASS: test_crm_proxy_and_pkce_login")
    finally:
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    test_eu_region_lock()
    test_pii_scanner_hardened()
    test_drive_manager_fixes()
    test_sanitizer_and_truncation_warning()
    test_docx_learning_and_pdf_synthetic()
    test_crm_proxy_and_pkce_login()
    print("ALL_V2_TESTS_PASSED")
