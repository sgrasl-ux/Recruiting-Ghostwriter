import json
import os
import re
import string
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import keyring
except Exception:
    keyring = None

from app import APP_VERSION

KEYRING_SERVICE = "neXtWork.RecruitingGhostwriter"
DEFAULT_CRM_BASE_URL = "https://crm.nextwork.ch"
DEFAULT_IAP_CLIENT_ID = "624391876858-r3s0gbleiivu0r79hv8f5tlk7o7kqjsr.apps.googleusercontent.com"

# Hard Datenschutz-Lock: ausschliesslich Vertex AI Europe West / EU (CH/EEA)
ALLOWED_REGIONS: List[Dict[str, str]] = [
    {"id": "eu", "label": "eu · Europa Multi-Region (EU)", "short": "EU Multi-Region", "country": "EU"},
    {"id": "europe-west6", "label": "europe-west6 · Zürich (CH)", "short": "Zürich (CH)", "country": "CH"},
    {"id": "europe-west3", "label": "europe-west3 · Frankfurt (DE)", "short": "Frankfurt (EU)", "country": "EU"},
    {"id": "europe-west4", "label": "europe-west4 · Niederlande (NL)", "short": "Niederlande (EU)", "country": "EU"},
    {"id": "europe-west1", "label": "europe-west1 · Belgien (BE)", "short": "Belgien (EU)", "country": "EU"},
    {"id": "europe-west9", "label": "europe-west9 · Paris (FR)", "short": "Paris (EU)", "country": "EU"},
]

ALLOWED_REGION_IDS = {r["id"] for r in ALLOWED_REGIONS}

VERTEX_MODEL_CATALOG: List[Dict[str, Any]] = [
    {
        "id": "gemini-4-hydrogen",
        "name": "Gemini 4 Hydrogen",
        "tier": "Empfohlen · Präzision",
        "recommended": True,
        "summary": "Höchste Fakten- & Reasoning-Qualität (auch im neXt CRM aktiv). Ideal für mehrseitige, widersprüchliche Bewerbungsdossiers, Zeugnis-Abgleich und den Berater-Check.",
        "best_for": "Komplexe Dossiers & Zeugnis-Abgleich",
        "speed": "Mittel",
        "cost": "Mittel–Hoch",
    },
    {
        "id": "gemini-4-argon",
        "name": "Gemini 4 Argon",
        "tier": "Schnell · Effizient",
        "recommended": True,
        "summary": "Auf Geschwindigkeit, Effizienz und hohe Zuverlässigkeit optimiert. Ideal für klare Standard-Lebensläufe über die EU Multi-Region.",
        "best_for": "Schnelle Standard-Dossiers & hohes Volumen",
        "speed": "Sehr schnell",
        "cost": "Günstig",
    },
    {
        "id": "gemini-4-neon",
        "name": "Gemini 4 Neon",
        "tier": "Ausgewogen",
        "recommended": False,
        "summary": "Starke Balance aus Strukturtreue, Tempo und Kosten. Gute Wahl für den Arbeitsalltag bei regulären Bewerbungsunterlagen ohne extreme Komplexität.",
        "best_for": "Tägliche Standard-Dossiers",
        "speed": "Schnell",
        "cost": "Mittel",
    },
    {
        "id": "gemini-4-carbon",
        "name": "Gemini 4 Carbon",
        "tier": "Maximale Tiefe",
        "recommended": False,
        "summary": "Für besonders schwierige Spezialprofile, sehr lange Werdegänge und heikle Widerspruchsprüfungen, sofern im Projekt/Endpoint freigeschaltet.",
        "best_for": "Spezialfälle & Tiefenanalyse",
        "speed": "Langsamer",
        "cost": "Hoch",
    },
]

ALLOWED_MODEL_IDS = {m["id"] for m in VERTEX_MODEL_CATALOG}
ALLOWED_AUTH_MODES = {"crm_proxy", "api_key", "service_account"}

DEFAULT_GLOBAL_RULES: Dict[str, Any] = {
    "version": 2,
    "banned_words": [
        "eigenverantwortlich",
        "massgeblich",
        "strikt",
        "erfolgreich",
        "umfassend",
        "hochkomplex",
        "fundiert",
        "versiert",
        "selbstständig",
        "selbständig",
        "hervorragend",
        "ausgezeichnet",
        "innovativ",
        "dynamisch",
        "proaktiv",
        "leidenschaftlich",
        "zielstrebig",
        "flexibel",
        "belastbar",
        "teamfähig",
    ],
    "replacements": [],
    "style_rules": [
        "Immer Schweizer Rechtschreibung (ss statt ß).",
        "Nur 100 % belegbare Fakten aus den Dokumenten übernehmen – nichts hinzudichten.",
        "Keine Marketing-Floskeln oder bewertende Adjektive.",
        "Kurze, nüchterne Stichpunkte (3 bis 7 Wörter, ein Fakt pro Bulletpoint).",
    ],
}


def get_app_data_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    path = Path(base) / "neXt work" / "RecruitingGhostwriter"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_config_path() -> Path:
    return get_app_data_dir() / "config.json"


def get_personal_rules_path() -> Path:
    return get_app_data_dir() / "personal_style.json"


def find_google_drive_root() -> Optional[str]:
    """Find Google Drive 'Geteilte Ablagen' quickly without stalling on disconnected drives."""
    try:
        import ctypes
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        existing_letters = [
            string.ascii_uppercase[i] for i in range(26) if (bitmask & (1 << i))
        ]
        preferred = [ltr for ltr in ["G", "H", "I", "F", "E", "D"] if ltr in existing_letters]
        for letter in preferred:
            drive_root = f"{letter}:\\"
            dtype = ctypes.windll.kernel32.GetDriveTypeW(drive_root)
            if dtype not in (2, 3):
                continue
            candidate = Path(f"{letter}:\\Geteilte Ablagen")
            if candidate.exists() and candidate.is_dir():
                return str(candidate)
    except Exception:
        pass
    return None


def default_config() -> Dict[str, Any]:
    drive_root = find_google_drive_root() or r"G:\Geteilte Ablagen"
    sargans_base = str(Path(drive_root) / "Kandidaten Sargans" / "Kandidaten" / "Stefan Grasl")
    sargans_tpl = str(Path(sargans_base) / "Vorlage_CV.docx")
    shared_tools = str(Path(drive_root) / "neXt work Tools" / "Recruiting Ghostwriter")

    return {
        "active_branch_id": "sargans",
        "region": "eu",
        "vertex_project": "next-crm-517706",
        "vertex_model": "gemini-4-hydrogen",
        "vertex_auth_mode": "crm_proxy",  # "crm_proxy" (Standard) | "api_key" | "service_account"
        "crm_base_url": DEFAULT_CRM_BASE_URL,
        "iap_oauth_client_id": DEFAULT_IAP_CLIENT_ID,
        "shared_root": shared_tools,
        "pdf_filename_pattern": "Dossier_{NACHNAME}_{VORNAME}.pdf",
        "max_chars_per_doc": 45000,
        "max_total_chars": 180000,
        "branches": [
            {
                "id": "sargans",
                "name": "Sargans",
                "base_path": sargans_base,
                "template_path": sargans_tpl,
                "status_available": "01_Verfügbar",
                "status_placed": "02_Im Einsatz",
                "folder_pattern": "{NACHNAME} {VORNAME} - {BERUF}",
                "docx_filename_pattern": "CV_{NACHNAME}_{VORNAME}.docx",
                "pdf_filename_pattern": "Dossier_{NACHNAME}_{VORNAME}.pdf",
            },
            {
                "id": "zuerich",
                "name": "Zürich",
                "base_path": str(Path(drive_root) / "Kandidaten Zürich" / "Kandidaten"),
                "template_path": str(Path(drive_root) / "Kandidaten Zürich" / "Vorlage_CV.docx"),
                "status_available": "01_Verfügbar",
                "status_placed": "02_Im Einsatz",
                "folder_pattern": "{NACHNAME} {VORNAME} - {BERUF}",
                "docx_filename_pattern": "{VORNAME}_{NACHNAME}_{BERUF}.docx",
                "pdf_filename_pattern": "Dossier_{VORNAME}_{NACHNAME}_{BERUF}.pdf",
            },
        ],
    }


def load_config() -> Dict[str, Any]:
    cfg_path = get_config_path()
    defaults = default_config()
    if not cfg_path.exists():
        save_config(defaults)
        return defaults
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        # Strip legacy non-EU providers if migrating from v1
        data.pop("provider", None)
        data.pop("azure_endpoint", None)
        data.pop("azure_deployment", None)
        data.pop("local_endpoint", None)
        data.pop("local_model", None)

        for k, v in defaults.items():
            if k not in data:
                data[k] = v
        if not data.get("branches"):
            data["branches"] = defaults["branches"]
        else:
            # Remove deprecated "Sargans FL" branch (merged into "Sargans")
            cleaned_branches = [
                b for b in data["branches"]
                if b.get("id") != "sargans_fl" and (b.get("name") or "").strip().lower() != "sargans fl"
            ]
            if cleaned_branches != data["branches"]:
                data["branches"] = cleaned_branches or defaults["branches"]
                if data.get("active_branch_id") == "sargans_fl":
                    data["active_branch_id"] = "sargans"
                save_config(data)
            # Backfill per-branch filename patterns for Zurich / Sargans
            changed_patterns = False
            for b in data["branches"]:
                bid = (b.get("id") or "").lower()
                if not b.get("docx_filename_pattern"):
                    b["docx_filename_pattern"] = (
                        "{VORNAME}_{NACHNAME}_{BERUF}.docx"
                        if bid == "zuerich"
                        else "CV_{NACHNAME}_{VORNAME}.docx"
                    )
                    changed_patterns = True
                if not b.get("pdf_filename_pattern"):
                    b["pdf_filename_pattern"] = (
                        "Dossier_{VORNAME}_{NACHNAME}_{BERUF}.pdf"
                        if bid == "zuerich"
                        else "Dossier_{NACHNAME}_{VORNAME}.pdf"
                    )
                    changed_patterns = True
            if changed_patterns:
                save_config(data)
        if data.get("region") not in ALLOWED_REGION_IDS:
            data["region"] = "eu"
        if data.get("vertex_model") not in ALLOWED_MODEL_IDS:
            data["vertex_model"] = "gemini-4-hydrogen"
        if data.get("vertex_auth_mode") not in ALLOWED_AUTH_MODES:
            data["vertex_auth_mode"] = "crm_proxy"
        return data
    except Exception:
        return defaults


def save_config(cfg: Dict[str, Any]) -> None:
    cfg_path = get_config_path()
    if cfg.get("region") not in ALLOWED_REGION_IDS:
        raise ValueError(
            f"Datenschutz-Sperre: Region '{cfg.get('region')}' ist nicht zulässig. "
            f"Erlaubt sind ausschliesslich Europe West / EU: {', '.join(sorted(ALLOWED_REGION_IDS))}."
        )
    if cfg.get("vertex_model") and cfg.get("vertex_model") not in ALLOWED_MODEL_IDS:
        raise ValueError(
            f"Qualitäts-Sperre: Modell '{cfg.get('vertex_model')}' ist nicht zulässig. "
            f"Erlaubt sind ausschliesslich Gemini-4-Modelle: {', '.join(sorted(ALLOWED_MODEL_IDS))}."
        )
    if cfg.get("vertex_auth_mode") and cfg.get("vertex_auth_mode") not in ALLOWED_AUTH_MODES:
        raise ValueError(f"Unbekannter Zugangsmodus: '{cfg.get('vertex_auth_mode')}'.")
    if cfg.get("crm_base_url"):
        from app.crm_auth import normalize_crm_base_url
        cfg["crm_base_url"] = normalize_crm_base_url(str(cfg.get("crm_base_url") or ""))
    # Remove any legacy provider keys
    for legacy in ("provider", "azure_endpoint", "azure_deployment", "local_endpoint", "local_model"):
        cfg.pop(legacy, None)
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def set_secret(key_name: str, value: str) -> bool:
    if not keyring:
        return False
    if not value:
        try:
            keyring.delete_password(KEYRING_SERVICE, key_name)
        except Exception:
            pass
        return True
    keyring.set_password(KEYRING_SERVICE, key_name, value)
    return True


def get_secret(key_name: str) -> str:
    if not keyring:
        return ""
    try:
        return keyring.get_password(KEYRING_SERVICE, key_name) or ""
    except Exception:
        return ""


def has_secret(key_name: str) -> bool:
    return bool(get_secret(key_name).strip())


def mask_secret(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 8:
        return "••••••••"
    return val[:4] + "••••••••••••" + val[-4:]


def get_active_branch(cfg: Dict[str, Any]) -> Dict[str, Any]:
    bid = cfg.get("active_branch_id")
    for b in cfg.get("branches", []):
        if b.get("id") == bid:
            return b
    return cfg["branches"][0]


def get_region_info(region_id: str) -> Dict[str, str]:
    for r in ALLOWED_REGIONS:
        if r["id"] == region_id:
            return r
    return ALLOWED_REGIONS[0]


def scan_consultant_folder(base_path: str) -> Dict[str, Any]:
    """Inspect a consultant's Google Drive root folder to auto-detect year/status structure."""
    root = Path(base_path)
    result: Dict[str, Any] = {
        "exists": root.exists() and root.is_dir(),
        "years": [],
        "status_available": "01_Verfügbar",
        "status_placed": "02_Im Einsatz",
        "template_found": "",
        "sample_candidates": [],
        "summary": "",
    }
    if not result["exists"]:
        result["summary"] = "Ordner existiert lokal (noch) nicht oder Google Drive ist nicht verbunden."
        return result

    years = []
    for entry in root.iterdir():
        if entry.is_dir() and re.fullmatch(r"20\d{2}", entry.name):
            years.append(entry.name)
        elif entry.is_file() and entry.suffix.lower() == ".docx" and "vorlage" in entry.name.lower():
            result["template_found"] = str(entry)

    years.sort()
    result["years"] = years

    if not result["template_found"]:
        for search_dir in [root.parent, root.parent / "Vorlagen", root / "Vorlagen"]:
            if search_dir.exists() and search_dir.is_dir():
                for f in search_dir.glob("*Vorlage*.docx"):
                    result["template_found"] = str(f)
                    break
            if result["template_found"]:
                break

    if years:
        latest_year = root / years[-1]
        subdirs = sorted([d.name for d in latest_year.iterdir() if d.is_dir()])
        for s in subdirs:
            sl = s.lower()
            if any(k in sl for k in ("verfüg", "verfueg", "aktiv", "01")):
                result["status_available"] = s
            elif any(k in sl for k in ("einsatz", "platz", "02")):
                result["status_placed"] = s
        avail_dir = latest_year / result["status_available"]
        if avail_dir.exists():
            result["sample_candidates"] = [
                d.name for d in sorted(avail_dir.iterdir()) if d.is_dir()
            ][:5]

    result["summary"] = (
        f"Erkannt: {len(years)} Jahresordner ({', '.join(years) if years else 'keine'}), "
        f"Status '{result['status_available']}' / '{result['status_placed']}'"
        + (" · Vorlage gefunden." if result["template_found"] else " · keine Vorlage im Ordner gefunden.")
    )
    return result


def is_dir_writable(dir_path: Path) -> bool:
    if not dir_path.exists() or not dir_path.is_dir():
        return False
    try:
        fd, tmp = tempfile.mkstemp(prefix=".nw_perm_", dir=str(dir_path))
        os.close(fd)
        os.remove(tmp)
        return True
    except Exception:
        return False


def get_shared_paths(cfg: Dict[str, Any]) -> Dict[str, Path]:
    root = Path(cfg.get("shared_root") or "")
    return {
        "root": root,
        "releases": root / "01_Releases",
        "global": root / "02_Global",
        "proposals": root / "03_Vorschlaege",
        "global_rules": root / "02_Global" / "rules_global.json",
    }


def load_global_rules(cfg: Dict[str, Any]) -> Dict[str, Any]:
    paths = get_shared_paths(cfg)
    p = paths["global_rules"]
    rules = json.loads(json.dumps(DEFAULT_GLOBAL_RULES))
    try:
        if p.exists() and p.is_file():
            loaded = json.loads(p.read_text(encoding="utf-8"))
            for k in ("banned_words", "replacements", "style_rules"):
                if isinstance(loaded.get(k), list):
                    rules[k] = loaded[k]
    except Exception:
        pass
    return rules


def save_global_rules(cfg: Dict[str, Any], rules: Dict[str, Any]) -> bool:
    paths = get_shared_paths(cfg)
    paths["global"].mkdir(parents=True, exist_ok=True)
    paths["global_rules"].write_text(
        json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return True


def load_personal_rules() -> Dict[str, Any]:
    p = get_personal_rules_path()
    default = {"style_rules": [], "replacements": [], "banned_words": []}
    if not p.exists():
        return default
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        for k in default:
            if not isinstance(data.get(k), list):
                data[k] = []
        return data
    except Exception:
        return default


def save_personal_rules(rules: Dict[str, Any]) -> None:
    get_personal_rules_path().write_text(
        json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def check_for_updates(cfg: Dict[str, Any]) -> Dict[str, Any]:
    info = {
        "current_version": APP_VERSION,
        "update_available": False,
        "latest_version": APP_VERSION,
        "release_path": "",
        "download_url": "",
        "notes": "",
        "source": "none",
    }
    # 1. Prefer neXt Match CRM update endpoint if configured
    crm_base = (cfg.get("crm_base_url") or "").strip().rstrip("/")
    if crm_base:
        try:
            import requests
            from app.crm_auth import build_crm_headers, is_loopback_url

            headers = build_crm_headers(
                crm_base,
                cfg,
                include_auth=False,
                include_content_type=False,
                require_iap=False,
            )
            # If production IAP-protected CRM and we have no IAP token yet, skip network call silently
            if is_loopback_url(crm_base) or "Proxy-Authorization" in headers:
                resp = requests.get(
                    f"{crm_base}/api/ghostwriter/version",
                    headers=headers,
                    timeout=4,
                    allow_redirects=False,
                )
                if resp.status_code == 200 and "json" in (resp.headers.get("Content-Type") or "").lower():
                    data = resp.json()
                    lv = str(data.get("latest_version") or data.get("version") or APP_VERSION)
                    info["latest_version"] = lv
                    info["notes"] = str(data.get("notes") or "")
                    info["download_url"] = str(data.get("download_url") or "")
                    info["source"] = "crm"
                    if lv != APP_VERSION:
                        info["update_available"] = True
                    return info
        except Exception:
            pass

    # 2. Fallback: Google Drive rollout folder
    paths = get_shared_paths(cfg)
    latest_file = paths["releases"] / "latest.json"
    try:
        if latest_file.exists():
            data = json.loads(latest_file.read_text(encoding="utf-8"))
            lv = str(data.get("version", APP_VERSION))
            info["latest_version"] = lv
            info["notes"] = str(data.get("notes", ""))
            info["source"] = "drive"
            exe_rel = str(data.get("file", ""))
            if exe_rel:
                info["release_path"] = str(paths["releases"] / exe_rel)
            if lv != APP_VERSION:
                info["update_available"] = True
    except Exception:
        pass
    return info
