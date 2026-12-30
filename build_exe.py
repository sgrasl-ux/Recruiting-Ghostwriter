"""Build standalone Windows app (dist/neXtGhostwriter/neXtGhostwriter.exe) via PyInstaller.

Embeds the Google IAP Desktop OAuth Client-Secret at build time from:
  1. NEXT_GHOSTWRITER_IAP_CLIENT_SECRET environment variable, OR
  2. Windows Credential Manager (keyring) from local dev login.
The generated app/_build_secrets.py is gitignored and removed right after the build.
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BUILD_SECRETS_FILE = ROOT / "app" / "_build_secrets.py"


def _resolve_iap_secret() -> str:
    env_val = os.environ.get("NEXT_GHOSTWRITER_IAP_CLIENT_SECRET", "").strip()
    if env_val:
        return env_val
    try:
        import keyring
        val = (keyring.get_password("neXtWork.RecruitingGhostwriter", "iap_oauth_client_secret") or "").strip()
        if val:
            return val
    except Exception:
        pass
    return ""


def build():
    if not (ROOT / "assets" / "app_icon.ico").exists():
        subprocess.run([sys.executable, str(ROOT / "build_icons.py")], cwd=str(ROOT), check=True)

    iap_secret = _resolve_iap_secret()
    if not iap_secret:
        raise RuntimeError(
            "Kein Google IAP Client-Secret gefunden (weder Env-Var NEXT_GHOSTWRITER_IAP_CLIENT_SECRET "
            "noch im Windows Credential Manager). Bitte einmalig einloggen oder Env-Var setzen."
        )

    # Write temporary gitignored module for PyInstaller bundling (never print the secret!)
    BUILD_SECRETS_FILE.write_text(
        f'"""Auto-generated at build time. DO NOT COMMIT."""\nIAP_CLIENT_SECRET = {iap_secret!r}\n',
        encoding="utf-8",
    )
    print("Embedded IAP Desktop OAuth Client-Secret (len=" + str(len(iap_secret)) + ") from local vault.")

    try:
        cmd = [
            sys.executable, "-m", "PyInstaller",
            "--noconfirm",
            "--clean",
            "--windowed",
            "--name", "neXtGhostwriter",
            "--icon", str(ROOT / "assets" / "app_icon.ico"),
            "--add-data", f"{ROOT / 'ui'};ui",
            "--add-data", f"{ROOT / 'assets'};assets",
            "--collect-all", "rapidocr_onnxruntime",
            "--collect-all", "webview",
            "--hidden-import", "app._build_secrets",
            "--hidden-import", "win32com.client",
            "--hidden-import", "pythoncom",
            "--hidden-import", "keyring.backends.Windows",
            "--hidden-import", "google.genai",
            "--hidden-import", "google.oauth2.service_account",
            str(ROOT / "main.py"),
        ]
        print("Running PyInstaller...")
        subprocess.run(cmd, cwd=str(ROOT), check=True)
    finally:
        # Remove plain-text secret module from source tree immediately after bundling
        if BUILD_SECRETS_FILE.exists():
            BUILD_SECRETS_FILE.unlink()
            print("Cleaned up temporary app/_build_secrets.py.")

    exe = ROOT / "dist" / "neXtGhostwriter" / "neXtGhostwriter.exe"
    print(f"\nBUILD COMPLETE: {exe} (exists={exe.exists()})")
    if not exe.exists():
        raise RuntimeError("EXE was not generated!")


if __name__ == "__main__":
    build()
