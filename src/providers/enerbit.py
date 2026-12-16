import base64
import json
import re
import time
import unicodedata
from collections import Counter, deque
from datetime import datetime

from selenium.common.exceptions import WebDriverException

from pathlib import Path
from core.browser import ElementLocator, InteractionOptions, close_driver, configure_downloads, interact_with_element, open_driver, requires_login
from core.settings import LOGS
from core.paths import FileInUseError, long_path, save_file
from providers.base import BaseProvider

ENERBIT = r"https://enerbit.app/billing/invoice-history/"
API_BASE = "https://back.enerbit.app"
LOGIN_TIMEOUT = 30
LOGIN_ATTEMPTS = 3
REJECTED_LOGIN_MARKERS = ("incorrect", "inválid", "invalid", "bloquead", "no coinciden")
API_TIMEOUT_SECONDS = 300
API_RETRIES = 3
DOWNLOAD_CONCURRENCY = 4
LOOKBACK_MONTHS = 3
FOLDER_PREFIX = "Facturas "
SERVICE_TYPE_NAMES = {
    "billerbit-street-light": "Alumbrado publico",
    "apagar-paga": "Resolucion CREG 101 120",
    "electricity-supply": "Energia tradicional",
    "enerBit-electricity-supply": "Cobertura financiera",
    "fixed-enerBit-electricity-supply-service": "Servicios enerBit",
    "distribution-infrastructure-fee": "Cargo infraestructura distribucion",
}

STREAM_SCRIPT = r"""
    var done = arguments[arguments.length-1];
    var base = arguments[0], period = arguments[1], limit = arguments[2];
    var controller = new AbortController(); setTimeout(function(){ controller.abort(); }, limit);
    (async function(){
      try{
        var token = JSON.parse(localStorage.getItem('auth-storage')).state.session.access_token;
        var r = await fetch(base + '/streaming/v1/history-documents/stream?invoice_periods=' + period, {headers:{Authorization:'Bearer ' + token}, signal: controller.signal});
        if (!r.ok) { done(JSON.stringify({error: 'status=' + r.status})); return; }
        var text = await r.text();
        var accounts = [], finished = false;
        text.split(/\r?\n\r?\n/).forEach(function(block){
          var event = (block.match(/^event: (.*)$/m) || [])[1];
          var line = block.split(/\r?\n/).filter(function(l){ return l.indexOf('data: ') === 0; }).map(function(l){ return l.slice(6); }).join('');
          if (event === 'period' && line) { accounts = accounts.concat(JSON.parse(line).service_accounts || []); }
          if (event === 'done') { finished = true; }
        });
        if (!finished) { done(JSON.stringify({error: 'respuesta incompleta: ' + text.slice(0, 200)})); return; }
        done(JSON.stringify({accounts: accounts}));
      }catch(e){ done(JSON.stringify({error: String(e)})); }
    })();
"""

DOCUMENT_SCRIPT = r"""
    var done = arguments[arguments.length-1];
    var base = arguments[0], account = arguments[1], document_id = arguments[2], limit = arguments[3];
    var controller = new AbortController(); setTimeout(function(){ controller.abort(); }, limit);
    (async function(){
      try{
        var token = JSON.parse(localStorage.getItem('auth-storage')).state.session.access_token;
        var r = await fetch(base + '/billing/api/v1/service-account/' + account + '/invoices/' + document_id + '/documents', {headers:{Authorization:'Bearer ' + token}, signal: controller.signal});
        if (!r.ok) { done(JSON.stringify({error: 'status=' + r.status})); return; }
        var bytes = new Uint8Array(await r.arrayBuffer()), bin = '', chunk = 0x8000;
        for (var i = 0; i < bytes.length; i += chunk) { bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk)); }
        done(JSON.stringify({b64: btoa(bin)}));
      }catch(e){ done(JSON.stringify({error: String(e)})); }
    })();
"""

INPUT_EMAIL = '''//input[@name='username' and @type='email']'''
INPUT_PASSWORD = '''//input[@name='password' and @type='password']'''
LOGIN_BUTTON = '''//button[@type='submit'][contains(normalize-space(), 'Iniciar sesión')]'''
PROFILE_BUTTON = '''//button[@data-testid='nav-account-card-trigger']'''
LOGOUT_BUTTON = '''//button[@data-testid='nav-account-card-sign-out']'''


def normalize_text(text):
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def safe_name(text):
    return re.sub(r'[<>:"/\\|?*]', "_", text)


def account_store(account):
    address = account.get("address") or ""
    store = address.rsplit(" - ", 1)[1] if " - " in address else ""
    return store.strip() or account["service_account_id"][:8]


def match_accounts(records, accounts):
    matched = {}
    unmatched = []
    for record in records:
        contract = str(record.contract or "").strip().lower()
        store_key = normalize_text(record.store)
        found = []
        for account in accounts:
            account_id = account["service_account_id"]
            by_contract = len(contract) >= 6 and account_id.lower().startswith(contract)
            portal_key = normalize_text(account_store(account))
            by_store = bool(store_key) and bool(portal_key) and (store_key in portal_key or portal_key in store_key)
            if by_contract or by_store:
                found.append(account_id)
        if not found:
            unmatched.append(record)
            continue
        for account_id in found:
            matched.setdefault(account_id, record)
    return matched, unmatched


class EnerbitProvider(BaseProvider):
    name = "EnerBit"
    folder_name = "EnerBit"
    credential_key = "EnerBit"
    uses_period = False
    lists_from_portal = True

    def __init__(self, output_dir, logger, stop_event, period=None):
        super().__init__(output_dir, logger, stop_event, period)
        if self.period is None:
            self.period = datetime.now().strftime("%Y-%m")
        elif not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(self.period)):
            raise ValueError(f"El periodo '{self.period}' no es válido. Use el formato AAAA-MM, por ejemplo 2026-03.")

    def wait_for_session(self, driver, timeout=LOGIN_TIMEOUT):
        script = "try{var a=JSON.parse(localStorage.getItem('auth-storage')||'{}');return !!(a.state&&a.state.session&&a.state.session.access_token);}catch(e){return false;}"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.is_stopped():
                return False
            if driver.execute_script(script):
                return True
            time.sleep(1)
        raise TimeoutError(f"No se obtuvo la sesión de enerBit en {timeout}s (revise usuario y contraseña).")

    def start_js(self, driver, key, script, *args):
        driver.execute_script(
            "window.__enerbit = window.__enerbit || {}; var key = arguments[0]; window.__enerbit[key] = null;"
            "var done = function(result){ window.__enerbit[key] = result; };"
            "(function(){" + script + "}).apply(null, Array.prototype.slice.call(arguments, 1).concat([done]));",
            key, API_BASE, *args, API_TIMEOUT_SECONDS * 1000
        )

    def read_js(self, driver, key):
        result = driver.execute_script(
            "var r = (window.__enerbit || {})[arguments[0]]; if (r !== null && r !== undefined) { delete window.__enerbit[arguments[0]]; } return r;", key
        )
        return json.loads(result) if result else None

    def api_call(self, driver, script, *args):
        last_error = None
        for attempt in range(1, API_RETRIES + 1):
            key = f"call_{time.monotonic_ns()}"
            self.start_js(driver, key, script, *args)
            deadline = time.monotonic() + API_TIMEOUT_SECONDS + 15
            data = None
            while data is None and time.monotonic() < deadline:
                time.sleep(1)
                data = self.read_js(driver, key)
            if data is None:
                data = {"error": f"sin respuesta en {API_TIMEOUT_SECONDS}s"}
            if not data.get("error"):
                return data
            last_error = data["error"]
            self.logger.warning(f"Falló la consulta a enerBit (intento {attempt}/{API_RETRIES}): {last_error}")
            time.sleep(5 * attempt)
        raise RuntimeError(f"La API de enerBit no respondió tras {API_RETRIES} intentos: {last_error}")

    def get_periods(self):
        year, month = (int(part) for part in self.period.split("-"))
        periods = []
        for back in range(LOOKBACK_MONTHS + 1):
            total = year * 12 + month - 1 - back
            periods.append(f"{total // 12:04d}-{total % 12 + 1:02d}")
        return periods

    def get_service_accounts(self, driver, period, attempts=API_RETRIES):
        for attempt in range(1, attempts + 1):
            accounts = self.api_call(driver, STREAM_SCRIPT, period)["accounts"]
            if accounts:
                return accounts
            self.logger.warning(f"enerBit no devolvió tiendas para {period} (intento {attempt}/{attempts}); puede ser lentitud del servidor.")
            if attempt < attempts:
                time.sleep(15)
        return []

    def start_download(self, driver, key, account_id, document_id):
        self.start_js(driver, key, DOCUMENT_SCRIPT, account_id, document_id)

    def read_download(self, driver, key):
        return self.read_js(driver, key)

    def save_document(self, job, data):
        content = base64.b64decode(data["b64"])
        if content[:4] != b"%PDF":
            raise ValueError("el archivo descargado no es un PDF")
        path = job["folder"] / job["name"]
        save_file(path, content)
        return path

    def collect_listings(self, driver):
        listings = []
        for index, period in enumerate(self.get_periods()):
            if self.is_stopped():
                break
            try:
                accounts = self.get_service_accounts(driver, period, API_RETRIES if index == 0 else 1)
            except Exception as e:
                if index == 0:
                    raise
                self.logger.warning(f"No se pudo consultar el periodo {period}: {e}")
                continue
            self.logger.info(f"Periodo {period}: {len(accounts)} tienda(s) encontradas.")
            listings.append((period, accounts))
        return listings

    def build_groups(self, listings, matched, selected_ids):
        groups = {}
        seen = set()
        for period, accounts in listings:
            for account in accounts:
                account_id = account["service_account_id"]
                if selected_ids is not None and account_id not in selected_ids:
                    continue
                store = account_store(account)
                for document in account.get("documents") or []:
                    if document["document_id"] in seen:
                        continue
                    seen.add(document["document_id"])
                    service_type = document.get("document_service_type") or "factura"
                    group = groups.get((account_id, service_type))
                    if group is None:
                        record = matched.get(account_id)
                        group = groups[(account_id, service_type)] = {
                            "account_id": account_id, "store": store, "label": SERVICE_TYPE_NAMES.get(service_type, service_type),
                            "contract": record.contract if record else account_id[:8], "docs": [], "index": 0, "row": None,
                        }
                    group["docs"].append({
                        "document_id": document["document_id"], "amount": document.get("payable_amount") or 0,
                        "period": document.get("document_period") or period,
                    })
        return list(groups.values())

    def apply_document(self, group):
        document = group["docs"][group["index"]]
        row = group["row"]
        row["period"] = document["period"]
        row["invoice_number"] = document["document_id"][:8]
        row["value"] = document["amount"]
        row["detail"] = group["label"]
        if group["index"] > 0:
            row["detail"] += f" (el PDF de {group['docs'][0]['period']} aún no está disponible)"

    def next_job(self, group, used_names):
        while group["index"] < len(group["docs"]):
            self.apply_document(group)
            document = group["docs"][group["index"]]
            if document["amount"] <= 0:
                group["row"]["status"] = "EN CERO"
                return None
            folder = self.output / f"{FOLDER_PREFIX}{safe_name(group['store'])}"
            Path(long_path(folder)).mkdir(parents=True, exist_ok=True)
            name = safe_name(f"{group['store']} - {group['label']} - {document['period']}.pdf")
            if (folder, name) in used_names:
                name = name[:-4] + f" - {document['document_id'][:8]}.pdf"
            used_names.add((folder, name))
            return {"group": group, "document": document, "folder": folder, "name": name, "attempt": 0}
        first = group["docs"][0]
        row = group["row"]
        row["status"] = "NO DISPONIBLE"
        row["period"] = first["period"]
        row["invoice_number"] = first["document_id"][:8]
        row["value"] = first["amount"]
        row["detail"] = f"{group['label']} (los PDF de los periodos {group['docs'][-1]['period']} a {first['period']} aún no están disponibles en el portal)"
        return None

    def download_documents(self, driver, groups):
        used_names = set()
        pending = deque()
        for group in groups:
            job = self.next_job(group, used_names)
            if job:
                pending.append(job)
        saved = 0
        self.logger.info(f"Facturas por descargar: {len(pending)} (de a {DOWNLOAD_CONCURRENCY} a la vez).")
        active = {}
        while pending or active:
            if self.is_stopped():
                while pending:
                    pending.popleft()["group"]["row"]["status"] = "CANCELADO"
            while pending and len(active) < DOWNLOAD_CONCURRENCY:
                job = pending.popleft()
                job["attempt"] += 1
                job["deadline"] = time.monotonic() + API_TIMEOUT_SECONDS + 15
                key = f"doc_{job['document']['document_id']}_{job['attempt']}"
                self.start_download(driver, key, job["group"]["account_id"], job["document"]["document_id"])
                active[key] = job
            if not active:
                break
            time.sleep(2)
            for key, job in list(active.items()):
                data = self.read_download(driver, key)
                if data is None and time.monotonic() < job["deadline"]:
                    continue
                del active[key]
                group = job["group"]
                row = group["row"]
                try:
                    if data is None:
                        raise TimeoutError(f"sin respuesta en {API_TIMEOUT_SECONDS}s")
                    if data.get("error"):
                        raise RuntimeError(data["error"])
                    path = self.save_document(job, data)
                    saved += 1
                    row["status"] = "OK"
                    row["file"] = str(path.relative_to(self.output))
                    self.logger.info(f"Guardada ({saved}): {job['folder'].name}\\{job['name']} (${job['document']['amount']:,.0f}).")
                except FileInUseError as e:
                    row["status"] = "ERROR"
                    row["detail"] = str(e)
                    self.logger.error(f"No se pudo guardar '{group['label']}' de la tienda {group['store']}: {e}")
                except Exception as e:
                    if "status=404" in str(e):
                        if self.is_stopped():
                            row["status"] = "CANCELADO"
                        else:
                            self.logger.info(f"PDF de {job['document']['period']} aún no disponible para {group['store']} - {group['label']}; se busca el periodo anterior")
                            group["index"] += 1
                            next_job = self.next_job(group, used_names)
                            if next_job:
                                pending.append(next_job)
                    elif job["attempt"] >= API_RETRIES:
                        row["status"] = "ERROR"
                        self.logger.error(f"No se pudo descargar '{group['label']}' de la tienda {group['store']} tras {API_RETRIES} intentos: {e}")
                    elif self.is_stopped():
                        row["status"] = "CANCELADO"
                    else:
                        self.logger.warning(f"Falló '{group['label']}' de la tienda {group['store']} (intento {job['attempt']}/{API_RETRIES}): {e}; se reintenta.")
                        pending.append(job)

    def process_period(self, driver, records, download_all, rows):
        periods = self.get_periods()
        self.logger.info(f"Consultando las facturas de los periodos {periods[-1]} a {self.period}...")
        listings = self.collect_listings(driver)
        accounts_by_id = {}
        for _, listed in listings:
            for account in listed:
                accounts_by_id.setdefault(account["service_account_id"], account)
        accounts = list(accounts_by_id.values())
        self.logger.info(f"Tiendas encontradas: {len(accounts)}.")
        if not accounts:
            if self.is_stopped():
                return
            message = f"enerBit no devolvió facturas para los periodos {periods[-1]} a {self.period}."
            self.logger.warning(message)
            if download_all:
                rows.append(self.make_row("TODAS", "", "SIN FACTURAS", self.period, detail=message))
            else:
                rows.extend(self.make_row(record.contract, record.store, "SIN FACTURAS", self.period, detail=message) for record in records)
            return
        matched, unmatched = match_accounts(records, accounts)
        selected_ids = None
        if not download_all:
            selected_ids = set(matched)
            if unmatched:
                missing = ", ".join(f"{record.contract} ({record.store})" for record in unmatched)
                available = ", ".join(f"{account['service_account_id'][:8]} ({account_store(account)})" for account in accounts)
                self.logger.warning(f"Sin coincidencia en el portal: {missing}. Cuentas disponibles: {available}. Corrija la maestra.")
            for record in unmatched:
                rows.append(self.make_row(record.contract, record.store, "NO ENCONTRADO EN EL PORTAL", self.period))
        groups = self.build_groups(listings, matched, selected_ids)
        for group in groups:
            first = group["docs"][0]
            group["row"] = self.make_row(group["contract"], group["store"], "", first["period"], first["document_id"][:8], first["amount"], "", "", group["label"])
            rows.append(group["row"])
        self.download_documents(driver, groups)

    def logout(self, driver):
        try:
            self.logger.info("Cerrando sesión...")
            interact_with_element(driver, ElementLocator("xpath", PROFILE_BUTTON), InteractionOptions(click=True))
            interact_with_element(driver, ElementLocator("xpath", LOGOUT_BUTTON), InteractionOptions(click=True))
            self.logger.info("Sesión cerrada con éxito.")
        except Exception as e:
            self.logger.error(f"No se pudo cerrar la sesión de EnerBit: {e}")

    def get_visible_text(self, driver):
        try:
            return driver.execute_script("return document.body ? document.body.innerText : '';") or ""
        except Exception:
            return ""

    def capture_failure(self, driver):
        folder = LOGS / "capturas"
        path = folder / f"{self.folder_name}_{datetime.now().strftime('%d_%m_%Y_%H_%M_%S')}.png"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            driver.save_screenshot(str(path))
        except Exception as e:
            self.logger.warning(f"No se pudo guardar la captura de EnerBit: {e}")
        return path

    def login(self, driver, user, password):
        for attempt in range(1, LOGIN_ATTEMPTS + 1):
            try:
                if requires_login(driver, ElementLocator("xpath", INPUT_EMAIL)):
                    self.logger.info("Sesión no iniciada, haciendo login...")
                    interact_with_element(driver, ElementLocator("xpath", INPUT_EMAIL), InteractionOptions(send_text=user, timeout=LOGIN_TIMEOUT))
                    interact_with_element(driver, ElementLocator("xpath", INPUT_PASSWORD), InteractionOptions(send_text=password, timeout=LOGIN_TIMEOUT))
                    interact_with_element(driver, ElementLocator("xpath", LOGIN_BUTTON), InteractionOptions(click=True, timeout=LOGIN_TIMEOUT))
                else:
                    self.logger.info("Sesión ya iniciada, se omite el login.")
                return self.wait_for_session(driver, LOGIN_TIMEOUT)
            except (TimeoutError, WebDriverException) as e:
                path = self.capture_failure(driver)
                text = self.get_visible_text(driver)
                self.logger.warning(f"Falló el inicio de sesión en EnerBit ({e}). URL: {driver.current_url}. Texto visible: {text[:300]!r}")
                if any(marker in text.lower() for marker in REJECTED_LOGIN_MARKERS):
                    raise RuntimeError(f"EnerBit rechazó el inicio de sesión (credenciales incorrectas o cuenta bloqueada). Revise usuario y contraseña (captura en {path})") from e
                if attempt == LOGIN_ATTEMPTS:
                    raise TimeoutError(f"No se obtuvo la sesión de EnerBit en {LOGIN_TIMEOUT}s tras {LOGIN_ATTEMPTS} intentos (captura en {path})") from e
                self.logger.info(f"Reintentando inicio de sesión en EnerBit (intento {attempt + 1} de {LOGIN_ATTEMPTS})")
                driver.delete_all_cookies()
                driver.execute_script("window.localStorage.clear(); window.sessionStorage.clear();")
                driver.get(ENERBIT)

    def run(self, records, download_all):
        user, password = self.get_credentials()
        self.logger.info(f"Iniciando descarga de EnerBit: última factura disponible desde {self.period} (hasta {LOOKBACK_MONTHS} meses atrás)")
        rows = []
        failure = ""
        driver = None
        try:
            driver = open_driver(ENERBIT)
            configure_downloads(driver, self.output)
            logged_in = self.login(driver, user, password)
            try:
                if logged_in:
                    self.process_period(driver, records, download_all, rows)
                else:
                    failure = "Proceso cancelado antes de iniciar la descarga."
            except Exception as e:
                failure = str(e)
                self.logger.error(f"Ocurrió un error al descargar las facturas: {e}", exc_info=True)
            self.logout(driver)
        except Exception as e:
            failure = str(e)
            self.logger.error(f"Error en EnerBit: {e}", exc_info=True)
        finally:
            if driver:
                close_driver(driver)
        if not rows:
            status = "CANCELADO" if self.is_stopped() else "ERROR"
            detail = failure or "No se generaron facturas para descargar."
            if download_all:
                rows = [self.make_row("TODAS", "", status, self.period, detail=detail)]
            else:
                rows = [self.make_row(record.contract, record.store, status, self.period, detail=detail) for record in records]
        counts = Counter(row["status"] for row in rows)
        self.logger.info("Descarga de EnerBit finalizada: " + ", ".join(f"{status}={count}" for status, count in sorted(counts.items())))
        return rows
