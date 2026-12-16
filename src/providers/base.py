import threading
from pathlib import Path

from core import credentials
from core.summary import SUMMARY_HEADERS

class MissingCredentialsError(Exception):
    pass

class BaseProvider:
    name: str = ""
    folder_name: str = ""
    credential_key: str | None = None
    uses_period: bool = False
    lists_from_portal: bool = False

    def __init__(self, output_dir: Path, logger, stop_event: threading.Event, period: str | None = None):
        self.output_dir = output_dir
        self.logger = logger
        self.stop_event = stop_event
        self.period = period
        self.output = Path(output_dir) / self.folder_name
        self.output.mkdir(parents=True, exist_ok=True)

    def is_stopped(self):
        return self.stop_event.is_set()

    def get_credentials(self):
        found = credentials.get_credentials(self.credential_key) if self.credential_key else None
        if not found:
            raise MissingCredentialsError(f"No hay credenciales guardadas para {self.name}. Configúrelas antes de ejecutar.")
        return found

    def make_row(self, contract, store="", status="", period="", invoice_number="", value="", due_date="", file="", detail=""):
        values = {
            "contract": contract, "store": store, "status": status, "period": period,
            "invoice_number": invoice_number, "value": value, "due_date": due_date,
            "file": file, "detail": detail,
        }
        return {key: values[key] for key in SUMMARY_HEADERS}

    def run(self, records: list, download_all: bool) -> list[dict]:
        raise NotImplementedError
