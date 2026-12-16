import re
import time
from collections import Counter
from datetime import datetime

import requests
from requests.adapters import HTTPAdapter

from pathlib import Path
from core.browser import trusted_context
from core.settings import LOGS
from core.paths import long_path, save_file
from providers.base import BaseProvider

BASE_URL = "https://checweb.cadenaportalgestion.com"
LOGIN_URL = f"{BASE_URL}/SegUsuario/Login"
LOGOUT_URL = f"{BASE_URL}/SegUsuario/LogOut"
HOME_URL = f"{BASE_URL}/Home/Index"
CONSULTATION_URL = f"{BASE_URL}/EPM/_Consulta?Id=0"
ACCOUNTS_URL = f"{BASE_URL}/EPM/GetAllAcount"
INVOICES_URL = f"{BASE_URL}/EPM/GetAll"
SAVE_QUERY_URL = f"{BASE_URL}/EPM/GuardarConsulta"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
REQUEST_TIMEOUT_SECONDS = 120
REQUEST_RETRIES = 3
REQUEST_DELAY_SECONDS = 3
PAGE_SIZE = 100
MAX_PAGES = 50
LOGIN_OK = "OK"
UNRECOGNIZED_DETAIL = "Respuesta no reconocida del portal de CHEC"
LOGIN_FAILED_DETAIL = "El portal de CHEC rechazó el inicio de sesión (revise usuario y contraseña; puede requerir código de seguridad). No se reintentó."

class UnrecognizedResponse(Exception):
    def __init__(self, body):
        super().__init__(UNRECOGNIZED_DETAIL)
        self.body = body if isinstance(body, bytes) else str(body).encode("utf-8")

class LoginRejected(Exception):
    pass

class TrustedAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        kwargs["ssl_context"] = trusted_context()
        super().init_poolmanager(*args, **kwargs)

class ChecProvider(BaseProvider):
    name = folder_name = "CHEC"
    credential_key = "CHEC"
    uses_period = False

    def create_session(self):
        session = requests.Session()
        session.mount("https://", TrustedAdapter())
        session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Referer": LOGIN_URL,
            "Origin": BASE_URL,
        })
        return session

    def fetch(self, session, method, url, **kwargs):
        last_error = None
        for attempt in range(1, REQUEST_RETRIES + 1):
            try:
                response = session.request(method, url, timeout=REQUEST_TIMEOUT_SECONDS, allow_redirects=False, **kwargs)
            except Exception as e:
                last_error = e
                if attempt < REQUEST_RETRIES:
                    time.sleep(5 * attempt)
                continue
            if response.status_code >= 500:
                last_error = RuntimeError(f"HTTP {response.status_code}")
                last_body = response.content
                if attempt < REQUEST_RETRIES:
                    time.sleep(5 * attempt)
                    continue
                raise UnrecognizedResponse(last_body)
            if response.status_code != 200:
                raise UnrecognizedResponse(response.content or f"HTTP {response.status_code}")
            return response
        raise RuntimeError(f"La consulta al portal de CHEC falló: {last_error}")

    def fetch_json(self, session, url, data):
        response = self.fetch(session, "POST", url, data=data, headers={"X-Requested-With": "XMLHttpRequest"})
        if "json" not in (response.headers.get("Content-Type") or "").lower():
            raise UnrecognizedResponse(response.content)
        try:
            payload = response.json()
        except ValueError:
            raise UnrecognizedResponse(response.content)
        if not isinstance(payload, dict) or not isinstance(payload.get("Data"), list):
            raise UnrecognizedResponse(response.content)
        return payload

    def login(self, session, username, password):
        self.fetch(session, "GET", LOGIN_URL)
        time.sleep(REQUEST_DELAY_SECONDS)
        try:
            response = session.post(
                LOGIN_URL,
                json={"model": {"Usuario": username, "Contrasena": password}},
                headers={"X-Requested-With": "XMLHttpRequest"},
                timeout=REQUEST_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
        except Exception as e:
            raise LoginRejected(f"No se pudo iniciar sesión en CHEC: {type(e).__name__}")
        try:
            answer = response.json() if response.status_code == 200 else None
        except ValueError:
            answer = response.text.strip()
        if answer != LOGIN_OK:
            raise LoginRejected(LOGIN_FAILED_DETAIL)

    def open_home(self, session):
        time.sleep(REQUEST_DELAY_SECONDS)
        response = self.fetch(session, "GET", HOME_URL)
        if "html" not in (response.headers.get("Content-Type") or "").lower():
            raise UnrecognizedResponse(response.content)
        match = re.search(r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', response.text)
        time.sleep(REQUEST_DELAY_SECONDS)
        consultation = self.fetch(session, "POST", CONSULTATION_URL, headers={"X-Requested-With": "XMLHttpRequest"})
        if "html" not in (consultation.headers.get("Content-Type") or "").lower():
            raise UnrecognizedResponse(consultation.content)
        return match.group(1) if match else None

    def logout(self, session, token):
        if not token:
            self.logger.warning("No se encontró el token para cerrar sesión en CHEC.")
            return
        try:
            session.post(
                LOGOUT_URL,
                data={"__RequestVerificationToken": token, "user_opt": "loginId"},
                timeout=REQUEST_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
            self.logger.info("Sesión de CHEC cerrada.")
        except Exception as e:
            self.logger.warning(f"No se pudo cerrar la sesión de CHEC: {type(e).__name__}")

    def list_accounts(self, session):
        time.sleep(REQUEST_DELAY_SECONDS)
        payload = self.fetch_json(session, ACCOUNTS_URL, {"sort": "", "page": 1, "pageSize": PAGE_SIZE, "group": "", "filter": ""})
        return {str(item.get("RelacionId", "")).strip() for item in payload["Data"] if isinstance(item, dict)}

    def list_invoices(self, session):
        invoices = []
        for page in range(1, MAX_PAGES + 1):
            time.sleep(REQUEST_DELAY_SECONDS)
            payload = self.fetch_json(session, INVOICES_URL, {"sort": "", "page": page, "pageSize": PAGE_SIZE, "group": "", "filter": ""})
            invoices.extend(item for item in payload["Data"] if isinstance(item, dict))
            total = payload.get("Total")
            if not payload["Data"] or not isinstance(total, int) or len(invoices) >= total:
                break
        return invoices

    def latest_invoice(self, invoices, contract):
        mine = [item for item in invoices if str(item.get("Nro_Cuenta", "")).strip() == contract]
        if not mine:
            return None
        return max(mine, key=lambda item: (str(item.get("Fecha_Factura") or ""), int(item.get("Id") or 0)))

    def download_pdf(self, session, invoice):
        url = str(invoice.get("URL") or "")
        if not url:
            raise UnrecognizedResponse(str(invoice))
        url = re.sub(r"^http://", "https://", url)
        time.sleep(REQUEST_DELAY_SECONDS)
        try:
            session.post(
                SAVE_QUERY_URL,
                json={"referenciaaPago": invoice.get("Identificador_Descarga"), "numeroContrato": invoice.get("Identificador_Descarga")},
                headers={"X-Requested-With": "XMLHttpRequest"},
                timeout=REQUEST_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
        except Exception as e:
            self.logger.warning(f"No se pudo registrar la consulta en CHEC: {type(e).__name__}")
        last_error = None
        for attempt in range(1, REQUEST_RETRIES + 1):
            try:
                response = requests.Session()
                response.mount("https://", TrustedAdapter())
                answer = response.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=REQUEST_TIMEOUT_SECONDS)
                if answer.status_code != 200:
                    raise RuntimeError(f"HTTP {answer.status_code}")
                content = answer.content
                break
            except Exception as e:
                last_error = e
                if attempt < REQUEST_RETRIES:
                    time.sleep(5 * attempt)
        else:
            raise RuntimeError(f"No se pudo descargar el PDF: {last_error}")
        if content[:4] != b"%PDF":
            raise ValueError("el archivo descargado no es un PDF")
        return content

    def save_raw_response(self, label, body):
        folder = LOGS / "capturas"
        Path(long_path(folder)).mkdir(parents=True, exist_ok=True)
        path = folder / f"{self.folder_name}_{label}_{datetime.now().strftime('%d_%m_%Y_%H_%M_%S')}.txt"
        Path(long_path(path)).write_bytes(body)
        self.logger.error(f"{label}: respuesta no reconocida del portal; cuerpo guardado en {path}")

    def pending_rows(self, records, rows, status, detail=""):
        for record in records[len(rows):]:
            rows.append(self.make_row(record.contract, store=record.store, status=status, detail=detail))

    def download_record(self, session, record, accounts, invoices):
        invoice = self.latest_invoice(invoices, record.contract)
        if invoice is None:
            if record.contract in accounts:
                self.logger.warning(f"Contrato {record.contract}: CHEC no tiene facturas para esta cuenta.")
                return self.make_row(record.contract, store=record.store, status="SIN FACTURAS")
            self.logger.error(f"Contrato {record.contract}: la cuenta no está asociada al usuario del portal de CHEC.")
            return self.make_row(record.contract, store=record.store, status="ERROR", detail="La cuenta no está asociada al usuario del portal de CHEC")
        try:
            content = self.download_pdf(session, invoice)
        except UnrecognizedResponse as e:
            self.save_raw_response(record.contract, e.body)
            return self.make_row(record.contract, store=record.store, status="ERROR", detail=UNRECOGNIZED_DETAIL)
        number = str(invoice.get("Documento") or "").strip() or "sin_numero"
        name = re.sub(r'[<>:"/\\|?*]', "_", f"factura_{record.contract}_{number}.pdf")
        save_file(self.output / name, content)
        match = re.search(r"_(\d{6})\.pdf$", str(invoice.get("Nombre_Archivo") or ""), re.IGNORECASE)
        period = match.group(1) if match else str(invoice.get("Fecha_Factura") or "")[:7].replace("-", "")
        self.logger.info(f"Contrato {record.contract}: guardada factura {number} ({len(content)} bytes).")
        return self.make_row(
            record.contract, store=record.store, status="OK", period=period, invoice_number=number,
            value=str(invoice.get("TotalPagar") or ""), due_date=str(invoice.get("Fecha_Vencimiento") or ""), file=name,
        )

    def run(self, records, download_all):
        username, password = self.get_credentials()
        self.logger.info(f"Iniciando descarga de {self.name}: {len(records)} contratos")
        rows = []
        if self.is_stopped():
            self.pending_rows(records, rows, "CANCELADO")
            return rows
        session = self.create_session()
        token = None
        logged_in = False
        try:
            self.login(session, username, password)
            logged_in = True
            token = self.open_home(session)
            accounts = self.list_accounts(session)
            invoices = self.list_invoices(session)
            for position, record in enumerate(records, start=1):
                if self.is_stopped():
                    self.pending_rows(records, rows, "CANCELADO")
                    break
                self.logger.info(f"[{position}/{len(records)}] Contrato {record.contract}")
                try:
                    rows.append(self.download_record(session, record, accounts, invoices))
                except Exception as e:
                    rows.append(self.make_row(record.contract, store=record.store, status="ERROR", detail=str(e)[:300]))
                    self.logger.error(f"Contrato {record.contract}: {e}")
                time.sleep(REQUEST_DELAY_SECONDS)
        except UnrecognizedResponse as e:
            self.save_raw_response("general", e.body)
            self.pending_rows(records, rows, "ERROR", UNRECOGNIZED_DETAIL)
        except Exception as e:
            self.logger.error(f"Ocurrió un error al descargar las facturas de {self.name}: {e}")
            self.pending_rows(records, rows, "ERROR", str(e)[:300])
        finally:
            if logged_in:
                self.logout(session, token)
            session.close()
        counts = Counter(row["status"] for row in rows)
        self.logger.info(f"Descarga finalizada: {dict(counts)}")
        return rows
