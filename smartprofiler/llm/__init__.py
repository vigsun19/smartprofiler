"""Profiling for local LLM inference.

Only numbers (timings, token counts and memory) are recorded. Prompts and
outputs are never stored or logged, and backends refuse hosts other than this
machine unless told otherwise.
"""
from .backends import BackendStats, Chunk, LLMBackend, LLMBackendError, OllamaBackend
from .compare import Comparison, ModelResult, compare_models
from .fit import FitReport, FitResult, FitThresholds, estimate_fit
from .memory import MemorySampler
from .profiler import MEMORY_METRICS, METRICS, LLMProfiler

__all__ = [
    "LLMProfiler",
    "LLMBackend",
    "OllamaBackend",
    "LLMBackendError",
    "BackendStats",
    "Chunk",
    "METRICS",
    "MEMORY_METRICS",
    "MemorySampler",
    "compare_models",
    "Comparison",
    "ModelResult",
    "estimate_fit",
    "FitReport",
    "FitResult",
    "FitThresholds",
]
