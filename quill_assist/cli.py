"""CLI entrypoint for Quill Assist (called by AutoHotkey v2 or directly in terminal)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional

from .backends import BackendError, HybridRouter, diagnose_backends
from .config import DEFAULT_CONFIG_PATH, load_config, save_config
from .gui import show_review_popup
from .prompts import MODES

# Exit code contract with AutoHotkey v2:
#   0 = Success, revised text written to --out-file (replace text in active app)
#   2 = Success, revised text written to --out-file (copy to clipboard only)
#   3 = Success, text was already clean / unchanged (skip paste)
#   1 = Cancelled or error (message written to --meta-file / stderr)


def _write_meta(meta_path: Optional[Path], payload: dict) -> None:
    if not meta_path:
        return
    try:
        meta_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except OSError:
        pass


def _read_input_text(in_file: Optional[Path], text_arg: Optional[str]) -> str:
    if text_arg is not None:
        return text_arg
    if in_file is not None:
        return in_file.read_text(encoding="utf-8-sig")
    if not sys.stdin.isatty():
        return sys.stdin.read()
    raise ValueError("No input text provided (use --in-file, --text, or stdin).")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="quill-assist",
        description="Lightweight hybrid AI grammar & academic writing assistant.",
    )
    parser.add_argument("--mode", choices=sorted(MODES.keys()), default="grammar")
    parser.add_argument("--ui", choices=("inline", "popup"), default="inline")
    parser.add_argument("--backend", choices=("hybrid", "gemini", "ollama"), default=None)
    parser.add_argument("--in-file", type=Path, default=None)
    parser.add_argument("--out-file", type=Path, default=None)
    parser.add_argument("--meta-file", type=Path, default=None)
    parser.add_argument("--text", type=str, default=None)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--set-backend", choices=("hybrid", "gemini", "ollama"), default=None)
    parser.add_argument("--doctor", action="store_true", help="Check backend health & config.")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)

    if args.set_backend:
        cfg.backend = args.set_backend
        save_config(cfg, args.config)
        print(f"Default backend saved as: {cfg.backend}")
        return 0

    if args.doctor:
        status, notes = diagnose_backends(cfg)
        print(json.dumps(status, indent=2))
        if notes:
            print("\nNotes:")
            for n in notes:
                print(f"- {n}")
        return 0

    try:
        original = _read_input_text(args.in_file, args.text)
    except Exception as exc:
        _write_meta(args.meta_file, {"ok": False, "error": str(exc)})
        print(f"Error reading input: {exc}", file=sys.stderr)
        return 1

    if not original.strip():
        _write_meta(args.meta_file, {"ok": False, "error": "Selection is empty."})
        return 1

    if args.ui == "popup":
        try:
            outcome = show_review_popup(
                original_text=original,
                cfg=cfg,
                initial_mode=args.mode,
                initial_backend=args.backend,
            )
        except Exception as exc:
            _write_meta(args.meta_file, {"ok": False, "error": f"Popup UI error: {exc}"})
            print(f"Popup UI error: {exc}", file=sys.stderr)
            return 1
        if outcome.action == "cancel":
            _write_meta(args.meta_file, {"ok": False, "cancelled": True})
            return 1
        if args.out_file:
            args.out_file.write_text(outcome.text, encoding="utf-8")
        else:
            print(outcome.text)
        meta = {"ok": True, "action": outcome.action}
        if outcome.result:
            meta.update(
                {
                    "backend": outcome.result.backend,
                    "model": outcome.result.model,
                    "latency_ms": outcome.result.latency_ms,
                    "mode": outcome.result.mode,
                    "fallback_reason": outcome.result.fallback_reason,
                }
            )
        _write_meta(args.meta_file, meta)
        return 0 if outcome.action == "replace" else 2

    # Headless inline mode
    router = HybridRouter(cfg)
    try:
        res = router.rewrite(original, mode_key=args.mode, backend_override=args.backend)
    except (BackendError, ValueError, Exception) as exc:
        _write_meta(args.meta_file, {"ok": False, "error": str(exc)})
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    _write_meta(
        args.meta_file,
        {
            "ok": True,
            "changed": res.changed,
            "backend": res.backend,
            "model": res.model,
            "latency_ms": res.latency_ms,
            "mode": res.mode,
            "fallback_reason": res.fallback_reason,
        },
    )

    if not res.changed:
        return 3

    if args.out_file:
        args.out_file.write_text(res.revised, encoding="utf-8")
    else:
        print(res.revised)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
