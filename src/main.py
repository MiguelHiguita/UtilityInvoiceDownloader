import sys
import time
import ctypes
from pathlib import Path

START_PERF = time.perf_counter()
SRC_DIR = Path(__file__).resolve().parent
RESOURCE_DIR = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else SRC_DIR
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from core.logger import logger

WINDOW_TITLE = "Descarga de Facturas - Servicios Públicos"
WINDOW_SIZE = (1200, 800)
WINDOW_MIN_SIZE = (900, 640)
BACKGROUND_COLOR = "#F4F6FB"
INDEX_PATH = RESOURCE_DIR / "ui" / "web" / "index.html"

def show_error(message):
    try:
        ctypes.windll.user32.MessageBoxW(0, message, WINDOW_TITLE, 0x10)
    except Exception:
        pass

def startup_seconds():
    psutil = sys.modules.get("psutil")
    if psutil is not None:
        try:
            return time.time() - psutil.Process().create_time()
        except Exception:
            pass
    return time.perf_counter() - START_PERF

def main():
    try:
        import webview
        from ui.api import Api
        api = Api()
        window = webview.create_window(
            WINDOW_TITLE,
            url=str(INDEX_PATH),
            js_api=api,
            width=WINDOW_SIZE[0],
            height=WINDOW_SIZE[1],
            background_color=BACKGROUND_COLOR,
            resizable=True,
            min_size=WINDOW_MIN_SIZE,
        )
        api._window = window
        logger.info(f"Arranque hasta webview.start: {startup_seconds():.2f} s")
        webview.start()
    except Exception as exc:
        logger.error(f"Error al iniciar la aplicación: {exc}", exc_info=True)
        show_error(f"No se pudo iniciar la aplicación:\n\n{exc}")

if __name__ == "__main__":
    main()
