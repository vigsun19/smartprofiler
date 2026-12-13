"""Profiling for local LLM inference.

Only numbers (timings and token counts) are recorded. Prompts and outputs are
never stored or logged, and backends refuse hosts other than this machine
unless told otherwise.
"""
from .backends import BackendStats, Chunk, LLMBackend, LLMBackendError, OllamaBackend
from .profiler import METRICS, LLMProfiler

__all__ = [
    "LLMProfiler",
    "LLMBackend",
    "OllamaBackend",
    "LLMBackendError",
    "BackendStats",
    "Chunk",
    "METRICS",
]
