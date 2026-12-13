"""Inference backends for :class:`~smartprofiler.llm.LLMProfiler`.

A backend talks to one local inference engine and turns its output into a
stream of :class:`Chunk` objects. The profiler does all timing on the client
side; a backend only reports what the engine itself measured (token counts,
model load time, server-side durations) on the final chunk.
"""
import ipaddress
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urlparse

import requests


class LLMBackendError(RuntimeError):
    """Raised when an inference backend reports an error."""


@dataclass
class BackendStats:
    """Numbers reported by the inference engine for one request.

    Every field is optional because not every engine (or every request)
    reports every number. Times are in seconds.
    """
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    load_time_s: Optional[float] = None
    prompt_eval_time_s: Optional[float] = None
    eval_time_s: Optional[float] = None
    server_total_time_s: Optional[float] = None


@dataclass
class Chunk:
    """One piece of a streamed response.

    ``text`` is the visible output delta. ``is_token`` is True when the engine
    produced any output for this chunk, including hidden "thinking" output,
    so time-to-first-token is measured correctly for reasoning models.
    ``stats`` is set on the final chunk only.
    """
    text: str = ""
    is_token: bool = False
    done: bool = False
    stats: Optional[BackendStats] = None


def is_local_host(url: str) -> bool:
    """Return True if ``url`` points at this machine (a loopback address)."""
    host = urlparse(url).hostname
    if host is None:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class LLMBackend(ABC):
    """Base class for inference backends."""

    #: Short backend name recorded alongside each profiling entry.
    name: str = "backend"

    def __init__(self, model: str):
        self.model = model

    @abstractmethod
    def generate(self, prompt: str, options: Optional[Dict[str, Any]] = None) -> Iterator[Chunk]:
        """Stream a completion for a single prompt."""

    @abstractmethod
    def chat(self, messages: List[Dict[str, Any]], options: Optional[Dict[str, Any]] = None) -> Iterator[Chunk]:
        """Stream a reply to a list of chat messages."""

    # Optional hooks. The defaults mean "not supported", and callers treat
    # them that way, so a backend only overrides what its engine can report.

    def memory_processes(self) -> list:
        """Return the ``psutil.Process`` objects whose memory belongs to the engine."""
        return []

    def model_memory(self) -> Optional[Dict[str, float]]:
        """Return the engine's own report of this model's memory, in MB, if loaded."""
        return None

    def loaded_models(self) -> List[str]:
        """Return the names of models the engine currently has loaded."""
        return []

    def loaded_model_memory(self) -> Dict[str, float]:
        """Return the memory (MB) of each loaded model, as the engine reports it."""
        return {}

    def installed_models(self) -> List[Dict[str, Any]]:
        """Return the models available to the engine.

        Each entry has ``name`` and, where known, ``size_mb`` (download size),
        ``parameter_size`` and ``quantization``.
        """
        return []

    def unload(self, model: Optional[str] = None) -> None:
        """Ask the engine to unload ``model`` (default: this backend's model)."""

    def version(self) -> Optional[str]:
        """The engine's version, or ``None`` if it can't be reached."""
        return None


_NS = 1e-9


def _ns_to_s(value: Optional[int]) -> Optional[float]:
    return value * _NS if value is not None else None


class OllamaBackend(LLMBackend):
    """Backend for a local Ollama server (https://ollama.com).

    Args:
        model: Model name as Ollama knows it, e.g. ``"llama3.2"``.
        host: Base URL of the Ollama server.
        allow_remote: Ollama is refused at any address other than this
            machine unless this is True, so prompts never leave the device
            by accident.
        timeout: ``requests`` timeout (seconds, or a ``(connect, read)`` tuple).
        keep_alive: Passed to Ollama to control how long the model stays loaded.
    """

    name = "ollama"

    def __init__(
        self,
        model: str,
        host: str = "http://localhost:11434",
        allow_remote: bool = False,
        timeout: Any = (5, 600),
        keep_alive: Optional[str] = None,
        session: Optional[requests.Session] = None,
    ):
        super().__init__(model)
        if not allow_remote and not is_local_host(host):
            raise ValueError(
                f"Refusing to send prompts to non-local host {host!r}. "
                "Pass allow_remote=True if this is intended."
            )
        self.host = host.rstrip("/")
        self.timeout = timeout
        self.keep_alive = keep_alive
        self._session = session or requests.Session()
        if not allow_remote:
            # Ignore HTTP(S)_PROXY and similar settings so a request meant for
            # localhost can never be routed through a proxy on another machine.
            self._session.trust_env = False

    def memory_processes(self) -> list:
        from .memory import find_processes_by_name
        return find_processes_by_name("ollama")

    def model_memory(self) -> Optional[Dict[str, float]]:
        for entry in self._ps():
            if _same_model(entry.get("name") or entry.get("model") or "", self.model):
                mb = 1024 * 1024
                result = {}
                if entry.get("size") is not None:
                    result["model_size_mb"] = entry["size"] / mb
                if entry.get("size_vram") is not None:
                    result["model_vram_mb"] = entry["size_vram"] / mb
                return result
        return None

    def loaded_models(self) -> List[str]:
        return [e.get("name") or e.get("model") for e in self._ps() if e.get("name") or e.get("model")]

    def loaded_model_memory(self) -> Dict[str, float]:
        return {(e.get("name") or e.get("model")): e["size"] / (1024 * 1024)
                for e in self._ps() if (e.get("name") or e.get("model")) and e.get("size") is not None}

    def installed_models(self) -> List[Dict[str, Any]]:
        models = []
        for entry in self._get_json("/api/tags").get("models") or []:
            name = entry.get("name") or entry.get("model")
            if not name:
                continue
            details = entry.get("details") or {}
            models.append({
                "name": name,
                "size_mb": entry["size"] / (1024 * 1024) if entry.get("size") is not None else None,
                "parameter_size": details.get("parameter_size"),
                "quantization": details.get("quantization_level"),
            })
        return models

    def version(self) -> Optional[str]:
        return self._get_json("/api/version").get("version")

    def unload(self, model: Optional[str] = None) -> None:
        response = self._session.post(
            self.host + "/api/generate",
            json={"model": model or self.model, "keep_alive": 0, "stream": False},
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            raise LLMBackendError(f"Ollama could not unload {model or self.model!r}: {_error_text(response)}")

    def _ps(self) -> List[Dict[str, Any]]:
        return self._get_json("/api/ps").get("models") or []

    def _get_json(self, path: str) -> Dict[str, Any]:
        """GET a JSON endpoint; an empty dict if Ollama can't be reached or answers badly."""
        try:
            response = self._session.get(self.host + path, timeout=self.timeout)
            if response.status_code >= 400:
                return {}
            data = response.json()
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):  # requests' errors are OSErrors too
            return {}

    def generate(self, prompt: str, options: Optional[Dict[str, Any]] = None) -> Iterator[Chunk]:
        payload = {"model": self.model, "prompt": prompt}
        return self._stream("/api/generate", payload, options, text_of=lambda d: d.get("response") or "")

    def chat(self, messages: List[Dict[str, Any]], options: Optional[Dict[str, Any]] = None) -> Iterator[Chunk]:
        payload = {"model": self.model, "messages": messages}
        return self._stream(
            "/api/chat", payload, options,
            text_of=lambda d: (d.get("message") or {}).get("content") or "",
            thinking_of=lambda d: (d.get("message") or {}).get("thinking") or "",
        )

    def _stream(self, path, payload, options, text_of, thinking_of=None) -> Iterator[Chunk]:
        payload = dict(payload, stream=True)
        if options:
            payload["options"] = options
        if self.keep_alive is not None:
            payload["keep_alive"] = self.keep_alive
        if thinking_of is None:
            thinking_of = lambda d: d.get("thinking") or ""  # noqa: E731

        try:
            response = self._session.post(self.host + path, json=payload, stream=True, timeout=self.timeout)
        except requests.ConnectionError as exc:
            raise LLMBackendError(f"Could not reach Ollama at {self.host}. Is it running?") from exc

        with response:
            if response.status_code >= 400:
                raise LLMBackendError(f"Ollama returned HTTP {response.status_code}: {_error_text(response)}")
            # Ollama streams with chunked transfer encoding; chunk_size=None
            # passes each chunk on as soon as it arrives, so TTFT stays accurate.
            for line in response.iter_lines(chunk_size=None):
                if not line:
                    continue
                data = json.loads(line)
                if "error" in data:
                    raise LLMBackendError(f"Ollama error: {data['error']}")
                text = text_of(data)
                is_token = bool(text or thinking_of(data))
                if data.get("done"):
                    yield Chunk(text=text, is_token=is_token, done=True, stats=BackendStats(
                        prompt_tokens=data.get("prompt_eval_count"),
                        completion_tokens=data.get("eval_count"),
                        load_time_s=_ns_to_s(data.get("load_duration")),
                        prompt_eval_time_s=_ns_to_s(data.get("prompt_eval_duration")),
                        eval_time_s=_ns_to_s(data.get("eval_duration")),
                        server_total_time_s=_ns_to_s(data.get("total_duration")),
                    ))
                    return
                yield Chunk(text=text, is_token=is_token)
        raise LLMBackendError("Ollama closed the stream before the response was complete.")


def _same_model(name: str, model: str) -> bool:
    """Ollama adds ":latest" to names given without a tag."""
    def norm(n):
        return n if ":" in n else n + ":latest"
    return norm(name) == norm(model)


def _error_text(response) -> str:
    try:
        return response.json().get("error", response.text)
    except ValueError:
        return response.text
