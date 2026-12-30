# neXt Ghostwriter v2.0

Universelle Windows-Desktop-App der **neXt work AG** zur faktenbasierten Erstellung von Kandidaten-Dossiers (`Vorlage_CV.docx` & Kunden-Versand-PDF) mit striktem **Vertex AI Europe West Lock**.

## Kernfunktionen (v2.0)
- **Kein Betterbird-Zwang:** Universeller Drag & Drop- / Datei- & Ordner-Workflow (PDF, DOCX, Bilder, TXT/MD).
- **Hartes Vertex AI Europe West Lock:** Ausschliesslich `europe-west6` (Zürich), `eu`, `europe-west3` (Frankfurt), `europe-west4` (Niederlande), `europe-west1` (Belgien), `europe-west9` (Paris) — API-Key (Standard) oder Service-Account JSON im Windows Credential Manager.
- **Live-Modellprüfung & Zweck-Karten:** Testet ausschliesslich Gemini-4-Modelle (`gemini-4-hydrogen`, `gemini-4-helium`, `gemini-4-neon`, `gemini-4-carbon`) live gegen den gewählten EU-Endpoint.
- **Vollseiten-Datenschutzscan (offline):** Prüft *jede* Seite mehrseitiger Scan-PDFs per RapidOCR auf AHV-Karten, CH/LI-IBAN, MRZ-Ausweise, Führerausweise und Arztzeugnisse.
- **Inline-Editor & Berater-Check:** Dossier-Felder direkt vor dem DOCX-Export korrigierbar.
- **NeXt Match CRM Branding:** `#1b2538` Navy + `#f97316 → #dc2626` Orange-Rot-Gradient, `nG`-Icon.

## Entwicklung & Start
```powershell
cd C:\dev\RecruitingGhostwriter
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python build_icons.py
.\.venv\Scripts\python tests\test_core.py
.\.venv\Scripts\python main.py
```

## EXE-Build
```powershell
.\.venv\Scripts\python build_exe.py
```
Ausgabe: `dist\neXtGhostwriter\neXtGhostwriter.exe` (kompatibel mit `installer.iss` für Inno Setup).
