const ALL_CONTRACTS = "__ALL__";
const POLL_MS = 500;

const $ = id => document.getElementById(id);

const app = {
  state: null,
  selected: [],
  scope: "portal",
  ALL: "__TODAS__",
  running: false,
  logIndex: 0,
  pollTimer: null,
  summaryPath: "",
  credKey: null,
  credStatus: [],
};

function currentMonth() {
  const now = new Date();
  return now.getFullYear() + "-" + String(now.getMonth() + 1).padStart(2, "0");
}

function orderedSelection() {
  return app.state ? app.state.providers.filter(p => app.selected.includes(p.name)).map(p => p.name) : [];
}

function findProvider(name) {
  return app.state ? app.state.providers.find(p => p.name === name) : null;
}

function renderMaster() {
  const master = app.state.master;
  $("master-path").textContent = master.path || "-";
  $("master-modified").textContent = master.modified || "-";
  $("master-total").textContent = master.loaded ? String(master.total) : "-";
  $("master-spinner").hidden = !master.loading;
  $("master-loading").hidden = !master.loading;
  const banner = $("master-error");
  banner.hidden = !master.error;
  banner.textContent = master.error || "";
  $("change-master").disabled = master.loading || app.running;
  $("reload-master").disabled = master.loading || app.running;
}

function renderProviders() {
  const box = $("providers");
  box.innerHTML = "";
  const providers = app.state.providers;
  const usable = providers.filter(p => p.available);
  const allOn = usable.length > 0 && usable.every(p => app.selected.includes(p.name));
  const total = providers.reduce((sum, p) => sum + p.count, 0);
  const cards = [{ name: app.ALL, title: "Todas las comercializadoras", detail: total + " contratos", on: allOn, available: usable.length > 0, all: true }];
  for (const provider of providers) {
    cards.push({
      name: provider.name,
      title: provider.name,
      detail: provider.available ? provider.count + " contratos" : "No disponible",
      on: app.selected.includes(provider.name),
      available: provider.available,
      message: provider.message,
    });
  }
  for (const card of cards) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "provider" + (card.all ? " all" : "") + (card.on ? " on" : "");
    button.disabled = app.running || !card.available;
    button.dataset.name = card.name;
    const title = document.createElement("b");
    title.textContent = card.title;
    const detail = document.createElement("span");
    detail.textContent = card.detail;
    if (!card.available && card.message) button.title = card.message;
    button.append(title, detail);
    button.onclick = () => (card.all ? toggleAll() : toggleProvider(card.name));
    box.appendChild(button);
  }
}

async function applySelection() {
  renderProviders();
  await renderContracts();
  renderProviderExtras();
  refreshButtons();
}

async function toggleProvider(name) {
  const index = app.selected.indexOf(name);
  if (index >= 0) app.selected.splice(index, 1);
  else app.selected.push(name);
  await applySelection();
}

async function toggleAll() {
  const usable = app.state.providers.filter(p => p.available).map(p => p.name);
  const allOn = usable.every(name => app.selected.includes(name));
  app.selected = allOn ? [] : usable;
  await applySelection();
}

function allOptionText(provider, count) {
  if (!provider.lists_from_portal) return "Todos los contratos (" + count + ")";
  return app.scope === "master" ? "Todos los contratos de la maestra (" + count + ")" : "Todas las cuentas del portal";
}

function renderScope() {
  const names = orderedSelection();
  const portal = names.map(findProvider).filter(p => p.lists_from_portal);
  const value = $("contract").value;
  const specific = names.length === 1 && !!value && value !== ALL_CONTRACTS;
  const box = $("scope-box");
  box.hidden = portal.length === 0 || specific;
  if (box.hidden) return;
  const total = portal.reduce((sum, p) => sum + p.count, 0);
  $("scope-title").textContent = "Cuentas de " + portal.map(p => p.name).join(", ");
  $("scope-master-label").textContent = "Solo los contratos de la maestra (" + total + ")";
  for (const radio of document.querySelectorAll("input[name=scope]")) {
    radio.checked = radio.value === app.scope;
    radio.disabled = app.running;
  }
  const empty = portal.filter(p => p.count === 0).map(p => p.name);
  const note = $("scope-note");
  note.hidden = !(app.scope === "master" && empty.length > 0);
  note.textContent = "La maestra no tiene contratos de " + empty.join(", ") + "; se omitirá.";
  const select = $("contract");
  if (names.length === 1 && select.options.length > 0) {
    select.options[0].textContent = allOptionText(portal[0], portal[0].count);
  }
}

async function renderContracts() {
  const select = $("contract");
  select.innerHTML = "";
  const names = orderedSelection();
  if (names.length === 0) {
    select.disabled = true;
    return;
  }
  if (names.length > 1) {
    const total = names.reduce((sum, name) => sum + findProvider(name).count, 0);
    const option = document.createElement("option");
    option.value = ALL_CONTRACTS;
    option.textContent = "Todos los contratos de las " + names.length + " comercializadoras (" + total + ")";
    select.appendChild(option);
    select.disabled = true;
    return;
  }
  const name = names[0];
  const contracts = await pywebview.api.get_contracts(name);
  if (orderedSelection().join("|") !== name) return;
  select.innerHTML = "";
  const all = document.createElement("option");
  all.value = ALL_CONTRACTS;
  all.textContent = allOptionText(findProvider(name), contracts.length);
  select.appendChild(all);
  for (const item of contracts) {
    const option = document.createElement("option");
    option.value = item.value;
    option.textContent = item.label;
    select.appendChild(option);
  }
  select.disabled = app.running;
  renderScope();
}

function renderProviderExtras() {
  const names = orderedSelection();
  const chosen = names.map(findProvider);
  const usesPeriod = chosen.some(p => p.uses_period);
  $("period-field").hidden = !usesPeriod;
  $("period-note").hidden = !chosen.some(p => p.lists_from_portal);
  renderScope();
  const lines = $("cred-lines");
  lines.innerHTML = "";
  const needLogin = chosen.filter(p => p.credential_key);
  lines.hidden = needLogin.length === 0;
  for (const provider of needLogin) {
    const row = document.createElement("div");
    row.className = "cred-row";
    const dot = document.createElement("span");
    dot.className = "dot " + (provider.has_credentials ? "ok" : "bad");
    const text = document.createElement("span");
    text.textContent = provider.name + ": " + (provider.has_credentials ? "credenciales configuradas" : "credenciales sin configurar");
    row.append(dot, text);
    if (!provider.has_credentials) {
      const link = document.createElement("a");
      link.href = "#";
      link.textContent = "Configurar";
      link.onclick = event => {
        event.preventDefault();
        openCredentials(provider.credential_key);
      };
      row.appendChild(link);
    }
    lines.appendChild(row);
  }
  const warning = $("provider-warning");
  const unavailable = chosen.filter(p => !p.available);
  warning.hidden = unavailable.length === 0;
  warning.textContent = unavailable.map(p => p.name + " no está disponible: " + p.message).join(" ");
}

function renderOutput() {
  $("output-dir").textContent = app.state.output_dir || "-";
}

function refreshButtons() {
  const ready = app.selected.length > 0 && app.state.master.loaded && !app.running;
  $("download").disabled = !ready;
  $("stop").disabled = !app.running;
  $("change-output").disabled = app.running;
  $("contract").disabled = app.running || orderedSelection().length !== 1;
  $("period").disabled = app.running;
  $("open-credentials").disabled = false;
}

function renderAll() {
  renderMaster();
  renderProviders();
  renderProviderExtras();
  renderOutput();
  refreshButtons();
}

async function refreshState() {
  app.state = await pywebview.api.get_state();
  renderAll();
  await renderContracts();
  refreshButtons();
}

async function loadMaster(force) {
  app.state.master.loading = true;
  app.state.master.error = "";
  renderMaster();
  try {
    app.state = await pywebview.api.load_master(force === true);
  } catch (error) {
    app.state.master.loading = false;
    app.state.master.error = "No se pudo cargar la maestra: " + error;
  }
  renderAll();
  await renderContracts();
  refreshButtons();
}

function appendLog(line) {
  const log = $("log");
  const parts = line.split(" | ");
  const level = parts.length > 1 ? parts[1].trim() : "INFO";
  const row = document.createElement("div");
  row.className = level;
  row.textContent = line;
  log.appendChild(row);
}

function setStatus(text, kind) {
  $("status-text").textContent = text;
  $("status-dot").className = "dot" + (kind ? " " + kind : "");
}

function renderResult(result) {
  const counts = $("counts");
  counts.innerHTML = "";
  const table = $("res-table");
  table.innerHTML = "";
  $("result").hidden = false;
  for (const entry of result.providers || []) {
    const row = table.insertRow();
    row.insertCell().textContent = entry.name;
    const info = row.insertCell();
    if (entry.error) {
      info.className = "err";
      info.textContent = "Error: " + entry.error;
    } else if (entry.cancelled) {
      info.textContent = "Cancelada";
    } else {
      info.textContent = Object.entries(entry.counts).map(([status, total]) => status + ": " + total).join(", ") || "Sin filas";
    }
    const action = row.insertCell();
    if (entry.folder) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn secondary";
      button.textContent = "Abrir carpeta";
      button.onclick = () => pywebview.api.open_path(entry.folder);
      action.appendChild(button);
    }
  }
  if (result.error && !(result.providers || []).length) {
    const chip = document.createElement("span");
    chip.className = "chip err";
    chip.textContent = "Error: " + result.error;
    counts.appendChild(chip);
  }
  for (const [status, total] of Object.entries(result.counts || {})) {
    const chip = document.createElement("span");
    chip.className = "chip";
    chip.textContent = status + ": " + total;
    counts.appendChild(chip);
  }
  app.summaryPath = result.summary || "";
  $("open-summary").hidden = !app.summaryPath;
}

async function poll() {
  let progress;
  try {
    progress = await pywebview.api.get_progress(app.logIndex);
  } catch (error) {
    app.pollTimer = setTimeout(poll, POLL_MS);
    return;
  }
  const log = $("log");
  const stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
  for (const line of progress.lines) appendLog(line);
  app.logIndex = progress.next;
  if (stick || progress.lines.length) log.scrollTop = log.scrollHeight;
  if (progress.running) {
    if (progress.current) setStatus("Descargando " + progress.current + " (" + progress.index + " de " + progress.total + " terminadas)", "run");
    app.pollTimer = setTimeout(poll, POLL_MS);
    return;
  }
  app.running = false;
  const result = progress.result;
  $("pbar").className = "pbar " + (result && result.error ? "err" : "done");
  if (result) {
    renderResult(result);
    if (result.error) setStatus("Finalizó con errores", "bad");
    else if (result.stopped) setStatus("Descarga detenida", "");
    else setStatus("Descarga finalizada", "ok");
  } else {
    setStatus("Finalizó", "");
  }
  renderAll();
  await renderContracts();
  refreshButtons();
}

async function startDownload() {
  const names = orderedSelection();
  if (names.length === 0) return;
  const period = names.some(name => findProvider(name).uses_period) ? $("period").value || currentMonth() : null;
  $("download").disabled = true;
  let response;
  try {
    response = await pywebview.api.start_download(names, $("contract").value || ALL_CONTRACTS, period, app.scope);
  } catch (error) {
    response = { ok: false, error: String(error) };
  }
  if (!response.ok) {
    refreshButtons();
    if (response.missing_credentials || response.needs_credentials) {
      openCredentials((response.missing_credentials || [response.needs_credentials])[0]);
      return;
    }
    setStatus(response.error || "No se pudo iniciar la descarga", "bad");
    return;
  }
  app.running = true;
  $("result").hidden = true;
  $("log").innerHTML = "";
  const progress = await pywebview.api.get_progress(0);
  app.logIndex = progress.next;
  for (const line of progress.lines) appendLog(line);
  $("pbar").className = "pbar running";
  setStatus("Descargando " + names.length + " comercializadora(s)...", "run");
  renderAll();
  $("contract").disabled = true;
  clearTimeout(app.pollTimer);
  app.pollTimer = setTimeout(poll, POLL_MS);
}

async function stopDownload() {
  $("stop").disabled = true;
  setStatus("Deteniendo...", "run");
  await pywebview.api.stop_download();
}

async function changeMaster() {
  const response = await pywebview.api.choose_master_file();
  if (response.cancelled) return;
  if (response.error) {
    app.state.master.error = response.error;
    renderMaster();
    return;
  }
  app.state = response;
  renderAll();
  await renderContracts();
  refreshButtons();
}

async function changeOutput() {
  const response = await pywebview.api.choose_output_dir();
  if (response.ok) {
    app.state.output_dir = response.output_dir;
    renderOutput();
  } else if (response.error) {
    setStatus(response.error, "bad");
  }
}

function renderCredList() {
  const list = $("cred-list");
  list.innerHTML = "";
  for (const item of app.credStatus) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "cred-item" + (item.key === app.credKey ? " on" : "");
    const dot = document.createElement("span");
    dot.className = "dot " + (item.configured ? "ok" : "bad");
    const name = document.createElement("b");
    name.textContent = item.key;
    const state = document.createElement("span");
    state.textContent = item.configured ? "Configurada" : "Sin configurar";
    button.append(dot, name, state);
    button.onclick = () => selectCredKey(item.key);
    list.appendChild(button);
  }
}

function selectCredKey(key) {
  app.credKey = key;
  $("cred-form-title").textContent = "Credenciales de " + key;
  $("cred-user").value = "";
  $("cred-pass").value = "";
  $("cred-message").hidden = true;
  const form = $("cred-form");
  for (const element of form.querySelectorAll("input, button")) element.disabled = false;
  renderCredList();
  $("cred-user").focus();
}

function showMessage(id, text, kind) {
  const box = $(id);
  box.hidden = !text;
  box.textContent = text || "";
  box.className = "banner" + (kind ? " " + kind : "");
}

async function openCredentials(key) {
  $("modal").hidden = false;
  $("import-confirm").hidden = true;
  $("import-legacy").hidden = false;
  showMessage("import-result", "");
  try {
    const status = await pywebview.api.get_credentials_status();
    app.credStatus = status.keys;
    app.credKey = null;
    for (const element of $("cred-form").querySelectorAll("input, button")) element.disabled = true;
    $("cred-form-title").textContent = "Seleccione una clave";
    renderCredList();
    if (key && app.credStatus.some(item => item.key === key)) selectCredKey(key);
  } catch (error) {
    showMessage("import-result", "No se pudo cargar el estado de las credenciales: " + error, "error");
  }
}

async function closeCredentials() {
  $("modal").hidden = true;
  $("cred-pass").value = "";
  await refreshState();
}

async function saveCredentials(event) {
  event.preventDefault();
  if (!app.credKey) return;
  try {
    const response = await pywebview.api.save_credentials(app.credKey, $("cred-user").value.trim(), $("cred-pass").value);
    $("cred-pass").value = "";
    if (response.ok) {
      app.credStatus = response.keys;
      renderCredList();
      showMessage("cred-message", "Credenciales guardadas.", "ok");
    } else {
      showMessage("cred-message", response.error, "error");
    }
  } catch (error) {
    $("cred-pass").value = "";
    showMessage("cred-message", "No se pudieron guardar las credenciales: " + error, "error");
  }
}

async function deleteCredentials() {
  if (!app.credKey) return;
  const response = await pywebview.api.delete_credentials(app.credKey);
  if (response.ok) {
    app.credStatus = response.keys;
    renderCredList();
    showMessage("cred-message", "Credenciales borradas.", "ok");
  } else {
    showMessage("cred-message", response.error, "error");
  }
}

async function importLegacy() {
  $("import-confirm").hidden = true;
  $("import-legacy").hidden = false;
  showMessage("import-result", "Importando...", "");
  try {
    const response = await pywebview.api.import_legacy_credentials();
    if (!response.ok) {
      showMessage("import-result", response.error, "error");
      return;
    }
    app.credStatus = response.keys;
    renderCredList();
    const entries = Object.entries(response.imported || {});
    const done = entries.filter(([, ok]) => ok).map(([key]) => key);
    const missing = entries.filter(([, ok]) => !ok).map(([key]) => key);
    let text = done.length ? "Importadas: " + done.join(", ") + "." : "No se importó ninguna credencial.";
    if (missing.length) text += " Sin datos: " + missing.join(", ") + ".";
    showMessage("import-result", text, done.length ? "ok" : "");
  } catch (error) {
    showMessage("import-result", "No se pudieron importar las credenciales: " + error, "error");
  }
}

function bindEvents() {
  $("contract").onchange = renderScope;
  for (const radio of document.querySelectorAll("input[name=scope]")) {
    radio.onchange = () => {
      app.scope = radio.value;
      renderScope();
    };
  }
  $("download").onclick = startDownload;
  $("stop").onclick = stopDownload;
  $("change-master").onclick = changeMaster;
  $("reload-master").onclick = () => loadMaster(true);
  $("change-output").onclick = changeOutput;
  $("open-folder").onclick = () => {
    const names = orderedSelection();
    pywebview.api.open_output_folder(names.length === 1 ? names[0] : null);
  };
  $("open-summary").onclick = () => app.summaryPath && pywebview.api.open_path(app.summaryPath);
  $("open-credentials").onclick = () => openCredentials(null);
  $("close-credentials").onclick = closeCredentials;
  $("cred-form").onsubmit = saveCredentials;
  $("cred-delete").onclick = deleteCredentials;
  $("import-legacy").onclick = () => {
    $("import-legacy").hidden = true;
    $("import-confirm").hidden = false;
  };
  $("import-no").onclick = () => {
    $("import-confirm").hidden = true;
    $("import-legacy").hidden = false;
  };
  $("import-yes").onclick = importLegacy;
  $("modal").onclick = event => {
    if (event.target === $("modal")) closeCredentials();
  };
  document.onkeydown = event => {
    if (event.key === "Escape" && !$("modal").hidden) closeCredentials();
  };
}

const LOADING_CONTROLS = ["change-master", "reload-master", "change-output", "open-folder", "open-credentials", "download", "stop"];

function paintLoading() {
  try {
    $("period").value = currentMonth();
    bindEvents();
    for (const id of LOADING_CONTROLS) $(id).disabled = true;
    $("master-spinner").hidden = false;
    $("master-loading").hidden = false;
    const box = $("providers");
    const note = document.createElement("span");
    note.className = "muted";
    note.textContent = "Cargando comercializadoras...";
    box.appendChild(note);
    setStatus("Cargando...", "run");
  } catch (error) {
    setStatus("Error al iniciar: " + error, "bad");
  }
}

async function init() {
  try {
    app.state = await pywebview.api.get_state();
    $("open-folder").disabled = false;
    if (app.state.running) {
      app.running = true;
      $("pbar").className = "pbar running";
      setStatus("Descargando...", "run");
      app.pollTimer = setTimeout(poll, POLL_MS);
    } else {
      setStatus("En espera", "");
    }
    renderAll();
    await loadMaster(false);
  } catch (error) {
    setStatus("Error al iniciar: " + error, "bad");
  }
}

paintLoading();
window.addEventListener("pywebviewready", init);
