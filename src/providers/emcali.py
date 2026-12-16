import base64
import json
import re
import time
from collections import Counter
from datetime import datetime

from selenium.common.exceptions import WebDriverException

from pathlib import Path
from core.settings import LOGS
from core.browser import ElementLocator, InteractionOptions, open_driver, close_driver, interact_with_element, requires_login
from core.paths import FileInUseError, long_path, save_file
from providers.base import BaseProvider

EMCALI_URL = "https://www.emcali.com.co/iniciar-sesion"
INVOICES_URL = "https://www.emcali.com.co/group/servicios/facturas"
LOGOUT_URL = "https://www.emcali.com.co/c/portal/logout"
VALIDATE_URL = "https://www.emcali.com.co/group/servicios/facturas?p_p_id=emcali_portal_duplicadofacturas_EmcaliPortalDuplicadoFacturasPortlet_INSTANCE_jnga&p_p_lifecycle=2&p_p_state=normal&p_p_mode=view&p_p_resource_id=validarDuplicado&p_p_cacheability=cacheLevelPage"
LOGIN_TIMEOUT = 30
LOGIN_ATTEMPTS = 3
PORTLET_LOAD_TIMEOUT_SECONDS = 120
REJECTED_LOGIN_MARKERS = ("incorrect", "inválid", "invalid", "bloquead", "no coinciden", "autenticación ha fallado", "authentication failed")
LOOKUP_RETRIES = 3
RETRY_WAIT_SECONDS = 5
FINAL_PASS_WAIT_SECONDS = 15
DOWNLOAD_CONCURRENCY = 4
ACCOUNT_MAX_PAGES = 30
WARMUP_TIMEOUT_SECONDS = 120
WARMUP_POLL_SECONDS = 3
WARMUP_CONFIRMATIONS = 2
RUN_TIMEOUT_SECONDS = 900
REQUEST_TIMEOUT_SECONDS = 120
ACCOUNT_SCRIPT_TIMEOUT_SECONDS = 100
WARMUP_REQUEST_TIMEOUT_SECONDS = 30
WARMUP_STATE_MARGIN_SECONDS = 10
REQUEST_RETRIES = 3

INPUT_EMAIL = '''//input[@id='_com_liferay_login_web_portlet_LoginPortlet_login']'''
INPUT_PASSWORD = '''//input[@id='_com_liferay_login_web_portlet_LoginPortlet_password']'''
LOGIN_BUTTON = '''//button[@type='submit'][contains(normalize-space(), 'Acceder')]'''


RUNNER_SCRIPT = r"""
var contracts = arguments[0], options = arguments[1];
var state = window.__emcali = {finished: false, results: {}, started: Date.now()};
var months = ['enero','febrero','marzo','abril','mayo','junio','julio','agosto','septiembre','octubre','noviembre','diciembre'];
var sleep = function(ms){ return new Promise(function(r){ setTimeout(r, ms); }); };
var periodKey = function(p){ var m = /([A-Za-zÁÉÍÓÚáéíóú]+)\s*-\s*(\d{4})/.exec(p || ''); return m ? (+m[2]) * 100 + months.indexOf(m[1].toLowerCase()) + 1 : 0; };
var lookup = async function(contract){
  var lastError = '';
  for (var attempt = 1; attempt <= options.lookupRetries; attempt++) {
    try {
      var html = await jQuery.ajax({type: 'POST', url: jQuery('#urlPortal').val(), data: {contrato: contract}, dataType: 'html', timeout: options.timeoutMs});
      var box = document.createElement('div');
      box.innerHTML = html || '';
      var rows = Array.prototype.map.call(box.querySelectorAll('.btn-descargar'), function(b){
        var tr = b.closest('tr');
        var cells = tr ? Array.prototype.map.call(tr.cells, function(c){ return (c.innerText || c.textContent || '').trim(); }) : [];
        var form = box.querySelector('#duplicadoForm' + b.getAttribute('form-id'));
        var fields = {};
        if (form) { Array.prototype.forEach.call(form.querySelectorAll('input[name]'), function(i){ if (i.name) { fields[i.name] = i.value; } }); }
        return {periodo: b.getAttribute('periodo'), valor: cells[1] || '', vencimiento: cells[2] || '', action: form ? form.getAttribute('action') : '', fields: fields};
      }).filter(function(r){ return r.action && Object.keys(r.fields).length; });
      if (rows.length) { return {rows: rows, attempts: attempt}; }
      lastError = 'respuesta vacía';
    } catch (e) {
      lastError = String(e && (e.status || e.statusText || e.message) || e);
      if (e && (e.status === 401 || e.status === 403)) { return {rows: [], attempts: attempt, error: 'sesión vencida (' + e.status + ')'}; }
    }
    if (attempt < options.lookupRetries) { await sleep(options.retryWaitMs); }
  }
  return {rows: [], attempts: options.lookupRetries, error: lastError};
};
var download = async function(contract, row){
  var lastError = '';
  for (var attempt = 1; attempt <= options.downloadRetries; attempt++) {
    try {
      var check = await jQuery.ajax({url: options.validateUrl, type: 'POST', data: {contrato: contract, periodo: row.periodo}, timeout: options.timeoutMs});
      if (typeof check === 'string') { try { check = JSON.parse(check); } catch (e) { check = null; } }
      if (check && check.resultado === 'error') { throw new Error('EMCALI: ' + (check.mensaje || 'no se pudo generar la factura')); }
      var r = await fetch(row.action, {method: 'POST', body: new URLSearchParams(row.fields), credentials: 'include'});
      if (!r.ok) { throw new Error('status=' + r.status); }
      var bytes = new Uint8Array(await r.arrayBuffer());
      if (String.fromCharCode.apply(null, bytes.subarray(0, 4)) !== '%PDF') { throw new Error('el archivo descargado no es un PDF'); }
      var bin = '', chunk = 0x8000;
      for (var i = 0; i < bytes.length; i += chunk) { bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk)); }
      return btoa(bin);
    } catch (e) {
      lastError = String(e && (e.statusText || e.message) || e);
      if (attempt < options.downloadRetries) { await sleep(options.retryWaitMs * attempt); }
    }
  }
  throw new Error(lastError);
};
var queue = contracts.slice();
var worker = async function(){
  while (queue.length) {
    var contract = queue.shift();
    var result = {contrato: contract};
    try {
      var found = await lookup(contract);
      if (!found.rows.length) {
        result.estado = 'SIN FACTURAS / NO ASOCIADO';
        result.detalle = found.error || '';
      } else {
        var latest = found.rows.reduce(function(a, b){ return periodKey(b.periodo) > periodKey(a.periodo) ? b : a; });
        result.periodo = latest.periodo; result.valor = latest.valor; result.vencimiento = latest.vencimiento;
        result.b64 = await download(contract, latest);
        result.estado = 'OK';
      }
    } catch (e) {
      result.estado = 'ERROR';
      result.detalle = String(e && (e.message || e) || e).slice(0, 300);
    }
    state.results[contract] = result;
  }
};
var workers = [];
for (var w = 0; w < options.concurrency; w++) { workers.push(worker()); }
Promise.all(workers).then(function(){ state.finished = true; });
"""


ACCOUNT_SCRIPT = r"""
var done = arguments[arguments.length-1];
var maxPages = arguments[0], url = jQuery('#cargarContratos').val();
(async function(){
  try {
    var all = [];
    for (var start = 1; start <= maxPages; start += 5) {
      var pages = [];
      for (var p = start; p < start + 5 && p <= maxPages; p++) { pages.push(p); }
      var htmls = await Promise.all(pages.map(function(page){
        return jQuery.ajax({url: url, type: 'POST', dataType: 'html', data: {page: page, suscriptor: ''}});
      }));
      var finished = false;
      htmls.forEach(function(html){
        var box = document.createElement('div');
        box.innerHTML = html || '';
        var ids = Array.prototype.map.call(box.querySelectorAll('.contrato-usuario'), function(a){ return a.getAttribute('data-contrato'); });
        if (!ids.length) { finished = true; }
        all = all.concat(ids);
      });
      if (finished) { break; }
    }
    done(JSON.stringify({contracts: all}));
  } catch (e) { done(JSON.stringify({error: String(e && (e.status || e.statusText || e.message) || e)})); }
})();
"""


WARMUP_SCRIPT = r"""
var contract = arguments[0], limitMs = arguments[1], waitMs = arguments[2], hitsNeeded = arguments[3], requestMs = arguments[4];
var state = window.__emcaliWarmup = {finished: false, ready: false, attempts: 0, ms: 0, error: '', cancel: false};
var sleep = async function(ms){
  var end = Date.now() + ms;
  while (!state.cancel && Date.now() < end) { await new Promise(function(r){ setTimeout(r, 250); }); }
};
(async function(){
  var start = Date.now(), hits = 0;
  while (!state.cancel && Date.now() - start < limitMs) {
    state.attempts++;
    try {
      var html = await jQuery.ajax({type: 'POST', url: jQuery('#urlPortal').val(), data: {contrato: contract}, dataType: 'html', timeout: requestMs});
      var box = document.createElement('div');
      box.innerHTML = html || '';
      hits = box.querySelector('.btn-descargar') ? hits + 1 : 0;
      if (hits >= hitsNeeded) { state.ready = true; break; }
    } catch (e) {
      if (e && (e.status === 401 || e.status === 403)) { state.error = 'sesión vencida'; break; }
    }
    await sleep(waitMs);
  }
  state.ms = Date.now() - start;
  state.finished = true;
})();
"""


class EmcaliProvider(BaseProvider):
    name = "EMCALI"
    folder_name = "EMCALI"
    credential_key = "EMCALI"
    uses_period = False

    def page_text(self, driver):
        try:
            return driver.execute_script("return document.body ? document.body.innerText : '';") or ""
        except Exception:
            return ""

    def capture_failure(self, driver):
        folder = LOGS / "capturas"
        path = folder / f"{self.folder_name}_{datetime.now().strftime('%d_%m_%Y_%H_%M_%S')}.png"
        try:
            Path(long_path(folder)).mkdir(parents=True, exist_ok=True)
            driver.save_screenshot(str(path))
        except Exception as e:
            self.logger.warning(f"No se pudo guardar la captura de EMCALI: {e}")
        return path

    def login_attempt(self, driver, user, password):
        if requires_login(driver, ElementLocator('xpath', INPUT_EMAIL), timeout=LOGIN_TIMEOUT):
            self.logger.info("Sesión no iniciada, haciendo login...")
            interact_with_element(driver, ElementLocator('xpath', INPUT_EMAIL), InteractionOptions(clear=True, send_text=user, timeout=LOGIN_TIMEOUT))
            interact_with_element(driver, ElementLocator('xpath', INPUT_PASSWORD), InteractionOptions(clear=True, send_text=password, timeout=LOGIN_TIMEOUT))
            interact_with_element(driver, ElementLocator('xpath', LOGIN_BUTTON), InteractionOptions(click=True, timeout=LOGIN_TIMEOUT))
        else:
            self.logger.info("Sesión ya iniciada, se omite el login.")
        deadline = time.monotonic() + LOGIN_TIMEOUT
        while time.monotonic() < deadline:
            if "/group/" in (driver.current_url or ""):
                self.logger.info("Inicio de sesión completado.")
                return True
            time.sleep(1)
        raise TimeoutError(f"No se completó el inicio de sesión en EMCALI en {LOGIN_TIMEOUT}s.")

    def login(self, driver, user, password):
        for attempt in range(1, LOGIN_ATTEMPTS + 1):
            try:
                return self.login_attempt(driver, user, password)
            except (TimeoutError, WebDriverException) as e:
                text = self.page_text(driver)
                path = self.capture_failure(driver)
                try:
                    url = driver.current_url
                except Exception:
                    url = ""
                self.logger.warning(f"Falló el intento {attempt} de inicio de sesión en EMCALI. URL: {url} | Texto: {text[:300]!r}")
                if any(marker in text.lower() for marker in REJECTED_LOGIN_MARKERS):
                    raise TimeoutError(f"EMCALI rechazó el inicio de sesión (revisa usuario y contraseña); no se reintenta (captura en {path})") from e
                if self.is_stopped():
                    return False
                if attempt == LOGIN_ATTEMPTS:
                    raise TimeoutError(f"No se obtuvo la sesión de EMCALI en {LOGIN_TIMEOUT}s tras {LOGIN_ATTEMPTS} intentos (captura en {path})") from e
                self.logger.info(f"Reintentando inicio de sesión en EMCALI (intento {attempt + 1} de {LOGIN_ATTEMPTS})")
                try:
                    driver.delete_all_cookies()
                    driver.get(EMCALI_URL)
                except WebDriverException as retry_error:
                    self.logger.warning(f"No se pudo reiniciar la página de EMCALI: {retry_error}")

    def run_contracts(self, driver, contracts, label):
        options = {
            "concurrency": DOWNLOAD_CONCURRENCY,
            "lookupRetries": LOOKUP_RETRIES,
            "downloadRetries": REQUEST_RETRIES,
            "retryWaitMs": RETRY_WAIT_SECONDS * 1000,
            "timeoutMs": REQUEST_TIMEOUT_SECONDS * 1000,
            "validateUrl": VALIDATE_URL,
        }
        driver.execute_script(RUNNER_SCRIPT, contracts, options)
        position = {contract: index for index, contract in enumerate(contracts, start=1)}
        results = {}
        deadline = time.monotonic() + RUN_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if self.is_stopped():
                break
            time.sleep(1)
            batch = driver.execute_script(
                "var s = window.__emcali || {results: {}}; var out = s.results; s.results = {};"
                "return {finished: !!s.finished, results: out};"
            )
            for contract, result in (batch.get("results") or {}).items():
                tag = f"[{label} {position.get(contract, '?')}/{len(contracts)}] Contrato {contract}"
                content = result.pop("b64", None)
                if result.get("estado") == "OK" and content:
                    name = re.sub(r'[<>:"/\\|?*]', "_", f"factura_{contract}_{result['periodo']}.pdf")
                    data = base64.b64decode(content)
                    try:
                        save_file(self.output / name, data)
                    except FileInUseError as e:
                        result["estado"] = "ERROR"
                        result["detalle"] = str(e)
                        self.logger.error(f"{tag}: {e}")
                    else:
                        result["archivo"] = name
                        self.logger.info(f"{tag}: guardada factura {result['periodo']} ({result['valor']}, {len(data)} bytes).")
                elif result.get("estado") == "ERROR":
                    self.logger.error(f"{tag}: {result.get('detalle')}")
                else:
                    result["estado"] = "SIN FACTURAS"
                    self.logger.warning(f"{tag}: sin facturas tras {LOOKUP_RETRIES} intentos ({result.get('detalle') or 'respuesta vacía'}).")
                results[contract] = result
            if batch.get("finished") and len(results) >= len(contracts):
                break
        if self.is_stopped():
            self.logger.warning(f"[{label}] Cancelado por el usuario; se conserva lo ya descargado.")
            return results
        for contract in contracts:
            if contract not in results:
                results[contract] = {"contrato": contract, "estado": "ERROR", "detalle": f"sin respuesta en {RUN_TIMEOUT_SECONDS}s"}
                self.logger.error(f"[{label}] Contrato {contract}: sin respuesta en {RUN_TIMEOUT_SECONDS}s.")
        return results

    def get_account_contracts(self, driver):
        driver.set_script_timeout(ACCOUNT_SCRIPT_TIMEOUT_SECONDS)
        for attempt in range(1, LOOKUP_RETRIES + 1):
            if self.is_stopped():
                return None
            try:
                data = json.loads(driver.execute_async_script(ACCOUNT_SCRIPT, ACCOUNT_MAX_PAGES))
                contracts = {str(contract).strip() for contract in data.get("contracts") or [] if contract}
                if contracts:
                    self.logger.info(f"Contratos vinculados a la cuenta de EMCALI: {len(contracts)}.")
                    return contracts
                self.logger.warning(f"EMCALI no devolvió la lista de contratos de la cuenta (intento {attempt}/{LOOKUP_RETRIES}): {data.get('error') or 'lista vacía'}.")
            except Exception as e:
                self.logger.warning(f"No se pudo leer la lista de contratos de la cuenta (intento {attempt}/{LOOKUP_RETRIES}): {e}")
            self.stop_event.wait(RETRY_WAIT_SECONDS)
        if self.is_stopped():
            return None
        self.logger.warning("Se consultarán todos los contratos sin validar primero los vinculados a la cuenta.")
        return None

    def warm_up(self, driver, contract):
        try:
            driver.execute_script(WARMUP_SCRIPT, contract, WARMUP_TIMEOUT_SECONDS * 1000, WARMUP_POLL_SECONDS * 1000, WARMUP_CONFIRMATIONS, WARMUP_REQUEST_TIMEOUT_SECONDS * 1000)
            deadline = time.monotonic() + WARMUP_TIMEOUT_SECONDS + WARMUP_REQUEST_TIMEOUT_SECONDS + WARMUP_STATE_MARGIN_SECONDS
            data = None
            while time.monotonic() < deadline:
                if self.is_stopped():
                    try:
                        driver.execute_script("if (window.__emcaliWarmup) { window.__emcaliWarmup.cancel = true; }")
                    except Exception:
                        pass
                    self.logger.warning("Verificación de EMCALI cancelada por el usuario.")
                    return
                state = driver.execute_script("return window.__emcaliWarmup || null;")
                if state and state.get("finished"):
                    data = state
                    break
                self.stop_event.wait(1)
            if data is None:
                try:
                    driver.execute_script("if (window.__emcaliWarmup) { window.__emcaliWarmup.cancel = true; }")
                except Exception:
                    pass
                self.logger.warning(f"EMCALI no respondió facturas en {WARMUP_TIMEOUT_SECONDS}s (sin respuesta); se continúa igual.")
            elif data.get("ready"):
                self.logger.info(f"EMCALI listo para consultar ({data['attempts']} consulta(s), {data['ms'] / 1000:.0f}s).")
            else:
                self.logger.warning(f"EMCALI no respondió facturas en {data['ms'] / 1000:.0f}s ({data.get('error') or 'respuestas vacías'}); se continúa igual.")
        except Exception as e:
            self.logger.warning(f"No se pudo verificar si EMCALI estaba listo: {e}; se continúa igual.")

    def download_latest_invoices(self, driver, contracts, results):
        driver.get(INVOICES_URL)
        wait_portlet = "return !!(window.jQuery && document.querySelector('#urlPortal'));"
        deadline = time.monotonic() + PORTLET_LOAD_TIMEOUT_SECONDS
        while not driver.execute_script(wait_portlet):
            if self.is_stopped():
                return
            if time.monotonic() > deadline:
                raise TimeoutError("No cargó la página de duplicados de facturas de EMCALI.")
            self.stop_event.wait(0.5)
        if self.is_stopped():
            return
        linked = contracts
        account = self.get_account_contracts(driver)
        if account is not None:
            linked = [contract for contract in contracts if contract in account]
            for contract in contracts:
                if contract not in account:
                    results[contract] = {"contrato": contract, "estado": "NO ASOCIADO A LA CUENTA", "detalle": "El contrato no aparece en 'Mis contratos' de la cuenta de EMCALI."}
                    self.logger.warning(f"Contrato {contract}: no está vinculado a la cuenta de EMCALI; se omite.")
        if linked and not self.is_stopped():
            self.warm_up(driver, linked[0])
            if not self.is_stopped():
                results.update(self.run_contracts(driver, linked, "Descarga"))
        pending = [contract for contract in linked if contract in results and results[contract]["estado"] != "OK"]
        if pending and not self.is_stopped():
            self.logger.info(f"Pasada final: {len(pending)} contrato(s) sin factura o con error; se reintentan en {FINAL_PASS_WAIT_SECONDS}s.")
            self.stop_event.wait(FINAL_PASS_WAIT_SECONDS)
            if not self.is_stopped():
                retried = self.run_contracts(driver, pending, "Pasada final")
                for contract, result in retried.items():
                    if result["estado"] == "OK" or results[contract]["estado"] != "ERROR":
                        results[contract] = result

    def logout(self, driver):
        try:
            driver.set_script_timeout(30)
            status = driver.execute_async_script(
                "var done = arguments[arguments.length-1];"
                "fetch(arguments[0], {credentials: 'include', redirect: 'manual'})"
                ".then(function(r){ done(String(r.status)); }).catch(function(e){ done('error: ' + e); });", LOGOUT_URL
            )
            self.logger.info(f"Sesión de EMCALI cerrada ({status}).")
        except Exception as e:
            self.logger.warning(f"No se pudo cerrar la sesión de EMCALI: {e}")

    def run(self, records, download_all):
        user, password = self.get_credentials()
        stores = {}
        for record in records:
            stores.setdefault(record.contract, record.store)
        contracts = list(stores)
        self.logger.info(f"Iniciando descarga de EMCALI: {len(contracts)} contratos")
        begin = time.monotonic()
        results = {}
        driver = None
        logged = False
        failure = ""
        try:
            driver = open_driver(EMCALI_URL)
            logged = self.login(driver, user, password)
            if logged:
                self.download_latest_invoices(driver, contracts, results)
        except Exception as e:
            failure = str(e)
            self.logger.error(f"Ocurrió un error al descargar las facturas:\n\n {failure} \n\n", exc_info=True)
        finally:
            if logged and driver is not None:
                self.logout(driver)
            close_driver(driver)
        rows = []
        for contract in contracts:
            result = results.get(contract)
            if result is None:
                if self.is_stopped():
                    result = {"estado": "CANCELADO", "detalle": "Cancelado por el usuario."}
                else:
                    result = {"estado": "ERROR", "detalle": failure or "El contrato no fue procesado."}
            rows.append(self.make_row(
                contract,
                store=stores[contract],
                status=result.get("estado", ""),
                period=result.get("periodo", ""),
                value=result.get("valor", ""),
                due_date=result.get("vencimiento", ""),
                file=result.get("archivo", ""),
                detail=result.get("detalle", ""),
            ))
        counts = Counter(row["status"] for row in rows)
        self.logger.info(f"Descarga finalizada en {time.monotonic() - begin:.0f}s: {dict(counts)}")
        return rows
