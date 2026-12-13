"""Memory sampling for inference engines that run in their own processes."""
import threading
import time
from typing import Callable, Dict, List, Optional

import psutil

_MB = 1024 * 1024


def find_processes_by_name(prefix: str) -> List[psutil.Process]:
    """Return processes whose name starts with ``prefix`` (case-insensitive), plus their children.

    Inference servers such as Ollama run the model in child processes, so the
    children are included. Processes we may not inspect are skipped.
    """
    prefix = prefix.lower()
    found: Dict[int, psutil.Process] = {}
    for proc in psutil.process_iter(["name"]):
        name = (proc.info.get("name") or "").lower()
        if not name.startswith(prefix):
            continue
        found[proc.pid] = proc
        try:
            for child in proc.children(recursive=True):
                found.setdefault(child.pid, child)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return list(found.values())


class MemorySampler:
    """Sample the total resident memory of a set of processes in a background thread.

    Also records the lowest system-wide available memory seen, i.e. how much
    headroom was left for everything else while the model was running, and how
    much the system's swap usage grew, the clearest sign it ran short.

    The process list is looked up again every ``rediscover_every`` samples,
    because an engine may start a new model process in the middle of a call
    (for example when it loads a model on first use).
    """

    def __init__(self, find_processes: Callable[[], List[psutil.Process]],
                 interval: float = 0.05, rediscover_every: int = 10):
        self._find = find_processes
        self.interval = interval
        self.rediscover_every = rediscover_every
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._procs: List[psutil.Process] = []
        self.peak_rss = 0
        self.last_rss = 0
        self.min_available: Optional[int] = None
        self.start_swap: Optional[int] = None
        self.peak_swap: Optional[int] = None
        self.samples = 0
        self.saw_process = False

    def start(self) -> "MemorySampler":
        self._procs = self._safe_find()
        self._sample()
        self._thread = threading.Thread(target=self._run, name="smartprofiler-memory", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> Dict[str, float]:
        """Stop sampling and return the metrics in MB (empty if nothing could be measured)."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        # Look again: a process started since the last lookup (e.g. a model
        # loaded during a short call) would otherwise be missed.
        self._procs = self._safe_find()
        self._sample()
        metrics: Dict[str, float] = {}
        if self.saw_process:
            metrics["peak_rss_mb"] = self.peak_rss / _MB
            metrics["rss_mb"] = self.last_rss / _MB
        if self.min_available is not None:
            metrics["min_available_mb"] = self.min_available / _MB
        if self.start_swap is not None and self.peak_swap is not None:
            metrics["swap_growth_mb"] = max(0, self.peak_swap - self.start_swap) / _MB
        return metrics

    def _run(self):
        n = 0
        while not self._stop.wait(self.interval):
            n += 1
            if n % self.rediscover_every == 0:
                self._procs = self._safe_find()
            self._sample()

    def _safe_find(self) -> List[psutil.Process]:
        try:
            return self._find()
        except Exception:  # discovery must never break the profiled call
            return []

    def _sample(self):
        total = 0
        alive = []
        for proc in self._procs:
            try:
                total += proc.memory_info().rss
                alive.append(proc)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        self._procs = alive
        if alive:
            self.saw_process = True
            self.last_rss = total
            self.peak_rss = max(self.peak_rss, total)
        available = psutil.virtual_memory().available
        self.min_available = available if self.min_available is None else min(self.min_available, available)
        swap = _swap_used()
        if swap is not None:
            if self.start_swap is None:
                self.start_swap = swap
            self.peak_swap = swap if self.peak_swap is None else max(self.peak_swap, swap)
        self.samples += 1


def _swap_used() -> Optional[int]:
    """Bytes of swap in use, or None where the system won't say."""
    try:
        return psutil.swap_memory().used
    except Exception:  # e.g. no permission, or swap not supported
        return None
