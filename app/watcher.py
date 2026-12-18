from __future__ import annotations

import os
import threading
import time
import unicodedata
from pathlib import Path

from app.config import AppConfig
from app.scanner import IGNORED_DIRS, ScanResult, is_temp_or_system_file, scan_library


def take_vault_snapshot(source_dir: Path) -> dict[str, tuple[int, int]] | None:
    """
    Fast stat-only snapshot of non-temp files in source_dir: {rel_posix: (size_bytes, mtime_ns)}.
    Returns None if source_dir is currently inaccessible.
    """
    if not source_dir.exists() or not source_dir.is_dir():
        return None
    snap: dict[str, tuple[int, int]] = {}
    try:
        for dirpath, dirnames, filenames in os.walk(source_dir):
            dirnames[:] = sorted(
                d for d in dirnames if not d.startswith(".") and d.lower() not in IGNORED_DIRS
            )
            cur = Path(dirpath)
            for fn in filenames:
                if is_temp_or_system_file(fn):
                    continue
                full = cur / fn
                try:
                    st = full.stat()
                except OSError:
                    continue
                rel = unicodedata.normalize("NFC", full.relative_to(source_dir).as_posix())
                snap[rel] = (int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        return None
    return snap


class VaultWatcher:
    """
    Lightweight periodic stat-poller designed for Google Drive for Desktop on Windows.
    Waits for new/modified files to stabilize before invoking the mutex-guarded scanner.
    """

    def __init__(self, config: AppConfig, *, settle_seconds: float = 1.2) -> None:
        self.config = config
        self.settle_seconds = settle_seconds
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._baseline: dict[str, tuple[int, int]] | None = None
        self._source_was_down = False

    def prime_baseline(self) -> None:
        self._baseline = take_vault_snapshot(self.config.source_dir)
        self._source_was_down = self._baseline is None

    def check_once(self) -> ScanResult | None:
        """
        Perform one lightweight diff check against baseline.
        If stable changes are found (or Drive recovers), invokes scan_library(trigger='auto').
        """
        current = take_vault_snapshot(self.config.source_dir)
        if current is None:
            if not self._source_was_down:
                self._source_was_down = True
                # Record inaccessible warning without wiping catalog
                return scan_library(self.config, trigger="auto")
            return None

        if self._baseline is None or self._source_was_down:
            self._source_was_down = False
            self._baseline = current
            return scan_library(self.config, trigger="auto")

        if current == self._baseline:
            return None

        # Detect added/modified/removed entries and verify new/modified files are stable
        changed_keys = [
            k for k, v in current.items() if self._baseline.get(k) != v
        ]
        if changed_keys and self.settle_seconds > 0:
            time.sleep(self.settle_seconds)
            recheck = take_vault_snapshot(self.config.source_dir)
            if recheck is None:
                return None
            # Only scan if the changed files have stopped growing/mutating
            still_changing = any(
                k in recheck and recheck.get(k) != current.get(k) for k in changed_keys
            )
            if still_changing:
                return None
            current = recheck

        self._baseline = current
        return scan_library(self.config, trigger="auto")

    def start(self) -> None:
        if self.config.watch_interval_seconds <= 0:
            return
        if self._thread and self._thread.is_alive():
            return
        self.prime_baseline()
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="LuyAKB-VaultWatcher", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)

    def _run_loop(self) -> None:
        interval = max(2, int(self.config.watch_interval_seconds))
        while not self._stop_event.wait(interval):
            try:
                self.check_once()
            except Exception:
                # Never crash background watcher thread
                continue
