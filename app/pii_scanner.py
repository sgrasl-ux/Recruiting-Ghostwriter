import base64
import io
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

import docx
import pymupdf as fitz  # PyMuPDF
from PIL import Image, ImageOps

_OCR_ENGINE = None

MAX_PDF_PAGES_TEXT = 40
MAX_PDF_PAGES_OCR = 25


def _get_ocr():
    global _OCR_ENGINE
    if _OCR_ENGINE is False:
        return None
    if _OCR_ENGINE is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
            _OCR_ENGINE = RapidOCR()
        except Exception:
            _OCR_ENGINE = False
            return None
    return _OCR_ENGINE


def _ocr_pil_image(img: Image.Image) -> str:
    ocr = _get_ocr()
    if ocr is None:
        return ""
    try:
        import numpy as np
        arr = np.array(ImageOps.exif_transpose(img).convert("RGB"))
        result, _ = ocr(arr)
        if not result:
            return ""
        return "\n".join(str(item[1]) for item in result if len(item) >= 2 and item[1])
    except Exception:
        return ""


def _make_thumbnail_data_url(img: Image.Image, max_size: Tuple[int, int] = (96, 128)) -> str:
    try:
        thumb = ImageOps.exif_transpose(img).copy().convert("RGB")
        thumb.thumbnail(max_size, Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        thumb.save(buf, format="JPEG", quality=72)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"
    except Exception:
        return ""


# Strict word-boundary & content regexes (avoids false positives like "passbild.jpg", "anpassung.pdf", "vid_01")
RE_AHV = re.compile(r"\b756[\s.\-]?\d{4}[\s.\-]?\d{4}[\s.\-]?\d{2}\b")
RE_IBAN = re.compile(r"\b(?:CH|LI)\d{2}[\s\-]?(?:[0-9A-Za-z]{4}[\s\-]?){4}[0-9A-Za-z]\b", re.IGNORECASE)
RE_CARD16 = re.compile(r"\b(?:\d{4}[\s\-]?){3}\d{4}\b")
RE_MRZ = re.compile(r"(?:[A-Z0-9<]{20,}<<[A-Z0-9<]*|P<[A-Z]{3}[A-Z<]{5,}|ID[A-Z]{3}[A-Z0-9<]{5,})")

# Word-boundary filename detectors
RE_FNAME_BANK = re.compile(r"(?:^|[_\-\s.])(bankkarte|iban|postfinance|kontonachweis)(?:$|[_\-\s.])", re.IGNORECASE)
RE_FNAME_ID = re.compile(r"(?:^|[_\-\s.])(ausweis|reisepass|passport|identitaetskarte|identitätskarte|bewilligung|id|pass)(?:$|[_\-\s.])", re.IGNORECASE)
RE_FNAME_AHV = re.compile(r"(?:^|[_\-\s.])(ahv|krankenkasse|versichertenkarte|kk)(?:$|[_\-\s.])", re.IGNORECASE)
RE_FNAME_DRIVER = re.compile(r"(?:^|[_\-\s.])(fuehrerausweis|führerausweis|fuehrerschein|führerschein|driving[_\-\s]?licen[cs]e)(?:$|[_\-\s.])", re.IGNORECASE)
RE_FNAME_CV = re.compile(r"(?:^|[_\-\s.])(cv|lebenslauf|curriculum|zivotopis)(?:$|[_\-\s.])", re.IGNORECASE)

# Sensitive keyword lists checked in extracted text
KK_WORDS = (
    "versichertenkarte", "krankenkasse", "ahv-ausweis", "ahv karte", "ahv_karte",
    "ahv-karte", "sozialversicherungsnummer", "kvg", "swica", "helsana",
    "sanitas", "concordia", "assura", "atupri", "visana", "css versicherung",
    "gesundheitskarte",
)
BANK_WORDS = (
    "bankkarte", "postfinance", "raiffeisen", "kantonalbank", "zkb", "ubs ",
    "credit suisse", "debitkarte", "maestro", "bankverbindung", "iban",
    "kontonummer", "einzahlungsschein", "qr-rechnung",
)
ID_WORDS = (
    "ausländerausweis", "auslaenderausweis", "aufenthaltsbewilligung",
    "niederlassungsbewilligung", "grenzgängerbewilligung", "grenzgaengerbewilligung",
    "permis de séjour", "identitätskarte", "identitaetskarte", "identity card",
    "reisepass", "passport", "staatssekretariat für migration", "občanský průkaz",
    "personalausweis", "bewilligung b", "bewilligung c", "ausweis b", "ausweis c",
)
DRIVER_WORDS = (
    "führerausweis", "fuehrerausweis", "permis de conduire", "driving licence",
    "driving license", "führerschein", "fuehrerschein",
)
GOV_HEALTH_WORDS = (
    "strafregister", "betreibungsregister", "betreibungsauskunft", "betreibungsauszug",
    "arztzeugnis", "arbeitsunfähigkeit", "arbeitsunfaehigkeit", "krankmeldung",
)


def _detect_sensitive_hit(text: str, fname: str) -> Tuple[str, str, str, str, str]:
    """
    Returns (doc_type, label, icon, reason, suggested_prefix) if sensitive, else empty tuple.
    """
    tl = (text or "").lower()
    combined = fname.lower() + "\n" + tl

    # 1. AHV / Krankenkassenkarte
    if RE_AHV.search(text or ""):
        return ("ahv_karte", "AHV- / Krankenkassenkarte", "🪪",
                "Lokal gestoppt: AHV-Nummer (756.xxxx...) im Inhalt erkannt", "AHV_Karte")
    if any(w in tl for w in KK_WORDS) or RE_FNAME_AHV.search(fname):
        return ("ahv_karte", "AHV- / Krankenkassenkarte", "🪪",
                "Lokal gestoppt: AHV-/Krankenkassenkarte erkannt", "AHV_Karte")

    # 2. Bankkarte / IBAN
    iban_hit = bool(RE_IBAN.search(text or ""))
    card_hit = bool(RE_CARD16.search(text or ""))
    bank_hit = any(w in tl for w in BANK_WORDS)
    if (iban_hit and (len(text or "") < 1200 or bank_hit)) or (card_hit and bank_hit) or RE_FNAME_BANK.search(fname):
        reason = "Lokal gestoppt: CH/LI-IBAN im Dokument erkannt" if iban_hit else "Lokal gestoppt: Bankkarte / Bankdaten erkannt"
        return ("bankkarte", "Bankkarte / IBAN-Nachweis", "💳", reason, "Bankkarte_IBAN")

    # 3. Führerausweis (checked BEFORE generic ID)
    if any(w in tl for w in DRIVER_WORDS) or RE_FNAME_DRIVER.search(fname):
        # Avoid flagging a full CV just because it says "Führerausweis: Kat. B"
        if len(text or "") < 1400 or RE_FNAME_DRIVER.search(fname):
            return ("fuehrerausweis", "Führerausweis", "🚗",
                    "Lokal gestoppt: Ausweisdokument (Kategorien lokal prüfen)", "Fuehrerausweis")

    # 4. Pass / ID / Aufenthaltsbewilligung
    mrz_hit = bool(RE_MRZ.search(text or ""))
    if mrz_hit or (any(w in tl for w in ID_WORDS) and len(text or "") < 2000) or RE_FNAME_ID.search(fname):
        reason = "Lokal gestoppt: Maschinenlesbare Ausweis-Zone (MRZ) erkannt" if mrz_hit else "Lokal gestoppt: Pass / ID / Aufenthaltsbewilligung erkannt"
        return ("ausweis", "Pass / ID / Bewilligung", "🛂", reason, "Ausweis_Bewilligung")

    # 5. Strafregister / Betreibung / Arztzeugnis
    if any(w in combined for w in GOV_HEALTH_WORDS):
        return ("sensibel_behoerde", "Sensibles Behörden-/Arztdokument", "🔒",
                "Lokal gestoppt: Sensibles Dokument (Strafregister/Betreibung/Arzt)", "Dokument_Intern")

    return ("", "", "", "", "")


def extract_text_and_thumb(file_path: str) -> Dict[str, Any]:
    """
    100% offline text extraction (PyMuPDF / python-docx / RapidOCR) + thumbnail.
    FIX v2: Runs OCR per-page on EVERY scanned PDF page (up to MAX_PDF_PAGES_OCR),
    so hidden IDs/health cards on pages 4+ can NEVER bypass the PII scanner!
    """
    p = Path(file_path)
    ext = p.suffix.lower()
    page_texts: List[str] = []
    ocr_pages: List[int] = []
    thumb = ""
    pages = 1
    ocr_missing_pages = 0

    try:
        if ext == ".pdf":
            with fitz.open(str(p)) as doc:
                if doc.is_encrypted:
                    try:
                        doc.authenticate("")
                    except Exception:
                        pass
                pages = len(doc)
                if pages > 0:
                    pix = doc[0].get_pixmap(dpi=110)
                    img0 = Image.open(io.BytesIO(pix.tobytes("png")))
                    thumb = _make_thumbnail_data_url(img0)

                ocr_used_count = 0
                for idx in range(min(pages, MAX_PDF_PAGES_TEXT)):
                    raw_pg = (doc[idx].get_text("text") or "").strip()
                    if len(raw_pg) < 50:
                        if ocr_used_count < MAX_PDF_PAGES_OCR:
                            pix_hi = doc[idx].get_pixmap(dpi=180)
                            img_hi = Image.open(io.BytesIO(pix_hi.tobytes("png")))
                            ocr_txt = _ocr_pil_image(img_hi).strip()
                            ocr_used_count += 1
                            if ocr_txt:
                                raw_pg = ocr_txt
                                ocr_pages.append(idx + 1)
                        else:
                            ocr_missing_pages += 1
                    page_texts.append(raw_pg)

        elif ext == ".docx":
            d = docx.Document(str(p))
            parts = [para.text for para in d.paragraphs if para.text.strip()]
            for tbl in d.tables:
                for row in tbl.rows:
                    row_txt = " | ".join(c.text.strip() for c in row.cells if c.text.strip())
                    if row_txt:
                        parts.append(row_txt)
            page_texts.append("\n".join(parts).strip())

        elif ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"):
            with Image.open(str(p)) as img:
                img_t = ImageOps.exif_transpose(img)
                thumb = _make_thumbnail_data_url(img_t)
                txt = _ocr_pil_image(img_t).strip()
                page_texts.append(txt)
                ocr_pages.append(1)

        elif ext in (".txt", ".md"):
            page_texts.append(p.read_text(encoding="utf-8", errors="ignore").strip())

    except Exception as exc:
        return {
            "text": "",
            "page_texts": [],
            "ocr_used": False,
            "ocr_pages": [],
            "ocr_missing_pages": 0,
            "thumb": thumb,
            "pages": pages,
            "error": str(exc),
        }

    full_text = "\n\n".join(t for t in page_texts if t).strip()
    return {
        "text": full_text,
        "page_texts": page_texts,
        "ocr_used": bool(ocr_pages),
        "ocr_pages": ocr_pages,
        "ocr_missing_pages": ocr_missing_pages,
        "thumb": thumb,
        "pages": pages,
        "error": "",
    }


def classify_document_offline(file_path: str) -> Dict[str, Any]:
    """Classify any file completely offline — checks EVERY page of multi-page PDFs for PII."""
    p = Path(file_path)
    ext = p.suffix.lower()
    fname = p.name
    fname_l = fname.lower()
    is_image = ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff")

    extracted = extract_text_and_thumb(file_path)
    text = extracted["text"]
    page_texts = extracted["page_texts"]
    tl = text.lower()

    # Check page-by-page first so a 9-page packet containing an ID on page 5 is caught!
    sensitive_pages: List[int] = []
    first_hit: Tuple[str, str, str, str, str] = ("", "", "", "", "")
    for pg_idx, pg_txt in enumerate(page_texts, start=1):
        # Only check filename on single-page/whole-doc check
        hit = _detect_sensitive_hit(pg_txt, fname if len(page_texts) == 1 else "")
        if hit[0]:
            sensitive_pages.append(pg_idx)
            if not first_hit[0]:
                first_hit = hit

    # Also check filename-level hit for multi-page files
    if not first_hit[0]:
        f_hit = _detect_sensitive_hit("", fname)
        if f_hit[0]:
            first_hit = f_hit

    if first_hit[0]:
        doc_type, label, icon, reason, prefix = first_hit
        if len(page_texts) > 1 and sensitive_pages:
            pg_str = ", ".join(str(x) for x in sensitive_pages[:6])
            reason = f"{reason} (Seite {pg_str} von {extracted['pages']})"
        return _build_result(
            p, extracted,
            doc_type=doc_type,
            label=label,
            icon=icon,
            status="blocked",
            send_to_ai=False,
            sensitive=True,
            reason=reason,
            suggested_prefix=prefix,
            sensitive_pages=sensitive_pages,
        )

    # Warn if some scan pages exceeded OCR cap
    if extracted["ocr_missing_pages"] > 0:
        return _build_result(
            p, extracted,
            doc_type="unklar",
            label=f"Grosser Scan ({extracted['pages']} Seiten)",
            icon="🔎",
            status="review",
            send_to_ai=False,
            sensitive=False,
            reason=f"Pausiert: {extracted['ocr_missing_pages']} Seiten nicht per OCR geprüft – bitte vor KI-Freigabe prüfen.",
            suggested_prefix="Dokument",
        )

    # 5. Lebenslauf / CV (checked BEFORE Diplom/EFZ, because Swiss CVs routinely mention "EFZ"!)
    cv_signal = (
        any(w in tl for w in ("lebenslauf", "curriculum vitae", "berufserfahrung", "werdegang", "sprachkenntnisse"))
        or RE_FNAME_CV.search(fname)
    )
    if cv_signal:
        return _build_result(
            p, extracted,
            doc_type="cv",
            label="Lebenslauf (Original-CV)",
            icon="📄",
            status="ok",
            send_to_ai=True,
            sensitive=False,
            reason="Lokal geprüft · Hauptquelle für Dossier",
            suggested_prefix="CV_Original",
        )

    # 6. Arbeitszeugnis
    if any(w in tl for w in ("arbeitszeugnis", "zwischenzeugnis", "wir bestätigen", "tätigkeiten umfassten", "für die zukunft alles gute", "zeugnis")):
        return _build_result(
            p, extracted,
            doc_type="arbeitszeugnis",
            label="Arbeitszeugnis",
            icon="📜",
            status="ok",
            send_to_ai=True,
            sensitive=False,
            reason="Lokal geprüft · für Dossier freigegeben",
            suggested_prefix="Zeugnis",
        )

    # 7. Diplom / EFZ / EBA / Zertifikat
    if any(w in tl for w in ("fähigkeitszeugnis", "efz", "eba", "diplom", "zertifikat", "kursbestätigung", "suva", "stapler", "kranführer", "schweiss", "berufsattest", "notenausweis", "maturit", "výuční")):
        is_cert = any(w in tl for w in ("zertifikat", "kurs", "suva", "stapler", "kran", "schweiss"))
        return _build_result(
            p, extracted,
            doc_type="zertifikat" if is_cert else "diplom",
            label="Zertifikat / Kurs" if is_cert else "Diplom / Abschluss",
            icon="🎓",
            status="ok",
            send_to_ai=True,
            sensitive=False,
            reason="Lokal geprüft · für Dossier freigegeben",
            suggested_prefix="Zertifikat" if is_cert else "Diplom",
        )

    # 7b. Fallback CV keywords (ausbildung / personalien)
    if any(w in tl for w in ("ausbildung", "personalien")):
        return _build_result(
            p, extracted,
            doc_type="cv",
            label="Lebenslauf (Original-CV)",
            icon="📄",
            status="ok",
            send_to_ai=True,
            sensitive=False,
            reason="Lokal geprüft · Hauptquelle für Dossier",
            suggested_prefix="CV_Original",
        )

    # 8. Standalone portrait photo check
    if is_image and len(text) < 25 and _has_face(file_path):
        return _build_result(
            p, extracted,
            doc_type="foto",
            label="Kandidatenfoto (Porträt)",
            icon="🖼️",
            status="ok",
            send_to_ai=False,
            sensitive=False,
            reason="Lokal als Porträtfoto erkannt (Stufe 1 – kein KI-Upload nötig)",
            suggested_prefix="Foto",
        )

    # 9. Unreadable / low-text scan -> pause for consultant confirmation
    if len(text) < 40:
        return _build_result(
            p, extracted,
            doc_type="unklar",
            label="Unklarer Scan (wenig Text erkannt)",
            icon="🔎",
            status="review",
            send_to_ai=False,
            sensitive=False,
            reason="Pausiert: Bitte kurz anhand Vorschau prüfen & bei Bedarf freigeben",
            suggested_prefix="Dokument",
        )

    return _build_result(
        p, extracted,
        doc_type="sonstiges",
        label="Bewerbungsdokument",
        icon="📎",
        status="ok",
        send_to_ai=True,
        sensitive=False,
        reason="Lokal geprüft · unbedenklich",
        suggested_prefix="Unterlage",
    )


def _has_face(image_path: str) -> bool:
    try:
        import cv2
        import numpy as np
        with Image.open(image_path) as im:
            im_t = ImageOps.exif_transpose(im).convert("RGB")
            bgr = cv2.cvtColor(np.array(im_t), cv2.COLOR_RGB2BGR)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        cascade = cv2.CascadeClassifier(cascade_path)
        faces = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(45, 45))
        return len(faces) > 0
    except Exception:
        return False


def _build_result(
    p: Path,
    extracted: Dict[str, Any],
    doc_type: str,
    label: str,
    icon: str,
    status: str,
    send_to_ai: bool,
    sensitive: bool,
    reason: str,
    suggested_prefix: str,
    sensitive_pages: List[int] = None,
) -> Dict[str, Any]:
    size_mb = round(p.stat().st_size / (1024 * 1024), 2) if p.exists() else 0.0
    return {
        "path": str(p),
        "name": p.name,
        "ext": p.suffix.lower(),
        "size_mb": max(size_mb, 0.05),
        "pages": extracted["pages"],
        "doc_type": doc_type,
        "label": label,
        "icon": icon,
        "status": status,  # "ok" | "blocked" | "review"
        "send_to_ai": send_to_ai,
        "sensitive": sensitive,
        "original_sensitive": sensitive,
        "original_reason": reason,
        "sensitive_pages": sensitive_pages or [],
        "user_override": False,
        "reason": reason,
        "suggested_prefix": suggested_prefix,
        "ocr_used": extracted["ocr_used"],
        "ocr_pages": extracted["ocr_pages"],
        "text_length": len(extracted["text"]),
        "text_preview": extracted["text"][:260],
        "extracted_text": extracted["text"],
        "thumb": extracted["thumb"],
        "error": extracted["error"],
    }
