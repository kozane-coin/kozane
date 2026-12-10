"""Build the macOS app (Apple silicon) with PyInstaller. Run on the Mac from the repository root:

    python app/build_mac.py        (needs: pip install pyinstaller pywebview segno cryptography liboqs-python pillow)

Needs dist/mac-native/ from app/build_native_mac.sh. Output: dist/mac/KOZANE.app and dist/KOZANE-mac-arm64.zip
"""
import base64
import re
import shutil
import subprocess
import sys
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
from kozane_app import APP_VERSION  # noqa: E402

NATIVE = ROOT / "dist" / "mac-native"
assert (NATIVE / "librandomx.dylib").exists() and (NATIVE / "lib" / "liboqs.dylib").exists(), \
    "run app/build_native_mac.sh first"
OUT = ROOT / "dist" / "mac"

# Icon: logo.png -> .icns via iconutil
iconset = ROOT / "dist" / "kozane.iconset"
shutil.rmtree(iconset, ignore_errors=True); iconset.mkdir(parents=True)
from PIL import Image  # noqa: E402
logo = Image.open(ROOT / "app" / "ui" / "logo.png").convert("RGBA")
for n in (16, 32, 128, 256, 512):
    logo.resize((n, n), Image.LANCZOS).save(iconset / f"icon_{n}x{n}.png")
    logo.resize((2 * n, 2 * n), Image.LANCZOS).save(iconset / f"icon_{n}x{n}@2x.png")
icon = ROOT / "dist" / "kozane.icns"
subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(icon)], check=True)

PyInstaller.__main__.run([
    str(ROOT / "app" / "kozane_app.py"), "--name", "KOZANE", "--onedir", "--windowed", "--noconfirm", "--clean",
    "--icon", str(icon), "--distpath", str(OUT), "--workpath", str(ROOT / "dist" / "pyi-build-mac"),
    "--specpath", str(ROOT / "dist"), "--paths", str(ROOT), "--target-arch", "arm64",
    "--osx-bundle-identifier", "org.kozane.app",
    "--add-data", f"{ROOT / 'app' / 'ui'}:ui", "--add-data", f"{NATIVE}:native", "--add-data", f"{ROOT / 'LICENSE'}:.",
    "--collect-submodules", "kozane", "--hidden-import", "oqs", "--hidden-import", "segno",
])
app = OUT / "KOZANE.app"
plist = app / "Contents" / "Info.plist"
for key, val in (("CFBundleShortVersionString", APP_VERSION), ("CFBundleVersion", APP_VERSION),
                 ("LSMinimumSystemVersion", "12.0")):
    subprocess.run(["plutil", "-replace", key, "-string", val, str(plist)], check=True)
subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(app)], check=True)   # ad-hoc, required on arm64

# The guides go next to KOZANE.app as single files, with their pictures inlined.
GUIDE = ROOT / "app" / "guide"
for lang in ("ja", "en"):
    src = GUIDE / f"{lang}-mac.html"
    if not src.exists():
        continue
    html = src.read_text(encoding="utf-8")
    html = re.sub(r'src="images/([\w.-]+\.png)"', lambda m: 'src="data:image/png;base64,'
                  + base64.b64encode((GUIDE / "images" / m.group(1)).read_bytes()).decode() + '"', html)
    (OUT / f"README_{lang}.html").write_text(html, encoding="utf-8")
shutil.rmtree(OUT / "KOZANE", ignore_errors=True)    # PyInstaller also leaves the bare onedir next to the .app
stage = ROOT / "dist" / "mac-release"
shutil.rmtree(stage, ignore_errors=True); (stage / "KOZANE").mkdir(parents=True)
for f in OUT.iterdir():
    shutil.move(str(f), stage / "KOZANE" / f.name)
zip_path = ROOT / "dist" / "KOZANE-mac-arm64.zip"
zip_path.unlink(missing_ok=True)
# ditto keeps the bundle's symlinks and signature intact (shutil.make_archive does not)
subprocess.run(["ditto", "-c", "-k", "--keepParent", "--sequesterRsrc", str(stage / "KOZANE"), str(zip_path)], check=True)
print("built", zip_path)
