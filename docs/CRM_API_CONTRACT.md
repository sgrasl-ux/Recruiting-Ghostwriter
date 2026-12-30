# neXt Match CRM – API-Schnittstelle für neXt Ghostwriter

Diese Spezifikation beschreibt die **6 kleinen Endpunkte**, die das **neXt Match CRM** (Cloud Run in `europe-west6` / Zürich) bereitstellen muss, damit sich die Desktop-App **ohne lokale API-Keys** direkt über die bestehenden CRM-Benutzerrechte anmelden kann.

## Überblick

```
Desktop-App (Windows)                       neXt Match CRM (europe-west6)       Vertex AI
─────────────────────                       ─────────────────────────────       ─────────
1. Lokaler Datenschutz-Scan
   (stoppt AHV, Ausweise, IBAN)
2. Browser-Login (PKCE + State)      ───▶   GET  /ghostwriter/connect
                                     ───▶   POST /api/ghostwriter/token
3. Status / Modellprüfung            ───▶   GET  /api/ghostwriter/health
                                     ───▶   GET  /api/ghostwriter/models
4. Extraktion (nur freigegeb. Text)  ───▶   POST /api/ghostwriter/extract  ───▶ Gemini 4 (CH)
5. Update-Check & Installer-Download ───▶   GET  /api/ghostwriter/version
```

**Sicherheit:**
- Alle Endpunkte nur per **HTTPS** erreichbar (`http://127.0.0.1` nur für lokale Entwicklung).
- Jeder API-Call trägt `Authorization: Bearer <token>`.
- Das CRM prüft bei jedem Aufruf, ob der Benutzer aktiv ist und die Berechtigung **`ghostwriter`** besitzt.
- **EU-Region-Lock:** Ausschliesslich `europe-west6` (Zürich) oder freigegebene EU-Regionen (`eu`, `europe-west1`, `europe-west3`, `europe-west4`, `europe-west9`).
- **Qualitäts-Lock:** Ausschliesslich **Gemini-4-Modelle** (`gemini-4-hydrogen`, `gemini-4-helium`, `gemini-4-neon`, `gemini-4-carbon`).
- **Kein Logging** von `prompt`-Inhalten oder Kandidatendaten.

---

## 1. Browser-Login starten (`GET /ghostwriter/connect`)

Wird von der Desktop-App im Standard-Browser geöffnet.

**Query-Parameter:**
- `callback`: Loopback-URL der Desktop-App (z. B. `http://127.0.0.1:54321/callback`) — **unbedingt prüfen**, dass Host `127.0.0.1` oder `localhost` ist!
- `state`: CSRF-Nonce (muss unverändert zurückgegeben werden).
- `code_challenge`: Base64URL(SHA256(`code_verifier`)).
- `code_challenge_method`: `S256`.
- `app`: `next-ghostwriter`.

**Ablauf im CRM:**
1. Falls nicht eingeloggt → normales CRM-Login zeigen.
2. Berechtigung `ghostwriter` prüfen (sonst klare Fehlermeldung oder Redirect mit `?error=access_denied&state=...`).
3. Kurzen, einmaligen **Authorization Code** (60 s gültig, gebunden an `code_challenge`, `callback`, User-ID) erzeugen.
4. Browser umleiten auf:
   ```
   {callback}?code=<ONE_TIME_CODE>&state=<STATE>
   ```

---

## 2. Authorization Code gegen Token tauschen (`POST /api/ghostwriter/token`)

**Request:**
```json
{
  "grant_type": "authorization_code",
  "code": "<ONE_TIME_CODE>",
  "code_verifier": "<VERIFIER>",
  "redirect_uri": "http://127.0.0.1:54321/callback"
}
```

**Prüfung im CRM:**
- Code existiert, ist unbenutzt & nicht abgelaufen.
- `Base64URL(SHA256(code_verifier)) === stored.code_challenge`.
- `redirect_uri === stored.callback`.
- Code sofort als verbraucht markieren.

**Response `200 OK`:**
```json
{
  "token": "<BEARER_TOKEN>",
  "user": {
    "name": "Stefan Grasl",
    "email": "s.grasl@nextwork.ch",
    "branch": "Sargans",
    "role": "berater"
  }
}
```
Bei fehlendem Recht: `403 Forbidden`.

---

## 3. Verbindung & Rechte prüfen (`GET /api/ghostwriter/health`)

**Header:** `Authorization: Bearer <token>`  
**Query:** `region=europe-west6&model=gemini-4-hydrogen`

**Response `200 OK`:**
```json
{
  "ok": true,
  "region": "europe-west6",
  "model": "gemini-4-hydrogen",
  "user": { "name": "Stefan Grasl", "email": "s.grasl@nextwork.ch", "branch": "Sargans" }
}
```
Fehler: `401` (Token abgelaufen/ungültig), `403` (kein Ghostwriter-Recht).

---

## 4. Verfügbare Gemini-4-Modelle (`GET /api/ghostwriter/models`)

**Header:** `Authorization: Bearer <token>`  
**Query:** `region=europe-west6`

**Response `200 OK`:**
```json
{
  "models": [
    { "id": "gemini-4-hydrogen", "available": true, "latency_ms": 420 },
    { "id": "gemini-4-helium",   "available": true, "latency_ms": 210 },
    { "id": "gemini-4-neon",     "available": false, "detail": "In europe-west6 nicht freigeschaltet." },
    { "id": "gemini-4-carbon",   "available": false, "detail": "Nur auf Anfrage aktiv." }
  ]
}
```
*(Die Desktop-App filtert zusätzlich hart alles ausser `gemini-4-*` heraus.)*

---

## 5. Dossier-Extraktion (`POST /api/ghostwriter/extract`)

**Header:** `Authorization: Bearer <token>`  
**Request:**
```json
{
  "prompt": "...",
  "region": "europe-west6",
  "model": "gemini-4-hydrogen",
  "max_output_tokens": 8192,
  "temperature": 0.1,
  "response_mime_type": "application/json"
}
```

**Response `200 OK`:**
```json
{
  "ok": true,
  "text": "{\"name_vollstaendig\": \"...\", ...}",
  "model": "gemini-4-hydrogen",
  "region": "europe-west6"
}
```
Fehler: `401` (neu anmelden), `403` (kein Recht), `429` (Rate-Limit), `503` (Vertex temporär nicht erreichbar).

---

## 6. Version & Installer-Download (`GET /api/ghostwriter/version`)

*(Ohne Auth oder mit Auth – ideal für den Download-Button im CRM und die automatische Update-Prüfung in der Desktop-App.)*

**Response `200 OK`:**
```json
{
  "latest_version": "2.0.0",
  "download_url": "https://crm.nextwork.ch/downloads/neXt-Ghostwriter-Setup-2.0.0.exe",
  "notes": "Erste Version mit CRM-Login."
}
```

---

## Empfohlene Menü-Integration im neXt Match CRM
- Im **Einstellungen-Dropdown-Menü** → **„neXt Ghostwriter“**:
  - Kurze Erklärung (1 Satz)
  - Download-Button für `neXt-Ghostwriter-Setup-2.0.0.exe`
  - Anzeige des eigenen Ghostwriter-Zugriffsstatus (und für Admins: Checkbox **`Ghostwriter-Zugang`** pro Benutzer + einfache Statistik: Anzahl Dossiers pro Berater/Monat, ohne Kandidatendaten)
