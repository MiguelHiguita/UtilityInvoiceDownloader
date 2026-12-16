import os
import re
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime
from html.parser import HTMLParser

from pathlib import Path
from core.browser import trusted_context
from core.settings import LOGS
from core.paths import long_path, save_file
from providers.base import BaseProvider

FORM_URL = os.environ.get("VATIA_BOGOTA_FORM_URL") or "https://flow.vatia.com.co/form/00000000-0000-0000-0000-000000000001"
FORM_TIMEOUT_SECONDS = 120
REQUEST_TIMEOUT_SECONDS = 120
REQUEST_RETRIES = 3
REQUEST_DELAY_SECONDS = 1
STATUS_POLL_SECONDS = 0.5

REQUEST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36",
    "Accept": "*/*",
}
READY_STATUSES = ("form-waiting", "success")
FAILED_STATUSES = ("canceled", "crashed", "error", "null")
INVOICE_TEXT = "Ver factura en PDF"
NO_DOCUMENTS_TEXT = "No hay Documentos Disponibles"
UNRECOGNIZED_DETAIL = "Respuesta no reconocida del portal de Vatia Bogotá"

class UnrecognizedResponse(Exception):
    def __init__(self, body):
        super().__init__(UNRECOGNIZED_DETAIL)
        self.body = body if isinstance(body, bytes) else str(body).encode("utf-8")

class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.text = []
        self.href = None
        self.link_text = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.link_text = []

    def handle_endtag(self, tag):
        if tag == "a" and self.href is not None:
            self.links.append((self.href, " ".join("".join(self.link_text).split())))
            self.href = None

    def handle_data(self, data):
        self.text.append(data)
        if self.href is not None:
            self.link_text.append(data)

class VatiaBogotaProvider(BaseProvider):
    name = folder_name = "Vatia Bogota"
    credential_key = None
    uses_period = False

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
            raise UnrecognizedResponse(last_body or str(last_error))
        raise RuntimeError(f"La consulta al portal de Vatia Bogotá falló: {last_error}")

    def request_invoice_link(self, contract):
        boundary = "----BotFacturasBoundary"
        body = f'--{boundary}\r\nContent-Disposition: form-data; name="field-0"\r\n\r\n{contract}\r\n--{boundary}--\r\n'.encode("utf-8")
        answer = self.fetch(FORM_URL, data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            waiting_url = json.loads(answer)["formWaitingUrl"]
            parts = urllib.parse.urlsplit(waiting_url)
        except (ValueError, KeyError, TypeError):
            raise UnrecognizedResponse(answer)
        status_url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path + "/n8n-execution-status", parts.query, ""))
        deadline = time.monotonic() + FORM_TIMEOUT_SECONDS
        while True:
            status = self.fetch(status_url).decode("utf-8", "replace").strip()
            if status in READY_STATUSES:
                break
            if status in FAILED_STATUSES:
                raise UnrecognizedResponse(status)
            if time.monotonic() >= deadline:
                raise TimeoutError(f"El portal de Vatia Bogotá no respondió en {FORM_TIMEOUT_SECONDS}s.")
            time.sleep(STATUS_POLL_SECONDS)
        page = self.fetch(waiting_url)
        parser = PageParser()
        parser.feed(page.decode("utf-8", "replace"))
        for href, text in parser.links:
            if INVOICE_TEXT in text and href:
                return urllib.parse.urljoin(waiting_url, href)
        if NO_DOCUMENTS_TEXT in " ".join(" ".join(parser.text).split()):
            return None
        raise UnrecognizedResponse(page)

    def download_pdf(self, url):
        last_error = None
        for attempt in range(1, REQUEST_RETRIES + 1):
            try:
                request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(request, context=trusted_context(), timeout=REQUEST_TIMEOUT_SECONDS) as response:
                    content = response.read()
                    disposition = response.headers.get("Content-Disposition") or ""
                if content[:4] != b"%PDF":
                    raise ValueError("el archivo descargado no es un PDF")
                match = re.search(r'filename="?([^";]+)"?', disposition)
                return content, (match.group(1).strip() if match else "")
            except Exception as e:
                last_error = e
                if attempt < REQUEST_RETRIES:
                    time.sleep(5 * attempt)
        raise RuntimeError(f"No se pudo descargar el PDF: {last_error}")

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
            link = self.request_invoice_link(record.contract)
        except UnrecognizedResponse as e:
            self.save_raw_response(record.contract, e.body)
            return self.make_row(record.contract, store=record.store, status="ERROR", detail=UNRECOGNIZED_DETAIL)
        if link is None:
            self.logger.warning(f"Contrato {record.contract}: Vatia no tiene documentos disponibles para este Id Cliente.")
            return self.make_row(record.contract, store=record.store, status="SIN FACTURAS")
        content, server_name = self.download_pdf(link)
        number = re.sub(r"\.pdf$", "", server_name, flags=re.IGNORECASE) or "sin_numero"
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
