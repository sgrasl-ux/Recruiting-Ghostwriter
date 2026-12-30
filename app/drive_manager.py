import datetime
import hashlib
import re
import shutil
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

CRYPTIC_STEM_RE = re.compile(
    r"^(img|scan|foto|photo|whatsapp|doc|dokument|pxl|dsc|image|untitled|bild|neu|file|attachment|anhang)[\s_\-0-9]*$",
    re.IGNORECASE,
)


def normalize_filename_part(text: str) -> str:
    """Normalize Swiss/European names for safe file names (preserves double names with '-')."""
    s = (text or "").strip()
    repl = {
        "ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue",
        "ß": "ss", "é": "e", "è": "e", "ê": "e", "á": "a", "à": "a",
        "ç": "c", "ñ": "n", "í": "i", "ó": "o", "ú": "u", "ž": "z",
        "š": "s", "č": "c", "ř": "r", "ě": "e", "ů": "u", "ý": "y",
    }
    for k, v in repl.items():
        s = s.replace(k, v)
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^A-Za-z0-9\-]+", "-", s)
    s = re.sub(r"-{2,}", "-", s).strip("-")
    return s or "Unbekannt"


def sanitize_folder_part(text: str) -> str:
    s = re.sub(r'[<>:"/\\|?*]+', " ", (text or "").strip())
    s = re.sub(r"\s{2,}", " ", s).strip(" .")
    return s or "Kandidat"


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _name_tokens(text: str) -> List[str]:
    norm = normalize_filename_part(text).lower()
    return [tok for tok in norm.split("-") if tok and tok != "unbekannt"]


def _extract_year_from_path(src: Path, base_path: Optional[Path] = None) -> str:
    """Extract the 4-digit year from the actual year folder segment (not from arbitrary folder text)."""
    if base_path is not None:
        try:
            rel = src.resolve().relative_to(base_path.resolve())
            if rel.parts and re.fullmatch(r"20\d{2}", rel.parts[0]):
                return rel.parts[0]
        except Exception:
            pass
    for part in reversed(src.parts):
        if re.fullmatch(r"20\d{2}", part):
            return part
    return "Alt"


def search_existing_candidate_folders(
    base_path: str,
    nachname: str,
    vorname: str,
) -> List[Dict[str, Any]]:
    """
    Search all year folders (20xx) using strict token matching to avoid false positives
    (e.g. 'Eder' must NOT match 'Leder', 'Jan' must NOT match 'Benjamin').
    """
    root = Path(base_path)
    if not root.exists() or not root.is_dir():
        return []

    last_tokens = _name_tokens(nachname)
    first_tokens = _name_tokens(vorname)
    if not last_tokens:
        return []

    matches: List[Dict[str, Any]] = []
    year_dirs = sorted(
        [d for d in root.iterdir() if d.is_dir() and re.fullmatch(r"20\d{2}", d.name)],
        key=lambda d: d.name,
        reverse=True,
    )

    for ydir in year_dirs:
        for sdir in ydir.iterdir():
            if not sdir.is_dir():
                continue
            for cdir in sdir.iterdir():
                if not cdir.is_dir():
                    continue
                # Split folder name at " - " so we only match the person portion, not job title
                person_part = cdir.name.split(" - ", 1)[0]
                folder_tokens = set(_name_tokens(person_part))
                if not all(lt in folder_tokens for lt in last_tokens):
                    continue
                if first_tokens and not any(ft in folder_tokens for ft in first_tokens):
                    continue

                exact_first = bool(first_tokens and all(ft in folder_tokens for ft in first_tokens))
                files = [f.name for f in cdir.iterdir() if f.is_file()]
                matches.append({
                    "year": ydir.name,
                    "status_folder": sdir.name,
                    "folder_name": cdir.name,
                    "path": str(cdir),
                    "file_count": len(files),
                    "files": files[:25],
                    "exact_match": exact_first,
                })

    matches.sort(key=lambda m: (not m["exact_match"], -int(m["year"]), m["folder_name"].lower()))
    return matches


def prepare_candidate_folder_and_merge(
    branch: Dict[str, Any],
    nachname: str,
    vorname: str,
    berufstitel: str,
    scanned_files: List[Dict[str, Any]],
    merge_source_path: Optional[str] = None,
    custom_docx_filename: str = "",
) -> Dict[str, Any]:
    base = Path(branch["base_path"])
    current_year = str(datetime.date.today().year)
    avail_name = branch.get("status_available") or "01_Verfügbar"

    folder_name = f"{sanitize_folder_part(nachname)} {sanitize_folder_part(vorname)} - {sanitize_folder_part(berufstitel)}"
    target_dir = base / current_year / avail_name / folder_name
    target_dir.mkdir(parents=True, exist_ok=True)

    existing_hashes: Dict[str, str] = {}
    for ef in target_dir.iterdir():
        if ef.is_file():
            try:
                existing_hashes[_file_sha256(ef)] = ef.name
            except Exception:
                pass

    merged_files: List[str] = []
    archived_cvs: List[str] = []
    skipped_old_dossiers: List[str] = []
    filed_new: List[Dict[str, str]] = []
    skipped_duplicates: List[str] = []

    n_clean = normalize_filename_part(nachname)
    # Preserve double first names (e.g. "Hans Peter" -> "Hans-Peter")
    v_clean = normalize_filename_part(vorname)

    if merge_source_path:
        src = Path(merge_source_path)
        if src.exists() and src.is_dir() and src.resolve() != target_dir.resolve():
            old_year = _extract_year_from_path(src, base)
            for item in sorted(src.iterdir()):
                if not item.is_file():
                    continue
                if item.name.startswith("~$"):
                    continue
                # Skip old compiled customer PDFs so they don't pollute the new folder
                if re.match(r"^Dossier_.*\.pdf$", item.name, flags=re.IGNORECASE):
                    skipped_old_dossiers.append(item.name)
                    continue
                try:
                    h = _file_sha256(item)
                except Exception:
                    continue
                if h in existing_hashes:
                    skipped_duplicates.append(item.name)
                    continue

                dest_name = item.name
                if re.match(r"^CV_.*\.(docx|pdf)$", item.name, flags=re.IGNORECASE):
                    if not item.name.lower().startswith("cv_original_"):
                        dest_name = f"Archiv_{item.stem}_{old_year}{item.suffix}"
                        archived_cvs.append(dest_name)

                dest_path = _unique_dest(target_dir / dest_name)
                shutil.copy2(str(item), str(dest_path))
                existing_hashes[h] = dest_path.name
                merged_files.append(dest_path.name)

    counters: Dict[str, int] = {}
    for f in scanned_files:
        src_path = Path(f["path"])
        if not src_path.exists() or not src_path.is_file():
            continue
        try:
            h = _file_sha256(src_path)
        except Exception:
            continue
        if h in existing_hashes:
            skipped_duplicates.append(src_path.name)
            continue

        prefix = f.get("suggested_prefix") or "Unterlage"
        is_cryptic = bool(CRYPTIC_STEM_RE.match(src_path.stem.strip()))
        is_sensitive = bool(f.get("original_sensitive") or f.get("sensitive"))
        if is_cryptic or is_sensitive:
            counters[prefix] = counters.get(prefix, 0) + 1
            suffix_num = f"_{counters[prefix]}" if counters[prefix] > 1 else ""
            dest_name = f"{prefix}_{n_clean}_{v_clean}{suffix_num}{src_path.suffix.lower()}"
        else:
            dest_name = src_path.name

        dest_path = _unique_dest(target_dir / dest_name)
        shutil.copy2(str(src_path), str(dest_path))
        existing_hashes[h] = dest_path.name
        filed_new.append({"original": src_path.name, "saved_as": dest_path.name, "path": str(dest_path)})

    b_clean = normalize_filename_part((berufstitel or "Fachkraft")[:40])
    raw_custom = (custom_docx_filename or "").strip()
    if raw_custom:
        safe_stem = re.sub(r'[\\/:*?"<>|]+', "_", Path(raw_custom).stem).strip(" ._")
        cv_filename = f"{safe_stem or f'CV_{n_clean}_{v_clean}'}.docx"
    else:
        pattern = (branch.get("docx_filename_pattern") or "CV_{NACHNAME}_{VORNAME}.docx").strip()
        cv_filename = (
            pattern.replace("{NACHNAME}", n_clean)
            .replace("{VORNAME}", v_clean)
            .replace("{BERUF}", b_clean)
        )
        cv_filename = re.sub(r'[\\/:*?"<>|]+', "_", cv_filename)
        if not cv_filename.lower().endswith(".docx"):
            cv_filename += ".docx"
    cv_path = target_dir / cv_filename

    return {
        "target_dir": str(target_dir),
        "cv_filename": cv_filename,
        "cv_path": str(cv_path),
        "merged_from": merge_source_path or "",
        "merged_files": merged_files,
        "archived_cvs": archived_cvs,
        "skipped_old_dossiers": skipped_old_dossiers,
        "filed_new": filed_new,
        "skipped_duplicates": skipped_duplicates,
    }


def _unique_dest(path: Path) -> Path:
    if not path.exists():
        return path
    idx = 2
    while True:
        cand = path.with_name(f"{path.stem}_{idx}{path.suffix}")
        if not cand.exists():
            return cand
        idx += 1
