"""Arranca Streamlit y guarda su salida en un log, línea a línea y en vivo.

Uso (desde Iniciar_Dashboard.bat):
    python scripts\\run_with_log.py <carpeta_logs> app.py --server.port=8501 ...

- Cada línea se muestra en pantalla y se escribe en el log al instante, con
  fecha y hora (no hay que cerrar el dashboard para verla).
- Un archivo por día (dashboard_AAAA-MM-DD.log); si el dashboard queda abierto
  varios días, cambia de archivo a medianoche.
- Borra los logs de más de LOG_RETENTION_DAYS días (30 por defecto).
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


def _retention_days() -> int:
    try:
        return max(1, int(os.getenv("LOG_RETENTION_DAYS", "30")))
    except ValueError:
        return 30


class DailyLog:
    def __init__(self, folder: Path):
        self.folder = folder
        self.folder.mkdir(parents=True, exist_ok=True)
        self._day = None
        self._file = None

    def _cleanup(self) -> None:
        limit = time.time() - _retention_days() * 86400
        for old in self.folder.glob("*.log"):  # dashboard_* y errores_*
            try:
                if old.stat().st_mtime < limit:
                    old.unlink()
            except OSError:
                pass

    def write(self, line: str) -> None:
        now = datetime.now()
        day = now.strftime("%Y-%m-%d")
        if day != self._day:
            if self._file:
                self._file.close()
            self._day = day
            self._file = open(self.folder / f"dashboard_{day}.log", "a", encoding="utf-8")
            self._cleanup()
        self._file.write(f"{now:%Y-%m-%d %H:%M:%S}  {line}\n")
        self._file.flush()

    def close(self) -> None:
        if self._file:
            self._file.close()


def main() -> int:
    if len(sys.argv) < 3:
        print("Uso: run_with_log.py <carpeta_logs> app.py [opciones de streamlit]")
        return 2
    log = DailyLog(Path(sys.argv[1]))
    # La consola de Windows puede no soportar algunos caracteres (emojis de
    # Streamlit); mejor reemplazarlos que caerse.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
    command = [sys.executable, "-m", "streamlit", "run", *sys.argv[2:]]
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    try:
        for raw in process.stdout:
            line = raw.rstrip("\r\n")
            print(line, flush=True)
            log.write(line)
    except KeyboardInterrupt:
        # Ctrl+C también le llega a Streamlit (misma consola); se espera a que cierre.
        log.write("Detenido por el usuario (Ctrl+C).")
    finally:
        try:
            code = process.wait(timeout=30)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            process.kill()
            code = process.wait()
        log.write(f"Streamlit terminó con código {code}.")
        log.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
