import re

import win32cred

from core.logger import logger
from core.settings import LEGACY_ROOT

TARGET_PREFIX = "BotFacturasServiciosPublicos:"
CREDENTIAL_KEYS = ["CHEC", "EMCALI", "EnerBit", "Vatia Cali", "Vatia Costa", "Vatia Medellin"]
ERROR_NOT_FOUND = 1168

def get_credentials(key):
    try:
        credential = win32cred.CredRead(TARGET_PREFIX + key, win32cred.CRED_TYPE_GENERIC, 0)
    except Exception as exc:
        code = getattr(exc, "winerror", None)
        if code != ERROR_NOT_FOUND:
            logger.error(f"No se pudieron leer las credenciales de {key}: {type(exc).__name__} (winerror={code}): {exc}")
        return None
    blob = credential["CredentialBlob"]
    password = blob.decode("utf-16-le") if isinstance(blob, (bytes, bytearray)) else str(blob)
    return credential["UserName"], password

def set_credentials(key, username, password):
    win32cred.CredWrite({
        "Type": win32cred.CRED_TYPE_GENERIC,
        "TargetName": TARGET_PREFIX + key,
        "UserName": username,
        "CredentialBlob": password,
        "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
    }, 0)

def delete_credentials(key):
    try:
        win32cred.CredDelete(TARGET_PREFIX + key, win32cred.CRED_TYPE_GENERIC, 0)
    except Exception:
        pass

def _read_source(path):
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""

def _extract_constants(path):
    text = _read_source(path)
    user = re.search(r"^EMCALI_USER\s*=\s*(['\"])(.*?)\1\s*$", text, re.MULTILINE)
    password = re.search(r"^EMCALI_PASSWORD\s*=\s*(['\"])(.*?)\1\s*$", text, re.MULTILINE)
    if user and password:
        return user.group(2), password.group(2)
    return None

def _extract_login(path, function_name):
    text = _read_source(path)
    start = re.search(rf"^def {function_name}\b", text, re.MULTILINE)
    if not start:
        return None
    body = text[start.end():]
    end = re.search(r"^def \w+", body, re.MULTILINE)
    if end:
        body = body[:end.start()]
    values = re.findall(r"send_text\s*=\s*(['\"])(.*?)\1", body)
    if len(values) < 2:
        return None
    return values[0][1], values[1][1]

def import_legacy_credentials(store=True):
    sources = {
        "EMCALI": lambda: _extract_constants(LEGACY_ROOT / "Bot Facturas EMCALI" / "src" / "main.py"),
        "EnerBit": lambda: _extract_login(LEGACY_ROOT / "Bot facturas EnerBIt" / "src" / "main.py", "iniciar_sesion"),
        "Vatia Cali": lambda: _extract_login(LEGACY_ROOT / "Bot Facturas Vatia Cali" / "src" / "main.py", "iniciar_sesion"),
        "Vatia Costa": lambda: _extract_login(LEGACY_ROOT / "Bot Facturas Vatia Costa" / "src" / "main.py", "iniciar_sesion"),
        "Vatia Medellin": lambda: _extract_login(LEGACY_ROOT / "Bot Facturas Vatia Medellin" / "src" / "main.py", "iniciar_sesion"),
    }
    result = {}
    for key, extract in sources.items():
        found = extract()
        result[key] = found is not None
        if found and store:
            set_credentials(key, found[0], found[1])
    return result
