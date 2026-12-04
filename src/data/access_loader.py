from __future__ import annotations

import base64
import logging
import os
import subprocess
import tempfile
import time
from pathlib import Path

import pandas as pd

from config.settings import AppSettings
from src.data.base_loader import BaseLoader


try:
    import pyodbc
except Exception:  # pragma: no cover - optional dependency
    pyodbc = None


log = logging.getLogger(__name__)


def _positive_int_env(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def _retries() -> int:
    try:
        return max(0, int(os.getenv("ACCESS_RETRIES", "2")))
    except ValueError:
        return 2


def _with_retries(action):
    retries = _retries()
    last_error = None
    for attempt in range(retries + 1):
        try:
            return action()
        except Exception as error:
            last_error = error
            if attempt >= retries:
                break
            delay = 2 ** attempt
            log.warning("Falló la lectura de Access (intento %s/%s), reintento en %ss: %s", attempt + 1, retries + 1, delay, error)
            time.sleep(delay)
    raise RuntimeError(f"No fue posible leer la base de Access después de {retries + 1} intentos: {last_error}") from last_error


# Sin @cache_data a propósito, igual que en csv_loader: `load_dashboard_data`
# ya cachea el resultado limpio durante 3 h. Cachear además las tablas crudas
# por mtime guardaba una copia completa por cada escritura de la línea en el
# .accdb, sin desalojar ninguna.
def _query(connection_string: str, query: str) -> pd.DataFrame:
    if pyodbc is None:
        raise ImportError(
            "pyodbc is not installed. Install it to read directly from Microsoft Access in production."
        )
    timeout = _positive_int_env("ACCESS_TIMEOUT_SECONDS", 30)

    def run() -> pd.DataFrame:
        connection = pyodbc.connect(connection_string, timeout=timeout)
        try:
            return pd.read_sql(query, connection)
        finally:
            connection.close()

    return _with_retries(run)


# --- Puente para Access/Office de 32 bits -----------------------------------
#
# Un Python de 64 bits no puede cargar el driver de Access de 32 bits (Windows
# no mezcla bits dentro de un proceso), y en la planta no se puede instalar el
# redistribuible de 64 bits. Windows sí trae un PowerShell de 32 bits en
# SysWOW64, que carga el proveedor ACE OLEDB que vino con Office. Ese proceso
# vuelca la tabla a un CSV temporal y aquí se lee con pandas. El volcado va en
# C# compilado con Add-Type porque un bucle en PowerShell puro tardaría varios
# minutos con la tabla M1.

_EXPORT_CSHARP = r"""
using System;
using System.Data;
using System.Data.OleDb;
using System.Globalization;
using System.IO;
using System.Text;

public static class SikaAccessExport {
    static readonly char[] Special = new char[] { ',', '"', '\r', '\n' };

    static string Q(string s) {
        if (s.IndexOfAny(Special) >= 0) return "\"" + s.Replace("\"", "\"\"") + "\"";
        return s;
    }

    static OleDbConnection Open(string db) {
        // Cadena armada a mano (sin OleDbConnectionStringBuilder) y con varias
        // variantes: algunos equipos rechazan "Mode" con el error "Format of the
        // initialization string does not conform to the OLE DB specification".
        string[] providers = new string[] { "Microsoft.ACE.OLEDB.16.0", "Microsoft.ACE.OLEDB.12.0", "Microsoft.Jet.OLEDB.4.0" };
        // 17 = Read (1) + Share Deny None (16) en número: es la combinación que
        // se quiere (sólo lectura sin bloquear a la línea) y evita el texto
        // "Read|Share Deny None", que es el que daba el error de formato.
        string[] modes = new string[] { "Mode=17;", "Mode=Share Deny None;", "Mode=Read;", "" };
        StringBuilder errors = new StringBuilder();
        foreach (string provider in providers) {
            foreach (string mode in modes) {
                string cs = "Provider=" + provider + ";Data Source=" + db + ";" + mode + "Persist Security Info=False;";
                try {
                    OleDbConnection connection = new OleDbConnection(cs);
                    connection.Open();
                    return connection;
                } catch (Exception e) {
                    errors.AppendLine("[" + provider + " " + (mode == "" ? "sin Mode" : mode) + "] " + e.Message);
                }
            }
        }
        throw new Exception("No se pudo abrir Access (ruta: " + db + "). Intentos:\n" + errors.ToString());
    }

    public static void Run(string db, string table, string outPath) {
        CultureInfo inv = CultureInfo.InvariantCulture;
        UTF8Encoding utf8 = new UTF8Encoding(false);
        using (OleDbConnection connection = Open(db))
        using (OleDbCommand command = connection.CreateCommand()) {
            command.CommandText = "SELECT * FROM [" + table.Replace("]", "]]") + "]";
            command.CommandTimeout = 0;
            using (OleDbDataReader reader = command.ExecuteReader())
            using (StreamWriter writer = new StreamWriter(outPath, false, utf8, 1 << 20))
            using (StreamWriter cols = new StreamWriter(outPath + ".cols", false, utf8)) {
                int n = reader.FieldCount;
                string[] cells = new string[n];
                object[] values = new object[n];
                for (int i = 0; i < n; i++) {
                    Type type = reader.GetFieldType(i);
                    string kind = type == typeof(DateTime) ? "date" : (type == typeof(string) ? "text" : "other");
                    cols.WriteLine(reader.GetName(i) + "\t" + kind);
                    cells[i] = Q(reader.GetName(i));
                }
                writer.WriteLine(string.Join(",", cells));
                while (reader.Read()) {
                    reader.GetValues(values);
                    for (int i = 0; i < n; i++) {
                        object v = values[i];
                        if (v == null || v is DBNull) cells[i] = "";
                        else if (v is DateTime) cells[i] = ((DateTime)v).ToString("yyyy-MM-dd HH:mm:ss", inv);
                        else if (v is IFormattable) cells[i] = Q(((IFormattable)v).ToString(null, inv));
                        else cells[i] = Q(Convert.ToString(v, inv));
                    }
                    writer.WriteLine(string.Join(",", cells));
                }
            }
        }
    }
}
"""

_EXPORT_SCRIPT = (
    "$ErrorActionPreference = 'Stop'\n"
    "$ProgressPreference = 'SilentlyContinue'\n"
    "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8\n"
    "try {\n"
    "Add-Type -ReferencedAssemblies System.Data -TypeDefinition @'\n"
    f"{_EXPORT_CSHARP.strip()}\n"
    "'@\n"
    "[SikaAccessExport]::Run($env:SIKA_ACCESS_DB, $env:SIKA_ACCESS_TABLE, $env:SIKA_ACCESS_OUT)\n"
    "exit 0\n"
    "} catch {\n"
    "$e = $_.Exception; while ($e.InnerException) { $e = $e.InnerException }\n"
    "[Console]::Error.WriteLine($e.Message)\n"
    "exit 1\n"
    "}\n"
)


def _powershell32() -> Path | None:
    root = Path(os.getenv("SystemRoot", r"C:\Windows"))
    # En Windows de 64 bits, SysWOW64 tiene el PowerShell de 32 bits; en un
    # Windows de 32 bits sólo existe System32, que ya es de 32 bits.
    for folder in ("SysWOW64", "System32"):
        candidate = root / folder / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if candidate.exists():
            return candidate
    return None


def _read_exported_csv(csv_path: Path) -> pd.DataFrame:
    kinds: dict[str, str] = {}
    cols_path = Path(f"{csv_path}.cols")
    if cols_path.exists():
        for line in cols_path.read_text(encoding="utf-8").splitlines():
            name, _, kind = line.rpartition("\t")
            if name:
                kinds[name] = kind
    dates = [name for name, kind in kinds.items() if kind == "date"]
    texts = {name: str for name, kind in kinds.items() if kind == "text"}
    frame = pd.read_csv(
        csv_path,
        encoding="utf-8",
        dtype=texts,
        keep_default_na=False,
        na_values=[""],
        low_memory=False,
    )
    # Mismos tipos que entrega pyodbc: las fechas/horas de Access como datetime
    # (la hora llega como 1899-12-30 + hora y data_cleaner la convierte).
    for name in dates:
        if name in frame:
            frame[name] = pd.to_datetime(frame[name], format="%Y-%m-%d %H:%M:%S", errors="coerce")
    return frame


def _query_via_powershell32(database_path: Path, table: str) -> pd.DataFrame:
    powershell = _powershell32()
    if powershell is None:
        raise RuntimeError("No se encontró el PowerShell de 32 bits de Windows (SysWOW64) para leer Access de 32 bits.")
    timeout = _positive_int_env("ACCESS_EXPORT_TIMEOUT_SECONDS", 1800)
    encoded = base64.b64encode(_EXPORT_SCRIPT.encode("utf-16-le")).decode("ascii")

    def run() -> pd.DataFrame:
        with tempfile.TemporaryDirectory(prefix="sika_access_") as workdir:
            out_path = Path(workdir) / "table.csv"
            env = {
                **os.environ,
                "SIKA_ACCESS_DB": str(database_path),
                "SIKA_ACCESS_TABLE": table,
                "SIKA_ACCESS_OUT": str(out_path),
            }
            completed = subprocess.run(
                [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
                env=env,
                capture_output=True,
                timeout=timeout,
                # Sin ventana y con prioridad baja, para no quitarle CPU al
                # software de la línea mientras se lee la tabla grande.
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0),
            )
            if completed.returncode != 0 or not out_path.exists():
                message = (completed.stderr or completed.stdout or b"").decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"Error leyendo la tabla [{table}] con Access de 32 bits: {message or 'sin detalle'}")
            return _read_exported_csv(out_path)

    return _with_retries(run)


def _pyodbc_has_driver() -> bool:
    if pyodbc is None:
        return False
    driver = os.getenv("ACCESS_ODBC_DRIVER", "Microsoft Access Driver (*.mdb, *.accdb)")
    try:
        return driver in pyodbc.drivers()
    except Exception:
        return False


def _use_powershell_bridge() -> bool:
    """ACCESS_BRIDGE: 'auto' (por defecto), 'pyodbc' o 'powershell32'."""
    bridge = os.getenv("ACCESS_BRIDGE", "auto").strip().lower()
    if bridge == "powershell32":
        return True
    if bridge == "pyodbc":
        return False
    return not _pyodbc_has_driver()


class AccessTableLoader(BaseLoader):
    def __init__(self, settings: AppSettings):
        self.settings = settings

    def load_table(self, table_name: str) -> pd.DataFrame:
        if not self.settings.access_connection_string or not self.settings.access_db_path:
            raise ValueError("ACCESS_DB_PATH is not configured.")
        table = self.settings.access_tables[table_name]
        if _use_powershell_bridge():
            log.info("Leyendo [%s] con el puente de Access de 32 bits", table)
            return _query_via_powershell32(self.settings.access_db_path, table)
        return _query(self.settings.access_connection_string, f"SELECT * FROM [{table}]")

    def load_all(self) -> dict[str, pd.DataFrame]:
        return {name: self.load_table(name) for name in self.settings.access_tables}