import re
import tempfile
import time
from collections import Counter
from datetime import datetime

from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

from pathlib import Path
from core.browser import close_driver, configure_downloads, open_driver
from core.settings import LOGS
from core.paths import long_path, save_file
from providers.base import BaseProvider

TRIPLE_A_URL = "https://portal.aaa.com.co/facturas"
INPUT_CONTRACT = "subscriptionId"
SEARCH_BUTTON = "following::button[1]"
INVOICE_ROWS_SCRIPT = r"""
    return Array.from(document.querySelectorAll('div[role=row][data-id]')).map(function(row){
        var cells = {};
        row.querySelectorAll('[role=gridcell]').forEach(function(cell){ cells[cell.getAttribute('data-field')] = (cell.innerText || '').trim(); });
        return {id: row.getAttribute('data-id'), cells: cells};
    });
"""
PRINT_BUTTON = ".//button[@aria-label='Imprimir']"
LOADING_TEXT = "Obteniendo facturas"
NO_INVOICES_MARKERS = ("no se encontr", "no existe", "no hay facturas", "sin facturas", "no tiene facturas", "no registra")
MONTHS = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8, "septiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12}
PAGE_LOAD_SECONDS = 20
CLOUDFLARE_WARNING_SECONDS = 30
RESULT_TIMEOUT_SECONDS = 180
STUCK_TIMEOUT_SECONDS = 90
RESULT_ATTEMPTS = 2
CLOUDFLARE_CHECK_SECONDS = 5
POLL_SECONDS = 0.5
DOWNLOAD_SETTLE_SECONDS = 0.5
CONTRACT_DELAY_SECONDS = 0
EMPTY_RESULT_GRACE_SECONDS = 2
SEARCH_ATTEMPTS = 2
CLOUDFLARE_WARNING = "Triple A: Cloudflare pide verificación en la ventana de Chrome; complétala para continuar"
CLOUDFLARE_DETAIL = "No se completó la verificación de Cloudflare"
CLOUDFLARE_FRAME = "iframe[src*='challenges.cloudflare.com']"
SEARCH_STUCK_DETAIL = f"El portal de Triple A se quedó en 'Obteniendo facturas…' y no respondió en {STUCK_TIMEOUT_SECONDS} s"
DOWNLOAD_STUCK_DETAIL = f"La descarga del PDF de Triple A no terminó en {STUCK_TIMEOUT_SECONDS} s"

def safe_name(text):
    return re.sub(r'[<>:"/\\|?*]', "_", text)

def parse_date(text):
    match = re.search(r"(\d{1,2})\s+([A-Za-záéíóú]+)\s+(\d{4})", text or "")
    if not match or match.group(2).lower() not in MONTHS:
        return (0, 0, 0)
    return (int(match.group(3)), MONTHS[match.group(2).lower()], int(match.group(1)))

class CloudflareTimeout(Exception):
    pass

class SearchNotReady(Exception):
    pass

class PortalStuck(Exception):
    pass

class TripleAProvider(BaseProvider):
    name = folder_name = "Triple A"
    credential_key = None
    uses_period = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.page_ready = False

    def page_text(self, driver):
        try:
            return driver.execute_script("return document.body ? document.body.innerText : '';") or ""
        except Exception:
            return ""

    def capture_failure(self, driver, contract=""):
        folder = LOGS / "capturas"
        stamp = datetime.now().strftime('%d_%m_%Y_%H_%M_%S')
        path = folder / f"{self.folder_name}_{contract}_{stamp}.png"
        try:
            Path(long_path(folder)).mkdir(parents=True, exist_ok=True)
            driver.save_screenshot(str(path))
            Path(long_path(path.with_suffix(".txt"))).write_text(self.page_text(driver), encoding="utf-8")
        except Exception as e:
            self.logger.warning(f"No se pudo guardar la captura de Triple A: {e}")
        return path

    def wait_for(self, driver, check, stuck_detail):
        begin = time.monotonic()
        warned = False
        seen_challenge = False
        last_check = None
        while True:
            if self.is_stopped():
                return None
            result = check()
            if result:
                return result
            now = time.monotonic()
            elapsed = now - begin
            if not seen_challenge and (last_check is None or now - last_check >= CLOUDFLARE_CHECK_SECONDS):
                last_check = now
                seen_challenge = bool(driver.find_elements(By.CSS_SELECTOR, CLOUDFLARE_FRAME))
            if not warned and seen_challenge and elapsed >= CLOUDFLARE_WARNING_SECONDS:
                warned = True
                self.logger.warning(CLOUDFLARE_WARNING)
            if not seen_challenge and elapsed >= STUCK_TIMEOUT_SECONDS:
                raise PortalStuck(stuck_detail)
            if elapsed >= RESULT_TIMEOUT_SECONDS:
                raise CloudflareTimeout(CLOUDFLARE_DETAIL)
            self.stop_event.wait(POLL_SECONDS)

    def read_invoices(self, driver):
        try:
            return driver.execute_script(INVOICE_ROWS_SCRIPT) or []
        except WebDriverException:
            return []

    def load_page(self, driver):
        driver.get(TRIPLE_A_URL)
        self.page_ready = True

    def find_field(self, driver):
        deadline = time.monotonic() + PAGE_LOAD_SECONDS
        while True:
            try:
                return driver.find_element(By.NAME, INPUT_CONTRACT)
            except WebDriverException:
                if time.monotonic() >= deadline:
                    raise TimeoutError("El portal de Triple A no cargó el campo de la póliza.")
                time.sleep(0.5)

    def submit_search(self, driver, contract, reload):
        if reload or not self.page_ready:
            self.load_page(driver)
        try:
            field = self.find_field(driver)
            field.send_keys(Keys.CONTROL, "a")
            field.send_keys(Keys.BACKSPACE)
            field.send_keys(contract)
            search = field.find_element(By.XPATH, SEARCH_BUTTON)
            deadline = time.monotonic() + PAGE_LOAD_SECONDS
            while not search.is_enabled():
                if time.monotonic() >= deadline:
                    raise SearchNotReady("El botón de búsqueda no se habilitó.")
                time.sleep(0.2)
            search.click()
        except WebDriverException as e:
            raise SearchNotReady(str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__)

    def send_search(self, driver, contract, reload):
        for attempt in range(1, SEARCH_ATTEMPTS + 1):
            try:
                self.submit_search(driver, contract, reload=reload or attempt > 1)
                return
            except SearchNotReady as e:
                if attempt == SEARCH_ATTEMPTS:
                    raise TimeoutError(f"La búsqueda de Triple A no respondió: {e}")
                self.logger.warning(f"Contrato {contract}: la búsqueda no respondió, se recarga la página.")

    def search_contract(self, driver, contract):
        self.send_search(driver, contract, reload=False)
        clicked = time.monotonic()

        def check():
            invoices = [item for item in self.read_invoices(driver) if item["cells"].get("subscriptionId") == contract]
            if invoices:
                return {"invoices": invoices}
            text = self.page_text(driver)
            if LOADING_TEXT in text or "Para ver esta información" in text:
                return None
            if time.monotonic() - clicked < EMPTY_RESULT_GRACE_SECONDS:
                return None
            lowered = text.lower()
            if any(marker in lowered for marker in NO_INVOICES_MARKERS):
                return {"invoices": []}
            return None

        for attempt in range(1, RESULT_ATTEMPTS + 1):
            try:
                return self.wait_for(driver, check, SEARCH_STUCK_DETAIL)
            except PortalStuck:
                if attempt == RESULT_ATTEMPTS:
                    raise
                self.logger.warning(f"Contrato {contract}: el portal no respondió en {STUCK_TIMEOUT_SECONDS} s; se recarga la página y se reintenta.")
                self.send_search(driver, contract, reload=True)
                clicked = time.monotonic()

    def download_pdf(self, driver, contract, invoice_id):
        with tempfile.TemporaryDirectory(prefix="triple_a_") as temp_folder:
            folder = Path(temp_folder)
            configure_downloads(driver, folder)
            row = driver.find_element(By.CSS_SELECTOR, f"div[role=row][data-id='{invoice_id}']")
            row.find_element(By.XPATH, PRINT_BUTTON).click()

            def check():
                files = [item for item in folder.iterdir() if item.is_file()]
                if not files or any(item.suffix.lower() in (".crdownload", ".tmp") for item in files):
                    return None
                time.sleep(DOWNLOAD_SETTLE_SECONDS)
                return files[0]

            downloaded = self.wait_for(driver, check, DOWNLOAD_STUCK_DETAIL)
            if downloaded is None:
                return None
            content = downloaded.read_bytes()
        if content[:4] != b"%PDF":
            raise ValueError("el archivo descargado no es un PDF")
        return content

    def download_record(self, driver, contract, store):
        found = self.search_contract(driver, contract)
        if found is None:
            return self.make_row(contract, store=store, status="CANCELADO", detail="Cancelado por el usuario.")
        if not found["invoices"]:
            self.logger.warning(f"Contrato {contract}: el portal de Triple A no tiene facturas para esta póliza.")
            return self.make_row(contract, store=store, status="SIN FACTURAS")
        latest = max(found["invoices"], key=lambda item: (parse_date(item["cells"].get("invoiceDate")), int(re.sub(r"\D", "", item["id"]) or 0)))
        cells = latest["cells"]
        number = latest["id"]
        content = self.download_pdf(driver, contract, number)
        if content is None:
            return self.make_row(contract, store=store, status="CANCELADO", detail="Cancelado por el usuario.")
        name = safe_name(f"factura_{contract}_{number}.pdf")
        save_file(self.output / name, content)
        issued = parse_date(cells.get("invoiceDate"))
        period = f"{next((m.capitalize() for m, n in MONTHS.items() if n == issued[1]), '')} {issued[0]}".strip()
        self.logger.info(f"Contrato {contract}: guardada factura {number} ({cells.get('monthValue', '')}, {len(content)} bytes).")
        return self.make_row(
            contract, store=store, status="OK", period=period, invoice_number=number,
            value=cells.get("monthValue", ""), due_date=cells.get("expirationDate", ""), file=name,
        )

    def run(self, records, download_all):
        stores = {}
        for record in records:
            stores.setdefault(record.contract, record.store)
        contracts = list(stores)
        self.logger.info(f"Iniciando descarga de {self.name}: {len(contracts)} contratos")
        begin = time.monotonic()
        rows = {}
        driver = None
        failure = ""
        try:
            driver = open_driver(TRIPLE_A_URL)
            self.page_ready = True
            for position, contract in enumerate(contracts, start=1):
                if self.is_stopped():
                    break
                self.logger.info(f"[{position}/{len(contracts)}] Contrato {contract}")
                try:
                    rows[contract] = self.download_record(driver, contract, stores[contract])
                except CloudflareTimeout as e:
                    path = self.capture_failure(driver, contract)
                    rows[contract] = self.make_row(contract, store=stores[contract], status="ERROR", detail=str(e))
                    self.logger.error(f"Contrato {contract}: {e}; captura en {path}")
                except Exception as e:
                    path = self.capture_failure(driver, contract)
                    rows[contract] = self.make_row(contract, store=stores[contract], status="ERROR", detail=str(e)[:300])
                    self.logger.error(f"Contrato {contract}: {e}; captura en {path}")
                if rows[contract]["status"] == "ERROR":
                    self.page_ready = False
                self.stop_event.wait(CONTRACT_DELAY_SECONDS)
        except Exception as e:
            failure = str(e)
            self.logger.error(f"Ocurrió un error al descargar las facturas:\n\n {failure} \n\n", exc_info=True)
        finally:
            close_driver(driver)
        result = []
        for contract in contracts:
            row = rows.get(contract)
            if row is None:
                if self.is_stopped():
                    row = self.make_row(contract, store=stores[contract], status="CANCELADO", detail="Cancelado por el usuario.")
                else:
                    row = self.make_row(contract, store=stores[contract], status="ERROR", detail=failure or "El contrato no fue procesado.")
            result.append(row)
        counts = Counter(row["status"] for row in result)
        self.logger.info(f"Descarga finalizada en {time.monotonic() - begin:.0f}s: {dict(counts)}")
        return result
