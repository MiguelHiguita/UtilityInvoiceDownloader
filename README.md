# UtilityInvoiceDownloader

Desktop application that downloads utility invoices (electricity, water, gas, sanitation) from several Colombian provider portals and writes an Excel summary per run. Each provider is a plugin that uses whichever technique the portal allows: Selenium, in-browser fetch, or plain HTTP.

## What it does

- Reads a master spreadsheet with contracts, stores and providers.
- Lets the user pick a provider and one contract (or all of them) from a pywebview UI.
- Downloads the latest invoice PDF per contract and stores it under `output/<Provider>/`.
- Generates `resumen_descarga_<timestamp>.xlsx` with status, period, value and due date for every contract.
- Supports cancelling a run, per-provider logs and screenshots on login failures.

## How it works

- `providers/` holds one class per portal behind a common `BaseProvider`; `providers/__init__.py` resolves them lazily by name.
- Selenium (undetected-chromedriver) for portals with JavaScript login: EMCALI, enerBit, Vatia/NumRot, Triple A.
- After login, enerBit and Vatia reuse the browser session: the bearer token is read from the page storage and the invoice API is called with `fetch` inside the browser, or replicated with HTTP.
- Plain HTTP replication with `urllib` / `requests.Session` (with the system certificate store through `truststore`) for Aguas de Manizales, Veolia, CHEC, Bioagricola/Llanogas and the Vatia Bogota form.
- A file lock prevents two automations from using the same Chrome profile at the same time.
- Packaged with PyInstaller (`.spec`, `empaquetar.ps1`); `iniciar.pyw` is the entry point.

## Tech stack

Python 3, Selenium, undetected-chromedriver, requests, openpyxl, pywebview, psutil, pywin32 (win32cred), truststore, PyInstaller.

## Project structure

```
iniciar.pyw
Descarga Facturas Servicios Publicos.spec
empaquetar.ps1
requirements.txt
.env.example
config/settings.example.json
src/
  main.py
  core/        browser, settings, credentials, master reader, logger, summary
  providers/   one module per provider
  ui/          pywebview API and web front end (html/css/js)
```

## Setup

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy config\settings.example.json config\settings.json
```

Edit `config/settings.json` so `master_path` points to your master spreadsheet (sheets `Bogota`, `Costa`, `Cali`, `Medellin`, with columns Contrato, Comercializador, Tienda, Ciudad, Centro de costo and Tipo servicio).

Credentials are stored in the Windows Credential Manager under the target `BotFacturasServiciosPublicos:<provider>` (providers `CHEC`, `EMCALI`, `EnerBit`, `Vatia Cali`, `Vatia Costa`, `Vatia Medellin`). Use the "Credenciales" button of the application to save or delete them; nothing is written to project files. The optional environment variables in `.env.example` only configure paths and URLs, and the application does not load `.env` by itself.

## Usage

```
python iniciar.pyw
```

To build the executable, run `empaquetar.ps1`. It also expects an `images/` folder with an `.ico` icon and a `lanzador/Launcher.cs` launcher, which are not included in this portfolio version.

## Note

This is a sanitized portfolio version of an internal automation I built at work. Company names, endpoints, credentials and data were replaced with placeholders, so it will not run against the original systems as-is.

Author: Miguel Angel Gonzalez Higuita
