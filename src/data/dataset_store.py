"""Datos del dashboard compartidos por todas las sesiones, con recarga anticipada.

Antes los datos vivían en `st.cache_data` con TTL de 3 h: al vencer, el primer
usuario que entraba esperaba la lectura completa de Access (con el puente de
32 bits, la tabla M1 tarda bastante). Aquí la recarga la hace un hilo en
segundo plano unos minutos ANTES de que venzan las 3 h, y mientras tanto todos
siguen viendo los datos anteriores. Sólo la primera carga, o el botón
"Actualizar datos", esperan la lectura.

Nunca hay dos lecturas de Access a la vez: el botón y el hilo comparten un
candado, así que la base de producción no recibe consultas duplicadas.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Hashable


log = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now().astimezone()


@dataclass(frozen=True)
class Snapshot:
    dataset: Any
    loaded_at: datetime | None
    next_refresh_at: datetime | None
    last_error: Exception | None


class DatasetStore:
    def __init__(
        self,
        load: Callable[[], Any],
        ttl: timedelta,
        lead: timedelta,
        retry: timedelta,
    ):
        self._load_fn = load
        self._ttl = ttl
        self._lead = min(lead, ttl)
        self._retry = retry
        self._state_lock = threading.Lock()
        self._load_lock = threading.Lock()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._dataset: Any = None
        self._loaded_at: datetime | None = None
        self._load_started_at: datetime | None = None
        self._fingerprint: Hashable = None
        self._wanted_fingerprint: Hashable = None
        self._last_error: Exception | None = None
        self._error_at: datetime | None = None

    # --- lectura -----------------------------------------------------------
    def snapshot(self) -> Snapshot:
        with self._state_lock:
            return Snapshot(self._dataset, self._loaded_at, self._next_due_locked(), self._last_error)

    def get(self, fingerprint: Hashable) -> Snapshot:
        """Datos vigentes; sólo bloquea si todavía no hay ninguno."""
        with self._state_lock:
            self._wanted_fingerprint = fingerprint
            empty = self._dataset is None
            changed = not empty and fingerprint != self._fingerprint
        if empty:
            self.refresh()
        elif changed:
            # La fuente cambió (p. ej. CSV nuevos en desarrollo): se recarga en
            # segundo plano y mientras tanto se siguen mostrando los anteriores.
            self._wake.set()
        self._ensure_thread()
        return self.snapshot()

    # --- carga -------------------------------------------------------------
    def refresh(self) -> None:
        """Recarga ya y espera. Si otra recarga empezó después de pedirla, la aprovecha."""
        requested_at = _now()
        with self._load_lock:
            with self._state_lock:
                if self._load_started_at is not None and self._load_started_at >= requested_at and self._last_error is None:
                    return
            self._load_locked()

    def _load_locked(self) -> None:
        with self._state_lock:
            fingerprint = self._wanted_fingerprint
        started_at = _now()
        try:
            dataset = self._load_fn()
        except Exception as error:
            with self._state_lock:
                self._load_started_at = started_at
                self._last_error = error
                self._error_at = _now()
            raise
        with self._state_lock:
            self._dataset = dataset
            self._loaded_at = _now()
            self._load_started_at = started_at
            self._fingerprint = fingerprint
            self._last_error = None
            self._error_at = None

    # --- hilo de recarga anticipada ---------------------------------------
    def _next_due_locked(self) -> datetime | None:
        if self._loaded_at is None:
            return None
        if self._last_error is not None and self._error_at is not None:
            return self._error_at + self._retry
        return self._loaded_at + self._ttl - self._lead

    def _ensure_thread(self) -> None:
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="dashboard-prefetch", daemon=True)
            self._thread.start()

    def _seconds_until_load_locked(self) -> float | None:
        """Segundos hasta la próxima recarga; None si aún no hay datos."""
        if self._dataset is None:
            return None
        due = self._next_due_locked()
        if self._last_error is None and self._wanted_fingerprint != self._fingerprint:
            return 0.0
        # Con un error pendiente se respeta la espera de reintento aunque la
        # fuente haya cambiado, para no martillar la base en bucle.
        return max(0.0, (due - _now()).total_seconds())

    def _run(self) -> None:
        while True:
            with self._state_lock:
                wait = self._seconds_until_load_locked()
            self._wake.wait(timeout=60.0 if wait is None else wait)
            self._wake.clear()
            with self._state_lock:
                wait = self._seconds_until_load_locked()
            if wait is None or wait > 0:
                continue
            try:
                with self._load_lock:
                    self._load_locked()
                log.info("Datos del dashboard recargados en segundo plano")
            except Exception:
                log.exception("Falló la recarga en segundo plano; se reintentará y se mantienen los datos anteriores")
