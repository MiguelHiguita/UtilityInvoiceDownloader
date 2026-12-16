import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime

from pathlib import Path
from core.browser import trusted_context
from core.settings import LOGS
from core.paths import long_path, save_file
from providers.base import BaseProvider

SITE_URL = "https://oficinavirtual.veolia.co"
REQUEST_TIMEOUT_SECONDS = 120
REQUEST_RETRIES = 3
REQUEST_DELAY_SECONDS = 6

REQUEST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36",
    "Accept": "*/*",
}
FORM_ACTION_PATTERN = re.compile(r'<form[^>]*\baction="([^"]*DuplicadoFactura\.php\?[^"]*)"', re.IGNORECASE)
NO_DATA_TEXT = b"No existen datos"

class UnrecognizedResponse(Exception):
    def __init__(self, body, detail="Respuesta no reconocida del portal de Veolia"):
        super().__init__(detail)
        self.body = body if isinstance(body, bytes) else str(body).encode("utf-8")

class VeoliaProvider(BaseProvider):
    name = folder_name = "Veolia"
    credential_key = None
    uses_period = False
    page_url = ""

    def fetch(self, url, data=None, headers=None):
        request_headers = dict(REQUEST_HEADERS)
        request_headers.update(headers or {})
        last_error = None
        last_body = b""
        for attempt in range(1, REQUEST_RETRIES + 1):
            try:
                request = urllib.request.Request(url, data=data, headers=request_headers, method="POST" if data is not None else "GET")
                with urllib.request.urlopen(request, context=trusted_context(), timeout=REQUEST_TIMEOUT_SECONDS) as response:
                    return response.read()
            except Exception as e:
                last_error = e
                if isinstance(e, urllib.error.HTTPError):
                    try:
                        last_body = e.read()
                    except Exception:
                        last_body = b""
                if attempt < REQUEST_RETRIES:
                    time.sleep(5 * attempt)
        if isinstance(last_error, urllib.error.HTTPError):
            raise UnrecognizedResponse(last_body or str(last_error), self.unrecognized_detail())
        raise RuntimeError(f"La consulta al portal de {self.name} falló: {last_error}")

    def unrecognized_detail(self):
        return f"Respuesta no reconocida del portal de {self.name}"

    def post_form(self, url, fields=None):
        body = urllib.parse.urlencode(fields or {}).encode("utf-8")
        return self.fetch(url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded", "Referer": self.page_url, "Origin": SITE_URL})

    def request_invoice_url(self, contract):
        answer = self.post_form(self.page_url, {"id": contract, "obtener_datos": "Obtener Factura"})
        match = FORM_ACTION_PATTERN.search(answer.decode("utf-8", "replace"))
        if not match:
            raise UnrecognizedResponse(answer, self.unrecognized_detail())
        url = match.group(1).replace("&amp;", "&")
        parts = urllib.parse.urlsplit(url)
        invoice_id = urllib.parse.parse_qs(parts.query).get("id_fac", [""])[0].strip()
        if not url.startswith(SITE_URL + "/") or "id_loc" not in parts.query:
            raise UnrecognizedResponse(answer, self.unrecognized_detail())
        if not invoice_id:
            return None, ""
        return url, invoice_id

    def download_pdf(self, url):
        content = self.post_form(url)
        if content[:4] == b"%PDF":
            return content
        if content.lstrip().startswith(NO_DATA_TEXT):
            return None
        raise UnrecognizedResponse(content, f"El archivo descargado de {self.name} no es un PDF")

    def save_raw_response(self, contract, body):
        folder = LOGS / "capturas"
        Path(long_path(folder)).mkdir(parents=True, exist_ok=True)
        path = folder / f"{self.folder_name}_{contract}_{datetime.now().strftime('%d_%m_%Y_%H_%M_%S')}.txt"
        Path(long_path(path)).write_bytes(body)
        self.logger.error(f"Contrato {contract}: respuesta no reconocida del portal; cuerpo guardado en {path}")

    def pending_rows(self, records, rows, status, detail=""):
        for record in records[len(rows):]:
            rows.append(self.make_row(record.contract, store=record.store, status=status, detail=detail))

    def download_record(self, record):
        contract = str(record.contract).strip()
        try:
            url, number = self.request_invoice_url(contract)
            if url is None:
                self.logger.warning(f"Contrato {record.contract}: {self.name} no tiene facturas para este contrato.")
                return self.make_row(record.contract, store=record.store, status="SIN FACTURAS")
            time.sleep(REQUEST_DELAY_SECONDS)
            content = self.download_pdf(url)
        except UnrecognizedResponse as e:
            self.save_raw_response(record.contract, e.body)
            return self.make_row(record.contract, store=record.store, status="ERROR", detail=str(e))
        if content is None:
            self.logger.warning(f"Contrato {record.contract}: {self.name} no tiene datos para la factura {number}.")
            return self.make_row(record.contract, store=record.store, status="SIN FACTURAS", invoice_number=number, detail="El portal no tiene datos para la factura")
        name = re.sub(r'[<>:"/\\|?*]', "_", f"factura_{record.contract}_{number}.pdf")
        save_file(self.output / name, content)
        self.logger.info(f"Contrato {record.contract}: guardada factura {number} ({len(content)} bytes).")
        return self.make_row(record.contract, store=record.store, status="OK", invoice_number=number, file=name)

    def run(self, records, download_all):
        self.logger.info(f"Iniciando descarga de {self.name}: {len(records)} contratos")
        rows = []
        for position, record in enumerate(records, start=1):
            if self.is_stopped():
                self.pending_rows(records, rows, "CANCELADO")
                break
            self.logger.info(f"[{position}/{len(records)}] Contrato {record.contract}")
            try:
                rows.append(self.download_record(record))
            except Exception as e:
                rows.append(self.make_row(record.contract, store=record.store, status="ERROR", detail=str(e)[:300]))
                self.logger.error(f"Contrato {record.contract}: {e}")
            time.sleep(REQUEST_DELAY_SECONDS)
        counts = Counter(row["status"] for row in rows)
        self.logger.info(f"Descarga finalizada: {dict(counts)}")
        return rows

class VeoliaBogotaProvider(VeoliaProvider):
    name = folder_name = "Veolia Bogota"
    page_url = SITE_URL + "/DEE/tunja"

class VeoliaCostaProvider(VeoliaProvider):
    name = folder_name = "Veolia Costa"
    page_url = SITE_URL + "/DEE/SabanaContrato"
