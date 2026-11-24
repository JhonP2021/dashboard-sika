import threading
import time
import unittest
from datetime import timedelta

from src.data.dataset_store import DatasetStore


class CountingLoader:
    def __init__(self, delay=0.0, fail_after=None):
        self.calls = 0
        self.delay = delay
        self.fail_after = fail_after
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            self.calls += 1
            call = self.calls
        time.sleep(self.delay)
        if self.fail_after is not None and call > self.fail_after:
            raise RuntimeError("Access no disponible")
        return f"datos-{call}"


def _store(loader, ttl=60.0, lead=0.0, retry=60.0):
    return DatasetStore(loader, ttl=timedelta(seconds=ttl), lead=timedelta(seconds=lead), retry=timedelta(seconds=retry))


def _wait_for(condition, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


class DatasetStoreTests(unittest.TestCase):
    def test_first_get_loads_and_next_gets_reuse(self):
        loader = CountingLoader()
        store = _store(loader)
        self.assertEqual(store.get("fp").dataset, "datos-1")
        self.assertEqual(store.get("fp").dataset, "datos-1")
        self.assertEqual(loader.calls, 1)

    def test_prefetch_runs_before_expiry_without_blocking(self):
        # TTL 1 s con anticipación de 0,8 s: debe recargar hacia los 0,2 s.
        loader = CountingLoader(delay=0.3)
        store = _store(loader, ttl=1.0, lead=0.8)
        store.get("fp")
        started = time.monotonic()
        while loader.calls < 2 and time.monotonic() - started < 1.0:
            # Mientras recarga en segundo plano, leer nunca espera.
            t0 = time.monotonic()
            self.assertEqual(store.get("fp").dataset, "datos-1")
            self.assertLess(time.monotonic() - t0, 0.1)
            time.sleep(0.02)
        self.assertTrue(_wait_for(lambda: store.snapshot().dataset == "datos-2"))

    def test_failed_reload_keeps_previous_data(self):
        loader = CountingLoader(fail_after=1)
        store = _store(loader, ttl=0.2, lead=0.0, retry=60.0)
        store.get("fp")
        self.assertTrue(_wait_for(lambda: store.snapshot().last_error is not None))
        snapshot = store.get("fp")
        self.assertEqual(snapshot.dataset, "datos-1")
        time.sleep(0.3)
        self.assertEqual(loader.calls, 2)  # respeta la espera de reintento

    def test_refresh_button_does_not_duplicate_running_load(self):
        loader = CountingLoader(delay=0.3)
        store = _store(loader)
        store.get("fp")
        threads = [threading.Thread(target=store.refresh) for _ in range(3)]
        for thread in threads:
            thread.start()
            time.sleep(0.05)
        for thread in threads:
            thread.join()
        # Una recarga en curso + como mucho una más para quien pidió después de que empezó.
        self.assertLessEqual(loader.calls, 3)
        self.assertEqual(store.snapshot().dataset, f"datos-{loader.calls}")

    def test_refresh_error_is_raised_and_old_data_kept(self):
        loader = CountingLoader(fail_after=1)
        store = _store(loader)
        store.get("fp")
        with self.assertRaises(RuntimeError):
            store.refresh()
        self.assertEqual(store.snapshot().dataset, "datos-1")


if __name__ == "__main__":
    unittest.main()
