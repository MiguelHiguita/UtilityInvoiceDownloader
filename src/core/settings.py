import os
import sys
import json
from pathlib import Path

def _resolve_base_dir():
    env_root = os.environ.get("BOT_APP_ROOT")
    if env_root and os.path.isdir(env_root):
        return Path(os.path.abspath(env_root))
    if getattr(sys, "frozen", False):
        exe_dir = Path(os.path.abspath(sys.executable)).parent
        try:
            marker_root = (exe_dir / "app_root.txt").read_text(encoding="utf-8-sig").strip()
        except OSError:
            marker_root = ""
        if marker_root and os.path.isdir(marker_root):
            return Path(os.path.abspath(marker_root))
        return exe_dir
    return Path(os.path.abspath(__file__)).parent.parent.parent

BASE_DIR = _resolve_base_dir()
CONFIG_PATH = BASE_DIR / "config" / "settings.json"
LOGS = BASE_DIR / "logs"
BROWSER_DATA_PATH = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "BotFacturas" / "navegador"
BOTS_LOCK_PATH = Path(os.environ.get("BOTS_LOCK_PATH") or BASE_DIR / "orquestador.lock")
LEGACY_ROOT = BASE_DIR.parent

DEFAULT_SETTINGS = {
    "master_path": os.environ.get("MASTER_PATH") or str(LEGACY_ROOT / "master.xlsx"),
    "output_dir": "",
}

def save_settings(settings):
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")

def load_settings():
    settings = {}
    if CONFIG_PATH.is_file():
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                settings = loaded
        except (ValueError, OSError):
            settings = {}
    for key, value in DEFAULT_SETTINGS.items():
        settings.setdefault(key, value)
    if not CONFIG_PATH.is_file():
        save_settings(settings)
    return settings

def get_output_dir(settings):
    output_dir = settings.get("output_dir") or ""
    folder = Path(output_dir) if output_dir.strip() else BASE_DIR / "output"
    folder.mkdir(parents=True, exist_ok=True)
    return folder
