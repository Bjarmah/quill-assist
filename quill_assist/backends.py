"""Hybrid LLM backend router: Gemini API primary + local Ollama fallback."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import AppConfig, resolve_gemini_api_key
from .prompts import build_user_prompt, get_mode, sanitize_model_output


@dataclass
class RewriteResult:
    original: str
    revised: str
    changed: bool
    mode: str
    backend: str  # "gemini" | "ollama"
    model: str
    latency_ms: int
    fallback_reason: Optional[str] = None


class BackendError(RuntimeError):
    """Raised when a backend cannot serve a rewrite request."""


def _http_post_json(
    url: str,
    payload: Dict[str, Any],
    timeout: float,
    headers: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=body, headers=req_headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise BackendError(f"HTTP {exc.code}: {detail or exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise BackendError(f"Connection error: {exc.reason}") from exc
    except TimeoutError as exc:
        raise BackendError(f"Timed out after {timeout:.1f}s") from exc
    except json.JSONDecodeError as exc:
        raise BackendError(f"Invalid JSON response: {exc}") from exc


def _http_get_json(url: str, timeout: float = 2.5) -> Dict[str, Any]:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class GeminiBackend:
    """Google Gemini REST API backend (fast, zero local RAM)."""

    name = "gemini"

    def __init__(self, cfg: AppConfig, api_key: Optional[str] = None) -> None:
        self.cfg = cfg
        self.api_key = api_key if api_key is not None else resolve_gemini_api_key()

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def rewrite(self, text: str, mode_key: str) -> RewriteResult:
        if not self.api_key:
            raise BackendError("GEMINI_API_KEY is not set.")

        mode = get_mode(mode_key)
        model = self.cfg.gemini_model
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent"
        )
        gen_cfg: Dict[str, Any] = {
            "temperature": self.cfg.temperature,
        }
        # Disable internal reasoning budget on Gemini 2.5 Flash for sub-second edits
        if "2.5" in model:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}

        payload = {
            "systemInstruction": {"parts": [{"text": mode.system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": build_user_prompt(text)}]}],
            "generationConfig": gen_cfg,
        }

        t0 = time.perf_counter()
        data = _http_post_json(
            url,
            payload,
            timeout=self.cfg.gemini_timeout_sec,
            headers={"x-goog-api-key": self.api_key},
        )
        latency_ms = int((time.perf_counter() - t0) * 1000)

        candidates = data.get("candidates") or []
        if not candidates:
            raise BackendError("Gemini returned no candidates.")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        raw_out = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        if not raw_out.strip():
            raise BackendError("Gemini returned empty text.")

        revised = sanitize_model_output(raw_out, text)
        return RewriteResult(
            original=text,
            revised=revised,
            changed=(revised != text),
            mode=mode.key,
            backend=self.name,
            model=model,
            latency_ms=latency_ms,
        )


class OllamaBackend:
    """Local Ollama backend (100% offline/private; auto-starts daemon on demand)."""

    name = "ollama"

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg

    def list_models(self, timeout: float = 2.0) -> List[str]:
        url = f"{self.cfg.ollama_base_url.rstrip('/')}/api/tags"
        data = _http_get_json(url, timeout=timeout)
        return [m.get("name", "") for m in data.get("models", []) if m.get("name")]

    def _find_ollama_exe(self) -> Optional[str]:
        found = shutil.which("ollama")
        if found:
            return found
        local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
        return str(local) if local.exists() else None

    def ensure_running(self) -> List[str]:
        """Return installed models, optionally starting `ollama serve` on demand."""
        try:
            return self.list_models(timeout=1.5)
        except Exception:
            if not self.cfg.auto_start_ollama:
                raise BackendError(
                    "Ollama daemon is not running (auto_start_ollama=false)."
                )

        exe = self._find_ollama_exe()
        if not exe:
            raise BackendError("Ollama executable not found on this machine.")

        creationflags = 0
        if os.name == "nt":
            creationflags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            )
        try:
            subprocess.Popen(
                [exe, "serve"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except OSError as exc:
            raise BackendError(f"Failed to start Ollama daemon: {exc}") from exc

        deadline = time.perf_counter() + 15.0
        while time.perf_counter() < deadline:
            time.sleep(0.35)
            try:
                return self.list_models(timeout=1.0)
            except Exception:
                continue
        raise BackendError("Started `ollama serve`, but API did not become ready in 15s.")

    def _pick_model(self, available: List[str]) -> str:
        for preferred in (self.cfg.ollama_model, self.cfg.ollama_fallback_model):
            if preferred in available:
                return preferred
            # Allow matching prefix (e.g. "qwen3.5:4b" matches "qwen3.5:4b-q4_K_M")
            for m in available:
                if m.startswith(preferred):
                    return m
        if available:
            return available[0]
        raise BackendError("No local Ollama models installed.")

    def rewrite(self, text: str, mode_key: str) -> RewriteResult:
        available = self.ensure_running()
        model = self._pick_model(available)
        mode = get_mode(mode_key)
        url = f"{self.cfg.ollama_base_url.rstrip('/')}/api/chat"

        payload: Dict[str, Any] = {
            "model": model,
            "stream": False,
            "think": False,  # Disable slow chain-of-thought on Qwen3/3.5 for fast CPU edits
            "options": {
                "temperature": self.cfg.temperature,
            },
            "messages": [
                {"role": "system", "content": mode.system_prompt},
                {"role": "user", "content": build_user_prompt(text)},
            ],
        }

        t0 = time.perf_counter()
        data = _http_post_json(url, payload, timeout=self.cfg.ollama_timeout_sec)
        latency_ms = int((time.perf_counter() - t0) * 1000)

        msg = data.get("message") or {}
        raw_out = msg.get("content", "")
        if not raw_out.strip():
            raise BackendError(f"Ollama ({model}) returned empty text.")

        revised = sanitize_model_output(raw_out, text)
        return RewriteResult(
            original=text,
            revised=revised,
            changed=(revised != text),
            mode=mode.key,
            backend=self.name,
            model=model,
            latency_ms=latency_ms,
        )


class HybridRouter:
    """Routes requests across Gemini (primary) and Ollama (local fallback)."""

    def __init__(
        self,
        cfg: AppConfig,
        gemini: Optional[GeminiBackend] = None,
        ollama: Optional[OllamaBackend] = None,
    ) -> None:
        self.cfg = cfg
        self.gemini = gemini or GeminiBackend(cfg)
        self.ollama = ollama or OllamaBackend(cfg)

    def rewrite(
        self,
        text: str,
        mode_key: str = "grammar",
        backend_override: Optional[str] = None,
    ) -> RewriteResult:
        if not text or not text.strip():
            raise ValueError("Selected text is empty.")
        if len(text) > self.cfg.max_input_chars:
            raise ValueError(
                f"Selection too long ({len(text)} chars > max {self.cfg.max_input_chars})."
            )

        choice = (backend_override or self.cfg.backend or "hybrid").strip().lower()

        if choice == "gemini":
            return self.gemini.rewrite(text, mode_key)

        if choice == "ollama":
            return self.ollama.rewrite(text, mode_key)

        if choice != "hybrid":
            raise ValueError(f"Unknown backend '{choice}'. Use hybrid, gemini, or ollama.")

        # Hybrid: Gemini primary -> Ollama offline fallback
        fallback_reason: Optional[str] = None
        if self.gemini.is_configured():
            try:
                return self.gemini.rewrite(text, mode_key)
            except BackendError as exc:
                fallback_reason = f"Gemini unavailable ({exc})"
        else:
            fallback_reason = "GEMINI_API_KEY not set"

        result = self.ollama.rewrite(text, mode_key)
        result.fallback_reason = fallback_reason
        return result


def diagnose_backends(cfg: AppConfig) -> Tuple[Dict[str, Any], List[str]]:
    """Run non-destructive health checks on Gemini config and local Ollama."""
    notes: List[str] = []
    gemini = GeminiBackend(cfg)
    ollama = OllamaBackend(cfg)

    gemini_key_set = gemini.is_configured()
    if not gemini_key_set:
        notes.append(
            "GEMINI_API_KEY is not set yet; hybrid mode will fall back to local Ollama. "
            "Add GEMINI_API_KEY to Windows Environment Variables or quill-assist/.env for <1s cloud edits."
        )

    ollama_exe = ollama._find_ollama_exe()
    ollama_running = False
    ollama_models: List[str] = []
    try:
        ollama_models = ollama.list_models(timeout=1.5)
        ollama_running = True
    except Exception:
        ollama_running = False
        if ollama_exe:
            notes.append(
                "Ollama is currently idle (0 MB RAM) and will auto-start on demand when offline fallback is needed."
            )
        else:
            notes.append("Ollama executable not found.")

    status = {
        "backend_mode": cfg.backend,
        "gemini_key_present": gemini_key_set,
        "gemini_model": cfg.gemini_model,
        "ollama_installed": bool(ollama_exe),
        "ollama_running": ollama_running,
        "ollama_models": ollama_models,
        "ollama_preferred_model": cfg.ollama_model,
    }
    return status, notes
