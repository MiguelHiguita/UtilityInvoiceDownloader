import os
import sys
from PyInstaller.utils.hooks import collect_submodules, collect_data_files

APP_DIR = os.path.dirname(os.path.abspath(SPEC))
ENTRY = os.environ.get("BUNDLE_ENTRY") or os.path.join(APP_DIR, "iniciar.pyw")
CONSOLE = os.environ.get("BUNDLE_CONSOLE") == "1"
NAME = os.environ.get("BUNDLE_NAME") or "Descarga Facturas Servicios Publicos"
sys.path.insert(0, os.path.join(APP_DIR, "src"))

hiddenimports = (
    collect_submodules("providers")
    + collect_submodules("core")
    + collect_submodules("ui")
    + ["webview.platforms.winforms", "webview.platforms.edgechromium", "webview.platforms.win32"]
    + ["clr", "clr_loader", "pythonnet", "truststore", "win32cred", "win32timezone", "win32api", "win32con", "win32job", "winreg"]
)
datas = [(os.path.join(APP_DIR, "src", "ui", "web"), "ui/web")]
datas += collect_data_files("webview")
datas += collect_data_files("undetected_chromedriver")

EXTRA_EXCLUDES = os.environ.get("BUNDLE_EXCLUDES", "").split(",")
excludes = [
    "tkinter", "matplotlib", "numpy", "pandas", "scipy", "PIL", "IPython", "pytest", "PyQt5", "PyQt6", "PySide2", "PySide6", "qtpy", "gi", "cairo",
    "webview.platforms.cocoa", "webview.platforms.gtk", "webview.platforms.qt", "webview.platforms.android", "webview.platforms.cef",
    "pip", "pydoc", "pydoc_data", "_pyrepl", "venv", "unittest", "doctest", "turtle", "idlelib", "lib2to3", "ensurepip", "test",
    "cryptography", "OpenSSL",
] + [m for m in EXTRA_EXCLUDES if m]

a = Analysis(
    [ENTRY],
    pathex=[os.path.join(APP_DIR, "src")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
SKIP_FILES = ("selenium/webdriver/common/macos/", "selenium/webdriver/common/linux", "selenium-manager.cdx.json", "selenium-manager-THIRD-PARTY-NOTICES.txt")
a.binaries = [item for item in a.binaries if not any(part in item[0].replace("\\", "/") for part in SKIP_FILES)]
a.datas = [item for item in a.datas if not any(part in item[0].replace("\\", "/") for part in SKIP_FILES)]
pyz = PYZ(a.pure)
icon = os.path.join(APP_DIR, "images", "Descarga-de-Facturas-Públicas.ico")
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=CONSOLE,
    icon=icon,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=NAME,
)
