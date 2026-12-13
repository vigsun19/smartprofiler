"""The ``smartprofiler`` command.

    smartprofiler fit                      will installed models fit? (estimate, instant)
    smartprofiler fit llama3.2 qwen3:4b    just these models
    smartprofiler compare llama3.2 llama3.2:1b
                                           run the models and measure speed and memory

Installed with the package (``pip install "smartprofiler[llm]"``); also runs
as ``python -m smartprofiler``.
"""

import argparse
import json
import sys
import warnings
from typing import Callable, List, Optional

DEFAULT_HOST = "http://localhost:11434"
DEFAULT_PROMPTS = [
    "Explain recursion in two sentences.",
    "Name three uses of a hash map.",
]
_MB_PER_GB = 1024

# Exit codes
OK, USAGE, NO_ENGINE = 0, 2, 3


def main(argv: Optional[List[str]] = None, backend_factory: Optional[Callable] = None) -> int:
    _make_output_safe()
    _hide_openssl_warning()
    parser = _parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return USAGE

    from .llm import FitThresholds, LLMBackendError, OllamaBackend

    if backend_factory is None:
        def backend_factory(model):
            return OllamaBackend(model, host=args.host, allow_remote=args.allow_remote)

    try:
        probe = backend_factory(args.models[0] if args.models else "")
    except (LLMBackendError, ValueError) as exc:
        _err(str(exc))
        return USAGE
    if probe.version() is None:
        _err(f"Can't reach Ollama at {args.host}. Is it running?\n"
             "Start the Ollama app (or run `ollama serve`). To install it, see https://ollama.com/download")
        return NO_ENGINE

    thresholds = FitThresholds(safe_mb=args.safe_gb * _MB_PER_GB, tight_mb=args.tight_gb * _MB_PER_GB,
                               swap_mb=args.swap_mb)
    if min(args.safe_gb, args.tight_gb, args.swap_mb) < 0:
        _err("--safe-gb, --tight-gb and --swap-mb can't be negative.")
        return USAGE
    if thresholds.tight_mb > thresholds.safe_mb:
        _err("--tight-gb must not be larger than --safe-gb.")
        return USAGE

    if args.command == "fit":
        return _fit(args, backend_factory, thresholds)
    return _compare(args, backend_factory, thresholds)


def _fit(args, backend_factory, thresholds) -> int:
    from .llm import estimate_fit
    from .llm.fit import FAILED, NOT_INSTALLED, WONT_FIT

    placeholder = "\0measure\0"
    report = estimate_fit(args.models or None, backend_factory=backend_factory, thresholds=thresholds,
                          measure_hint=placeholder)
    # Suggest measuring the models that may fit (up to three, smallest first).
    runnable = [r.model for r in report.results if r.verdict not in (WONT_FIT, NOT_INSTALLED, FAILED)][:3]
    hint = ("To measure instead, run: smartprofiler compare " + " ".join(runnable)) if runnable else ""
    report.notes = [note.replace(placeholder, hint).rstrip() for note in report.notes]
    if not report.results:
        _err("No models are installed. Pull one first, for example: ollama pull llama3.2:1b")
        return OK
    if args.json:
        print(_report_json(report))
    else:
        print(report)
    return OK


def _compare(args, backend_factory, thresholds) -> int:
    from .llm import compare_models

    if not args.models:
        _err("Name at least one model, for example: smartprofiler compare llama3.2 llama3.2:1b")
        return USAGE
    if args.runs < 1:
        _err("--runs must be at least 1.")
        return USAGE
    progress = (lambda message: None) if args.quiet else (lambda message: print(message, file=sys.stderr))
    result = compare_models(
        args.models,
        args.prompt or DEFAULT_PROMPTS,
        runs=args.runs,
        unload_between=not args.no_unload,
        order=args.order,
        options={"temperature": 0},
        backend_factory=backend_factory,
        progress=progress,
    )
    report = result.fit_report(thresholds)
    if args.csv:
        result.to_csv(args.csv)
        _err(f"Saved {args.csv}")
    if args.plot:
        path = result.plot(output_dir=args.plot)
        if path:
            _err(f"Saved {path}")
    if args.json:
        data = json.loads(_report_json(report))
        data["comparison"] = result.rows()
        print(json.dumps(data, indent=2, default=str))
    else:
        print(result.table())
        print()
        print(report)
    return OK


def _report_json(report) -> str:
    return json.dumps({
        "total_memory_mb": report.total_memory_mb,
        "estimated": report.estimated,
        "recommended": report.best().model if report.best() else None,
        "recommendation": report.recommendation(),
        "safe_models": report.safe_models(),
        "models": report.rows(),
        "notes": report.notes,
    }, indent=2, default=str)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smartprofiler",
        description="Profile local LLMs: will a model fit on this machine, and how fast does it run?",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {_version()}")
    sub = parser.add_subparsers(dest="command", metavar="command")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--host", default=DEFAULT_HOST, help=f"Ollama address (default: {DEFAULT_HOST})")
    common.add_argument("--allow-remote", action="store_true",
                        help="allow a host other than this machine (its memory isn't what's measured here)")
    common.add_argument("--json", action="store_true", help="print JSON instead of tables")
    common.add_argument("--safe-gb", type=float, default=2.0, metavar="GB",
                        help="free memory a model must leave to be 'safe' (default: 2)")
    common.add_argument("--tight-gb", type=float, default=1.0, metavar="GB",
                        help="free memory below which a model is 'risky' (default: 1)")
    common.add_argument("--swap-mb", type=float, default=256, metavar="MB",
                        help="swap growth that makes a model 'risky' (default: 256)")

    fit = sub.add_parser(
        "fit", parents=[common],
        help="estimate whether installed models fit in memory (instant, runs nothing)",
        description="Estimate, from download sizes and the memory free right now, whether each model "
                    "fits on this machine. Nothing is run. Use `smartprofiler compare` to measure.")
    fit.add_argument("models", nargs="*", metavar="model", help="models to check (default: every installed model)")

    compare = sub.add_parser(
        "compare", parents=[common],
        help="run models on the same prompts and measure speed and memory",
        description="Run each model cold on the same prompts and measure speed, latency and memory, "
                    "then say whether each fits. Loaded models are unloaded first.")
    compare.add_argument("models", nargs="+", metavar="model", help="models to compare")
    compare.add_argument("--prompt", action="append", metavar="TEXT",
                         help="a prompt to run (repeat for several; default: two short built-in prompts)")
    compare.add_argument("--runs", type=int, default=2, help="times to run each prompt (default: 2)")
    compare.add_argument("--order", choices=["smallest_first", "as_given"], default="smallest_first",
                         help="order to run models in (default: smallest_first)")
    compare.add_argument("--no-unload", action="store_true",
                         help="don't unload models first (faster, but load times and memory are less accurate)")
    compare.add_argument("--csv", metavar="PATH", help="also save the comparison as CSV")
    compare.add_argument("--plot", metavar="DIR", help="also save a chart in DIR")
    compare.add_argument("--quiet", action="store_true", help="don't print progress")
    return parser


def _version() -> str:
    try:
        from importlib.metadata import version
        return version("smartprofiler")
    except Exception:
        return "unknown"


def _err(message: str) -> None:
    print(message, file=sys.stderr)


def _hide_openssl_warning() -> None:
    """Hide urllib3's NotOpenSSLWarning, which Python builds linked against
    LibreSSL print on import. It's about TLS to remote servers; this command only talks to
    Ollama over plain HTTP on this machine. (The library itself leaves it alone.)"""
    warnings.filterwarnings("ignore", message=r"urllib3 v2 only supports OpenSSL")


def _make_output_safe() -> None:
    """Don't crash on consoles that can't print the verdict icons (older Windows code pages)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


if __name__ == "__main__":
    sys.exit(main())
