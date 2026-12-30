import base64
import io
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
import pymupdf
from PIL import Image, ImageOps


def _detect_largest_face(img_bgr: np.ndarray) -> Optional[Tuple[int, int, int, int]]:
    """Multi-pass Haar cascade face detection (handles lighting, contrast, slight tilt)."""
    if img_bgr is None or img_bgr.size == 0:
        return None
    if not hasattr(cv2, "CascadeClassifier"):
        return None

    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    gray_eq = cv2.equalizeHist(gray)

    # Reject overly tiny images early
    h_img, w_img = gray.shape[:2]
    if w_img < 60 or h_img < 60:
        return None
    min_dim = max(36, int(min(w_img, h_img) * 0.05))
    min_size = (min(min_dim, 80), min(min_dim, 80))

    cascade_dir = Path(cv2.data.haarcascades)
    attempts = [
        ("haarcascade_frontalface_default.xml", gray, 1.1, 5),
        ("haarcascade_frontalface_default.xml", gray_eq, 1.08, 4),
        ("haarcascade_frontalface_alt2.xml", gray_eq, 1.08, 3),
    ]
    for xml_name, src, scale_f, neighbors in attempts:
        xml_path = cascade_dir / xml_name
        if not xml_path.exists():
            continue
        cascade = cv2.CascadeClassifier(str(xml_path))
        if cascade.empty():
            continue
        faces = cascade.detectMultiScale(src, scaleFactor=scale_f, minNeighbors=neighbors, minSize=min_size)
        if len(faces) > 0:
            faces_sorted = sorted(faces, key=lambda f: int(f[2]) * int(f[3]), reverse=True)
            x, y, w, h = [int(v) for v in faces_sorted[0]]
            return (x, y, w, h)
    return None


def _crop_portrait(pil_img: Image.Image, face: Tuple[int, int, int, int]) -> Image.Image:
    """Crop a clean portrait around a detected face with balanced shoulders/headroom."""
    x, y, w, h = face
    pw, ph = pil_img.size
    left = max(0, int(x - 0.50 * w))
    right = min(pw, int(x + w + 0.50 * w))
    top = max(0, int(y - 0.60 * h))
    bottom = min(ph, int(y + h + 1.05 * h))
    if right <= left or bottom <= top:
        return pil_img
    return pil_img.crop((left, top, right, bottom))


def _maybe_crop_if_page_like(pil_img: Image.Image, face: Tuple[int, int, int, int]) -> Tuple[Image.Image, bool]:
    """If an embedded PDF image is actually a full-page scan or wide banner, crop strictly to the portrait."""
    pw, ph = pil_img.size
    _, _, fw, fh = face
    face_area_ratio = (fw * fh) / float(max(1, pw * ph))
    # Normal headshot: face fills roughly 10–65% of the image area.
    # Full-page scan / composite layout: face fills much less (< 9%).
    if face_area_ratio < 0.09 or pw > 1200 or ph > 1600:
        return _crop_portrait(pil_img, face), True
    return pil_img, False


def _pixmap_to_rgb_pil(doc: pymupdf.Document, xref: int, smask: int = 0) -> Image.Image:
    """Extract PDF image cleanly handling CMYK and soft-masks (white background instead of black)."""
    pix = pymupdf.Pixmap(doc, xref)
    if smask > 0:
        try:
            mask = pymupdf.Pixmap(doc, smask)
            if pix.n - pix.alpha > 3:
                pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
            pix = pymupdf.Pixmap(pix, mask)
        except Exception:
            pass
    if pix.n - pix.alpha > 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    if pix.alpha:
        rgba = Image.frombytes("RGBA", (pix.width, pix.height), pix.samples)
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(bg, rgba).convert("RGB")
    if pix.n == 1:
        return Image.frombytes("L", (pix.width, pix.height), pix.samples).convert("RGB")
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def _pil_to_data_url(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=88)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _save_and_result(img: Image.Image, out_path: Path, stage: str, source: str) -> Dict[str, Optional[str]]:
    clean = img.convert("RGB")
    clean.save(str(out_path), format="JPEG", quality=92)
    return {
        "found": True,
        "stage": stage,
        "path": str(out_path),
        "source": source,
        "data_url": _pil_to_data_url(clean),
    }


def extract_candidate_photo(
    scanned_files: List[Dict],
    temp_dir: Path,
) -> Dict[str, Optional[str]]:
    """
    Erweiterte 3-Stufen-Foto-Logik (PDF + DOCX + separate Bilder):
    Stufe 1: Separate Porträt-Bilddatei (EXIF-korrigiert, nicht sensibel)
    Stufe 2: Eingebettete Bilder in CV-PDF (Seite 1–2, inkl. SMask/CMYK) & CV-DOCX (word/media)
             mit automatischem Porträt-Zuschnitt falls das Bild ein Ganzseiten-Scan ist
    Stufe 3: Seite 1–2 des CV mit 300 DPI rendern + OpenCV-Gesichtszuschnitt
    """
    temp_dir.mkdir(parents=True, exist_ok=True)
    out_path = temp_dir / "candidate_photo.jpg"

    # Stage 1: Separate portrait photo file (doc_type == "foto" or non-sensitive image with face)
    for f in scanned_files:
        if f.get("original_sensitive"):
            continue
        p = Path(f["path"])
        if not p.exists():
            continue
        if f.get("doc_type") == "foto":
            try:
                with Image.open(str(p)) as raw_img:
                    img = ImageOps.exif_transpose(raw_img).convert("RGB")
                bgr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
                face = _detect_largest_face(bgr)
                if face is not None:
                    img, cropped = _maybe_crop_if_page_like(img, face)
                    stage = "Stufe 1 (Porträt zugeschnitten)" if cropped else "Stufe 1 (separate Bilddatei)"
                    return _save_and_result(img, out_path, stage, f["name"])
                return _save_and_result(img, out_path, "Stufe 1 (separate Bilddatei)", f["name"])
            except Exception:
                pass

    # Fallback Stage 1b: non-sensitive image that wasn't classified as "foto" (e.g. "unklar") but has a face
    for f in scanned_files:
        if f.get("original_sensitive") or f.get("ext") not in (".jpg", ".jpeg", ".png", ".webp"):
            continue
        if f.get("doc_type") in ("arbeitszeugnis", "diplom", "zertifikat"):
            continue
        p = Path(f["path"])
        if not p.exists():
            continue
        try:
            with Image.open(str(p)) as raw_img:
                img = ImageOps.exif_transpose(raw_img).convert("RGB")
            bgr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
            face = _detect_largest_face(bgr)
            if face is not None:
                img, cropped = _maybe_crop_if_page_like(img, face)
                return _save_and_result(img, out_path, "Stufe 1 (aus Bild erkannt & zugeschnitten)" if cropped else "Stufe 1 (aus Bild erkannt)", f["name"])
        except Exception:
            continue

    # Prioritized documents: CVs first, then other non-sensitive PDFs/DOCXs
    pdf_files = [
        f for f in scanned_files
        if f.get("ext") == ".pdf" and not f.get("original_sensitive") and Path(f["path"]).exists()
    ]
    pdf_files.sort(key=lambda x: (0 if x.get("doc_type") == "cv" else 1))

    docx_files = [
        f for f in scanned_files
        if f.get("ext") == ".docx" and not f.get("original_sensitive") and Path(f["path"]).exists()
    ]
    docx_files.sort(key=lambda x: (0 if x.get("doc_type") == "cv" else 1))

    # Stage 2a: Embedded images in pages 1–2 of PDFs (handles CMYK & SMask transparency)
    for f in pdf_files:
        try:
            with pymupdf.open(f["path"]) as doc:
                for page_idx in range(min(len(doc), 2)):
                    page = doc[page_idx]
                    seen_xrefs = set()
                    for img_info in page.get_images(full=True):
                        xref = img_info[0]
                        smask = img_info[1] if len(img_info) > 1 else 0
                        if xref in seen_xrefs:
                            continue
                        seen_xrefs.add(xref)
                        try:
                            pil_img = _pixmap_to_rgb_pil(doc, xref, smask=smask)
                        except Exception:
                            continue
                        if pil_img.width < 100 or pil_img.height < 100:
                            continue
                        bgr = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
                        face = _detect_largest_face(bgr)
                        if face is not None:
                            pil_out, cropped = _maybe_crop_if_page_like(pil_img, face)
                            stage = (
                                f"Stufe 2 (aus PDF Seite {page_idx + 1} ausgeschnitten)"
                                if cropped
                                else f"Stufe 2 (eingebettetes PDF-Foto, Seite {page_idx + 1})"
                            )
                            return _save_and_result(pil_out, out_path, stage, f["name"])
        except Exception:
            continue

    # Stage 2b: Embedded images inside DOCX CV files (word/media/*)
    for f in docx_files:
        try:
            with zipfile.ZipFile(f["path"], "r") as zf:
                media = sorted(
                    n for n in zf.namelist()
                    if n.startswith("word/media/") and n.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".bmp"))
                )
                for mname in media:
                    try:
                        pil_img = ImageOps.exif_transpose(Image.open(io.BytesIO(zf.read(mname)))).convert("RGB")
                    except Exception:
                        continue
                    if pil_img.width < 100 or pil_img.height < 100:
                        continue
                    bgr = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
                    face = _detect_largest_face(bgr)
                    if face is not None:
                        pil_out, cropped = _maybe_crop_if_page_like(pil_img, face)
                        stage = "Stufe 2 (aus Word-CV ausgeschnitten)" if cropped else "Stufe 2 (eingebettetes Word-Foto)"
                        return _save_and_result(pil_out, out_path, stage, f["name"])
        except Exception:
            continue

    # Stage 3: Render page 1–2 of PDFs at 300 DPI + OpenCV portrait crop
    for f in pdf_files:
        try:
            with pymupdf.open(f["path"]) as doc:
                for page_idx in range(min(len(doc), 2)):
                    pix = doc[page_idx].get_pixmap(dpi=300)
                    pil_page = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                    bgr = cv2.cvtColor(np.array(pil_page), cv2.COLOR_RGB2BGR)
                    face = _detect_largest_face(bgr)
                    if face is not None:
                        cropped = _crop_portrait(pil_page, face)
                        return _save_and_result(
                            cropped,
                            out_path,
                            f"Stufe 3 (300-DPI-Zuschnitt aus Seite {page_idx + 1} – bitte kurz prüfen)",
                            f["name"],
                        )
        except Exception:
            continue

    return {
        "found": False,
        "stage": "Kein Kandidatenfoto gefunden",
        "path": None,
        "source": None,
        "data_url": "",
    }
