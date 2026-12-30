import base64
import io
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import fitz
import numpy as np
from PIL import Image, ImageOps


def _detect_largest_face(img_bgr: np.ndarray) -> Optional[Tuple[int, int, int, int]]:
    if img_bgr is None or img_bgr.size == 0:
        return None
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
    cascade = cv2.CascadeClassifier(cascade_path)
    faces = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(40, 40))
    if len(faces) == 0:
        return None
    faces_sorted = sorted(faces, key=lambda f: int(f[2]) * int(f[3]), reverse=True)
    x, y, w, h = [int(v) for v in faces_sorted[0]]
    return (x, y, w, h)


def _pil_to_data_url(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=88)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def extract_candidate_photo(
    scanned_files: List[Dict],
    temp_dir: Path,
) -> Dict[str, Optional[str]]:
    """
    3-Stufen-Foto-Logik:
    Stufe 1: Separate Porträt-Bilddatei (EXIF-korrigiert, nicht sensibel)
    Stufe 2: Eingebettetes PDF-Bild auf Seite 1–2 des CV (>=120x120 px) mit OpenCV-Gesichtserkennung
    Stufe 3: Seite 1 des CV mit 300 DPI rendern + OpenCV Gesichtszuschnitt (+0.45*w, +0.55*h, +0.95*h)
    """
    temp_dir.mkdir(parents=True, exist_ok=True)
    out_path = temp_dir / "candidate_photo.jpg"

    # Stage 1: Separate portrait photo file
    for f in scanned_files:
        if f.get("doc_type") == "foto" and Path(f["path"]).exists():
            try:
                with Image.open(f["path"]) as raw_img:
                    img = ImageOps.exif_transpose(raw_img).convert("RGB")
                img.save(str(out_path), format="JPEG", quality=92)
                return {
                    "found": True,
                    "stage": "Stufe 1 (separate Bilddatei)",
                    "path": str(out_path),
                    "source": f["name"],
                    "data_url": _pil_to_data_url(img),
                }
            except Exception:
                pass

    # Candidate PDFs prioritized: CVs first, then other non-sensitive PDFs
    pdf_files = [
        f for f in scanned_files
        if f.get("ext") == ".pdf" and not f.get("original_sensitive") and Path(f["path"]).exists()
    ]
    pdf_files.sort(key=lambda x: (0 if x.get("doc_type") == "cv" else 1))

    # Stage 2: Embedded images in pages 1–2 of PDF with OpenCV face detection
    for f in pdf_files:
        try:
            with fitz.open(f["path"]) as doc:
                for page_idx in range(min(len(doc), 2)):
                    page = doc[page_idx]
                    for img_info in page.get_images(full=True):
                        xref = img_info[0]
                        base_img = doc.extract_image(xref)
                        w = base_img.get("width", 0)
                        h = base_img.get("height", 0)
                        if w < 120 or h < 120:
                            continue
                        pil_img = Image.open(io.BytesIO(base_img["image"])).convert("RGB")
                        bgr = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
                        if _detect_largest_face(bgr) is not None:
                            pil_img.save(str(out_path), format="JPEG", quality=92)
                            return {
                                "found": True,
                                "stage": f"Stufe 2 (eingebettetes PDF-Bild, Seite {page_idx + 1})",
                                "path": str(out_path),
                                "source": f["name"],
                                "data_url": _pil_to_data_url(pil_img),
                            }
        except Exception:
            continue

    # Stage 3: Render page 1 at 300 DPI + OpenCV portrait crop
    for f in pdf_files:
        try:
            with fitz.open(f["path"]) as doc:
                if len(doc) == 0:
                    continue
                pix = doc[0].get_pixmap(dpi=300)
                pil_page = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
                bgr = cv2.cvtColor(np.array(pil_page), cv2.COLOR_RGB2BGR)
                face = _detect_largest_face(bgr)
                if face is not None:
                    x, y, w, h = face
                    pw, ph = pil_page.size
                    left = max(0, int(x - 0.45 * w))
                    right = min(pw, int(x + w + 0.45 * w))
                    top = max(0, int(y - 0.55 * h))
                    bottom = min(ph, int(y + h + 0.95 * h))
                    cropped = pil_page.crop((left, top, right, bottom))
                    cropped.save(str(out_path), format="JPEG", quality=92)
                    return {
                        "found": True,
                        "stage": "Stufe 3 (300-DPI-Zuschnitt aus Seite 1 – bitte kurz prüfen)",
                        "path": str(out_path),
                        "source": f["name"],
                        "data_url": _pil_to_data_url(cropped),
                    }
        except Exception:
            continue

    return {
        "found": False,
        "stage": "Kein Kandidatenfoto gefunden",
        "path": None,
        "source": None,
        "data_url": "",
    }
