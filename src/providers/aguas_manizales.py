import re
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime

from pathlib import Path
from core.browser import trusted_context
from core.settings import LOGS
from core.paths import long_path, save_file
from providers.base import BaseProvider

BASE_URL = "https://portal.aguasdemanizales.com.co/FacAguas"
REQUEST_TIMEOUT_SECONDS = 120
REQUEST_RETRIES = 3
REQUEST_DELAY_SECONDS = 6.5
PERIODS_TO_SCAN = 6

REQUEST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36",
    "Accept": "*/*",
}
UNRECOGNIZED_DETAIL = "Respuesta no reconocida del portal de Aguas de Manizales"

class UnrecognizedResponse(Exception):
    def __init__(self, body):
        super().__init__(UNRECOGNIZED_DETAIL)
        self.body = body if isinstance(body, bytes) else str(body).encode("utf-8")

class AguasManizalesProvider(BaseProvider):
    name = folder_name = "Aguas de Manizales"
    credential_key = None
    uses_period = False

    def fetch(self, url):
        last_error = None
        last_body = b""
        for attempt in range(1, REQUEST_RETRIES + 1):
            try:
                request = urllib.request.Request(url, headers=REQUEST_HEADERS)
                with urllib.request.urlopen(request, context=trusted_context(), timeout=REQUEST_TIMEOUT_SECONDS) as response:
                    return response.status, response.read() 
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return 404, b""
                last_error = e
                try:
                    last_body = e.read()
                except Exception:
                    last_body = b""
            except Exception as e:
                last_error = e
            if attempt < REQUEST_RETRIES:
                time.sleep(5 * attempt)
        if isinstance(last_error, urllib.error.HTTPError):
            raise UnrecognizedResponse(last_body or str(last_error))
        raise RuntimeError(f"La consulta al portal de Aguas de Manizales falló: {last_error}")

    def candidate_periods(self):
        now = datetime.now()
        year, month = now.year, now.month
        periods = []
        for _ in range(PERIODS_TO_SCAN):
            month -= 1
            if month == 0:
                year, month = year - 1, 12
            periods.append(f"{year}{month:02d}")
        return periods

    def download_pdf(self, contract, period):
        url = f"{BASE_URL}/{period}/{contract}-{period}-AGUASDEMANIZALES.pdf"
        status, content = self.fetch(url)
        if status == 404:
            return None
        if status != 200:
            raise UnrecognizedResponse(content or f"HTTP {status}")
        if content[:4] != b"%PDF":
            raise ValueError("el archivo descargado no es un PDF")
        return content

    def find_latest_invoice(self, contract):
        for position, period in enumerate(self.candidate_periods()):
            if position:
                time.sleep(REQUEST_DELAY_SECONDS)
            content = self.download_pdf(contract, period)
            if content is not None:
                return period, content
        return None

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
        try:
            found = self.find_latest_invoice(record.contract)
        except UnrecognizedResponse as e:
            self.save_raw_response(record.contract, e.body)
            return self.make_row(record.contract, store=record.store, status="ERROR", detail=UNRECOGNIZED_DETAIL)
        if found is None:
            self.logger.warning(f"Contrato {record.contract}: Aguas de Manizales no tiene facturas en los últimos {PERIODS_TO_SCAN} períodos.")
            return self.make_row(record.contract, store=record.store, status="SIN FACTURAS")
        period, content = found
        name = re.sub(r'[<>:"/\\|?*]', "_", f"factura_{record.contract}_{period}.pdf")
        save_file(self.output / name, content)
        self.logger.info(f"Contrato {record.contract}: guardada factura {period} ({len(content)} bytes).")
        return self.make_row(record.contract, store=record.store, status="OK", period=period, file=name)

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
