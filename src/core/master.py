import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import unicodedata
import warnings
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime

from core.logger import logger

PROVIDERS = ["Aguas de Manizales", "Bioagricola del Llano", "CHEC", "EMCALI", "EnerBit", "Triple A", "Vatia Bogota", "Vatia Cali", "Vatia Costa", "Vatia Medellin", "Veolia Bogota", "Veolia Costa"]

CACHE_VERSION = 1

SOURCE_SHEETS = ["Bogota", "Costa", "Cali", "Medellin"]

PROVIDER_RULES = {
    "Aguas de Manizales": ("Medellin", lambda value: value == "AGUAS DE MANIZALES"),
    "Bioagricola del Llano": ("Bogota", lambda value: "BIO" in value and "LLANO" in value),
    "CHEC": ("Medellin", lambda value: value == "CHEC"),
    "EMCALI": ("Cali", lambda value: value == "EMCALI"),
    "EnerBit": ("Bogota", lambda value: value.startswith("ENERBIT")),
    "Triple A": ("Costa", lambda value: value == "TRIPLE A"),
    "Vatia Bogota": ("Bogota", lambda value: value == "VATIA"),
    "Vatia Cali": ("Cali", lambda value: value == "VATIA"),
    "Vatia Costa": ("Costa", lambda value: value == "VATIA"),
    "Vatia Medellin": ("Medellin", lambda value: value == "VATIA"),
    "Veolia Bogota": ("Bogota", lambda value: "SERVI TUNJA" in value),
    "Veolia Costa": ("Costa", lambda value: value == "VEOLIA"),
}

CELLS_BEYOND_LAST_COLUMN = re.compile(rb'<c r="(?:[M-Z]|[A-Z]{2,3})\d+".*?(?=</row>)', re.S)
SPREADSHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
RELATIONSHIP_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

class MasterError(Exception):
    pass

@dataclass(frozen=True)
class ContractRecord:
    provider: str
    contract: str
    store: str
    city: str
    cost_center: str
    service_type: str
    sheet: str
    row: int

    @property
    def label(self):
        place = f"{self.store} ({self.city})" if self.store and self.city else (self.store or (f"({self.city})" if self.city else ""))
        return " - ".join(part for part in (self.contract, place) if part)

@dataclass
class MasterData:
    path: str
    modified: datetime
    records: dict = field(default_factory=dict)
    from_cache: bool = False

def _strip_accents(value):
    return "".join(c for c in unicodedata.normalize("NFD", value) if unicodedata.category(c) != "Mn")

def _normalize_text(value):
    if value is None:
        return ""
    return re.sub(r"\s+", " ", _strip_accents(str(value))).strip().upper()

def _normalize_header(value):
    return _normalize_text(value).replace("#", "").replace(" ", "")

def _normalize_contract(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value).strip()
    return str(value).strip()

def _clean_cell(value):
    if value is None:
        return ""
    return str(value).strip()

def _cell(row, index):
    if index is None or index >= len(row):
        return None
    return row[index]

def _find_columns(sheet_name, header):
    normalized = [_normalize_header(value) for value in header]
    def index_of(name):
        return normalized.index(name) if name in normalized else None
    columns = {
        "contract": index_of("CONTRATO"),
        "provider": index_of("COMERCIALIZADOR"),
        "store": index_of("TIENDA"),
        "city": index_of("CIUDAD"),
        "cost_center": index_of("CENTRODECOSTO"),
        "service_type": index_of("TIPOSERVICIO"),
    }
    if columns["contract"] is None:
        raise MasterError(f"La hoja '{sheet_name}' de la maestra no tiene la columna de contrato.")
    if columns["provider"] is None:
        raise MasterError(f"La hoja '{sheet_name}' de la maestra no tiene la columna de comercializador.")
    if columns["store"] is None:
        columns["store"] = next((i for i, value in enumerate(normalized) if not value), None)
    return columns

def _cache_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(base, "BotFacturasServiciosPublicos", "cache")

def _cache_path(path):
    digest = hashlib.sha1(os.path.abspath(path).lower().encode("utf-8")).hexdigest()[:16]
    return os.path.join(_cache_dir(), f"maestra_{digest}.json")

def _cache_key(path, stat):
    return {
        "version": CACHE_VERSION,
        "path": os.path.abspath(path),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }

def _read_cache(path, stat):
    cache_path = _cache_path(path)
    if not os.path.isfile(cache_path):
        return None
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("key") != _cache_key(path, stat):
            return None
        rows = data["rows"]
        for sheet_name in SOURCE_SHEETS:
            for row in rows[sheet_name]:
                if len(row) != 7:
                    raise ValueError("fila de caché inválida")
        return rows
    except Exception as e:
        logger.warning(f"Caché de la maestra no utilizable, se lee el Excel completo: {type(e).__name__}: {e}")
        return None

def _write_cache(path, stat, rows):
    cache_path = _cache_path(path)
    temp_path = f"{cache_path}.{os.getpid()}.tmp"
    try:
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        with open(temp_path, "w", encoding="utf-8") as f:
            json.dump({"key": _cache_key(path, stat), "rows": rows}, f, ensure_ascii=False)
        os.replace(temp_path, cache_path)
    except Exception as e:
        logger.warning(f"No se pudo escribir la caché de la maestra: {type(e).__name__}: {e}")
        try:
            os.remove(temp_path)
        except OSError:
            pass

def _build_trimmed_workbook(path):
    with zipfile.ZipFile(path) as archive:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        rel_ids = {sheet.get("name"): sheet.get(f"{{{RELATIONSHIP_NS}}}id") for sheet in workbook.find(f"{{{SPREADSHEET_NS}}}sheets")}
        relations = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets = {relation.get("Id"): relation.get("Target") for relation in relations}
        keep = {}
        for sheet_name in SOURCE_SHEETS:
            target = targets[rel_ids[sheet_name]]
            keep[target.lstrip("/") if target.startswith("/") else f"xl/{target}"] = sheet_name
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_STORED) as trimmed:
            for info in archive.infolist():
                name = info.filename
                if name in keep:
                    trimmed.writestr(name, CELLS_BEYOND_LAST_COLUMN.sub(b"", archive.read(name)))
                elif name.startswith("xl/worksheets/sheet") or name == "xl/calcChain.xml" or name.startswith("xl/model/"):
                    continue
                elif name.startswith("xl/worksheets/_rels/"):
                    if name.replace("_rels/", "").rsplit(".rels", 1)[0] in keep:
                        trimmed.writestr(name, archive.read(name))
                else:
                    trimmed.writestr(name, archive.read(name))
    output.seek(0)
    return output

def _extract_rows(source):
    from openpyxl import load_workbook
    workbook = None
    try:
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message="Defined names for sheet index")
                workbook = load_workbook(source, read_only=True, data_only=True)
        except Exception as e:
            raise MasterError(f"No se pudo abrir el archivo maestro: {e}") from e
        missing = [name for name in SOURCE_SHEETS if name not in workbook.sheetnames]
        if missing:
            raise MasterError(f"Al archivo maestro le faltan las hojas: {', '.join(missing)}")
        extracted = {}
        for sheet_name in SOURCE_SHEETS:
            rows = workbook[sheet_name].iter_rows(max_col=12, values_only=True)
            header = next(rows, None)
            if header is None:
                raise MasterError(f"La hoja '{sheet_name}' de la maestra está vacía.")
            columns = _find_columns(sheet_name, header)
            sheet_rows = []
            for row_number, row in enumerate(rows, start=2):
                contract = _normalize_contract(_cell(row, columns["contract"]))
                if not contract:
                    continue
                sheet_rows.append([
                    row_number,
                    _normalize_text(_cell(row, columns["provider"])),
                    contract,
                    _clean_cell(_cell(row, columns["store"])),
                    _clean_cell(_cell(row, columns["city"])),
                    _clean_cell(_cell(row, columns["cost_center"])),
                    _clean_cell(_cell(row, columns["service_type"])),
                ])
            extracted[sheet_name] = sheet_rows
        return extracted
    finally:
        if workbook is not None:
            try:
                workbook.close()
            except Exception:
                pass

def _read_excel_rows(path):
    try:
        return _extract_rows(_build_trimmed_workbook(path))
    except Exception as e:
        logger.warning(f"No se pudo leer la maestra directamente de la red, se usa una copia local: {type(e).__name__}: {e}")
    temp_dir = tempfile.mkdtemp(prefix="maestra_")
    try:
        copy_path = os.path.join(temp_dir, "maestra.xlsx")
        try:
            shutil.copy2(path, copy_path)
        except OSError as e:
            raise MasterError(f"No se pudo copiar el archivo maestro: {e}") from e
        return _extract_rows(copy_path)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

def _classify(extracted):
    records = {name: [] for name in PROVIDERS}
    seen = {name: set() for name in PROVIDERS}
    for sheet_name in SOURCE_SHEETS:
        rules = [(name, match) for name, (sheet, match) in PROVIDER_RULES.items() if sheet == sheet_name]
        for row_number, provider_value, contract, store, city, cost_center, service_type in extracted[sheet_name]:
            for provider, match in rules:
                if not match(provider_value) or contract in seen[provider]:
                    continue
                seen[provider].add(contract)
                records[provider].append(ContractRecord(
                    provider=provider,
                    contract=contract,
                    store=store,
                    city=city,
                    cost_center=cost_center,
                    service_type=service_type,
                    sheet=sheet_name,
                    row=row_number,
                ))
    return records

def load_master(path, force=False):
    if not path or not os.path.isfile(path):
        raise MasterError(f"No se encontró el archivo maestro: {path}")
    stat = os.stat(path)
    extracted = None if force else _read_cache(path, stat)
    from_cache = extracted is not None
    if extracted is None:
        extracted = _read_excel_rows(path)
        _write_cache(path, stat, extracted)
    records = _classify(extracted)
    modified = datetime.fromtimestamp(stat.st_mtime)
    return MasterData(path=str(path), modified=modified, records=records, from_cache=from_cache)
