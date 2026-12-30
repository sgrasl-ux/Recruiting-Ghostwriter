import io
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List

import docx
import pymupdf as fitz
from PIL import Image, ImageOps


def _find_soffice() -> str:
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    for cand in (
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    ):
        if Path(cand).exists():
            return cand
    return ""


def _render_docx_fallback_pdf(docx_path: str, out_pdf_path: str) -> str:
    """Pure-Python fallback if MS Word COM and LibreOffice are unavailable."""
    d = docx.Document(docx_path)
    pdf = fitz.open()
    page = pdf.new_page(width=595, height=842)
    y = 56.0
    margin_x = 52.0
    max_w = 595.0 - 2 * margin_x

    for p in d.paragraphs:
        if 'w:type="page"' in p._p.xml:
            page = pdf.new_page(width=595, height=842)
            y = 56.0
        txt = p.text.replace("\t", "    ").strip()
        if not txt:
            y += 10.0
            continue
        if y > 770.0:
            page = pdf.new_page(width=595, height=842)
            y = 56.0
        is_bold = any(r.bold for r in p.runs if r.text.strip())
        fontname = "hebo" if is_bold else "helv"
        rect = fitz.Rect(margin_x, y, margin_x + max_w, 800.0)
        page.insert_textbox(rect, txt, fontsize=11.0, fontname=fontname, color=(0.08, 0.08, 0.08))
        lines = max(1, (len(txt) // 78) + 1)
        y += lines * 15.0 + 4.0

    pdf.save(out_pdf_path)
    pdf.close()
    return out_pdf_path


def convert_docx_to_pdf(docx_path: str, out_pdf_path: str) -> Dict[str, str]:
    """
    3-tier DOCX -> PDF conversion:
    1. MS Word COM (1:1 exact neXt work layout on Windows)
    2. LibreOffice headless
    3. Pure-Python PyMuPDF fallback
    """
    src = str(Path(docx_path).resolve())
    dst = str(Path(out_pdf_path).resolve())

    # Tier 1: MS Word COM
    try:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        word = None
        doc = None
        try:
            word = win32com.client.DispatchEx("Word.Application")
            word.Visible = False
            word.DisplayAlerts = 0
            try:
                word.AutomationSecurity = 3
            except Exception:
                pass
            doc = word.Documents.Open(
                FileName=src,
                ConfirmConversions=False,
                ReadOnly=True,
                AddToRecentFiles=False,
            )
            if doc is None and word.ProtectedViewWindows.Count > 0:
                doc = word.ProtectedViewWindows.Item(1).Edit()
            if doc is not None:
                doc.ExportAsFixedFormat(
                    OutputFileName=dst,
                    ExportFormat=17,
                    OpenAfterExport=False,
                    OptimizeFor=0,
                    CreateBookmarks=0,
                    DocStructureTags=True,
                    BitmapMissingFonts=True,
                    UseISO19005_1=False,
                )
                doc.Close(False)
                doc = None
        finally:
            if doc is not None:
                try:
                    doc.Close(False)
                except Exception:
                    pass
            if word is not None:
                try:
                    word.Quit(False)
                except Exception:
                    pass
            pythoncom.CoUninitialize()

        if Path(dst).exists() and Path(dst).stat().st_size > 0:
            return {"path": dst, "engine": "MS Word COM (1:1)"}
    except Exception:
        pass

    # Tier 2: LibreOffice headless
    soffice = _find_soffice()
    if soffice:
        try:
            out_dir = str(Path(dst).parent)
            subprocess.run(
                [soffice, "--headless", "--convert-to", "pdf", "--outdir", out_dir, src],
                check=True,
                timeout=60,
            )
            converted = Path(out_dir) / (Path(src).stem + ".pdf")
            if converted.exists():
                if str(converted.resolve()) != dst:
                    shutil.move(str(converted), dst)
                return {"path": dst, "engine": "LibreOffice"}
        except Exception:
            pass

    # Tier 3: Pure-Python fallback
    _render_docx_fallback_pdf(src, dst)
    return {"path": dst, "engine": "Fallback-PDF (MS Word liefert 1:1 Layout)"}


def _image_to_a4_pdf(img_path: str) -> fitz.Document:
    """Convert image scan to A4 PDF while honoring EXIF orientation."""
    with Image.open(img_path) as raw:
        im = ImageOps.exif_transpose(raw).convert("RGB")
        im.thumbnail((1754, 2480), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=82, optimize=True)
        img_bytes = buf.getvalue()
        w, h = im.size

    a4_w, a4_h = (595.0, 842.0) if h >= w else (842.0, 595.0)
    margin = 20.0
    max_w, max_h = a4_w - 2 * margin, a4_h - 2 * margin
    scale = min(max_w / w, max_h / h)
    dw, dh = w * scale, h * scale
    x0 = (a4_w - dw) / 2.0
    y0 = (a4_h - dh) / 2.0

    pdf_doc = fitz.open()
    page = pdf_doc.new_page(width=a4_w, height=a4_h)
    page.insert_image(fitz.Rect(x0, y0, x0 + dw, y0 + dh), stream=img_bytes)
    return pdf_doc


def build_customer_pdf(
    ordered_file_paths: List[str],
    output_pdf_path: str,
) -> Dict[str, Any]:
    if not ordered_file_paths:
        raise ValueError("Keine Dokumente für das Versand-PDF ausgewählt.")

    merged = fitz.open()
    temp_dir = Path(tempfile.mkdtemp(prefix="nw_pdf_"))
    included: List[str] = []
    skipped_errors: List[Dict[str, str]] = []
    engine_used = "PDF-Merge"

    try:
        for idx, fpath in enumerate(ordered_file_paths):
            p = Path(fpath)
            if not p.exists() or not p.is_file():
                skipped_errors.append({"file": p.name, "error": "Datei nicht gefunden"})
                continue
            ext = p.suffix.lower()

            try:
                if ext == ".docx":
                    tmp_pdf = temp_dir / f"doc_{idx}.pdf"
                    conv = convert_docx_to_pdf(str(p), str(tmp_pdf))
                    engine_used = conv["engine"]
                    with fitz.open(str(tmp_pdf)) as src_pdf:
                        merged.insert_pdf(src_pdf)
                    included.append(p.name)

                elif ext == ".pdf":
                    with fitz.open(str(p)) as src_pdf:
                        if src_pdf.is_encrypted and not src_pdf.authenticate(""):
                            raise RuntimeError("PDF ist passwortgeschützt")
                        merged.insert_pdf(src_pdf)
                    included.append(p.name)

                elif ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"):
                    with _image_to_a4_pdf(str(p)) as img_pdf:
                        merged.insert_pdf(img_pdf)
                    included.append(p.name)

                else:
                    skipped_errors.append({"file": p.name, "error": f"Nicht unterstütztes Format ({ext})"})
            except Exception as exc:
                skipped_errors.append({"file": p.name, "error": str(exc)})

        if len(merged) == 0:
            raise RuntimeError("Das kombinierte Versand-PDF enthält 0 Seiten.")

        merged.set_metadata({
            "title": "",
            "author": "neXt work AG",
            "subject": "",
            "keywords": "",
            "creator": "",
            "producer": "",
        })

        out = Path(output_pdf_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        merged.save(str(out), garbage=4, deflate=True, clean=True)
        page_count = len(merged)
        size_mb = round(out.stat().st_size / (1024 * 1024), 2)
        return {
            "output_path": str(out),
            "pages": page_count,
            "size_mb": size_mb,
            "included_files": included,
            "skipped_errors": skipped_errors,
            "engine": engine_used,
        }
    finally:
        merged.close()
        shutil.rmtree(temp_dir, ignore_errors=True)
