import os
import logging
import threading
import time
from datetime import datetime
from pathlib import Path

from core import credentials
from core.logger import logger
from core.master import PROVIDERS, MasterError, load_master as read_master
from core.settings import get_output_dir, load_settings, save_settings
from core.summary import write_consolidated_summary, write_summary
from providers import get_provider

ALL_CONTRACTS = "__ALL__"

class LogCollector(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.INFO)
        self.lines = []
        self.lines_lock = threading.Lock()

    def emit(self, record):
        try:
            stamp = datetime.fromtimestamp(record.created).strftime("%H:%M:%S")
            tag = f"[{record.threadName}] " if record.threadName in PROVIDERS else ""
            line = f"{stamp} | {record.levelname} | {tag}{record.getMessage()}"
            with self.lines_lock:
                self.lines.append(line)
        except Exception:
            pass

    def since(self, index):
        with self.lines_lock:
            return list(self.lines[index:]), len(self.lines)

class Api:
    def __init__(self):
        self._window = None
        self._settings = load_settings()
        self._master = None
        self._master_error = ""
        self._master_loading = False
        self._master_lock = threading.Lock()
        self._provider_info = {}
        self._provider_lock = threading.Lock()
        self._state_logged = False
        self._running = False
        self._stop_event = threading.Event()
        self._result = None
        self._thread = None
        self._current = []
        self._index = 0
        self._total = 0
        self._state_lock = threading.Lock()
        self._collector = LogCollector()
        logger.addHandler(self._collector)
        threading.Thread(target=self._preload_providers, daemon=True, name="preload_providers").start()

    def _preload_providers(self):
        try:
            for name in PROVIDERS:
                self._get_provider_info(name)
        except Exception as exc:
            logger.warning(f"No se pudieron precargar las comercializadoras: {exc}")

    def _format_date(self, value):
        return value.strftime("%d/%m/%Y %H:%M") if value else ""

    def _master_state(self):
        master = self._master
        return {
            "path": self._settings.get("master_path", ""),
            "modified": self._format_date(master.modified) if master else "",
            "loaded": master is not None,
            "loading": self._master_loading,
            "error": self._master_error,
            "total": sum(len(items) for items in master.records.values()) if master else 0,
        }

    def _get_provider_info(self, name):
        with self._provider_lock:
            if name not in self._provider_info:
                try:
                    cls = get_provider(name)
                    self._provider_info[name] = {
                        "available": True,
                        "message": "",
                        "credential_key": cls.credential_key,
                        "uses_period": bool(cls.uses_period),
                        "lists_from_portal": bool(getattr(cls, "lists_from_portal", False)),
                    }
                except Exception as exc:
                    logger.error(f"No se pudo cargar el proveedor {name}: {exc}", exc_info=True)
                    self._provider_info[name] = {
                        "available": False,
                        "message": f"{type(exc).__name__}: {exc}",
                        "credential_key": None,
                        "uses_period": False,
                        "lists_from_portal": False,
                    }
            return self._provider_info[name]

    def _has_credentials(self, key):
        try:
            return credentials.get_credentials(key) is not None
        except Exception:
            return False

    def get_state(self):
        started = time.perf_counter()
        providers = []
        for name in PROVIDERS:
            info = self._get_provider_info(name)
            key = info["credential_key"]
            count = len(self._master.records.get(name, [])) if self._master else 0
            providers.append({
                "name": name,
                "count": count,
                "available": info["available"],
                "message": info["message"],
                "credential_key": key,
                "uses_period": info["uses_period"],
                "lists_from_portal": info["lists_from_portal"],
                "has_credentials": self._has_credentials(key) if key else None,
            })
        state = {
            "providers": providers,
            "master": self._master_state(),
            "output_dir": str(get_output_dir(self._settings)),
            "running": self._running,
        }
        if not self._state_logged:
            self._state_logged = True
            logger.info(f"Estado inicial listo en {time.perf_counter() - started:.2f} s")
        return state

    def load_master(self, force=False):
        with self._master_lock:
            self._master_loading = True
            started = time.perf_counter()
            try:
                self._master = read_master(self._settings.get("master_path", ""), bool(force))
                self._master_error = ""
                total = sum(len(items) for items in self._master.records.values())
                logger.info(f"Maestra cargada en {time.perf_counter() - started:.2f} s: {total} contratos (caché {'sí' if self._master.from_cache else 'no'})")
            except MasterError as exc:
                self._master = None
                self._master_error = str(exc)
                logger.error(f"No se pudo cargar la maestra: {exc}")
            except Exception as exc:
                self._master = None
                self._master_error = f"Error inesperado al cargar la maestra: {exc}"
                logger.error(f"Error inesperado al cargar la maestra: {exc}", exc_info=True)
            finally:
                self._master_loading = False
        return self.get_state()

    def get_contracts(self, provider):
        records = self._master.records.get(provider, []) if self._master else []
        return [{"value": record.contract, "label": record.label} for record in records]

    def choose_master_file(self):
        try:
            import webview
            selected = self._window.create_file_dialog(
                webview.FileDialog.OPEN,
                allow_multiple=False,
                file_types=("Archivos de Excel (*.xlsx;*.xlsm)",),
            )
        except Exception as exc:
            logger.error(f"No se pudo abrir el selector de archivos: {exc}", exc_info=True)
            return {"ok": False, "error": f"No se pudo abrir el selector de archivos: {exc}"}
        if not selected:
            return {"ok": False, "cancelled": True}
        self._settings["master_path"] = str(selected[0])
        save_settings(self._settings)
        state = self.load_master()
        state["ok"] = True
        return state

    def choose_output_dir(self):
        try:
            import webview
            selected = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        except Exception as exc:
            logger.error(f"No se pudo abrir el selector de carpetas: {exc}", exc_info=True)
            return {"ok": False, "error": f"No se pudo abrir el selector de carpetas: {exc}"}
        if not selected:
            return {"ok": False, "cancelled": True}
        self._settings["output_dir"] = str(selected[0])
        save_settings(self._settings)
        return {"ok": True, "output_dir": str(get_output_dir(self._settings))}

    def start_download(self, providers, contract, period, portal_scope="portal"):
        if portal_scope not in ("portal", "master"):
            return {"ok": False, "error": "Alcance no válido."}
        if isinstance(providers, str):
            providers = [providers]
        names = [name for name in PROVIDERS if name in set(providers or [])]
        if not names:
            return {"ok": False, "error": "Seleccione al menos una comercializadora."}
        if self._running:
            return {"ok": False, "error": "Ya hay una descarga en curso."}
        if self._master is None:
            return {"ok": False, "error": "La maestra no está cargada."}
        missing = []
        for name in names:
            info = self._get_provider_info(name)
            if not info["available"]:
                return {"ok": False, "error": f"La comercializadora {name} no está disponible: {info['message']}"}
            key = info["credential_key"]
            if key and not self._has_credentials(key) and key not in missing:
                missing.append(key)
        if missing:
            return {"ok": False, "needs_credentials": missing[0], "missing_credentials": missing}
        single = len(names) == 1 and contract != ALL_CONTRACTS
        jobs = []
        for name in names:
            records = list(self._master.records.get(name, []))
            if single:
                records = [record for record in records if record.contract == contract]
            if not records and single:
                return {"ok": False, "error": "No se encontró el contrato seleccionado en la maestra."}
            from_portal = self._get_provider_info(name)["lists_from_portal"]
            download_all = not single
            if from_portal and not single and portal_scope == "master":
                download_all = False
            skipped = not records and not (from_portal and download_all)
            if skipped:
                logger.warning(f"{name}: no tiene contratos en la maestra; se omite.")
            jobs.append((name, records, skipped, download_all))
        if all(job[2] for job in jobs):
            return {"ok": False, "error": "Las comercializadoras seleccionadas no tienen contratos en la maestra."}
        self._running = True
        self._result = None
        self._current = []
        self._index = 0
        self._total = len(jobs)
        self._stop_event = threading.Event()
        self._thread = threading.Thread(
            target=self._run_download,
            args=(jobs, period),
            daemon=True,
        )
        self._thread.start()
        return {"ok": True}

    def _run_provider(self, name, records, download_all, period, output_dir):
        cls = get_provider(name)
        if cls.uses_period:
            instance = cls(output_dir, logger, self._stop_event, period)
        else:
            instance = cls(output_dir, logger, self._stop_event)
        if getattr(cls, "lists_from_portal", False) and download_all:
            logger.info(f"Iniciando descarga de {name} (todas las cuentas del portal)")
        elif getattr(cls, "lists_from_portal", False):
            logger.info(f"Iniciando descarga de {name} ({len(records)} contrato(s) de la maestra)")
        else:
            logger.info(f"Iniciando descarga de {name} ({len(records)} contrato(s))")
        rows = instance.run(records, download_all)
        summary_path = write_summary(rows, instance.output)
        logger.info(f"Descarga de {name} finalizada. Resumen: {summary_path}")
        return rows, str(summary_path), str(instance.output)

    def _run_job(self, position, job, period, output_dir, results, collected, totals, errors):
        name, records, skipped, download_all = job
        entry = results[position]
        if skipped:
            entry["error"] = "Sin contratos en la maestra"
            return
        if self._stop_event.is_set():
            entry["cancelled"] = True
            return
        previous_name = threading.current_thread().name
        threading.current_thread().name = name
        with self._state_lock:
            self._current.append(name)
        try:
            rows, summary, folder = self._run_provider(name, records, download_all, period, output_dir)
            entry["summary"] = summary
            entry["folder"] = folder
            with self._state_lock:
                for row in rows:
                    status = str(row.get("status") or "Sin estado")
                    entry["counts"][status] = entry["counts"].get(status, 0) + 1
                    totals[status] = totals.get(status, 0) + 1
                collected[position] = (name, rows)
        except Exception as exc:
            logger.error(f"Error en la descarga de {name}: {exc}", exc_info=True)
            entry["error"] = str(exc) or type(exc).__name__
            with self._state_lock:
                errors.append(f"{name}: {entry['error']}")
        finally:
            with self._state_lock:
                self._current.remove(name)
                self._index += 1
            threading.current_thread().name = previous_name

    def _run_download(self, jobs, period):
        results = [{"name": job[0], "counts": {}, "summary": "", "folder": "", "error": "", "cancelled": False} for job in jobs]
        collected = {}
        totals = {}
        errors = []
        try:
            output_dir = get_output_dir(self._settings)
            for position in range(len(jobs)):
                self._run_job(position, jobs[position], period, output_dir, results, collected, totals, errors)
            ordered = [collected[position] for position in sorted(collected)]
            summary = next((entry["summary"] for entry in results if entry["summary"]), "")
            if len(jobs) >= 2 and ordered:
                try:
                    summary = str(write_consolidated_summary(ordered, output_dir))
                    logger.info(f"Resumen general: {summary}")
                except Exception as exc:
                    logger.error(f"No se pudo escribir el resumen general: {exc}", exc_info=True)
                    errors.append(f"Resumen general: {exc}")
            self._result = {
                "providers": results,
                "counts": totals,
                "summary": summary,
                "error": "; ".join(errors),
                "stopped": self._stop_event.is_set(),
            }
        except Exception as exc:
            logger.error(f"Error en la descarga: {exc}", exc_info=True)
            self._result = {"providers": results, "counts": totals, "summary": "", "error": str(exc) or type(exc).__name__, "stopped": self._stop_event.is_set()}
        finally:
            self._running = False

    def stop_download(self):
        if self._running:
            self._stop_event.set()
            logger.info("Se solicitó detener la descarga")
        return {"ok": True}

    def get_progress(self, since=0):
        lines, next_index = self._collector.since(int(since or 0))
        running = self._running
        return {
            "lines": lines,
            "next": next_index,
            "running": running,
            "current": ", ".join(self._current) if running else "",
            "index": self._index,
            "total": self._total,
            "result": None if running else self._result,
        }

    def open_output_folder(self, provider=None):
        folder = get_output_dir(self._settings)
        if provider:
            try:
                candidate = folder / get_provider(provider).folder_name
                if candidate.is_dir():
                    folder = candidate
            except Exception:
                pass
        return self.open_path(str(folder))

    def open_path(self, path):
        try:
            os.startfile(str(Path(path)))
            return {"ok": True}
        except Exception as exc:
            logger.error(f"No se pudo abrir {path}: {exc}", exc_info=True)
            return {"ok": False, "error": f"No se pudo abrir la ruta: {exc}"}

    def get_credentials_status(self):
        keys = list(credentials.CREDENTIAL_KEYS)
        return {"keys": [{"key": key, "configured": self._has_credentials(key)} for key in keys]}

    def save_credentials(self, key, username, password):
        if not username or not password:
            return {"ok": False, "error": "Ingrese usuario y contraseña."}
        try:
            credentials.set_credentials(key, username, password)
        except Exception as exc:
            logger.error(f"No se pudieron guardar las credenciales de {key}: {type(exc).__name__}")
            return {"ok": False, "error": "No se pudieron guardar las credenciales."}
        logger.info(f"Credenciales guardadas para {key}")
        return {"ok": True, **self.get_credentials_status()}

    def delete_credentials(self, key):
        try:
            credentials.delete_credentials(key)
        except Exception as exc:
            logger.error(f"No se pudieron borrar las credenciales de {key}: {type(exc).__name__}")
            return {"ok": False, "error": "No se pudieron borrar las credenciales."}
        logger.info(f"Credenciales borradas para {key}")
        return {"ok": True, **self.get_credentials_status()}

    def import_legacy_credentials(self):
        try:
            imported = credentials.import_legacy_credentials(store=True)
        except Exception as exc:
            logger.error(f"No se pudieron importar las credenciales: {type(exc).__name__}")
            return {"ok": False, "error": "No se pudieron importar las credenciales de los bots anteriores."}
        logger.info(f"Credenciales importadas: {sum(1 for ok in imported.values() if ok)} de {len(imported)}")
        return {"ok": True, "imported": imported, **self.get_credentials_status()}
