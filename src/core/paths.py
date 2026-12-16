from pathlib import Path
import os

LONG_PREFIX = "\\\\?\\"
LONG_UNC_PREFIX = "\\\\?\\UNC\\"


def long_path(path):
    path = str(path)
    if os.name != "nt":
        return path
    if path.startswith(LONG_PREFIX):
        return path
    path = os.path.abspath(path)
    if path.startswith("\\\\"):
        return LONG_UNC_PREFIX + path[2:]
    return LONG_PREFIX + path


class FileInUseError(Exception):
    pass


def save_file(path, content):
    target = Path(long_path(path))
    try:
        if target.exists() and target.stat().st_size == len(content) and target.read_bytes() == content:
            return False
    except OSError:
        pass
    try:
        target.write_bytes(content)
    except PermissionError as e:
        raise FileInUseError(
            f"No se pudo guardar {target.name}: el archivo está abierto en otro programa o no hay permiso para reemplazarlo. "
            "Ciérralo y vuelve a descargar ese contrato."
        ) from e
    return True
