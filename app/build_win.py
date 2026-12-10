"""Build the Windows app with PyInstaller. Run with Windows Python from the repository root:

    python app/build_win.py        (needs: pip install pyinstaller pywebview segno cryptography liboqs-python pillow)

Needs dist/win-native/ from app/build_native_win.sh. Output: dist/KOZANE/KOZANE.exe and dist/KOZANE-win64.zip
"""
import shutil
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent
NATIVE = ROOT / "dist" / "win-native"
assert (NATIVE / "randomx.dll").exists() and (NATIVE / "bin" / "oqs.dll").exists(), "run app/build_native_win.sh first"

icon = ROOT / "dist" / "kozane.ico"
from PIL import Image  # noqa: E402
Image.open(ROOT / "app" / "ui" / "logo.png").save(icon, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])

PyInstaller.__main__.run([
    str(ROOT / "app" / "kozane_app.py"), "--name", "KOZANE", "--onedir", "--windowed", "--noconfirm", "--clean",
    "--icon", str(icon), "--distpath", str(ROOT / "dist"), "--workpath", str(ROOT / "dist" / "pyi-build"),
    "--specpath", str(ROOT / "dist"), "--paths", str(ROOT),
    "--add-data", f"{ROOT / 'app' / 'ui'};ui", "--add-data", f"{NATIVE};native", "--add-data", f"{ROOT / 'LICENSE'};.",
    "--collect-submodules", "kozane", "--hidden-import", "oqs", "--hidden-import", "segno",
])
# The guides go next to KOZANE.exe as single files, with their pictures inlined.
import base64, re  # noqa: E402,E401
GUIDE = ROOT / "app" / "guide"
for lang in ("ja", "en"):
    html = (GUIDE / f"{lang}.html").read_text(encoding="utf-8")
    html = re.sub(r'src="images/([\w.-]+\.png)"', lambda m: 'src="data:image/png;base64,'
                  + base64.b64encode((GUIDE / "images" / m.group(1)).read_bytes()).decode() + '"', html)
    (ROOT / "dist" / "KOZANE" / f"README_{lang}.html").write_text(html, encoding="utf-8")
zip_base = ROOT / "dist" / "KOZANE-win64"
shutil.make_archive(str(zip_base), "zip", ROOT / "dist", "KOZANE")
print("built", zip_base.with_suffix(".zip"))
