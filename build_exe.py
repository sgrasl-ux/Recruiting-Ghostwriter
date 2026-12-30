"""Build standalone Windows app (dist/neXtGhostwriter/neXtGhostwriter.exe) via PyInstaller."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def build():
    # Ensure icons exist first
    if not (ROOT / "assets" / "app_icon.ico").exists():
        subprocess.run([sys.executable, str(ROOT / "build_icons.py")], cwd=str(ROOT), check=True)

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
        "--hidden-import", "win32com.client",
        "--hidden-import", "pythoncom",
        "--hidden-import", "keyring.backends.Windows",
        "--hidden-import", "google.genai",
        "--hidden-import", "google.oauth2.service_account",
        str(ROOT / "main.py"),
    ]
    print("Running:", " ".join(cmd))
    subprocess.run(cmd, cwd=str(ROOT), check=True)
    exe = ROOT / "dist" / "neXtGhostwriter" / "neXtGhostwriter.exe"
    print(f"\nBUILD COMPLETE: {exe} (exists={exe.exists()})")


if __name__ == "__main__":
    build()
