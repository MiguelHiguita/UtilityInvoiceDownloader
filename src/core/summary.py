from datetime import datetime
from pathlib import Path

SUMMARY_HEADERS = {
    "contract": "Contrato",
    "store": "Tienda",
    "status": "Estado",
    "period": "Periodo",
    "invoice_number": "Número factura",
    "value": "Valor",
    "due_date": "Vencimiento",
    "file": "Archivo",
    "detail": "Detalle",
}

def write_summary(rows, folder):
    from openpyxl import Workbook
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Resumen"
    sheet.append(list(SUMMARY_HEADERS.values()))
    for row in rows:
        sheet.append([row.get(key, "") for key in SUMMARY_HEADERS])
    path = folder / f"resumen_descarga_{datetime.now().strftime('%d_%m_%Y_%H_%M_%S')}.xlsx"
    workbook.save(path)
    workbook.close()
    return path

def write_consolidated_summary(results, folder):
    from openpyxl import Workbook
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Resumen"
    sheet.append(["Comercializadora"] + list(SUMMARY_HEADERS.values()))
    for name, rows in results:
        for row in rows:
            sheet.append([name] + [row.get(key, "") for key in SUMMARY_HEADERS])
    path = folder / f"resumen_general_{datetime.now().strftime('%d_%m_%Y_%H_%M_%S')}.xlsx"
    workbook.save(path)
    workbook.close()
    return path
