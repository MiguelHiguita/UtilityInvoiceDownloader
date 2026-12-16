import os
import sys
import logging

from core.settings import LOGS

class InfoFilter(logging.Filter):
    def filter(self, record):
        return record.levelno < logging.ERROR

class UserFilter(logging.Filter):
    def __init__(self):
        import getpass
        super().__init__()
        try:
            self.username = getpass.getuser()
        except Exception:
            self.username = os.environ.get("USERNAME", "system")
    def filter(self, record):
        record.username = self.username
        return True

def clean_old_logs(logs_path, days=30):
    from datetime import datetime
    now = datetime.now()
    for subfolder in ("execution_info", "execution_errors", "capturas"):
        folder = os.path.join(logs_path, subfolder)
        if not os.path.isdir(folder):
            continue
        for filename in os.listdir(folder):
            filepath = os.path.join(folder, filename)
            if not os.path.isfile(filepath):
                continue
            try:
                modified_time = datetime.fromtimestamp(os.path.getmtime(filepath))
                age_days = (now - modified_time).days
                if age_days > days:
                    os.remove(filepath)
            except OSError:
                continue

CLEANUP_MARKER = "last_cleanup.txt"

def should_clean_today(logs_path):
    from datetime import date
    marker = os.path.join(logs_path, CLEANUP_MARKER)
    today = date.today().isoformat()
    try:
        with open(marker, "r", encoding="utf-8") as f:
            if f.read().strip() == today:
                return False
    except OSError:
        pass
    try:
        with open(marker, "w", encoding="utf-8") as f:
            f.write(today)
    except OSError:
        pass
    return True

def clean_old_logs_daily(logs_path, days=30):
    try:
        if should_clean_today(logs_path):
            clean_old_logs(logs_path, days=days)
    except Exception:
        pass

def setup_logging(logs_path, name="app"):
    from datetime import datetime
    logging.raiseExceptions = False
    LOG_DIR_INFO = os.path.join(logs_path, "execution_info")
    LOG_DIR_ERROR = os.path.join(logs_path, "execution_errors")
    os.makedirs(LOG_DIR_INFO, exist_ok=True)
    os.makedirs(LOG_DIR_ERROR, exist_ok=True)
    import threading
    threading.Thread(target=clean_old_logs_daily, args=(logs_path, 30), daemon=True, name="clean_old_logs").start()
    timestamp = datetime.now().strftime("%d_%m_%Y_%H_%M_%S")
    logger = logging.getLogger(name)
    logger.propagate = False
    logger.setLevel(logging.INFO)
    if logger.hasHandlers():
        logger.handlers.clear()
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | USER = %(username)s | SYS = %(name)s | MOD = %(module)s | FUNC = %(funcName)s | LN = %(lineno)d | MSG = %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )
    user_filter = UserFilter()
    info_handler = logging.FileHandler(
        os.path.join(LOG_DIR_INFO, f"log_info_{timestamp}.log"),
        encoding="utf-8",
        delay=True
    )
    info_handler.setLevel(logging.INFO)
    info_handler.setFormatter(formatter)
    info_handler.addFilter(InfoFilter())
    info_handler.addFilter(user_filter)
    error_handler = logging.FileHandler(
        os.path.join(LOG_DIR_ERROR, f"log_errores_{timestamp}.log"),
        encoding="utf-8",
        delay=True
    )
    error_handler.setLevel(logging.ERROR)
    error_handler.setFormatter(formatter)
    error_handler.addFilter(user_filter)
    logger.addHandler(info_handler)
    logger.addHandler(error_handler)
    if sys.stdout is not None:
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(logging.INFO)
        console_handler.setFormatter(formatter)
        console_handler.addFilter(user_filter)
        logger.addHandler(console_handler)
    return logger

try:
    logger = setup_logging(LOGS, name="Bot Facturas Servicios Publicos")
except Exception as e:
    if sys.stdout is not None:
        print(f"Ocurrió un error al inicializar el logger: {e}")
    logging.basicConfig(level=logging.INFO)
    logger = logging.getLogger("fallback")
    logger.warning(f"Usando logger de respaldo (consola únicamente): {e}")
