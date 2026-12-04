"""Registro de errores del dashboard.

- Todo (INFO en adelante) sale por la consola; run_with_log.py lo copia al log
  general del día (logs/dashboard_AAAA-MM-DD.log).
- Los errores (ERROR en adelante) se guardan además, con su traza completa, en
  logs/errores_AAAA-MM-DD.log, para poder revisar qué falló sin buscar entre
  todo el log.
- También se capturan los errores no controlados, incluidos los de hilos en
  segundo plano (la recarga anticipada de datos).

La carpeta se puede cambiar con DASHBOARD_LOG_DIR. Los archivos de más de 30
días los borran Iniciar_Dashboard.bat y run_with_log.py.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
from datetime import datetime
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent
FORMAT = "%(asctime)s  %(levelname)s  %(name)s  %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class DailyErrorFileHandler(logging.Handler):
    """Un archivo errores_AAAA-MM-DD.log por día; cambia solo a medianoche."""

    def __init__(self, folder: Path):
        super().__init__(level=logging.ERROR)
        self.folder = folder
        self._day = None
        self._stream = None

    def emit(self, record: logging.LogRecord) -> None:
        try:
            day = datetime.fromtimestamp(record.created).strftime("%Y-%m-%d")
            if day != self._day:
                if self._stream:
                    self._stream.close()
                self.folder.mkdir(parents=True, exist_ok=True)
                self._stream = open(self.folder / f"errores_{day}.log", "a", encoding="utf-8")
                self._day = day
            self._stream.write(self.format(record) + "\n" + "-" * 80 + "\n")
            self._stream.flush()
        except Exception:
            self.handleError(record)

    def close(self) -> None:
        if self._stream:
            self._stream.close()
        super().close()


def log_dir() -> Path:
    custom = os.getenv("DASHBOARD_LOG_DIR", "").strip().strip('"')
    return Path(custom) if custom else BASE_DIR / "logs"


def setup_logging() -> None:
    """Idempotente: Streamlit re-ejecuta app.py en cada interacción."""
    root = logging.getLogger()
    if any(getattr(handler, "_sika", False) for handler in root.handlers):
        return
    formatter = logging.Formatter(FORMAT, DATE_FORMAT)

    console = logging.StreamHandler(sys.stderr)
    console.setLevel(logging.INFO)
    console.setFormatter(formatter)
    console._sika = True

    errors = DailyErrorFileHandler(log_dir())
    errors.setFormatter(formatter)
    errors._sika = True

    root.addHandler(console)
    root.addHandler(errors)
    if root.level > logging.INFO or root.level == logging.NOTSET:
        root.setLevel(logging.INFO)

    log = logging.getLogger("dashboard")

    def thread_hook(args):
        if issubclass(args.exc_type, SystemExit):
            return
        log.error("Error no controlado en el hilo %s", getattr(args.thread, "name", "?"),
                  exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    def process_hook(exc_type, exc_value, exc_traceback):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_traceback)
            return
        log.critical("Error no controlado", exc_info=(exc_type, exc_value, exc_traceback))

    threading.excepthook = thread_hook
    sys.excepthook = process_hook
