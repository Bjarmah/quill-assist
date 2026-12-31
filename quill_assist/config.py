"""Configuration loading and persistence for Quill Assist."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"


@dataclass
class AppConfig:
    """Runtime settings for Quill Assist."""

    backend: str = "hybrid"  # "hybrid" | "gemini" | "ollama"
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_timeout_sec: float = 12.0
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3.5:4b"
    ollama_fallback_model: str = "qwen3.5:0.8b"
    ollama_timeout_sec: float = 45.0
    auto_start_ollama: bool = True
    temperature: float = 0.1
    max_input_chars: int = 12000


def _read_dotenv_key(env_path: Path, key_name: str) -> Optional[str]:
    """Read a key from a local .env file without external dependencies."""
    if not env_path.exists():
        return None
    try:
        for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key_name:
                val = v.strip().strip('"').strip("'")
                if val:
                    return val
    except OSError:
        return None
    return None


def resolve_gemini_api_key(env_path: Path = DEFAULT_ENV_PATH) -> Optional[str]:
    """Resolve GEMINI_API_KEY (or GOOGLE_API_KEY) from env vars or local .env."""
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = os.environ.get(name, "").strip()
        if val:
            return val
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = _read_dotenv_key(env_path, name)
        if val:
            return val
    return None


def load_config(config_path: Path = DEFAULT_CONFIG_PATH) -> AppConfig:
    """Load config.json, merging safely with defaults."""
    cfg = AppConfig()
    if not config_path.exists():
        return cfg
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            valid_fields = set(asdict(cfg).keys())
            for k, v in data.items():
                if k in valid_fields:
                    setattr(cfg, k, v)
    except (OSError, json.JSONDecodeError):
        return cfg
    return cfg


def save_config(cfg: AppConfig, config_path: Path = DEFAULT_CONFIG_PATH) -> None:
    """Persist configuration to config.json."""
    config_path.write_text(
        json.dumps(asdict(cfg), indent=2) + "\n",
        encoding="utf-8",
    )
