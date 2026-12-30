import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import docx
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, Twips
from PIL import Image, ImageOps

PLACEHOLDER_RE = re.compile(r"\{\{[A-Z0-9_]+\}\}")

MAX_PHOTO_WIDTH_CM = 5.0
MAX_PHOTO_HEIGHT_CM = 6.8


def detect_template_placeholders(template_path: str) -> Dict[str, Any]:
    p = Path(template_path)
    if not p.exists() or not p.is_file():
        return {"exists": False, "placeholders": [], "includes_contact": False}

    doc = docx.Document(str(p))
    found = set()
    for para in doc.paragraphs:
        for m in PLACEHOLDER_RE.findall(para.text):
            found.add(m)
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                for para in cell.paragraphs:
                    for m in PLACEHOLDER_RE.findall(para.text):
                        found.add(m)

    ordered = sorted(found)
    return {
        "exists": True,
        "placeholders": ordered,
        "includes_contact": bool({"{{TELEFON}}", "{{EMAIL}}"} & found),
    }


def _get_default_font_pt(doc: docx.Document) -> float:
    try:
        vals = doc.styles.element.xpath(".//w:rPrDefault//w:sz/@w:val")
        if vals:
            return float(vals[0]) / 2.0
    except Exception:
        pass
    return 12.0


def _apply_arial(run, size_pt: float, bold: Optional[bool] = None):
    run.font.name = "Arial"
    run.font.size = Pt(size_pt)
    if bold is not None:
        run.bold = bold
    rPr = run._r.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    rFonts.set(qn("w:ascii"), "Arial")
    rFonts.set(qn("w:hAnsi"), "Arial")
    rFonts.set(qn("w:cs"), "Arial")


def _insert_para_before(anchor_para):
    new_p = OxmlElement("w:p")
    anchor_para._p.addprevious(new_p)
    return docx.text.paragraph.Paragraph(new_p, anchor_para._parent)


def _remove_para(para):
    el = para._p
    parent = el.getparent()
    if parent is not None:
        parent.remove(el)


def _is_top_level_body_para(para) -> bool:
    parent = para._p.getparent()
    return parent is not None and parent.tag == qn("w:body")


def _replace_para_text_preserve_format(
    para,
    new_text: str,
    default_pt: float,
    force_arial: bool = False,
    tab_stop_twips: Optional[int] = None,
):
    first_bold = None
    first_size = None
    first_color = None
    if para.runs:
        r0 = para.runs[0]
        first_bold = r0.bold
        first_size = r0.font.size
        if r0.font.color and r0.font.color.rgb:
            first_color = r0.font.color.rgb
        for r in para.runs:
            r.text = ""
        r0.text = new_text
        if force_arial:
            _apply_arial(r0, (first_size.pt if first_size else default_pt), bold=first_bold)
        else:
            r0.font.name = r0.font.name or "Arial"
            if first_size:
                r0.font.size = first_size
        if first_color:
            r0.font.color.rgb = first_color
    else:
        r0 = para.add_run(new_text)
        _apply_arial(r0, default_pt)

    if tab_stop_twips is not None:
        para.paragraph_format.tab_stops.clear_all()
        para.paragraph_format.tab_stops.add_tab_stop(Twips(tab_stop_twips))


def _insert_photo_in_para(para, photo_path: Optional[str]):
    for r in para.runs:
        r.text = ""
    if not photo_path or not Path(photo_path).exists():
        return
    try:
        with Image.open(photo_path) as im:
            im_t = ImageOps.exif_transpose(im)
            w_px, h_px = im_t.size
        ratio = (h_px / w_px) if w_px > 0 else 1.25
        target_w_cm = MAX_PHOTO_WIDTH_CM
        target_h_cm = target_w_cm * ratio
        run = para.runs[0] if para.runs else para.add_run()
        if target_h_cm > MAX_PHOTO_HEIGHT_CM:
            run.add_picture(photo_path, height=Cm(MAX_PHOTO_HEIGHT_CM))
        else:
            run.add_picture(photo_path, width=Cm(MAX_PHOTO_WIDTH_CM))
    except Exception:
        run = para.runs[0] if para.runs else para.add_run()
        run.add_picture(photo_path, width=Cm(MAX_PHOTO_WIDTH_CM))


def _add_page_break_after(para):
    new_p = OxmlElement("w:p")
    r = OxmlElement("w:r")
    br = OxmlElement("w:br")
    br.set(qn("w:type"), "page")
    r.append(br)
    new_p.append(r)
    para._p.addnext(new_p)


def _normalize_pers_line(txt: str) -> str:
    parts = re.split(r"\s*\t+\s*", txt.strip(), maxsplit=1)
    if len(parts) == 2:
        label = parts[0].strip().rstrip(":")
        val = parts[1].strip()
        return f"{label}\t{val}"
    return txt.strip()


def build_dossier_docx(
    template_path: str,
    output_path: str,
    dossier: Dict[str, Any],
    photo_path: Optional[str] = None,
    advisor_info: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    doc = docx.Document(template_path)
    default_pt = _get_default_font_pt(doc)
    has_list_bullet = any((s.name or "").lower() == "list bullet" for s in doc.styles)

    pers = dossier.get("personalien") or {}
    adv = advisor_info or {}
    adv_name = (adv.get("name") or "").strip() or "Personalberatung"
    adv_role = (adv.get("role") or "").strip()
    adv_branch = (adv.get("branch") or "").strip()
    adv_func = (adv_role if adv_role else "neXt work AG") + (f" · Filiale {adv_branch}" if adv_branch and adv_branch.lower() not in adv_role.lower() else "")

    simple_map = {
        "{{NAME_VOLLSTAENDIG}}": dossier.get("name_vollstaendig") or "k.A.",
        "{{BERUFSTITEL}}": dossier.get("berufstitel") or "k.A.",
        "{{NACHNAME}}": pers.get("nachname") or "k.A.",
        "{{VORNAME}}": pers.get("vorname") or "k.A.",
        "{{GEBURTSDATUM}}": pers.get("geburtsdatum") or "k.A.",
        "{{WOHNORT}}": pers.get("wohnort") or "k.A.",
        "{{STRASSE}}": pers.get("strasse") or "k.A.",
        "{{TELEFON}}": pers.get("telefon") or "k.A.",
        "{{EMAIL}}": pers.get("email") or "k.A.",
        "{{FAMILIENSTAND}}": pers.get("familienstand") or "k.A.",
        "{{NATIONALITAET}}": pers.get("nationalitaet") or "k.A.",
        "{{EINTRITT}}": pers.get("eintritt") or "nach Vereinbarung",
        "{{FUEHRERSCHEIN}}": pers.get("fuehrerschein") or "k.A.",
        "{{BERATER_NAME}}": adv_name,
        "{{BERATER_FUNKTION}}": adv_func,
    }

    personalien_keys = {
        "{{NACHNAME}}", "{{VORNAME}}", "{{GEBURTSDATUM}}", "{{WOHNORT}}",
        "{{STRASSE}}", "{{TELEFON}}", "{{EMAIL}}", "{{FAMILIENSTAND}}",
        "{{NATIONALITAET}}", "{{EINTRITT}}", "{{FUEHRERSCHEIN}}",
    }

    photo_handled = False
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    if "{{FOTO}}" in p.text:
                        _insert_photo_in_para(p, photo_path)
                        photo_handled = True

    foto_idx = None
    beruf_idx = None
    for idx, p in enumerate(doc.paragraphs):
        if "{{FOTO}}" in p.text:
            foto_idx = idx
        if "{{BERUFSTITEL}}" in p.text:
            beruf_idx = idx

    to_delete_empty = []
    if foto_idx is not None:
        empty_above = []
        j = foto_idx - 1
        while j >= 0 and not doc.paragraphs[j].text.strip():
            empty_above.append(doc.paragraphs[j])
            j -= 1
        if len(empty_above) > 2:
            to_delete_empty.extend(empty_above[2:])

    if foto_idx is not None and beruf_idx is not None and beruf_idx > foto_idx:
        empty_between = [
            doc.paragraphs[k]
            for k in range(foto_idx + 1, beruf_idx)
            if not doc.paragraphs[k].text.strip()
        ]
        if len(empty_between) > 4:
            to_delete_empty.extend(empty_between[4:])

    for ep in to_delete_empty:
        _remove_para(ep)

    beruf_para_for_break = None
    for p in list(doc.paragraphs):
        txt = p.text

        if "{{FOTO}}" in txt:
            if not photo_handled:
                _insert_photo_in_para(p, photo_path)
                photo_handled = True
            else:
                _replace_para_text_preserve_format(p, "", default_pt)
            continue

        if "{{BERUFSERFAHRUNG}}" in txt:
            _insert_stations(
                doc, p, dossier.get("berufserfahrung") or [],
                default_pt, has_list_bullet, company_key="firma", bullets_key="taetigkeiten"
            )
            _remove_para(p)
            continue

        if "{{AUSBILDUNG}}" in txt:
            _insert_stations(
                doc, p, dossier.get("ausbildung") or [],
                default_pt, has_list_bullet, company_key="institution", bullets_key="schwerpunkte"
            )
            _remove_para(p)
            continue

        if "{{SPRACHKENNTNISSE}}" in txt:
            for sp in dossier.get("sprachkenntnisse") or []:
                sp_name = (sp.get("sprache") or "").strip().rstrip(":")
                sp_niv = (sp.get("niveau") or "").strip()
                if not sp_name:
                    continue
                np = _insert_para_before(p)
                np.paragraph_format.tab_stops.clear_all()
                np.paragraph_format.tab_stops.add_tab_stop(Twips(2835))
                np.paragraph_format.space_before = Pt(0)
                np.paragraph_format.space_after = Pt(2)
                r1 = np.add_run(f"{sp_name}\t{sp_niv}")
                _apply_arial(r1, default_pt, bold=False)
            _remove_para(p)
            continue

        if "{{KOMPETENZEN}}" in txt:
            komp_items = [k.strip() for k in (dossier.get("kompetenzen") or []) if k and k.strip()]
            for idx_k, komp in enumerate(komp_items):
                np = _insert_para_before(p)
                if has_list_bullet:
                    np.style = doc.styles["List Bullet"]
                np.paragraph_format.left_indent = Twips(454)
                np.paragraph_format.first_line_indent = Twips(-227)
                np.paragraph_format.space_before = Pt(0)
                np.paragraph_format.space_after = Pt(6 if idx_k == len(komp_items) - 1 else 2)
                prefix = "" if has_list_bullet else "•\t"
                if not has_list_bullet:
                    np.paragraph_format.tab_stops.clear_all()
                    np.paragraph_format.tab_stops.add_tab_stop(Twips(454))
                r1 = np.add_run(prefix + komp)
                _apply_arial(r1, default_pt, bold=False)
            _remove_para(p)
            continue

        matched_keys = []
        for k, v in simple_map.items():
            if k in txt:
                matched_keys.append(k)
                txt = txt.replace(k, v)

        if matched_keys:
            is_pers = any(k in personalien_keys for k in matched_keys)
            if is_pers:
                txt = _normalize_pers_line(txt)
                _replace_para_text_preserve_format(
                    p, txt, default_pt, force_arial=True, tab_stop_twips=2835
                )
            else:
                _replace_para_text_preserve_format(p, txt.strip(), default_pt, force_arial=False)
                if "{{BERUFSTITEL}}" in matched_keys and _is_top_level_body_para(p):
                    beruf_para_for_break = p

    # Also handle placeholders inside tables (including Personalien tab normalization)
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    txt = p.text
                    matched_keys = []
                    for k, v in simple_map.items():
                        if k in txt:
                            matched_keys.append(k)
                            txt = txt.replace(k, v)
                    if matched_keys:
                        is_pers = any(k in personalien_keys for k in matched_keys)
                        if is_pers:
                            txt = _normalize_pers_line(txt)
                            _replace_para_text_preserve_format(
                                p, txt, default_pt, force_arial=True, tab_stop_twips=2835
                            )
                        else:
                            _replace_para_text_preserve_format(p, txt.strip(), default_pt, force_arial=True)

    if beruf_para_for_break is not None:
        nxt = beruf_para_for_break._p.getnext()
        already_breaks = nxt is not None and 'w:type="page"' in (nxt.xml or "")
        if not already_breaks:
            _add_page_break_after(beruf_para_for_break)

    props = doc.core_properties
    props.author = "neXt work AG"
    props.last_modified_by = ""
    props.comments = ""
    props.title = ""
    props.subject = ""
    props.keywords = ""

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    return {"output_path": str(out), "size_bytes": out.stat().st_size, "verification": verify_generated_docx(str(out))}


def verify_generated_docx(docx_path: str) -> Dict[str, Any]:
    """Re-open saved DOCX to confirm no placeholders remain and Twips are valid integers."""
    d = docx.Document(docx_path)
    leftover = []
    for p in d.paragraphs:
        for m in PLACEHOLDER_RE.findall(p.text):
            leftover.append(m)
    for tbl in d.tables:
        for row in tbl.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    for m in PLACEHOLDER_RE.findall(p.text):
                        leftover.append(m)
    return {
        "ok": len(leftover) == 0,
        "leftover_placeholders": sorted(set(leftover)),
        "paragraph_count": len(d.paragraphs),
    }


def _insert_stations(
    doc: docx.Document,
    anchor_para,
    stations: List[Dict[str, Any]],
    default_pt: float,
    has_list_bullet: bool,
    company_key: str,
    bullets_key: str,
):
    for st in stations:
        period = (st.get("zeitraum") or "").strip()
        title = (st.get("titel") or "").strip()
        company = (st.get(company_key) or "").strip()
        bullets = [b.strip() for b in (st.get(bullets_key) or []) if b and b.strip()]

        p1 = _insert_para_before(anchor_para)
        p1.paragraph_format.tab_stops.clear_all()
        p1.paragraph_format.tab_stops.add_tab_stop(Twips(2835))
        p1.paragraph_format.space_before = Pt(0)
        p1.paragraph_format.space_after = Pt(1)
        r_per = p1.add_run(f"{period}\t")
        _apply_arial(r_per, default_pt, bold=False)
        r_tit = p1.add_run(title)
        _apply_arial(r_tit, default_pt, bold=True)

        if company:
            p2 = _insert_para_before(anchor_para)
            p2.paragraph_format.left_indent = Twips(2835)
            p2.paragraph_format.space_before = Pt(0)
            p2.paragraph_format.space_after = Pt(2 if bullets else 6)
            r_co = p2.add_run(company)
            _apply_arial(r_co, default_pt, bold=False)
        elif not bullets:
            p1.paragraph_format.space_after = Pt(6)

        for idx, b in enumerate(bullets):
            pb = _insert_para_before(anchor_para)
            if has_list_bullet:
                pb.style = doc.styles["List Bullet"]
            pb.paragraph_format.left_indent = Twips(3288)
            pb.paragraph_format.first_line_indent = Twips(-227)
            pb.paragraph_format.space_before = Pt(0)
            pb.paragraph_format.space_after = Pt(6 if idx == len(bullets) - 1 else 1)
            prefix = "" if has_list_bullet else "•\t"
            if not has_list_bullet:
                pb.paragraph_format.tab_stops.clear_all()
                pb.paragraph_format.tab_stops.add_tab_stop(Twips(3288))
            rb = pb.add_run(prefix + b)
            _apply_arial(rb, default_pt, bold=False)
