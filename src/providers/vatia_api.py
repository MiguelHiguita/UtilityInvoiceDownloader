import re
import json
import time
import base64
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta

from selenium.common.exceptions import WebDriverException

from pathlib import Path
from core.browser import (
    ElementLocator, InteractionOptions, trusted_context, open_driver, close_driver,
    interact_with_element, requires_login,
)
from core.settings import LOGS
from core.paths import long_path, save_file
from providers.base import BaseProvider

LOGIN_URL = "https://numrot7.net/vatia/login"
COMPANY_IDENTIFIER = "VatiaProduccion"
DOCUMENT_IDENTIFIER = "facturadigital"
SEARCH_URL = "https://www.numrot.net/nrwebDocument/api/Document/GetInfoDocument"
DOWNLOAD_URL = "https://www.numrot.net/nrwebDocument/api/Document/DownloadFilesFromWeb"
SEARCH_DAYS = 180
LOGIN_TIMEOUT = 30
LOGIN_ATTEMPTS = 3
CREDENTIAL_ERRORS = ("incorrect", "inválid", "invalid", "bloquead", "no coinciden")
REQUEST_TIMEOUT_SECONDS = 120
REQUEST_RETRIES = 3
REQUEST_DELAY_SECONDS = 1

USER_INPUT = "//input[@formcontrolname='user']"
PASSWORD_INPUT = "//input[@formcontrolname='password']"
SUBMIT_BUTTON = "//input[@type='submit' and @name='IngresarBtn']"
USER_MENU = "//a[@id='navbarDropdownUser']"
LOGOUT_LINK = "//a[@id='Logout']"

class VatiaApiProvider(BaseProvider):
    uses_period = False

    def wait_for_token(self, driver, timeout=LOGIN_TIMEOUT):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            token = driver.execute_script("return sessionStorage.getItem('token');")
            if token and len(token) > 50:
                return token.strip('"')
            time.sleep(1)
        raise TimeoutError(f"No se obtuvo la sesión de {self.name} en {timeout}s.")

    def request(self, url, token, body=None, timeout=REQUEST_TIMEOUT_SECONDS):
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://numrot7.net",
            "Referer": "https://numrot7.net/",
            "User-Agent": "Mozilla/5.0",
        }
        data = None
        if body is not None:
            headers.update({"Content-Type": "application/json", "X-Company-Identifier": COMPANY_IDENTIFIER, "X-Language": "es"})
            data = json.dumps(body).encode("utf-8")
        last_error = None
        for attempt in range(1, REQUEST_RETRIES + 1):
            try:
                request = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
                with urllib.request.urlopen(request, context=trusted_context(), timeout=timeout) as response:
                    return response.read()
            except Exception as e:
                last_error = e
                if getattr(e, "code", None) in (400, 401, 403, 404):
                    break
                if attempt < REQUEST_RETRIES:
                    time.sleep(5 * attempt)
        raise RuntimeError(f"{url} falló: {last_error}")

    def find_latest_invoice(self, token, contract):
        body = {
            "CompanyIdentifier": COMPANY_IDENTIFIER,
            "DocumentIdentifier": DOCUMENT_IDENTIFIER,
            "PageNumber": 1,
            "InitialDate": (date.today() - timedelta(days=SEARCH_DAYS)).isoformat(),
            "FinalDate": date.today().isoformat(),
            "GlobalSearch": contract,
            "SpecificSearch": {},
            "FilterValidityRadian": False,
            "RadianSearch": {},
            "CompanyCode": "",
            "CountryCode": "",
            "AdditionalNit": None,
            "FilterPaymentStatus": "-1",
        }
        response = json.loads(self.request(SEARCH_URL, token, body))
        invoices = []
        for result in response.get("Results") or []:
            fields = {}
            for field in result.get("Value") or []:
                fields.setdefault(field.get("FieldType"), field.get("FieldValue"))
                fields.setdefault(field.get("FieldName"), field.get("FieldValue"))
            if str(fields.get("DocumentoIdInterno") or "").strip() != contract:
                continue
            invoices.append({
                "number": str(fields.get("NumeroDocumento") or ""),
                "document_id": fields.get("IdDocumento"),
                "value": fields.get("ValorTotalDecimal"),
                "customer": fields.get("NombreCliente"),
                "customer_nit": str(fields.get("ClienteNit") or ""),
                "company_nit": str(result.get("Key") or "").split("_")[0],
            })
        if not invoices:
            return None
        return max(invoices, key=lambda invoice: (int("".join(filter(str.isdigit, invoice["number"])) or 0), invoice["number"]))

    def download_invoice_pdf(self, token, invoice):
        body = {
            "CompanyIdentifier": COMPANY_IDENTIFIER,
            "DocumentIdentifier": DOCUMENT_IDENTIFIER,
            "IdDocuments": [invoice["document_id"]],
            "NombreCliente": [invoice["customer"]],
            "ClienteNit": [invoice["customer_nit"]],
            "EmpresaNit": [invoice["company_nit"]],
            "isPDF": True,
            "isXML": False,
            "isAttach": False,
        }
        answer = json.loads(self.request(DOWNLOAD_URL, token, body) or b"[]")
        files = [item for item in (answer if isinstance(answer, list) else [answer]) if isinstance(item, dict) and item.get("fileContent")]
        if not files:
            raise ValueError(f"el portal no devolvió el PDF: {str(answer)[:200]}")
        content = base64.b64decode(files[0]["fileContent"])
        if content[:4] != b"%PDF":
            raise ValueError("el archivo descargado no es un PDF")
        return content

    def login(self, driver, username, password):
        driver.execute_script("window.sessionStorage.clear(); window.localStorage.clear();")
        driver.delete_all_cookies()
        driver.refresh()
        if requires_login(driver, ElementLocator("xpath", USER_INPUT), timeout=30):
            self.logger.info("Sesión no iniciada, haciendo login...")
            interact_with_element(driver, ElementLocator("xpath", USER_INPUT), InteractionOptions(send_text=username, clear=True))
            interact_with_element(driver, ElementLocator("xpath", PASSWORD_INPUT), InteractionOptions(send_text=password, clear=True))
            time.sleep(1)
            interact_with_element(driver, ElementLocator("xpath", SUBMIT_BUTTON), InteractionOptions(click=True))
        else:
            self.logger.info("Sesión ya iniciada, se omite el login.")

    def capture_failure(self, driver):
        folder = LOGS / "capturas"
        Path(long_path(folder)).mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%d_%m_%Y_%H_%M_%S")
        path = folder / f"{self.folder_name}_{stamp}.png"
        counter = 1
        while path.exists():
            counter += 1
            path = folder / f"{self.folder_name}_{stamp}_{counter}.png"
        try:
            driver.save_screenshot(str(path))
        except Exception as e:
            self.logger.warning(f"No se pudo guardar la captura: {e}")
        try:
            text = driver.execute_script("return document.body.innerText;") or ""
        except Exception:
            text = ""
        text = re.sub(r"\s+", " ", text).strip()
        try:
            url = driver.current_url
        except Exception:
            url = ""
        self.logger.warning(f"Sin sesión en {self.name} | URL: {url} | Página: {text[:300]} | Captura: {path}")
        return path, text

    def start_session(self, driver, username, password):
        path = ""
        for attempt in range(1, LOGIN_ATTEMPTS + 1):
            if attempt > 1:
                self.logger.info(f"Reintentando inicio de sesión en {self.name} (intento {attempt} de {LOGIN_ATTEMPTS})")
                driver.get(LOGIN_URL)
            try:
                self.login(driver, username, password)
                return self.wait_for_token(driver)
            except (TimeoutError, WebDriverException):
                path, text = self.capture_failure(driver)
                lowered = text.lower()
                if any(marker in lowered for marker in CREDENTIAL_ERRORS):
                    raise RuntimeError(f"El portal rechazó el inicio de sesión de {self.name}: {text[:200]} (captura en {path})")
        raise TimeoutError(f"No se obtuvo la sesión de {self.name} en {LOGIN_TIMEOUT}s tras {LOGIN_ATTEMPTS} intentos (captura en {path})")

    def logout(self, driver):
        try:
            interact_with_element(driver, ElementLocator("xpath", USER_MENU), InteractionOptions(click=True, timeout=5, max_attempts=1))
            interact_with_element(driver, ElementLocator("xpath", LOGOUT_LINK), InteractionOptions(click=True, timeout=5, max_attempts=1))
            time.sleep(2)
            self.logger.info(f"Sesión de {self.name} cerrada con el enlace 'Cerrar sesión' ({LOGOUT_LINK}).")
        except Exception as e:
            self.logger.warning(f"No se pudo cerrar la sesión de {self.name} desde el portal: {str(e).splitlines()[0] if str(e) else type(e).__name__}")
        try:
            driver.execute_script("window.sessionStorage.clear(); window.localStorage.clear();")
            driver.delete_all_cookies()
        except Exception as e:
            self.logger.warning(f"No se pudo limpiar la sesión local de {self.name}: {e}")

    def pending_rows(self, records, rows, status, detail=""):
        for record in records[len(rows):]:
            rows.append(self.make_row(record.contract, store=record.store, status=status, detail=detail))

    def download_record(self, token, record):
        invoice = self.find_latest_invoice(token, record.contract)
        if invoice is None:
            self.logger.warning(f"Contrato {record.contract}: sin facturas en los últimos {SEARCH_DAYS} días.")
            return self.make_row(record.contract, store=record.store, status="SIN FACTURAS")
        content = self.download_invoice_pdf(token, invoice)
        name = re.sub(r'[<>:"/\\|?*]', "_", f"factura_{record.contract}_{invoice['number']}.pdf")
        save_file(self.output / name, content)
        self.logger.info(f"Contrato {record.contract}: guardada factura {invoice['number']} (valor {invoice['value']}, {len(content)} bytes).")
        return self.make_row(
            record.contract, store=record.store, status="OK", invoice_number=invoice["number"],
            value=invoice["value"], file=name, detail=invoice["customer"] or "",
        )

    def run(self, records, download_all):
        username, password = self.get_credentials()
        self.logger.info(f"Iniciando descarga de {self.name}: {len(records)} contratos")
        rows = []
        if self.is_stopped():
            self.pending_rows(records, rows, "CANCELADO")
            return rows
        driver = None
        token = None
        try:
            driver = open_driver(LOGIN_URL)
            token = self.start_session(driver, username, password)
            for position, record in enumerate(records, start=1):
                if self.is_stopped():
                    self.pending_rows(records, rows, "CANCELADO")
                    break
                self.logger.info(f"[{position}/{len(records)}] Contrato {record.contract}")
                try:
                    rows.append(self.download_record(token, record))
                except Exception as e:
                    rows.append(self.make_row(record.contract, store=record.store, status="ERROR", detail=str(e)[:300]))
                    self.logger.error(f"Contrato {record.contract}: {e}")
                time.sleep(REQUEST_DELAY_SECONDS)
        except Exception as e:
            self.logger.error(f"Ocurrió un error al descargar las facturas de {self.name}: {e}", exc_info=True)
            self.pending_rows(records, rows, "ERROR", str(e)[:300])
        finally:
            if driver is not None and token:
                self.logout(driver)
            close_driver(driver)
        counts = Counter(row["status"] for row in rows)
        self.logger.info(f"Descarga finalizada: {dict(counts)}")
        return rows

class VatiaCaliProvider(VatiaApiProvider):
    name = folder_name = credential_key = "Vatia Cali"

class VatiaCostaProvider(VatiaApiProvider):
    name = folder_name = credential_key = "Vatia Costa"

class VatiaMedellinProvider(VatiaApiProvider):
    name = folder_name = credential_key = "Vatia Medellin"
