import concurrent.futures
import json
import re
import time
from typing import Any, Dict, List, Tuple

import requests

from app.config import (
    ALLOWED_MODEL_IDS,
    ALLOWED_REGION_IDS,
    VERTEX_MODEL_CATALOG,
    get_secret,
    load_global_rules,
    load_personal_rules,
)


def to_swiss_spelling(text: str) -> str:
    if not isinstance(text, str):
        return text
    return text.replace("ß", "ss")


def _clean_customer_string(
    text: str,
    banned_words: List[str],
    replacements: List[Dict[str, str]],
) -> str:
    if not isinstance(text, str):
        return ""
    s = to_swiss_spelling(text)
    s = re.sub(r"\[\d+\]", "", s)
    s = re.sub(r"⚠️.*", "", s)
    s = re.sub(r"\[PRÜFEN:.*?\]", "", s, flags=re.IGNORECASE)

    for rep in replacements:
        old = (rep.get("from") or "").strip()
        new = (rep.get("to") or "").strip()
        if old and new:
            s = re.sub(re.escape(old), new, s, flags=re.IGNORECASE)

    for w in banned_words:
        w_clean = (w or "").strip()
        if len(w_clean) >= 4:
            s = re.sub(rf"\b{re.escape(w_clean)}[a-zäöü]*\b", "", s, flags=re.IGNORECASE)

    s = re.sub(r"\s{2,}", " ", s).strip(" ,;:-")
    return s


def sanitize_dossier_json(data: Dict[str, Any], cfg: Dict[str, Any], extra_hints: List[str] = None) -> Dict[str, Any]:
    global_rules = load_global_rules(cfg)
    personal_rules = load_personal_rules()
    banned = list(dict.fromkeys(global_rules.get("banned_words", []) + personal_rules.get("banned_words", [])))
    replacements = global_rules.get("replacements", []) + personal_rules.get("replacements", [])

    personalien = data.get("personalien") or {}
    clean_pers: Dict[str, str] = {}
    for k, v in personalien.items():
        val = to_swiss_spelling(str(v or "")).strip()
        clean_pers[k] = val if val else "k.A."

    clean_beruf = []
    for st in data.get("berufserfahrung") or []:
        bullets = [
            _clean_customer_string(b, banned, replacements)
            for b in (st.get("taetigkeiten") or [])
        ]
        bullets = [b for b in bullets if b]
        clean_beruf.append({
            "zeitraum": to_swiss_spelling(str(st.get("zeitraum") or "")).strip(),
            "titel": _clean_customer_string(str(st.get("titel") or ""), banned, replacements),
            "firma": to_swiss_spelling(str(st.get("firma") or "")).strip(),
            "taetigkeiten": bullets,
        })

    clean_ausb = []
    for ab in data.get("ausbildung") or []:
        bullets = [
            _clean_customer_string(b, banned, replacements)
            for b in (ab.get("schwerpunkte") or [])
        ]
        bullets = [b for b in bullets if b]
        clean_ausb.append({
            "zeitraum": to_swiss_spelling(str(ab.get("zeitraum") or "")).strip(),
            "titel": _clean_customer_string(str(ab.get("titel") or ""), banned, replacements),
            "institution": to_swiss_spelling(str(ab.get("institution") or "")).strip(),
            "schwerpunkte": bullets,
        })

    clean_sprachen = []
    for sp in data.get("sprachkenntnisse") or []:
        spr = to_swiss_spelling(str(sp.get("sprache") or "")).strip().rstrip(":")
        niv = to_swiss_spelling(str(sp.get("niveau") or "")).strip()
        if spr:
            clean_sprachen.append({"sprache": spr, "niveau": niv})

    clean_komp = [
        _clean_customer_string(str(k), banned, replacements)
        for k in (data.get("kompetenzen") or [])
    ]
    clean_komp = [k for k in clean_komp if k]

    bc = data.get("berater_check") or {}
    hints = [to_swiss_spelling(str(x)) for x in (bc.get("hinweise") or [])]
    if extra_hints:
        hints.extend(to_swiss_spelling(h) for h in extra_hints)

    clean_bc = {
        "widersprueche": [to_swiss_spelling(str(x)) for x in (bc.get("widersprueche") or [])],
        "zeitluecken": [to_swiss_spelling(str(x)) for x in (bc.get("zeitluecken") or [])],
        "fehlende_angaben": [to_swiss_spelling(str(x)) for x in (bc.get("fehlende_angaben") or [])],
        "hinweise": hints,
    }

    return {
        "name_vollstaendig": to_swiss_spelling(str(data.get("name_vollstaendig") or "")).strip(),
        "berufstitel": to_swiss_spelling(str(data.get("berufstitel") or "")).strip(),
        "personalien": clean_pers,
        "berufserfahrung": clean_beruf,
        "ausbildung": clean_ausb,
        "sprachkenntnisse": clean_sprachen,
        "kompetenzen": clean_komp,
        "berater_check": clean_bc,
    }


def _parse_json_response(raw: str) -> Dict[str, Any]:
    txt = (raw or "").strip()
    fence = "\x60\x60\x60"
    m = re.search(fence + r"(?:json)?\s*([\s\S]*?)" + fence, txt)
    if m:
        txt = m.group(1).strip()
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        start = txt.find("{")
        end = txt.rfind("}")
        if start != -1 and end > start:
            return json.loads(txt[start:end + 1])
        raise


def validate_eu_region(cfg: Dict[str, Any]) -> str:
    """Enforce hard Europe West / EU compliance lock on every AI call."""
    region = (cfg.get("region") or "").strip()
    if region not in ALLOWED_REGION_IDS:
        raise ValueError(
            f"Datenschutz-Region-Lock: '{region}' ist nicht zugelassen. "
            f"Erlaubt sind ausschliesslich Europe West / EU: {', '.join(sorted(ALLOWED_REGION_IDS))}."
        )
    return region


def _vertex_endpoint(region: str, project: str, model: str) -> Tuple[str, str]:
    """Return (host, location) URL pair strictly inside Europe West / EU."""
    if region == "eu":
        # Multi-region EU host via europe-west4 for REST compatibility
        host = "https://europe-west4-aiplatform.googleapis.com"
        loc = "europe-west4"
    else:
        host = f"https://{region}-aiplatform.googleapis.com"
        loc = region
    if project:
        url = f"{host}/v1/projects/{project}/locations/{loc}/publishers/google/models/{model}:generateContent"
    else:
        url = f"{host}/v1/publishers/google/models/{model}:generateContent"
    return url, loc


def build_extraction_prompt(
    documents: List[Dict[str, Any]],
    interview_notes: str,
    template_placeholders: List[str],
    cfg: Dict[str, Any],
) -> Tuple[str, List[str]]:
    global_rules = load_global_rules(cfg)
    personal_rules = load_personal_rules()
    max_per_doc = int(cfg.get("max_chars_per_doc") or 45000)
    max_total = int(cfg.get("max_total_chars") or 180000)

    global_style = "\n".join(f"- {r}" for r in global_rules.get("style_rules", []))
    banned_list = ", ".join(global_rules.get("banned_words", []) + personal_rules.get("banned_words", []))
    personal_style = "\n".join(f"- {r}" for r in personal_rules.get("style_rules", []))
    repl_lines = "\n".join(
        f"- Ersetze '{r['from']}' konsequent durch '{r['to']}'"
        for r in (global_rules.get("replacements", []) + personal_rules.get("replacements", []))
        if r.get("from") and r.get("to")
    )

    doc_blocks: List[str] = []
    trunc_warnings: List[str] = []
    used_chars = 0

    for idx, d in enumerate(documents, 1):
        raw_txt = d.get("extracted_text") or ""
        remaining = max(0, max_total - used_chars)
        limit = min(max_per_doc, remaining)
        if limit <= 0:
            trunc_warnings.append(
                f"Dokument «{d.get('name')}» überschritt das Gesamtlimit ({max_total:,} Zeichen) und wurde nicht vollständig übermittelt."
            )
            continue
        txt = raw_txt[:limit]
        if len(raw_txt) > limit:
            trunc_warnings.append(
                f"Dokument «{d.get('name')}» wurde nach {limit:,} von {len(raw_txt):,} Zeichen gekürzt – bitte Rest manuell prüfen."
            )
        used_chars += len(txt)
        doc_blocks.append(
            f"=== DOKUMENT {idx}: {d.get('name')} (Typ: {d.get('label')}) ===\n{txt}"
        )

    docs_joined = "\n\n".join(doc_blocks)

    prompt = f"""Du bist der hochpräzise Recruiting Ghostwriter der neXt work AG (Schweiz / FL).
Deine Aufgabe: Extrahiere aus allen freigegebenen Bewerbungsunterlagen ein 100 % faktenbasiertes Kandidaten-Dossier als valides JSON.

## OBERSTE FIRMEN-REGELN (Ebene 1 – Global, zwingend):
{global_style}
- Quellen-Hierarchie: Offizielle Dokumente (Arbeitszeugnisse, Diplome, Zertifikate) gelten vor dem Lebenslauf; neuere Dokumente gelten vor älteren. Abweichungen gehören NUR in berater_check.widersprueche.
- Verbotene Werbefloskeln/Adjektive (NIEMALS verwenden): {banned_list}
- Schweizer Rechtschreibung: IMMER ss statt ß.
- NIEMALS interne Warnungen (⚠️, [PRÜFEN]) oder Quellennummern ([1]) in Kundenfelder schreiben.
- Fehlende Personalien-Felder mit exakt "k.A." angeben.
- Berufserfahrung & Ausbildung chronologisch absteigend (aktuellste Station zuerst).
- Datumsformate: Geburtsdatum TT.MM.JJJJ, Zeiträume MM.JJJJ – MM.JJJJ, MM.JJJJ – heute oder JJJJ – JJJJ.
- Doppel-Vornamen vollständig übernehmen (z.B. "Hans Peter" oder "Hans-Peter").

## PERSÖNLICHER BERATER-STYLE (Ebene 3 – optional, solange keine Firmenregel verletzt wird):
{personal_style or "- (keine persönlichen Regeln hinterlegt)"}
{repl_lines}

## AKTIVE PLATZHALTER IN DER FILIAL-VORLAGE:
{", ".join(template_placeholders) if template_placeholders else "Standard-Vorlage"}

## BERATER-INTERVIEWNOTIZEN:
{interview_notes.strip() or "(keine)"}

## FREIGEGEBENE BEWERBUNGSUNTERLAGEN:
{docs_joined}

## ANTWORTFORMAT (AUSSCHLIESSLICH VALIDES JSON):
{{
  "name_vollstaendig": "Vorname(n) Nachname",
  "berufstitel": "Exakte aktuelle Berufsbezeichnung oder höchster Abschluss",
  "personalien": {{
    "nachname": "...",
    "vorname": "...",
    "geburtsdatum": "TT.MM.JJJJ oder k.A.",
    "wohnort": "PLZ Ort oder k.A.",
    "strasse": "Strasse Nr. oder k.A.",
    "telefon": "Telefonnummer oder k.A.",
    "email": "E-Mail oder k.A.",
    "familienstand": "... oder k.A.",
    "nationalitaet": "z.B. Schweiz oder Französisch (Bewilligung C) oder k.A.",
    "eintritt": "Datum oder nach Vereinbarung",
    "fuehrerschein": "z.B. Kat. B oder k.A."
  }},
  "berufserfahrung": [
    {{
      "zeitraum": "MM.JJJJ – heute",
      "titel": "Exakter Jobtitel",
      "firma": "Firma AG, Ort (Kanton)",
      "taetigkeiten": ["Kurzer nüchterner Fakt (3–7 Wörter)"]
    }}
  ],
  "ausbildung": [
    {{
      "zeitraum": "JJJJ – JJJJ",
      "titel": "Exakter Abschluss / Titel",
      "institution": "Schule / Lehrbetrieb, Ort",
      "schwerpunkte": ["Optionaler belegter Schwerpunkt"]
    }}
  ],
  "sprachkenntnisse": [
    {{"sprache": "Deutsch", "niveau": "Muttersprache / fliessend / ..."}}
  ],
  "kompetenzen": ["AutoCAD", "MS-Office"],
  "berater_check": {{
    "widersprueche": ["Dokumentierte Abweichung zwischen CV und Zeugnis inkl. gewählter Quelle"],
    "zeitluecken": ["Alle Zeitlücken > 3 Monate sowie unklare Überschneidungen"],
    "fehlende_angaben": ["Alle Felder mit k.A."],
    "hinweise": ["Weitere nützliche Hinweise für den Berater"]
  }}
}}
"""
    return prompt, trunc_warnings


def _call_crm_proxy(
    prompt: str,
    cfg: Dict[str, Any],
    region: str,
    model: str,
    max_output_tokens: int = 8192,
    timeout_s: int = 120,
    retries: int = 1,
) -> str:
    from app.crm_auth import _crm_request, normalize_crm_base_url

    base = normalize_crm_base_url(cfg.get("crm_base_url") or "")
    if not base:
        raise ValueError("Keine neXt Match CRM-Adresse hinterlegt. Bitte in den Einstellungen eintragen.")

    url = f"{base}/api/ghostwriter/extract"
    payload = {
        "prompt": prompt,
        "region": region,
        "model": model,
        "max_output_tokens": max_output_tokens,
        "temperature": 0.1,
        "response_mime_type": "application/json",
    }

    last_err = ""
    for attempt in range(retries + 1):
        resp = _crm_request(
            "POST",
            url,
            crm_base_url=base,
            cfg=cfg,
            include_auth=True,
            json_body=payload,
            timeout_s=timeout_s,
        )
        if resp.status_code < 400:
            data = resp.json()
            text = data.get("text")
            if isinstance(text, str) and text.strip():
                return text
            if isinstance(data.get("dossier"), dict):
                return json.dumps(data["dossier"], ensure_ascii=False)
            raise RuntimeError("CRM-Proxy lieferte keine auswertbare Antwort.")

        if resp.status_code == 401:
            raise PermissionError("CRM-Sitzung abgelaufen – bitte in den Einstellungen neu anmelden.")
        if resp.status_code == 403:
            detail = ""
            try:
                err_json = resp.json()
                detail = str(err_json.get("error") or err_json.get("message") or "").strip()
            except Exception:
                detail = (resp.text or "")[:180].strip()
            if detail:
                raise PermissionError(f"Zugriff verweigert (HTTP 403): {detail}")
            raise PermissionError("Kein Ghostwriter-Recht oder Konto-Abweichung im neXt Match CRM.")
        if resp.status_code == 404:
            raise RuntimeError(f"CRM-Endpunkt nicht gefunden ({url}). Bitte Adresse prüfen.")

        last_err = f"HTTP {resp.status_code} (CRM Proxy · {model} · {region}): {resp.text[:260]}"
        if resp.status_code in (429, 503, 504) and attempt < retries:
            time.sleep(1.5 * (attempt + 1))
            continue
        break

    raise RuntimeError(f"neXt Match CRM Fehler – {last_err}")


def _call_vertex(
    prompt: str,
    cfg: Dict[str, Any],
    region: str,
    model_override: str = "",
    max_output_tokens: int = 8192,
    timeout_s: int = 120,
    retries: int = 1,
) -> str:
    auth_mode = cfg.get("vertex_auth_mode", "crm_proxy")
    model = (model_override or cfg.get("vertex_model") or "gemini-4-hydrogen").strip()
    if model not in ALLOWED_MODEL_IDS:
        raise ValueError(
            f"Qualitäts-Lock: Modell '{model}' ist nicht zugelassen. "
            f"Erlaubt sind ausschliesslich Gemini-4-Modelle: {', '.join(sorted(ALLOWED_MODEL_IDS))}."
        )
    project = (cfg.get("vertex_project") or "").strip()

    if auth_mode == "crm_proxy":
        return _call_crm_proxy(
            prompt=prompt,
            cfg=cfg,
            region=region,
            model=model,
            max_output_tokens=max_output_tokens,
            timeout_s=timeout_s,
            retries=retries,
        )

    if auth_mode == "service_account":
        sa_json = get_secret("vertex_service_account_json")
        if not sa_json:
            raise ValueError("Kein Vertex Service-Account JSON in den Einstellungen hinterlegt.")
        sa_info = json.loads(sa_json)
        if not project:
            project = sa_info.get("project_id", "")
        from google import genai
        from google.genai import types
        from google.oauth2 import service_account

        creds = service_account.Credentials.from_service_account_info(
            sa_info,
            scopes=["https://www.googleapis.com/auth/cloud-platform"],
        )
        client = genai.Client(
            vertexai=True,
            project=project,
            location=region,
            credentials=creds,
        )
        resp = client.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.1,
                max_output_tokens=max_output_tokens,
                response_mime_type="application/json",
            ),
        )
        return resp.text or ""

    api_key = get_secret("vertex_api_key")
    if not api_key:
        raise ValueError("Kein Vertex API-Key hinterlegt. Bitte unter ⚙ Einstellungen speichern.")

    url, loc = _vertex_endpoint(region, project, model)
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": max_output_tokens,
            "responseMimeType": "application/json",
        },
    }

    last_err = ""
    for attempt in range(retries + 1):
        resp = requests.post(url, params={"key": api_key}, json=payload, timeout=timeout_s)
        if resp.status_code < 400:
            data = resp.json()
            candidates = data.get("candidates") or []
            if not candidates:
                raise RuntimeError(f"Vertex AI ({model} · {loc}) lieferte keine Antwort.")
            parts = candidates[0].get("content", {}).get("parts") or []
            return "".join(p.get("text", "") for p in parts)

        # Retry publisher-level URL once if project-scoped path returned 400/403/404
        if project and resp.status_code in (400, 403, 404):
            pub_url, _ = _vertex_endpoint(region, "", model)
            resp2 = requests.post(pub_url, params={"key": api_key}, json=payload, timeout=timeout_s)
            if resp2.status_code < 400:
                data = resp2.json()
                candidates = data.get("candidates") or []
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts") or []
                    return "".join(p.get("text", "") for p in parts)

        last_err = f"HTTP {resp.status_code} ({model} · {loc}): {resp.text[:260]}"
        if resp.status_code in (429, 503, 504) and attempt < retries:
            time.sleep(1.5 * (attempt + 1))
            continue
        break

    raise RuntimeError(f"Vertex AI Fehler – {last_err}")


def _probe_single_model(model_meta: Dict[str, Any], cfg: Dict[str, Any], region: str) -> Dict[str, Any]:
    mid = model_meta["id"]
    t0 = time.time()
    try:
        _call_vertex(
            'Antworte exakt mit JSON: {"ok": true}',
            cfg,
            region=region,
            model_override=mid,
            max_output_tokens=24,
            timeout_s=20,
            retries=0,
        )
        ms = int((time.time() - t0) * 1000)
        return {
            **model_meta,
            "status": "available",
            "status_label": f"Verfügbar ({ms} ms)",
            "latency_ms": ms,
            "detail": f"In Region {region} erreichbar & freigeschaltet.",
        }
    except Exception as exc:
        msg = str(exc)
        low = msg.lower()
        if "404" in msg or "not found" in low or "does not exist" in low:
            status, label = "unavailable", "Nicht verfügbar"
            detail = f"Modell ist in {region} nicht freigeschaltet."
        elif "401" in msg or "403" in msg or "api-key" in low or "permission" in low or "unauthenticated" in low:
            status, label = "auth_error", "Zugriff / Key prüfen"
            detail = msg[:160]
        else:
            status, label = "error", "Fehler"
            detail = msg[:160]
        return {
            **model_meta,
            "status": status,
            "status_label": label,
            "latency_ms": None,
            "detail": detail,
        }


def check_available_models(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Probe all curated Gemini-4 models strictly inside the selected Europe West / EU region."""
    region = validate_eu_region(cfg)
    if cfg.get("vertex_auth_mode") == "crm_proxy":
        from app.crm_auth import _crm_request, normalize_crm_base_url
        base = normalize_crm_base_url(cfg.get("crm_base_url") or "")
        if not base:
            raise ValueError("Keine neXt Match CRM-Adresse hinterlegt.")
        resp = _crm_request(
            "GET",
            f"{base}/api/ghostwriter/models",
            crm_base_url=base,
            cfg=cfg,
            include_auth=True,
            params={"region": region},
            timeout_s=20,
        )
        if resp.status_code == 401:
            raise PermissionError("CRM-Sitzung abgelaufen – bitte neu anmelden.")
        if resp.status_code == 403:
            raise PermissionError("Kein Ghostwriter-Recht im neXt Match CRM.")
        if resp.status_code == 200:
            data = resp.json()
            raw_models = data.get("models") or []
            allowed_map = {str(m.get("id")): m for m in raw_models if str(m.get("id")) in ALLOWED_MODEL_IDS}
            results: List[Dict[str, Any]] = []
            for meta in VERTEX_MODEL_CATALOG:
                mid = meta["id"]
                crm_entry = allowed_map.get(mid)
                if crm_entry and crm_entry.get("available", True):
                    ms = crm_entry.get("latency_ms")
                    results.append({
                        **meta,
                        "status": "available",
                        "status_label": f"Verfügbar ({ms} ms)" if ms else "Freigegeben",
                        "latency_ms": ms,
                        "detail": crm_entry.get("detail") or f"Über neXt Match CRM in {region} freigegeben.",
                    })
                else:
                    results.append({
                        **meta,
                        "status": "unavailable",
                        "status_label": "Nicht verfügbar",
                        "latency_ms": None,
                        "detail": (crm_entry or {}).get("detail") or f"Im CRM für {region} nicht freigegeben.",
                    })
            available_ids = [r["id"] for r in results if r["status"] == "available"]
            return {
                "ok": True,
                "region": region,
                "models": results,
                "available_count": len(available_ids),
                "available_ids": available_ids,
            }
        if resp.status_code != 404:
            raise RuntimeError(f"CRM Modellprüfung fehlgeschlagen (HTTP {resp.status_code}): {resp.text[:220]}")

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_probe_single_model, m, cfg, region) for m in VERTEX_MODEL_CATALOG]
        for fut in futs:
            results.append(fut.result())

    available_ids = [r["id"] for r in results if r["status"] == "available"]
    return {
        "ok": True,
        "region": region,
        "models": results,
        "available_count": len(available_ids),
        "available_ids": available_ids,
    }


def extract_dossier_with_ai(
    documents: List[Dict[str, Any]],
    interview_notes: str,
    template_placeholders: List[str],
    cfg: Dict[str, Any],
) -> Dict[str, Any]:
    region = validate_eu_region(cfg)
    allowed_docs = [
        d for d in documents
        if d.get("send_to_ai") and not (d.get("sensitive") and not d.get("user_override"))
    ]
    if not allowed_docs and not interview_notes.strip():
        raise ValueError("Keine freigegebenen Dokumente oder Interviewnotizen für die KI-Analyse vorhanden.")

    prompt, trunc_warnings = build_extraction_prompt(allowed_docs, interview_notes, template_placeholders, cfg)
    raw = _call_vertex(prompt, cfg, region=region, max_output_tokens=8192, timeout_s=150, retries=1)
    parsed = _parse_json_response(raw)
    return sanitize_dossier_json(parsed, cfg, extra_hints=trunc_warnings)


def refine_dossier_with_ai(
    current_dossier: Dict[str, Any],
    instruction: str,
    cfg: Dict[str, Any],
) -> Dict[str, Any]:
    """Apply a consultant's natural-language adjustment to the current dossier JSON via Gemini 4 (EU)."""
    region = validate_eu_region(cfg)
    instr = (instruction or "").strip()
    if not instr:
        raise ValueError("Bitte gib eine kurze Anweisung zur Anpassung ein.")

    global_rules = load_global_rules(cfg)
    personal_rules = load_personal_rules()
    banned_list = ", ".join(global_rules.get("banned_words", []) + personal_rules.get("banned_words", []))

    current_json = json.dumps(current_dossier, ensure_ascii=False, indent=2)
    prompt = f"""Du bist der Recruiting Ghostwriter der neXt work AG (Schweiz).
Überarbeite das bestehende Kandidaten-Dossier-JSON exakt nach folgender Berater-Anweisung.

## REGELN:
- Behalte alle unveränderten Fakten exakt bei. Erfinde nichts hinzu.
- Schweizer Rechtschreibung: IMMER ss statt ß.
- Keine Werbefloskeln/verbotene Adjektive: {banned_list}
- Gib ausschliesslich valides JSON in exakt demselben Schema zurück.
- Keine internen Warnungen in Kundenfelder (nur in berater_check).

## AKTUELLES DOSSIER (JSON):
{current_json}

## ANWEISUNG DES BERATERS:
{instr}

## ANTWORT:
Ausschliesslich das aktualisierte valide JSON.
"""
    raw = _call_vertex(prompt, cfg, region=region, max_output_tokens=8192, timeout_s=120, retries=1)
    parsed = _parse_json_response(raw)
    return sanitize_dossier_json(parsed, cfg)


def test_ai_connection(cfg: Dict[str, Any]) -> Dict[str, Any]:
    region = validate_eu_region(cfg)
    model = (cfg.get("vertex_model") or "gemini-4-hydrogen").strip()
    if cfg.get("vertex_auth_mode") == "crm_proxy":
        from app.crm_auth import _crm_request, normalize_crm_base_url
        base = normalize_crm_base_url(cfg.get("crm_base_url") or "")
        if not base:
            raise ValueError("Keine neXt Match CRM-Adresse hinterlegt.")
        t0 = time.time()
        resp = _crm_request(
            "GET",
            f"{base}/api/ghostwriter/health",
            crm_base_url=base,
            cfg=cfg,
            include_auth=True,
            params={"region": region, "model": model},
            timeout_s=15,
        )
        ms = int((time.time() - t0) * 1000)
        if resp.status_code == 401:
            raise PermissionError("CRM-Sitzung abgelaufen – bitte neu anmelden.")
        if resp.status_code == 403:
            raise PermissionError("Kein Ghostwriter-Recht im neXt Match CRM freigeschaltet.")
        if resp.status_code >= 400:
            raise RuntimeError(f"CRM Health-Check fehlgeschlagen (HTTP {resp.status_code}): {resp.text[:220]}")
        data = resp.json() if resp.content else {}
        return {
            "ok": bool(data.get("ok", True)),
            "region": str(data.get("region") or region),
            "model": str(data.get("model") or model),
            "latency_ms": ms,
            "user": data.get("user") or {},
        }

    t0 = time.time()
    raw = _call_vertex(
        f'Antworte exakt mit JSON: {{"ok": true, "region": "{region}"}}',
        cfg,
        region=region,
        model_override=model,
        max_output_tokens=32,
        timeout_s=25,
        retries=0,
    )
    parsed = _parse_json_response(raw)
    ms = int((time.time() - t0) * 1000)
    return {"ok": bool(parsed.get("ok", True)), "region": region, "model": model, "latency_ms": ms}
