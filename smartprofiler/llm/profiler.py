"""Profiler for local LLM inference."""
import logging
import math
import threading
import time
from contextlib import contextmanager
from functools import wraps
from typing import Any, Callable, Dict, Iterator, List, Optional

from ..base_profiler import BaseProfiler
from .backends import BackendStats, Chunk, LLMBackend
from .memory import MemorySampler

#: Metric keys recorded for every call. All values are numbers, so they work
#: with :func:`smartprofiler.plot_profiling_stats`.
METRICS = (
    "wall_time_s",
    "ttft_s",
    "prompt_tokens",
    "completion_tokens",
    "tokens_per_sec",
    "prompt_tokens_per_sec",
    "load_time_s",
)

#: Memory metrics (MB), recorded when ``track_memory`` is on and the backend
#: supports them: peak and final resident memory of the engine's processes,
#: lowest system memory available during the call, growth in swap use, and the engine's own report
#: of the model's size and how much of it sits in GPU memory.
MEMORY_METRICS = ("peak_rss_mb", "rss_mb", "min_available_mb", "swap_growth_mb", "model_size_mb", "model_vram_mb")


class LLMProfiler(BaseProfiler):
    """Profile local LLM inference: latency, time to first token and throughput.

    Calls go through the profiler (``generate``, ``chat`` and their streaming
    versions), which records one entry per call in ``self.stats``. Only
    numbers are recorded and logged: prompts and outputs are never stored.

    Use ``profile_block``, ``profile_line`` or ``profile_function`` to group
    calls under a label, e.g. one label per pipeline step.

    Example::

        from smartprofiler.llm import LLMProfiler, OllamaBackend

        profiler = LLMProfiler(OllamaBackend(model="llama3.2"))
        with profiler.profile_block("summarize"):
            text = profiler.generate("Summarize: ...")
        print(profiler.summary())
    """

    def __init__(self, backend: LLMBackend, logger: Optional[Any] = None,
                 track_memory: bool = True, memory_interval: float = 0.05, **kwargs):
        """
        Args:
            backend: The inference backend to send calls to.
            logger: Optional logger (see :class:`~smartprofiler.base_profiler.BaseProfiler`).
            track_memory: Sample the engine's memory during each call (see ``MEMORY_METRICS``).
            memory_interval: Seconds between memory samples.
        """
        super().__init__(logger=logger, **kwargs)
        self.backend = backend
        self.track_memory = track_memory
        self.memory_interval = memory_interval
        self._local = threading.local()
        self._lock = threading.Lock()

    # ----- inference calls -------------------------------------------------

    def generate(self, prompt: str, *, label: Optional[str] = None,
                 options: Optional[Dict[str, Any]] = None) -> str:
        """Run a completion and return the full text."""
        return "".join(self.stream_generate(prompt, label=label, options=options))

    def chat(self, messages: List[Dict[str, Any]], *, label: Optional[str] = None,
             options: Optional[Dict[str, Any]] = None) -> str:
        """Run a chat turn and return the assistant's reply text."""
        return "".join(self.stream_chat(messages, label=label, options=options))

    def stream_generate(self, prompt: str, *, label: Optional[str] = None,
                        options: Optional[Dict[str, Any]] = None) -> Iterator[str]:
        """Run a completion, yielding text as it is produced."""
        return self._profile_stream(lambda: self.backend.generate(prompt, options), "generate", label)

    def stream_chat(self, messages: List[Dict[str, Any]], *, label: Optional[str] = None,
                    options: Optional[Dict[str, Any]] = None) -> Iterator[str]:
        """Run a chat turn, yielding reply text as it is produced."""
        return self._profile_stream(lambda: self.backend.chat(messages, options), "chat", label)

    def _profile_stream(self, start: Callable[[], Iterator[Chunk]], kind: str,
                        label: Optional[str]) -> Iterator[str]:
        label = label or self._current_label() or f"{self.backend.name}:{kind}"
        stats: Optional[BackendStats] = None
        first_token_at: Optional[float] = None
        status = "error"
        sampler = None
        if self.track_memory:
            sampler = MemorySampler(self.backend.memory_processes, interval=self.memory_interval).start()
        t0 = time.perf_counter()
        try:
            for chunk in start():
                if chunk.is_token and first_token_at is None:
                    first_token_at = time.perf_counter()
                if chunk.done:
                    stats = chunk.stats
                if chunk.text:
                    yield chunk.text
            status = "ok"
        except GeneratorExit:
            status = "cancelled"
            raise
        finally:
            wall = time.perf_counter() - t0
            ttft = first_token_at - t0 if first_token_at is not None else None
            memory = {}
            if sampler is not None:
                memory.update(sampler.stop())
                try:
                    memory.update(self.backend.model_memory() or {})
                except Exception as exc:  # memory figures must never break the call
                    if self.enable_logging:
                        self.logger.log(logging.DEBUG, f"Could not read model memory: {exc}")
            self._record(label, kind, status, wall, ttft, stats or BackendStats(), memory)

    # ----- grouping calls under a label -------------------------------------

    def _current_label(self) -> Optional[str]:
        stack = getattr(self._local, "labels", None)
        return stack[-1] if stack else None

    @contextmanager
    def profile_block(self, label: str = "LLM block"):
        """Record every call made inside the block under ``label``."""
        stack = getattr(self._local, "labels", None)
        if stack is None:
            stack = self._local.labels = []
        stack.append(label)
        try:
            yield self
        finally:
            stack.pop()

    def profile_line(self, label: str = "LLM line"):
        """Same as :meth:`profile_block`, for a single call."""
        return self.profile_block(label)

    def profile_function(self, func: Callable) -> Callable:
        """Decorator: record every call made inside ``func`` under its name."""
        @wraps(func)
        def wrapper(*args, **kwargs):
            with self.profile_block(f"Function '{func.__name__}'"):
                return func(*args, **kwargs)
        return wrapper

    # ----- recording and summarizing ---------------------------------------

    def _record(self, label: str, kind: str, status: str, wall: float,
                ttft: Optional[float], s: BackendStats, memory: Optional[Dict[str, float]] = None):
        tokens_per_sec = None
        if s.completion_tokens is not None:
            if s.eval_time_s:
                tokens_per_sec = s.completion_tokens / s.eval_time_s
            elif ttft is not None and wall > ttft:
                # Engine reported no decode time: estimate it from the client side.
                tokens_per_sec = s.completion_tokens / (wall - ttft)
        prompt_tps = None
        if s.prompt_tokens is not None and s.prompt_eval_time_s:
            prompt_tps = s.prompt_tokens / s.prompt_eval_time_s

        values = {
            "wall_time_s": wall,
            "ttft_s": ttft,
            "prompt_tokens": s.prompt_tokens,
            "completion_tokens": s.completion_tokens,
            "tokens_per_sec": tokens_per_sec,
            "prompt_tokens_per_sec": prompt_tps,
            "load_time_s": s.load_time_s,
        }
        metrics = {k: v for k, v in values.items() if v is not None}
        metrics.update(memory or {})
        entry = {
            "label": label,
            "metrics": metrics,
            "backend": self.backend.name,
            "model": self.backend.model,
            "kind": kind,
            "status": status,
        }
        with self._lock:
            self.stats.append(entry)
        if self.enable_logging:
            shown = ", ".join(f"{k}={_fmt(v)}" for k, v in metrics.items())
            self.logger.log(self.log_level, f"{label} [{self.backend.name}/{self.backend.model} {kind} {status}]: {shown}")

    def summary(self, label: Optional[str] = None) -> Dict[str, Any]:
        """Aggregate the recorded calls (optionally for one label only).

        Returns counts, latency and time-to-first-token percentiles, total
        tokens and mean decode throughput. Only completed calls are included
        in the timing figures.
        """
        with self._lock:
            entries = [e for e in self.stats if label is None or e["label"] == label]
        ok = [e["metrics"] for e in entries if e.get("status") == "ok"]

        def col(key):
            return [m[key] for m in ok if key in m]

        def pct(values, p):
            if not values:
                return None
            values = sorted(values)
            return values[min(len(values) - 1, max(0, math.ceil(p / 100 * len(values)) - 1))]

        wall, ttft, tps = col("wall_time_s"), col("ttft_s"), col("tokens_per_sec")
        all_metrics = [e["metrics"] for e in entries]

        def peak(key):
            values = [m[key] for m in all_metrics if key in m]
            return max(values) if values else None
        return {
            "calls": len(entries),
            "completed": len(ok),
            "wall_time_s": {"p50": pct(wall, 50), "p95": pct(wall, 95), "p99": pct(wall, 99)},
            "ttft_s": {"p50": pct(ttft, 50), "p95": pct(ttft, 95), "p99": pct(ttft, 99)},
            "tokens_per_sec_mean": sum(tps) / len(tps) if tps else None,
            "prompt_tokens_total": sum(col("prompt_tokens")),
            "completion_tokens_total": sum(col("completion_tokens")),
            "cold_starts": sum(1 for v in col("load_time_s") if v > 1.0),
            "peak_rss_mb": peak("peak_rss_mb"),
            "model_size_mb": peak("model_size_mb"),
            "model_vram_mb": peak("model_vram_mb"),
            "min_available_mb": min((m["min_available_mb"] for m in all_metrics
                                     if "min_available_mb" in m), default=None),
            "swap_growth_mb": peak("swap_growth_mb"),
        }


def _fmt(value):
    return f"{value:.4f}" if isinstance(value, float) else str(value)
