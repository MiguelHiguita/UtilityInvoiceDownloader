import os
from pathlib import Path
from dataclasses import dataclass
from typing import Literal, Optional

from core.logger import logger
from core.settings import BROWSER_DATA_PATH, BOTS_LOCK_PATH

BROWSER_PROFILE_MAX_MB = 300
ATTACH_MODE = True
WARM_PROFILE = True
LOGGER_NAME = "Bot Facturas Servicios Publicos"

@dataclass
class ElementLocator:
    by: Literal["id", "xpath", "text", "css"]
    value: str

@dataclass
class InteractionOptions:
    click: bool = False
    click_type: Literal["classic", "actionchains", "javascript"] = "actionchains"
    send_text: Optional[str] = None
    scroll: bool = True
    scroll_type: Literal["actionchains", "js_classic", "js_behaviour", "js_coords"] = "actionchains"
    clear: bool = False
    enter: bool = False
    paste: bool = False
    timeout: int = 120
    max_attempts: int = 3

def find_chrome():
    import winreg
    import win32api
    candidates = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe") as key:
                candidates.append(os.path.expandvars(winreg.QueryValue(key, None).strip('"')))
        except OSError:
            pass
    for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")):
        if base:
            candidates.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
    for path in candidates:
        if os.path.isfile(path):
            info = win32api.GetFileVersionInfo(path, "\\")
            ms, ls = info["FileVersionMS"], info["FileVersionLS"]
            return path, f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    raise FileNotFoundError("No se encontró Google Chrome instalado en este PC.")

def trusted_context():
    import ssl
    if "truststore" in getattr(ssl.SSLContext, "__module__", ""):
        return ssl.create_default_context()
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        pass
    try:
        from pip._vendor import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        return ssl.create_default_context()

def _download(url, timeout=60):
    import ssl
    import urllib.error
    import urllib.request
    contexts = (trusted_context(), ssl.create_default_context())
    for i, context in enumerate(contexts):
        try:
            with urllib.request.urlopen(url, context=context, timeout=timeout) as response:
                return response.read()
        except urllib.error.URLError as e:
            if not isinstance(e.reason, ssl.SSLCertVerificationError) or i == len(contexts) - 1:
                raise

def get_chromedriver(major, force=False):
    import io
    import json
    import shutil
    import zipfile
    from undetected_chromedriver.patcher import Patcher

    CHROME_FOR_TESTING_URL = "https://googlechromelabs.github.io/chrome-for-testing/latest-versions-per-milestone-with-downloads.json"

    drivers_dir = BROWSER_DATA_PATH / "drivers"
    target = drivers_dir / str(major) / "chromedriver.exe"
    if target.is_file() and not force:
        return target
    drivers_dir.mkdir(parents=True, exist_ok=True)
    logger.info(f"Descargando chromedriver para Chrome {major} (solo ocurre cuando Chrome se actualiza)...")
    milestone = json.loads(_download(CHROME_FOR_TESTING_URL))["milestones"][str(major)]
    url = next(d["url"] for d in milestone["downloads"]["chromedriver"] if d["platform"] == "win32")
    with zipfile.ZipFile(io.BytesIO(_download(url))) as package:
        data = package.read(next(n for n in package.namelist() if n.endswith("chromedriver.exe")))
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_exe = target.with_name("chromedriver_tmp.exe")
    temp_exe.write_bytes(data)
    patcher = Patcher(executable_path=str(temp_exe), version_main=major)
    patcher.auto()
    if not patcher.is_binary_patched(str(temp_exe)):
        with open(temp_exe, "ab") as file:
            file.write(b"undetected chromedriver")
        logger.warning("uc no encontró qué parchear en este chromedriver; se usará sin parche.")
    os.replace(temp_exe, target)
    for old in drivers_dir.iterdir():
        if old.is_dir() and old.name != str(major):
            shutil.rmtree(old, ignore_errors=True)
    logger.info(f"chromedriver {major} listo en: {target}")
    return target

def _kill_profile_orphans(profile):
    import psutil
    target = os.path.normcase(str(profile))
    orphans = []
    for proc in psutil.process_iter(["name", "cmdline"]):
        try:
            if (proc.info["name"] or "").lower() != "chrome.exe":
                continue
            for arg in proc.info["cmdline"] or []:
                if arg.startswith("--user-data-dir=") and os.path.normcase(arg.split("=", 1)[1].strip('"')) == target:
                    orphans.append(proc)
                    break
        except psutil.Error:
            continue
    for proc in orphans:
        try:
            proc.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(orphans, timeout=10)
    if orphans:
        logger.warning(f"Se cerraron {len(orphans)} procesos de Chrome huérfanos del perfil {profile.name}.")

def _merge_dict(base, extra):
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge_dict(base[key], value)
        else:
            base[key] = value
    return base

def _write_preferences(profile):
    import json
    prefs_path = profile / "Default" / "Preferences"
    prefs = {}
    if prefs_path.is_file():
        try:
            prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError):
            logger.warning(f"Preferencias del perfil {profile.name} dañadas; se regeneran.")
    downloads = str(Path.home() / "Downloads")
    os.makedirs(downloads, exist_ok=True)
    _merge_dict(prefs, {
        "download": {"default_directory": downloads, "prompt_for_download": False, "directory_upgrade": True},
        "savefile": {"default_directory": downloads},
        "credentials_enable_service": False,
        "autofill": {"profile_enabled": False, "credit_card_enabled": False},
        "translate": {"enabled": False},
        "profile": {
            "exited_cleanly": True,
            "password_manager_enabled": False,
            "password_manager_leak_detection": False,
            "default_content_setting_values": {"automatic_downloads": 1, "notifications": 2},
        },
    })
    prefs_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = prefs_path.with_name("Preferences.tmp")
    temp_path.write_text(json.dumps(prefs, ensure_ascii=True), encoding="ascii")
    os.replace(temp_path, prefs_path)

def _prepare_profile(profile):
    import shutil

    BROWSER_PRUNE_ROOT = (
        "ShaderCache", "GrShaderCache", "GraphiteDawnCache", "GPUPersistentCache", "Crashpad", "BrowserMetrics",
        "CrashpadMetrics", "optimization_guide_model_store", "OptGuideOnDevice", "screen_ai", "component_crx_cache",
        "extensions_crx_cache", "Webstore Downloads", "segmentation_platform", "SwReporter", "Snapshots"
    )

    BROWSER_PRUNE_DEFAULT = (
        "Cache", "Code Cache", "GPUCache", "DawnGraphiteCache", "DawnWebGPUCache", "DawnCache",
        "Service Worker", "Sessions", "Session Storage", "History", "Visited Links", "Top Sites",
        "Favicons", "Shortcuts", "Network Action Predictor", "blob_storage", "Download Service",
        "optimization_guide", "Feature Engagement Tracker", "Segmentation Platform", "shared_proto_db",
        "commerce_subscription_db", "discounts_db", "parcel_tracking_db", "chrome_cart_db",
        "Site Characteristics Database", "BudgetDatabase", "heavy_ad_intervention_opt_out", "GCM Store"
    )

    try:
        (profile / "lockfile").unlink(missing_ok=True)
    except PermissionError:
        _kill_profile_orphans(profile)
    for base, prefixes in ((profile, BROWSER_PRUNE_ROOT), (profile / "Default", BROWSER_PRUNE_DEFAULT)):
        if not base.is_dir():
            continue
        for item in base.iterdir():
            if item.name.startswith(prefixes) or item.suffix == ".pma":
                try:
                    if item.is_dir():
                        shutil.rmtree(item)
                    else:
                        item.unlink()
                except OSError as e:
                    logger.warning(f"No se pudo limpiar {item}: {e}")
    size_mb = sum(f.stat().st_size for f in profile.rglob("*") if f.is_file()) / 2**20 if profile.is_dir() else 0
    if size_mb > BROWSER_PROFILE_MAX_MB:
        if WARM_PROFILE:
            logger.warning(f"El perfil {profile.name} ocupa {size_mb:.0f} MB (límite {BROWSER_PROFILE_MAX_MB} MB); se conserva para mantener las cookies de Google.")
        else:
            logger.warning(f"El perfil {profile.name} ocupa {size_mb:.0f} MB (límite {BROWSER_PROFILE_MAX_MB} MB); se reinicia.")
            shutil.rmtree(profile, ignore_errors=True)
            size_mb = 0
    _write_preferences(profile)
    return size_mb

def _kill_on_close_job(*pids):
    import win32api
    import win32con
    import win32job
    job = win32job.CreateJobObject(None, "")
    info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
    for pid in pids:
        try:
            handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pid)
            try:
                win32job.AssignProcessToJobObject(job, handle)
            finally:
                handle.Close()
        except Exception as e:
            logger.warning(f"No se pudo asociar el proceso {pid} al job del navegador: {e}")
    return job

BROWSER_ARGS = (
    "--lang=es-CO",
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--disable-features=CalculateNativeWinOcclusion,IntensiveWakeUpThrottling,OptimizationGuideModelDownloading,OptimizationHintsFetching,OptimizationTargetPrediction,OptimizationHints",
    "--disable-component-update",
    "--disable-extensions",
    "--disable-default-apps",
    "--disk-cache-size=52428800",
    "--hide-crash-restore-bubble",
)

def _launch_browser(chrome_path, major, driver_path, profile, zoom_percentage):
    import undetected_chromedriver as uc

    options = uc.ChromeOptions()
    for arg in BROWSER_ARGS:
        options.add_argument(arg)
    options.add_argument(f"--force-device-scale-factor={zoom_percentage / 100.0}")
    options.add_argument("about:blank")
    return uc.Chrome(
        options=options, user_data_dir=str(profile), driver_executable_path=str(driver_path),
        browser_executable_path=chrome_path, version_main=major
    )

def _free_port():
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]

def _launch_plain_chrome(chrome_path, profile, port, zoom_percentage, start_url="about:blank"):
    import subprocess
    args = [
        chrome_path,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        *BROWSER_ARGS,
        f"--force-device-scale-factor={zoom_percentage / 100.0}",
        start_url,
    ]
    return subprocess.Popen(args, close_fds=True)

def _connect_driver(driver_path, port, process):
    import time
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service
    options = Options()
    options.add_experimental_option("debuggerAddress", f"127.0.0.1:{port}")
    deadline = time.time() + 30
    last_error = None
    while time.time() < deadline:
        try:
            driver = webdriver.Chrome(service=Service(str(driver_path)), options=options)
            driver.browser_pid = process.pid
            return driver
        except Exception as e:
            last_error = e
            time.sleep(1)
    raise RuntimeError(f"No fue posible conectar con el navegador en el puerto {port}: {last_error}")

def _attach_driver(chrome_path, driver_path, profile, zoom_percentage):
    _kill_profile_orphans(profile)
    port = _free_port()
    process = _launch_plain_chrome(chrome_path, profile, port, zoom_percentage)
    try:
        return _connect_driver(driver_path, port, process)
    except RuntimeError:
        try:
            process.terminate()
        except Exception:
            pass
        _kill_profile_orphans(profile)
        raise

def process_alive(pid, started_at=None):
    import ctypes
    from ctypes import wintypes
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return ctypes.get_last_error() != 87
        try:
            exit_code = wintypes.DWORD()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) and exit_code.value != 259:
                return False
            times = [wintypes.FILETIME() for _ in range(4)]
            if started_at and kernel32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                created = ((times[0].dwHighDateTime << 32) + times[0].dwLowDateTime) / 1e7 - 11644473600
                if created > float(started_at) + 5:
                    return False
            return True
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return True

def acquire_bots_lock():
    import json
    import time
    import ctypes
    import getpass
    import platform
    from datetime import datetime
    if os.environ.get("ORQUESTADOR_EN_EJECUCION"):
        return True
    info = {"equipo": platform.node(), "usuario": getpass.getuser(), "pid": os.getpid(), "inicio": datetime.now().isoformat(timespec="seconds"), "inicio_ts": time.time(), "origen": f"manual: {LOGGER_NAME}"}
    try:
        for _ in range(2):
            try:
                fd = os.open(BOTS_LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as file:
                    json.dump(info, file)
                return True
            except FileExistsError:
                try:
                    text = BOTS_LOCK_PATH.read_text(encoding="utf-8-sig")
                except FileNotFoundError:
                    continue
                try:
                    holder = json.loads(text)
                except json.JSONDecodeError:
                    holder = {}
                stale = False
                if holder.get("equipo") == platform.node():
                    try:
                        ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_ulonglong
                        boot_time = time.time() - ctypes.windll.kernel32.GetTickCount64() / 1000
                    except Exception:
                        boot_time = None
                    started_at = holder.get("inicio_ts")
                    if boot_time and (not isinstance(started_at, (int, float)) or started_at < boot_time):
                        stale = True
                    elif holder.get("pid"):
                        stale = not process_alive(holder["pid"], started_at)
                if not stale:
                    logger.error(f"Hay otra ejecución en curso (orquestador u otro bot): {holder or 'sin datos'}. No se ejecuta este bot para no chocar en Chrome, SAP u Outlook. Si no hay nada corriendo, borra el archivo {BOTS_LOCK_PATH}.")
                    return False
                aside_path = BOTS_LOCK_PATH.with_name(f"orquestador.lock.abandonado_{os.getpid()}")
                try:
                    os.replace(BOTS_LOCK_PATH, aside_path)
                except FileNotFoundError:
                    continue
                if aside_path.read_text(encoding="utf-8-sig") != text:
                    try:
                        os.rename(aside_path, BOTS_LOCK_PATH)
                    except OSError:
                        pass
                    logger.error("Otra ejecución tomó el lock en este momento; no se ejecuta este bot.")
                    return False
                logger.warning(f"Lock de bots abandonado descartado: {text}")
                aside_path.unlink(missing_ok=True)
    except OSError as e:
        logger.warning(f"No fue posible verificar el lock de bots en {BOTS_LOCK_PATH} ({e}); se continúa sin él.")
        return True
    return False

def release_bots_lock():
    import json
    if os.environ.get("ORQUESTADOR_EN_EJECUCION"):
        return
    try:
        if json.loads(BOTS_LOCK_PATH.read_text(encoding="utf-8-sig")).get("pid") == os.getpid():
            BOTS_LOCK_PATH.unlink(missing_ok=True)
    except Exception:
        pass

def close_driver(driver):
    import psutil
    if driver is None:
        release_bots_lock()
        return
    processes = []
    try:
        browser = psutil.Process(driver.browser_pid)
        processes = [browser] + browser.children(recursive=True)
    except Exception:
        pass
    try:
        driver.execute_cdp_cmd("Browser.close", {})
    except Exception:
        pass
    _, alive = psutil.wait_procs(processes, timeout=10)
    driver.browser_pid = None
    try:
        driver.quit()
    except Exception as e:
        logger.warning(f"Error al cerrar el driver: {e}")
    if alive:
        logger.warning(f"{len(alive)} proceso(s) de Chrome no cerraron en 10s; se fuerza su cierre.")
    for proc in alive:
        try:
            proc.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(alive, timeout=5)
    job = getattr(driver, "_bot_job", None)
    if job is not None:
        import win32job
        try:
            win32job.TerminateJobObject(job, 0)
        except Exception:
            pass
        job.Close()
        driver._bot_job = None
    release_bots_lock()
    logger.info("Navegador cerrado.")

def open_driver(url, zoom=80):
    import shutil
    import selenium
    import undetected_chromedriver as uc
    driver = None
    try:
        if not acquire_bots_lock():
            raise RuntimeError("Otro bot está usando el navegador (orquestador.lock); intenta cuando termine.")
        logger.info("Iniciando navegador...")
        chrome_path, chrome_version = find_chrome()
        major = int(chrome_version.split(".")[0])
        driver_path = get_chromedriver(major)
        profile = BROWSER_DATA_PATH / "perfil"

        mode = "uc"
        if ATTACH_MODE:
            try:
                size_mb = _prepare_profile(profile)
                driver = _attach_driver(chrome_path, driver_path, profile, zoom)
                mode = "attach"
            except Exception as e:
                logger.warning(f"No fue posible abrir Chrome en modo attach, se usa el modo uc: {str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__}")
                driver = None
        if driver is None:
            for attempt in range(1, 4):
                size_mb = _prepare_profile(profile)
                try:
                    driver = _launch_browser(chrome_path, major, driver_path, profile, zoom)
                    break
                except Exception as e:
                    if attempt == 3:
                        raise
                    logger.warning(f"Chrome no arrancó (intento {attempt}/3): {str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__}")
                    _kill_profile_orphans(profile)
                    if "only supports chrome version" in str(e).lower():
                        driver_path = get_chromedriver(major, force=True)
                    elif attempt == 2:
                        logger.warning(f"Se reinicia el perfil {profile.name} por posible daño.")
                        shutil.rmtree(profile, ignore_errors=True)
        driver._bot_job = _kill_on_close_job(driver.browser_pid, driver.service.process.pid)
        logger.info(f"Navegador listo | Chrome {chrome_version} | {chrome_path} | perfil {profile.name} ({size_mb:.0f} MB) | modo {mode} | uc {uc.__version__} | selenium {selenium.__version__}")
        for handle in driver.window_handles:
            if handle != driver.current_window_handle:
                driver.switch_to.window(handle)
                driver.close()
        driver.switch_to.window(driver.window_handles[0])
        driver.maximize_window()
        logger.info(f"Abriendo: {url}")
        driver.get(url)
        return driver
    except Exception as e:
        logger.error(f"Ocurrió un error al iniciar el navegador:\n\n {str(e)} \n\n", exc_info=True)
        if driver is not None:
            close_driver(driver)
        else:
            release_bots_lock()
        raise

def interact_with_element(driver, locator: ElementLocator, options: Optional[InteractionOptions] = None):
    import time
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.common.action_chains import ActionChains
    from selenium.common.exceptions import WebDriverException, NoSuchWindowException, InvalidSessionIdException
    if driver is None:
        raise RuntimeError("El navegador no está disponible (driver = None).")
    options = options or InteractionOptions()
    deadline = time.monotonic() + options.timeout
    attempt = 0
    last_error = None
    while True:
        attempt += 1
        try:
            element = find_element(driver, locator)
            if options.scroll:
                if options.scroll_type == "actionchains":
                    ActionChains(driver).move_to_element(element).perform()
                elif options.scroll_type == "js_classic":
                    driver.execute_script("arguments[0].scrollIntoView(true);", element)
                elif options.scroll_type == "js_behaviour":
                    driver.execute_script("arguments[0].scrollIntoView({behavior: 'auto', block: 'center', inline: 'nearest'});", element)
                elif options.scroll_type == "js_coords":
                    y = element.location['y']
                    driver.execute_script("window.scrollTo(0, arguments[0]);", y - 200)
            if options.click:
                if options.click_type == "classic":
                    element.click()
                elif options.click_type == "actionchains":
                    ActionChains(driver).click(element).perform()
                elif options.click_type == "javascript":
                    driver.execute_script("arguments[0].click();", element)
            if options.paste:
                ActionChains(driver).click(element).key_down(Keys.CONTROL).send_keys('v').key_up(Keys.CONTROL).perform()
            if options.clear:
                element.clear()
            if options.send_text:
                element.send_keys(options.send_text)
            if options.enter:
                element.send_keys(Keys.RETURN)
            return element
        except (NoSuchWindowException, InvalidSessionIdException):
            raise
        except WebDriverException as e:
            last_error = e
        if time.monotonic() >= deadline:
            raise TimeoutError(f"No fue posible interactuar con el elemento '{locator.value}' después de {attempt} intentos ({options.timeout}s).") from last_error
        if attempt == 1 or attempt % 10 == 0:
            logger.info(f"Reintentando... {locator.value}...")
        time.sleep(0.5)

def _xpath_literal(value):
    if "'" not in value:
        return f"'{value}'"
    if '"' not in value:
        return f'"{value}"'
    parts = value.split("'")
    return "concat(" + ", \"'\", ".join(f"'{p}'" for p in parts) + ")"

def find_element(driver, locator: ElementLocator):
    from selenium.webdriver.common.by import By
    if locator.by == "text":
        final_locator = (By.XPATH, f"//*[contains(text(), {_xpath_literal(locator.value)})]")
    else:
        by_map = {"id": By.ID, "xpath": By.XPATH, "css": By.CSS_SELECTOR}
        final_locator = (by_map[locator.by], locator.value)
    return driver.find_element(*final_locator)

def configure_downloads(driver, folder):
    os.makedirs(folder, exist_ok=True)
    driver.execute_cdp_cmd("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(folder)})

def requires_login(driver, locator: ElementLocator, timeout=8):
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.common.exceptions import TimeoutException
    from selenium.webdriver.common.by import By
    if locator.by == "text":
        final_locator = (By.XPATH, f"//*[contains(text(), {_xpath_literal(locator.value)})]")
    else:
        by_map = {"id": By.ID, "xpath": By.XPATH, "css": By.CSS_SELECTOR}
        final_locator = (by_map[locator.by], locator.value)
    try:
        WebDriverWait(driver, timeout).until(EC.visibility_of_element_located(final_locator))
        return True
    except TimeoutException:
        return False
