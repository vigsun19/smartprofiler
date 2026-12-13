"""Compare local models side by side: speed, latency and memory."""
import csv
import json
import math
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import psutil

from .backends import LLMBackend, LLMBackendError, OllamaBackend
from .profiler import LLMProfiler

#: Columns of :meth:`Comparison.rows`, with a header and format for :meth:`Comparison.table`.
COLUMNS = [
    ("model", "Model", "{}"),
    ("tokens_per_sec", "Tokens/s", "{:.1f}"),
    ("ttft_p50_s", "TTFT p50 (s)", "{:.3f}"),
    ("ttft_p95_s", "TTFT p95 (s)", "{:.3f}"),
    ("wall_p50_s", "Latency p50 (s)", "{:.2f}"),
    ("wall_p95_s", "Latency p95 (s)", "{:.2f}"),
    ("cold_load_s", "Load (s)", "{:.2f}"),
    ("model_size_mb", "Model mem (MB)", "{:.0f}"),
    ("model_vram_mb", "GPU mem (MB)", "{:.0f}"),
    ("peak_rss_mb", "Peak RSS (MB)", "{:.0f}"),
    ("free_before_mb", "Free before (MB)", "{:.0f}"),
    ("min_available_mb", "Min free (MB)", "{:.0f}"),
    ("swap_growth_mb", "Swap + (MB)", "{:.0f}"),
    ("calls", "Calls", "{}"),
    ("error", "Error", "{}"),
]

_PLOTS = [
    ("tokens_per_sec", "Decode speed (tokens/s, higher is better)"),
    ("ttft_p50_s", "Time to first token, p50 (s)"),
    ("wall_p50_s", "Latency per call, p50 (s)"),
    ("cold_load_s", "Model load time (s)"),
    ("model_size_mb", "Model memory (MB)"),
    ("peak_rss_mb", "Engine peak resident memory (MB)"),
]


@dataclass
class ModelResult:
    """Results for one model in a comparison."""
    model: str
    profiler: Optional[LLMProfiler] = None
    error: Optional[str] = None
    free_before_mb: Optional[float] = None
    row: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Comparison:
    """The result of :func:`compare_models`."""
    results: List[ModelResult]
    #: Model names in the order they were actually run (see ``order``).
    run_order: List[str] = field(default_factory=list)

    def rows(self) -> List[Dict[str, Any]]:
        """One dict per model, keyed by the names in ``COLUMNS``."""
        return [dict(r.row) for r in self.results]

    def table(self) -> str:
        """A Markdown table, readable as plain text too. Empty columns are left out."""
        rows = self.rows()
        cols = [c for c in COLUMNS if any(row.get(c[0]) is not None for row in rows)]
        cells = [[h for _, h, _ in cols]]
        for row in rows:
            cells.append([_format(row.get(key), fmt) for key, _, fmt in cols])
        widths = [max(len(r[i]) for r in cells) for i in range(len(cols))]
        lines = ["| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |" for r in cells]
        lines.insert(1, "|" + "|".join("-" * (w + 2) for w in widths) + "|")
        return "\n".join(lines)

    def to_csv(self, path: str) -> None:
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=[key for key, _, _ in COLUMNS])
            writer.writeheader()
            writer.writerows(self.rows())

    def to_json(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.rows(), f, indent=2)

    def fit_report(self, thresholds=None):
        """Will each model fit on this machine? See :mod:`smartprofiler.llm.fit`."""
        from .fit import from_comparison
        return from_comparison(self, thresholds)

    def plot(self, output_dir: str = ".", output_file: str = "model_comparison.png") -> Optional[str]:
        """Save a bar chart per metric, one bar per model. Returns the file path."""
        import matplotlib
        import matplotlib.pyplot as plt

        rows = [r for r in self.rows() if not r.get("error")]
        panels = [(k, t) for k, t in _PLOTS if any(r.get(k) is not None for r in rows)]
        if not panels:
            return None
        cols = 2 if len(panels) > 1 else 1
        nrows = math.ceil(len(panels) / cols)
        fig, axes = plt.subplots(nrows, cols, figsize=(6 * cols, 3.6 * nrows), constrained_layout=True, squeeze=False)
        fig.suptitle("Local model comparison", fontsize=14)
        names = [r["model"] for r in rows]
        color = matplotlib.colormaps["tab10"](0)
        for ax, (key, title) in zip(axes.flat, panels):
            values = [r.get(key) or 0 for r in rows]
            bars = ax.bar(range(len(rows)), values, color=color)
            for bar, value in zip(bars, values):
                ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height(), _format(value, "{:.3g}"),
                        ha="center", va="bottom", fontsize=8)
            ax.set_title(title, fontsize=10)
            ax.set_xticks(range(len(rows)))
            ax.set_xticklabels(names, rotation=20, ha="right", fontsize=8)
            ax.spines[["top", "right"]].set_visible(False)
            ax.margins(y=0.15)
        for ax in list(axes.flat)[len(panels):]:
            ax.set_visible(False)
        os.makedirs(output_dir, exist_ok=True)
        path = os.path.join(output_dir, output_file)
        fig.savefig(path, dpi=150)
        plt.close(fig)
        return path


def compare_models(
    models: List[str],
    prompts: List[str],
    *,
    runs: int = 1,
    warmup: bool = True,
    unload_between: bool = True,
    unload_timeout_s: float = 30.0,
    settle_s: float = 1.0,
    options: Optional[Dict[str, Any]] = None,
    track_memory: bool = True,
    order: str = "smallest_first",
    backend_factory: Callable[[str], LLMBackend] = OllamaBackend,
    progress: Optional[Callable[[str], None]] = print,
    **profiler_kwargs,
) -> Comparison:
    """Run the same prompts on each model and compare speed, latency and memory.

    Models are run smallest first (``order="smallest_first"``, by the size the
    engine reports; models of unknown size run last, in the order given), so
    a big model that pushes other apps' memory to disk can't make free memory
    look better than it is for the models measured after it. Results are
    always reported in the order given. Use ``order="as_given"`` to run them
    in that order too.

    For each model:

    1. With ``unload_between``, every model the engine has loaded is unloaded
       first, so each model starts cold and its memory is measured on its own.
       Note this also unloads models other applications may be using; they
       reload on their next request.
    2. With ``warmup``, the first prompt is sent once and its load time is
       reported as ``cold_load_s``. Its timings are not part of the speed and
       latency figures, which describe the model once it is loaded.
    3. Each prompt is sent ``runs`` times.
    4. With ``unload_between``, the model is unloaded again, and the run
       waits for its memory to be freed, so the next model (or whatever runs
       after the comparison, such as ``estimate_fit``) starts from a clean slate.

    Engines confirm an unload, and even stop listing the model, before its
    process has exited and the memory is free. So after unloading, the run
    waits (up to ``unload_timeout_s`` in all) until the engine reports nothing
    loaded, the engine's processes have given back at least half the memory
    the unloaded models used, and free memory has stopped rising for
    ``settle_s`` seconds. Without this, a model would be measured while the
    previous one was still in memory.

    A model that fails (for example because it isn't installed) gets its
    error in the ``error`` column, and the comparison carries on.

    Args:
        models: Model names, e.g. ``["llama3.2:1b", "llama3.2:3b"]``.
        prompts: Prompts to send to each model.
        runs: How many times to send each prompt.
        options: Engine options for every call, e.g. ``{"temperature": 0}``.
        track_memory: Measure memory during calls (see ``LLMProfiler``).
        order: ``"smallest_first"`` (default) or ``"as_given"``.
        backend_factory: Builds a backend for a model name. Use it to set a
            host or to use another backend, e.g.
            ``lambda m: OllamaBackend(m, host="http://127.0.0.1:11435")``.
        progress: Called with a short status line as the run goes; ``None`` for quiet.
        **profiler_kwargs: Passed to each ``LLMProfiler`` (logging is off by default).
    """
    if not models:
        raise ValueError("models must not be empty")
    if not prompts:
        raise ValueError("prompts must not be empty")
    if runs < 1:
        raise ValueError("runs must be at least 1")
    if order not in ("smallest_first", "as_given"):
        raise ValueError('order must be "smallest_first" or "as_given"')
    say = progress or (lambda _msg: None)
    profiler_kwargs.setdefault("enable_logging", False)

    results = [ModelResult(model=m) for m in models]
    sequence = _run_order(models, backend_factory) if order == "smallest_first" else list(range(len(models)))
    for i, index in enumerate(sequence, 1):
        model = models[index]
        result = results[index]
        backend = None
        try:
            backend = backend_factory(model)
            if unload_between:
                if not _unload_all(backend, unload_timeout_s, settle_s):
                    say(f"[{i}/{len(models)}] {model}: memory was still being freed after "
                        f"{unload_timeout_s:g}s; memory figures may be low")
            profiler = LLMProfiler(backend, track_memory=track_memory, **profiler_kwargs)
            result.profiler = profiler
            # Free memory with this model not yet loaded: the starting point for its fit verdict.
            result.free_before_mb = psutil.virtual_memory().available / (1024 * 1024)
            if warmup:
                say(f"[{i}/{len(models)}] {model}: loading")
                profiler.generate(prompts[0], label="warmup", options=options)
            total = runs * len(prompts)
            n = 0
            for _ in range(runs):
                for prompt in prompts:
                    n += 1
                    say(f"[{i}/{len(models)}] {model}: call {n}/{total}")
                    profiler.generate(prompt, label="measured", options=options)
        except (LLMBackendError, ValueError, OSError) as exc:
            result.error = str(exc)
            say(f"[{i}/{len(models)}] {model}: failed: {exc}")
        finally:
            if unload_between and backend is not None:
                try:
                    _unload_all(backend, unload_timeout_s, settle_s)
                except Exception:  # best effort: the model may never have loaded
                    pass
        result.row = _row(result, warmup)
    return Comparison(results, run_order=[models[i] for i in sequence])


def _run_order(models: List[str], backend_factory: Callable[[str], LLMBackend]) -> List[int]:
    """Indexes of ``models``, smallest first by the engine's reported size.

    Models of unknown size go last in the order given; if the engine can't be
    asked, the order given is kept.
    """
    try:
        installed = backend_factory(models[0]).installed_models()
    except Exception:  # e.g. a refused host: each model will report its own error
        return list(range(len(models)))

    def norm(name):
        return name if ":" in name else name + ":latest"
    sizes = {norm(m["name"]): m.get("size_mb") for m in installed if m.get("name")}

    def key(i):
        size = sizes.get(norm(models[i]))
        return (size is None, size or 0, i)
    return sorted(range(len(models)), key=key)


def _unload_all(backend: LLMBackend, timeout_s: float, settle_s: float) -> bool:
    """Unload every model the engine has loaded and wait until the memory is
    really free. Returns False if that took longer than ``timeout_s``."""
    deadline = time.monotonic() + timeout_s

    def left():
        return max(0.0, deadline - time.monotonic())

    sizes = _safe(backend.loaded_model_memory, {})
    names = _safe(backend.loaded_models, []) or list(sizes)
    rss_before = _engine_rss_mb(backend)
    for name in names:
        backend.unload(name)
    ok = _wait_until_unloaded(backend, left())
    freed = sum(sizes.values())
    if names and freed and rss_before is not None:
        # The engine stops listing a model before its process exits; wait for the
        # memory itself. Half the reported size is a clear sign the process is gone.
        ok = _wait_for_engine_rss(backend, rss_before - freed / 2, left()) and ok
    return _wait_for_memory_to_settle(left(), settle_s) and ok


def _engine_rss_mb(backend: LLMBackend) -> Optional[float]:
    """Total resident memory of the engine's processes, or None if they can't be seen."""
    procs = _safe(backend.memory_processes, [])
    if not procs:
        return None
    total = 0
    for proc in procs:
        try:
            total += proc.memory_info().rss
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return total / (1024 * 1024)


def _wait_for_engine_rss(backend: LLMBackend, target_mb: float, timeout_s: float, poll_s: float = 0.25) -> bool:
    deadline = time.monotonic() + timeout_s
    while True:
        rss = _engine_rss_mb(backend)
        if rss is None or rss <= target_mb:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_s)


def _safe(fn, default):
    try:
        return fn()
    except Exception:  # an engine hook failing must not stop the comparison
        return default


def _wait_for_memory_to_settle(timeout_s: float, window_s: float, tolerance_mb: float = 32,
                               poll_s: float = 0.25) -> bool:
    """Wait until free memory has risen by less than ``tolerance_mb`` over the last
    ``window_s`` seconds, i.e. memory being released has come back. False on timeout."""
    if window_s <= 0:
        return True
    start = time.monotonic()
    samples = []
    while True:
        now = time.monotonic()
        available = psutil.virtual_memory().available / (1024 * 1024)
        samples.append((now, available))
        if now - start >= window_s:
            earlier = [a for t, a in samples if t <= now - window_s]
            if earlier and available - earlier[-1] < tolerance_mb:
                return True
        if now - start >= timeout_s:
            return False
        time.sleep(poll_s)


def _wait_until_unloaded(backend: LLMBackend, timeout_s: float, poll_s: float = 0.25) -> bool:
    """Wait until the engine reports no loaded models. False if it timed out."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            if not backend.loaded_models():
                return True
        except Exception:  # can't tell: don't block the run on it
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_s)


def _row(result: ModelResult, warmup: bool) -> Dict[str, Any]:
    row: Dict[str, Any] = {key: None for key, _, _ in COLUMNS}
    row["model"] = result.model
    row["error"] = result.error
    row["free_before_mb"] = result.free_before_mb
    profiler = result.profiler
    if profiler is None:
        return row
    measured = profiler.summary(label="measured")
    overall = profiler.summary()  # memory peaks include the warm-up, when the model loads
    row.update({
        "tokens_per_sec": measured["tokens_per_sec_mean"],
        "ttft_p50_s": measured["ttft_s"]["p50"],
        "ttft_p95_s": measured["ttft_s"]["p95"],
        "wall_p50_s": measured["wall_time_s"]["p50"],
        "wall_p95_s": measured["wall_time_s"]["p95"],
        "model_size_mb": overall["model_size_mb"],
        "model_vram_mb": overall["model_vram_mb"],
        "peak_rss_mb": overall["peak_rss_mb"],
        "min_available_mb": overall["min_available_mb"],
        "swap_growth_mb": overall["swap_growth_mb"],
        "calls": measured["completed"],
    })
    if warmup:
        loads = [e["metrics"].get("load_time_s") for e in profiler.get_stats()
                 if e["label"] == "warmup" and e["status"] == "ok"]
        row["cold_load_s"] = loads[0] if loads else None
    return row


def _format(value, fmt: str) -> str:
    if value is None:
        return "-"
    try:
        return fmt.format(value)
    except (ValueError, TypeError):
        return str(value)
