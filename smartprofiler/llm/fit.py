"""Will it fit? Memory verdicts for running local models on this machine.

Two ways to get a :class:`FitReport`:

* :meth:`Comparison.fit_report` after :func:`compare_models`: verdicts from
  what was measured while each model ran.
* :func:`estimate_fit`: a quick check of installed models without running
  them, from their download size. Useful before trying a model that may be
  too big for the machine.
"""
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional

import psutil

from .backends import LLMBackend, OllamaBackend

SAFE = "safe"
TIGHT = "tight"
RISKY = "risky"
WONT_FIT = "won't fit"
NOT_INSTALLED = "not installed"
FAILED = "failed"

_ICONS = {SAFE: "✅", TIGHT: "⚠️", RISKY: "❌", WONT_FIT: "⛔", NOT_INSTALLED: "·", FAILED: "·"}
_RANK = {SAFE: 0, TIGHT: 1, RISKY: 2, WONT_FIT: 3}

#: Measured on Apple Silicon with Ollama: loaded models took about 1.2x their
#: download size (2019 -> 2442 MB and 1240 -> 1448 MB) at the default context
#: length. Longer contexts need more.
DEFAULT_OVERHEAD = 1.2

#: Rough memory the operating system itself keeps in use with no apps open
#: (about what an idle 8 GB Mac leaves unavailable). Used only to choose the
#: advice: "close some apps" or "use a smaller model".
IDLE_SYSTEM_MB = 3072

_MB = 1024 * 1024


@dataclass
class FitThresholds:
    """Free memory, in MB, that decides each verdict.

    A model is *safe* if free memory stayed at or above ``safe_mb``, *tight*
    at or above ``tight_mb``, and *risky* below that. Swap growth of
    ``swap_mb`` or more while the model ran makes it risky too, because the
    system was already moving memory to disk.
    """
    safe_mb: float = 2048
    tight_mb: float = 1024
    swap_mb: float = 256


@dataclass
class FitResult:
    """The verdict for one model."""
    model: str
    verdict: str
    reason: str
    estimated: bool = False
    model_memory_mb: Optional[float] = None
    free_before_mb: Optional[float] = None
    lowest_free_mb: Optional[float] = None
    swap_growth_mb: Optional[float] = None
    tokens_per_sec: Optional[float] = None
    #: Whether the model would leave enough free on this machine with no other
    #: apps open (a rough guide; ``None`` if its memory is unknown).
    fits_when_idle: Optional[bool] = None


def fits_when_idle(model_memory_mb: Optional[float], total_mb: float,
                   thresholds: Optional[FitThresholds] = None) -> Optional[bool]:
    """Roughly, whether a model would at least be 'tight' on this machine with no
    other apps open, so closing apps (not a smaller model) is the fix."""
    if model_memory_mb is None:
        return None
    t = thresholds or FitThresholds()
    return total_mb - IDLE_SYSTEM_MB - model_memory_mb >= t.tight_mb


def assess(lowest_free_mb: float, swap_growth_mb: Optional[float] = None,
           thresholds: Optional[FitThresholds] = None, estimated: bool = False,
           close_apps: bool = False):
    """Return ``(verdict, reason)`` for the lowest free memory seen while a model ran
    (or, with ``estimated``, the free memory a model is expected to leave).

    With ``close_apps``, a risky model is one that would fit if other apps
    weren't using the memory, so the advice is to close apps rather than to
    pick a smaller model.
    """
    t = thresholds or FitThresholds()
    advice = "close some apps to free memory." if close_apps else "prefer a smaller model."
    free = _mb(lowest_free_mb)
    if lowest_free_mb >= t.safe_mb:
        verdict = SAFE
        reason = f"Should leave about {free} free." if estimated else f"Leaves {free} free."
    elif lowest_free_mb >= t.tight_mb:
        verdict = TIGHT
        reason = (f"Should run, but would leave only about {free} free. " if estimated
                  else f"Runs, but leaves only {free} free. ") + "Close other apps for the best performance."
    else:
        verdict = RISKY
        reason = (f"Would leave only about {free} free. " if estimated
                  else f"Free memory fell to {free}. ") + "Your machine may slow down or swap; " + advice
    # Say so when a model is right at a limit, so near-identical numbers with
    # different verdicts make sense.
    if verdict == RISKY and lowest_free_mb >= t.tight_mb * 0.9:
        reason += f" (Just under the {_mb(t.tight_mb)} needed for 'tight'.)"
    elif verdict == TIGHT and lowest_free_mb >= t.safe_mb * 0.9:
        reason += f" (Just under the {_mb(t.safe_mb)} needed for 'safe'.)"
    if swap_growth_mb:
        if swap_growth_mb >= t.swap_mb:
            verdict = RISKY
            reason = (f"The system swapped {_mb(swap_growth_mb)} to disk while it ran and free memory "
                      f"fell to {_mb(lowest_free_mb)}. Expect slowdowns; " + advice)
        elif verdict == SAFE:
            verdict = TIGHT
            reason = f"Leaves {_mb(lowest_free_mb)} free, but the system started swapping."
    return verdict, reason


@dataclass
class FitReport:
    """Verdicts for a set of models on this machine."""
    results: List[FitResult]
    total_memory_mb: float
    estimated: bool = False
    notes: List[str] = field(default_factory=list)

    def safe_models(self) -> List[str]:
        """Models that leave comfortable headroom."""
        return [r.model for r in self.results if r.verdict == SAFE]

    def best(self) -> Optional[FitResult]:
        """The model to recommend: the largest safe one (bigger models are usually more
        capable), else the largest tight one."""
        for level in (SAFE, TIGHT):
            candidates = [r for r in self.results if r.verdict == level]
            if candidates:
                return max(candidates, key=lambda r: (r.model_memory_mb or 0, r.tokens_per_sec or 0))
        return None

    def fastest(self) -> Optional[FitResult]:
        """The fastest model among those that fit comfortably (or, failing that, tightly)."""
        for level in (SAFE, TIGHT):
            candidates = [r for r in self.results if r.verdict == level and r.tokens_per_sec is not None]
            if candidates:
                return max(candidates, key=lambda r: r.tokens_per_sec)
        return None

    def recommendation(self) -> str:
        best = self.best()
        if best is None:
            if any(r.verdict == RISKY and r.fits_when_idle for r in self.results):
                return ("No model fits comfortably with what's open right now. "
                        "Close some apps, or try a smaller model.")
            return "No model fits comfortably on this machine. Try a smaller or more quantized model."
        if best.verdict == SAFE:
            text = f"Recommended: {best.model} (the largest model that fits comfortably)."
        else:
            text = f"Recommended: {best.model} (it fits, but closing other apps helps)."
        fastest = self.fastest()
        if fastest is not None and fastest.model != best.model and fastest.verdict == best.verdict:
            text += f" Fastest: {fastest.model} ({fastest.tokens_per_sec:.0f} tokens/s)."
        return text

    def rows(self) -> List[Dict[str, Any]]:
        return [asdict(r) for r in self.results]

    def table(self) -> str:
        """A Markdown table, readable as plain text too."""
        free_col = "Free after load (est.)" if self.estimated else "Lowest free"
        headers = ["Model", "Verdict", "Model memory" + (" (est.)" if self.estimated else ""),
                   "Free before", free_col, "Swap", "Tokens/s", "Why"]
        cells = [headers]
        for r in self.results:
            cells.append([
                r.model,
                f"{_ICONS.get(r.verdict, '')} {r.verdict}".strip(),
                _mb(r.model_memory_mb),
                _mb(r.free_before_mb),
                _mb(r.lowest_free_mb),
                f"+{_mb(r.swap_growth_mb)}" if r.swap_growth_mb else "-",
                f"{r.tokens_per_sec:.1f}" if r.tokens_per_sec is not None else "-",
                r.reason,
            ])
        # Drop columns with no data in any row (the "Why" column always stays).
        keep = [i for i in range(len(headers))
                if i in (0, 1, len(headers) - 1) or any(row[i] not in ("-", "") for row in cells[1:])]
        cells = [[row[i] for i in keep] for row in cells]
        widths = [max(_width(row[i]) for row in cells) for i in range(len(keep))]
        lines = ["| " + " | ".join(_pad(c, w) for c, w in zip(row, widths)) + " |" for row in cells]
        lines.insert(1, "|" + "|".join("-" * (w + 2) for w in widths) + "|")
        return "\n".join(lines)

    def __str__(self) -> str:
        kind = "estimated from download sizes" if self.estimated else "measured while each model ran"
        parts = [f"Will it fit? This machine has {_mb(self.total_memory_mb)} of memory ({kind}).", "",
                 self.table(), "", self.recommendation()]
        parts += self.notes
        return "\n".join(parts)


def from_comparison(comparison, thresholds: Optional[FitThresholds] = None) -> FitReport:
    """Build a :class:`FitReport` from the rows of a :class:`Comparison`."""
    total = psutil.virtual_memory().total / _MB
    results = []
    for row in comparison.rows():
        model, error = row["model"], row.get("error")
        common = dict(model=model, model_memory_mb=row.get("model_size_mb"),
                      free_before_mb=row.get("free_before_mb"), lowest_free_mb=row.get("min_available_mb"),
                      swap_growth_mb=row.get("swap_growth_mb"), tokens_per_sec=row.get("tokens_per_sec"))
        if error:
            # The model never ran, so free memory during the attempt says nothing about it.
            common.update(free_before_mb=None, lowest_free_mb=None, swap_growth_mb=None)
            if _is_memory_error(error):
                results.append(FitResult(verdict=WONT_FIT, reason=f"The engine could not load it: {error}", **common))
            elif _is_not_found(error):
                results.append(FitResult(verdict=NOT_INSTALLED, reason="Not installed, so not measured.", **common))
            else:
                results.append(FitResult(verdict=FAILED, reason=f"Not measured: {error}", **common))
            continue
        if row.get("min_available_mb") is None:
            results.append(FitResult(verdict=FAILED, reason="No memory data (memory tracking was off).", **common))
            continue
        idle = fits_when_idle(row.get("model_size_mb"), total, thresholds)
        verdict, reason = assess(row["min_available_mb"], row.get("swap_growth_mb"), thresholds, close_apps=bool(idle))
        results.append(FitResult(verdict=verdict, reason=reason, fits_when_idle=idle, **common))
    t = thresholds or FitThresholds()
    return FitReport(results, total_memory_mb=total,
                     notes=_swap_notes(comparison, t.swap_mb))


def _swap_notes(comparison, swap_mb: float) -> List[str]:
    """Warn when a model pushed other apps' memory to disk before others were measured.

    After that, free memory looks better than usual until the apps pull their
    memory back in, so models measured next can look safer than they are.
    """
    rows = {r["model"]: r for r in comparison.rows()}
    order = list(getattr(comparison, "run_order", None) or rows)
    notes = []
    for i, model in enumerate(order):
        swap = (rows.get(model) or {}).get("swap_growth_mb")
        later = [m for m in order[i + 1:] if not (rows.get(m) or {}).get("error")]
        if swap and swap >= swap_mb and later:
            notes.append(f"Note: while {model} ran, the system moved {_mb(swap)} of other apps' memory to disk. "
                         f"Free memory for the models measured after it ({', '.join(later)}) may look better "
                         "than usual until that memory comes back.")
    return notes


def estimate_fit(
    models: Optional[List[str]] = None,
    *,
    backend_factory: Callable[[str], LLMBackend] = OllamaBackend,
    thresholds: Optional[FitThresholds] = None,
    overhead: float = DEFAULT_OVERHEAD,
    measure_hint: str = "Measure with compare_models() to be sure.",
) -> FitReport:
    """Estimate whether installed models fit, without running them.

    A model's memory is estimated as ``overhead`` times its download size,
    and compared with the memory free right now. Estimates are a guide: the
    real figure depends on context length and on what else is running. Use
    :func:`compare_models` and :meth:`Comparison.fit_report` to measure.

    Args:
        models: Model names to check (default: every installed model).
        backend_factory: Builds a backend; only used to ask the engine which
            models are installed and loaded.
        thresholds: Free-memory levels for each verdict.
        overhead: Loaded size as a multiple of download size.
        measure_hint: The closing sentence of the estimates note, pointing
            to a way to measure.
    """
    backend = backend_factory(models[0] if models else "")
    installed = {m["name"]: m for m in backend.installed_models()}
    loaded = backend.loaded_models()
    vm = psutil.virtual_memory()
    available, total = vm.available / _MB, vm.total / _MB

    wanted = models or sorted(installed, key=lambda n: installed[n].get("size_mb") or 0)
    results = []
    for name in wanted:
        entry = _find(installed, name)
        if entry is None:
            results.append(FitResult(model=name, verdict=NOT_INSTALLED, estimated=True,
                                     reason=f"Not installed. Run `ollama pull {name}` to check it."))
            continue
        size = entry.get("size_mb")
        if size is None:
            results.append(FitResult(model=entry["name"], verdict=FAILED, estimated=True,
                                     reason="The engine did not report its size."))
            continue
        need = size * overhead
        is_loaded = any(_same(entry["name"], m) for m in loaded)
        after = available if is_loaded else available - need  # a loaded model already uses its memory
        idle = fits_when_idle(need, total, thresholds)
        common = dict(model=entry["name"], estimated=True, model_memory_mb=need,
                      free_before_mb=available, lowest_free_mb=max(after, 0), fits_when_idle=idle)
        if need > total * 0.9:
            # Bigger than the machine (less what the system itself needs): no amount
            # of closing apps makes room.
            results.append(FitResult(verdict=WONT_FIT, **common, reason=(
                f"Needs about {_mb(need)}, and this machine has {_mb(total)} in total. "
                "Try a smaller or more quantized version.")))
            continue
        if after < 0:
            # More than is free now, but the system can make room by moving other
            # apps' memory to disk: it loads, at a cost.
            results.append(FitResult(verdict=RISKY, **common, reason=(
                f"Needs about {_mb(need)} but only {_mb(available)} is free: loading it would push "
                "other apps to swap. "
                + ("Close some apps first." if idle
                   else "Prefer a smaller model: even with other apps closed, it would leave little free."))))
            continue
        verdict, reason = assess(after, None, thresholds, estimated=True, close_apps=bool(idle))
        if is_loaded:
            reason = "Already loaded. " + reason
        results.append(FitResult(verdict=verdict, reason=reason, **common))

    notes = []
    others = [m for m in loaded if not any(_same(m, r.model) for r in results)]
    if others:
        notes.append(f"Note: {', '.join(others)} {'is' if len(others) == 1 else 'are'} loaded right now and "
                     "using memory; unloading frees it for other models.")
    notes.append("Estimates use download size x "
                 f"{overhead:g}; longer contexts need more. " + measure_hint)
    return FitReport(results, total_memory_mb=total, estimated=True, notes=notes)


def _find(installed: Dict[str, Dict[str, Any]], name: str) -> Optional[Dict[str, Any]]:
    for key, entry in installed.items():
        if _same(key, name):
            return entry
    return None


def _same(a: str, b: str) -> bool:
    def norm(n):
        return n if ":" in n else n + ":latest"
    return norm(a) == norm(b)


def _is_memory_error(error: str) -> bool:
    return bool(re.search(r"memory|out of memory|oom|insufficient", error, re.I))


def _is_not_found(error: str) -> bool:
    return bool(re.search(r"not found|pull", error, re.I))


def _mb(value: Optional[float]) -> str:
    """Format MB for people: MB below 1000, else GB with enough decimals that
    values either side of a 1 GB or 2 GB limit don't look the same."""
    if value is None:
        return "-"
    if round(value) < 1000:  # 999.6 would otherwise print as "1000 MB"
        return f"{value:.0f} MB"
    gb = value / 1024
    return f"{gb:.2f} GB" if gb < 10 else f"{gb:.1f} GB"


def _width(text: str) -> int:
    # Emoji take two columns in most terminals; the variation selector takes none.
    return sum(0 if ch == "️" else 2 if ord(ch) > 0x2000 else 1 for ch in text)


def _pad(text: str, width: int) -> str:
    return text + " " * (width - _width(text))
