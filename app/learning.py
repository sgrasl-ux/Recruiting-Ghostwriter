import datetime
import difflib
import json
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List

import docx

from app.config import (
    get_shared_paths,
    is_dir_writable,
    load_global_rules,
    load_personal_rules,
    save_global_rules,
    save_personal_rules,
)

RE_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
RE_PHONE = re.compile(r"(?:\+41|0041|0)\s*\d{2}[\s.-]?\d{3}[\s.-]?\d{2}[\s.-]?\d{2}")
RE_DATE = re.compile(r"\b\d{1,2}\.\d{1,2}\.\d{2,4}\b")
RE_AHV = re.compile(r"\b756[\s.\-]?\d{4}[\s.\-]?\d{4}[\s.\-]?\d{2}\b")
RE_IBAN = re.compile(r"\b(?:CH|LI)\d{2}", re.IGNORECASE)
RE_ZIP = re.compile(r"\b\d{4}\b")
RE_STREET = re.compile(r"\b[A-ZÄÖÜa-zäöü]{3,}(?:strasse|str\.|weg|gasse|platz|allee)\s*\d+[a-zA-Z]?\b", re.IGNORECASE)


def _extract_docx_lines(docx_path: str) -> List[str]:
    doc = docx.Document(docx_path)
    return [p.text.strip() for p in doc.paragraphs if p.text.strip()]


def _contains_pii(text: str, candidate_tokens: List[str]) -> bool:
    if not text:
        return True
    if any(r.search(text) for r in (RE_EMAIL, RE_PHONE, RE_DATE, RE_AHV, RE_IBAN, RE_ZIP, RE_STREET)):
        return True
    tl = text.lower()
    for tok in candidate_tokens:
        if len(tok) >= 3 and re.search(rf"\b{re.escape(tok.lower())}\b", tl):
            return True
    return False


def analyze_word_edits(
    original_lines: List[str],
    edited_docx_path: str,
    candidate_name: str = "",
) -> List[Dict[str, Any]]:
    if not Path(edited_docx_path).exists():
        return []

    edited_lines = _extract_docx_lines(edited_docx_path)
    if original_lines == edited_lines:
        return []

    cand_tokens = [t for t in re.split(r"[\s\-]+", candidate_name or "") if len(t) >= 3]
    suggestions: List[Dict[str, Any]] = []
    seen = set()

    pers_prefixes = (
        "name\t", "vorname\t", "geburtsdatum\t", "wohnort\t", "strasse\t",
        "telefon\t", "e-mail\t", "familienstand\t", "nationalität\t",
        "eintritt\t", "führerschein\t",
    )

    sm = difflib.SequenceMatcher(None, original_lines, edited_lines)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        # Conservative matching: only analyze 1:1 equal-length replace blocks so
        # inserting/deleting a bullet doesn't produce mismatched junk diffs!
        if tag != "replace" or (i2 - i1) != (j2 - j1):
            continue
        for old_line, new_line in zip(original_lines[i1:i2], edited_lines[j1:j2]):
            ol = old_line.lstrip("•- ").lstrip("\t").strip()
            nl = new_line.lstrip("•- ").lstrip("\t").strip()
            if ol.lower().startswith(pers_prefixes) or nl.lower().startswith(pers_prefixes):
                continue
            old_words = ol.split()
            new_words = nl.split()
            wsm = difflib.SequenceMatcher(None, old_words, new_words)
            for wtag, wi1, wi2, wj1, wj2 in wsm.get_opcodes():
                if wtag == "replace" and (wi2 - wi1) <= 3 and (wj2 - wj1) <= 3:
                    old_frag = " ".join(old_words[wi1:wi2]).strip(" ,.;:")
                    new_frag = " ".join(new_words[wj1:wj2]).strip(" ,.;:")
                    if (
                        len(old_frag) >= 3
                        and len(new_frag) >= 3
                        and old_frag.lower() != new_frag.lower()
                        and not _contains_pii(old_frag, cand_tokens)
                        and not _contains_pii(new_frag, cand_tokens)
                    ):
                        key = ("rep", old_frag.lower(), new_frag.lower())
                        if key not in seen:
                            seen.add(key)
                            suggestions.append({
                                "kind": "replacement",
                                "from": old_frag,
                                "to": new_frag,
                                "label": f"Begriff ersetzen: «{old_frag}» → «{new_frag}»",
                            })
                elif wtag == "delete" and (wi2 - wi1) == 1:
                    removed = old_words[wi1].strip(" ,.;:")
                    if len(removed) >= 5 and removed[0].islower() and not _contains_pii(removed, cand_tokens):
                        key = ("ban", removed.lower())
                        if key not in seen:
                            seen.add(key)
                            suggestions.append({
                                "kind": "banned_word",
                                "word": removed,
                                "label": f"Wort künftig vermeiden: «{removed}»",
                            })

    return suggestions[:6]


def save_rule_to_personal_style(rule: Dict[str, Any]) -> Dict[str, Any]:
    personal = load_personal_rules()
    kind = rule.get("kind")
    if kind == "replacement":
        entry = {"from": rule["from"], "to": rule["to"]}
        if entry not in personal["replacements"]:
            personal["replacements"].append(entry)
    elif kind == "banned_word":
        w = rule["word"].strip()
        if w and w not in personal["banned_words"]:
            personal["banned_words"].append(w)
    elif kind == "style_rule":
        s = (rule.get("text") or "").strip()
        if s and s not in personal["style_rules"]:
            personal["style_rules"].append(s)
    save_personal_rules(personal)
    return personal


def delete_personal_rule(kind: str, index: int) -> Dict[str, Any]:
    personal = load_personal_rules()
    arr = personal.get(kind)
    if isinstance(arr, list) and 0 <= index < len(arr):
        arr.pop(index)
        save_personal_rules(personal)
    return personal


def propose_rule_globally(cfg: Dict[str, Any], rule: Dict[str, Any], branch_name: str) -> Dict[str, Any]:
    paths = get_shared_paths(cfg)
    prop_dir = paths["proposals"]
    prop_dir.mkdir(parents=True, exist_ok=True)
    pid = uuid.uuid4().hex[:8]
    ts = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    payload = {
        "id": pid,
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "branch": branch_name,
        "rule": rule,
    }
    out = prop_dir / f"vorschlag_{ts}_{pid}.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "path": str(out), "id": pid}


def list_global_proposals(cfg: Dict[str, Any]) -> Dict[str, Any]:
    paths = get_shared_paths(cfg)
    can_admin = is_dir_writable(paths["global"]) or (
        not paths["global"].exists() and paths["root"].exists() and is_dir_writable(paths["root"])
    )
    proposals = []
    if paths["proposals"].exists():
        for f in sorted(paths["proposals"].glob("vorschlag_*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                data["_file"] = f.name
                proposals.append(data)
            except Exception:
                pass
    return {"can_admin": can_admin, "proposals": proposals}


def decide_global_proposal(cfg: Dict[str, Any], filename: str, approve: bool) -> Dict[str, Any]:
    paths = get_shared_paths(cfg)
    pfile = paths["proposals"] / filename
    if not pfile.exists():
        return {"ok": False, "error": "Vorschlag nicht mehr vorhanden."}

    data = json.loads(pfile.read_text(encoding="utf-8"))
    if approve:
        g_rules = load_global_rules(cfg)
        r = data.get("rule") or {}
        kind = r.get("kind")
        if kind == "replacement":
            entry = {"from": r["from"], "to": r["to"]}
            if entry not in g_rules["replacements"]:
                g_rules["replacements"].append(entry)
        elif kind == "banned_word":
            w = r["word"].strip()
            if w and w not in g_rules["banned_words"]:
                g_rules["banned_words"].append(w)
        elif kind == "style_rule":
            s = (r.get("text") or "").strip()
            if s and s not in g_rules["style_rules"]:
                g_rules["style_rules"].append(s)
        save_global_rules(cfg, g_rules)

    pfile.unlink(missing_ok=True)
    return {"ok": True, "approved": approve}
