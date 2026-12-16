import re
import time
from collections import Counter

import requests
from requests.adapters import HTTPAdapter

from core.browser import trusted_context
from core.paths import save_file
from providers.base import BaseProvider

BASE_URL = "https://facturacion.bioagricoladelllano.com.co/"
ORIGIN_URL = "https://facturacion.bioagricoladelllano.com.co"
QUERY_URL = "https://transactional.llanogas.com/kiosko/obtenerFacturas/{code}"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 Edg/124.0.0.0"

CONTRACT_PREFIX = "0"
CODE_LENGTH = 12
REQUEST_TIMEOUT_SECONDS = 120
REQUEST_RETRIES = 3
RETRY_WAIT_SECONDS = 5

class TrustedAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        kwargs["ssl_context"] = trusted_context()
        super().init_poolmanager(*args, **kwargs)

class BioagricolaProvider(BaseProvider):
    name = "Bioagricola del Llano"
    folder_name = "Bioagricola del Llano"
    credential_key = None
    uses_period = False

    def create_session(self):
        session = requests.Session()
        session.mount("https://", TrustedAdapter())
        session.headers.update({
            "User-Agent": USER_AGENT,
            "Referer": BASE_URL,
            "Origin": ORIGIN_URL,
            "Accept": "*/*",
        })
        return session

    def query_invoices(self, session, code):
        last_error = ""
        for attempt in range(1, REQUEST_RETRIES + 1):
            try:
                response = session.get(QUERY_URL.format(code=code), timeout=REQUEST_TIMEOUT_SECONDS)
                if response.status_code != 200:
                    raise RuntimeError(f"HTTP {response.status_code}")
                data = response.json()
                if not isinstance(data, list):
                    raise RuntimeError("la respuesta no es una lista")
                return [item for item in data if item.get("codigo_aseo") in (None, code)]
            except Exception as e:
                last_error = str(e)
                self.logger.error(f"Consulta {code} intento {attempt}/{REQUEST_RETRIES} falló:\n\n {last_error} \n\n", exc_info=True)
                if attempt < REQUEST_RETRIES:
                    time.sleep(RETRY_WAIT_SECONDS * attempt)
        raise RuntimeError(last_error)

    def download_invoice(self, session, item):
        if item.get("segmento") == "GAS":
            request_args = {
                "data": {
                    "POST_PR_INT_NUMERO_FACTURA": item.get("codigo_gas"),
                    "POST_PR_STR_INT_EMPRESA": item.get("emp"),
                }
            }
        else:
            request_args = {
                "json": {
                    "jndi": item.get("jndi"),
                    "format": item.get("format"),
                    "reportName": f"{item.get('path')}{item.get('reportname')}",
                    "parameters": {
                        "PR_STR_CODIGO_USUARIO": item.get("nro_factura"),
                        "PR_STR_IMAGES_PATH": item.get("path"),
                    },
                }
            }
        last_error = ""
        for attempt in range(1, REQUEST_RETRIES + 1):
            try:
                response = session.post(item["url"], timeout=REQUEST_TIMEOUT_SECONDS, **request_args)
                if response.status_code != 200:
                    raise RuntimeError(f"HTTP {response.status_code}")
                content = response.content
                if content[:4] != b"%PDF":
                    raise RuntimeError(f"la respuesta no es un PDF (content-type={response.headers.get('Content-Type')}, primeros bytes={content[:30]!r})")
                return content
            except Exception as e:
                last_error = str(e)
                self.logger.error(f"Descarga factura {item.get('nro_factura')} intento {attempt}/{REQUEST_RETRIES} falló:\n\n {last_error} \n\n", exc_info=True)
                if attempt < REQUEST_RETRIES:
                    time.sleep(RETRY_WAIT_SECONDS * attempt)
        raise RuntimeError(last_error)

    def process_contract(self, session, record):
        contract = record.contract
        store = record.store
        code = f"{CONTRACT_PREFIX}{contract}"
        if len(code) != CODE_LENGTH:
            detail = f"El código '{code}' tiene {len(code)} caracteres y se esperaban {CODE_LENGTH}."
            self.logger.error(f"Contrato {contract}: {detail}")
            return [self.make_row(contract, store, "CODIGO INVALIDO", detail=detail)]
        try:
            invoices = self.query_invoices(session, code)
        except Exception as e:
            self.logger.error(f"Contrato {contract}: no se pudo consultar:\n\n {str(e)} \n\n", exc_info=True)
            return [self.make_row(contract, store, "ERROR", detail=f"Consulta: {e}")]
        if not invoices:
            self.logger.info(f"Contrato {contract}: sin facturas.")
            return [self.make_row(contract, store, "SIN FACTURAS", detail="La consulta no devolvió facturas.")]
        results = []
        for index, item in enumerate(invoices, start=1):
            number = item.get("nro_factura")
            period = item.get("periodo")
            row_args = {
                "period": period if period is not None else "",
                "invoice_number": number if number is not None else "",
                "value": item.get("total_factura") if item.get("total_factura") is not None else "",
                "due_date": item.get("limite_pago") if item.get("limite_pago") is not None else "",
            }
            try:
                content = self.download_invoice(session, item)
                suffix = number if number else (re.sub(r"[^\w\-.]", "_", str(period)) if period else index)
                filename = re.sub(r"[^\w\-.]", "_", f"factura_{code}_{suffix}.pdf")
                path = self.output / filename
                save_file(path, content)
                self.logger.info(f"Contrato {contract}: factura {number} guardada en {path} ({len(content)} bytes).")
                results.append(self.make_row(contract, store, "OK", file=filename, **row_args))
            except Exception as e:
                self.logger.error(f"Contrato {contract}: no se pudo descargar la factura {number}:\n\n {str(e)} \n\n", exc_info=True)
                results.append(self.make_row(contract, store, "ERROR", detail=f"Descarga: {e}", **row_args))
        return results

    def run(self, records, download_all):
        self.logger.info(f"Iniciando descarga de Bioagricola del Llano: {len(records)} contratos")
        rows = []
        session = self.create_session()
        for position, record in enumerate(records):
            if self.is_stopped():
                self.logger.info("Descarga cancelada por el usuario.")
                for pending in records[position:]:
                    rows.append(self.make_row(pending.contract, pending.store, "CANCELADO", detail="Proceso cancelado por el usuario."))
                break
            try:
                rows.extend(self.process_contract(session, record))
            except Exception as e:
                self.logger.error(f"Contrato {record.contract}: error inesperado:\n\n {str(e)} \n\n", exc_info=True)
                rows.append(self.make_row(record.contract, record.store, "ERROR", detail=str(e)))
        counts = dict(Counter(row["status"] for row in rows))
        self.logger.info(f"Descarga finalizada: {counts}")
        return rows
