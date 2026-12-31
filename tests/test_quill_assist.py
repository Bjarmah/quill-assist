"""Unit tests for Quill Assist (prompts, diffing, hybrid routing, config, CLI)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from quill_assist.backends import BackendError, HybridRouter, RewriteResult
from quill_assist.cli import main as cli_main
from quill_assist.config import AppConfig, load_config, resolve_gemini_api_key, save_config
from quill_assist.diff_utils import compute_word_diff, summarize_changes
from quill_assist.prompts import get_mode, sanitize_model_output


class _FakeBackend:
    def __init__(self, name: str, configured: bool = True, reply: str = "", error: str = "") -> None:
        self.name = name
        self._configured = configured
        self._reply = reply
        self._error = error
        self.calls = 0

    def is_configured(self) -> bool:
        return self._configured

    def rewrite(self, text: str, mode_key: str) -> RewriteResult:
        self.calls += 1
        if self._error:
            raise BackendError(self._error)
        revised = self._reply if self._reply != "" else text
        return RewriteResult(
            original=text,
            revised=revised,
            changed=(revised != text),
            mode=mode_key,
            backend=self.name,
            model=f"fake-{self.name}",
            latency_ms=42,
        )


class TestPromptsAndSanitization(unittest.TestCase):
    def test_strips_think_tags_and_preamble(self) -> None:
        raw = "<think>checking grammar</think>\nHere is the corrected text:\n\nShe goes to school."
        out = sanitize_model_output(raw, "She go to school.")
        self.assertEqual(out, "She goes to school.")

    def test_strips_accidental_code_fence_and_quotes(self) -> None:
        raw = '```\n"This is fixed."\n```'
        out = sanitize_model_output(raw, "This are fixed.")
        self.assertEqual(out, "This is fixed.")

    def test_preserves_leading_and_trailing_whitespace(self) -> None:
        out = sanitize_model_output("Fixed sentence.", "  Broken sentence.\n")
        self.assertEqual(out, "  Fixed sentence.\n")

    def test_preserves_intentional_quotes(self) -> None:
        out = sanitize_model_output('"Exact quote."', '"Exakt quote."')
        self.assertEqual(out, '"Exact quote."')

    def test_unknown_mode_raises(self) -> None:
        with self.assertRaises(ValueError):
            get_mode("pirate")


class TestDiffUtils(unittest.TestCase):
    def test_word_diff_detects_replacement(self) -> None:
        spans = compute_word_diff("He go to school.", "He goes to school.")
        deleted, inserted = summarize_changes(spans)
        self.assertEqual((deleted, inserted), (1, 1))
        tags = [s.tag for s in spans]
        self.assertIn("delete", tags)
        self.assertIn("insert", tags)

    def test_word_diff_unchanged(self) -> None:
        spans = compute_word_diff("Already clean.", "Already clean.")
        self.assertEqual(summarize_changes(spans), (0, 0))


class TestHybridRouter(unittest.TestCase):
    def test_hybrid_uses_gemini_when_configured(self) -> None:
        cfg = AppConfig(backend="hybrid")
        gem = _FakeBackend("gemini", configured=True, reply="Fixed via Gemini.")
        oll = _FakeBackend("ollama", reply="Fixed via Ollama.")
        res = HybridRouter(cfg, gemini=gem, ollama=oll).rewrite("Fix me.", "grammar")
        self.assertEqual(res.backend, "gemini")
        self.assertEqual(res.revised, "Fixed via Gemini.")
        self.assertIsNone(res.fallback_reason)
        self.assertEqual(gem.calls, 1)
        self.assertEqual(oll.calls, 0)

    def test_hybrid_falls_back_to_ollama_on_gemini_failure(self) -> None:
        cfg = AppConfig(backend="hybrid")
        gem = _FakeBackend("gemini", configured=True, error="HTTP 429: quota exceeded")
        oll = _FakeBackend("ollama", reply="Fixed offline.")
        res = HybridRouter(cfg, gemini=gem, ollama=oll).rewrite("Fix me.", "grammar")
        self.assertEqual(res.backend, "ollama")
        self.assertEqual(res.revised, "Fixed offline.")
        self.assertIn("429", res.fallback_reason or "")
        self.assertEqual(gem.calls, 1)
        self.assertEqual(oll.calls, 1)

    def test_hybrid_falls_back_when_key_missing(self) -> None:
        cfg = AppConfig(backend="hybrid")
        gem = _FakeBackend("gemini", configured=False)
        oll = _FakeBackend("ollama", reply="Local edit.")
        res = HybridRouter(cfg, gemini=gem, ollama=oll).rewrite("Fix me.", "academic")
        self.assertEqual(res.backend, "ollama")
        self.assertEqual(res.fallback_reason, "GEMINI_API_KEY not set")
        self.assertEqual(gem.calls, 0)

    def test_rejects_empty_and_oversized_input(self) -> None:
        cfg = AppConfig(max_input_chars=20)
        router = HybridRouter(cfg, gemini=_FakeBackend("gemini"), ollama=_FakeBackend("ollama"))
        with self.assertRaises(ValueError):
            router.rewrite("   ")
        with self.assertRaises(ValueError):
            router.rewrite("x" * 25)


class TestConfigAndCli(unittest.TestCase):
    def test_config_roundtrip_and_dotenv_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            env_path = Path(td) / ".env"
            save_config(AppConfig(backend="ollama", ollama_model="qwen3.5:0.8b"), cfg_path)
            loaded = load_config(cfg_path)
            self.assertEqual(loaded.backend, "ollama")
            self.assertEqual(loaded.ollama_model, "qwen3.5:0.8b")

            env_path.write_text("# comment\nGEMINI_API_KEY='test-key-123'\n", encoding="utf-8")
            with patch.dict("os.environ", {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}, clear=False):
                self.assertEqual(resolve_gemini_api_key(env_path), "test-key-123")

    def test_cli_exit_codes_changed_and_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            in_f = Path(td) / "in.txt"
            out_f = Path(td) / "out.txt"
            meta_f = Path(td) / "meta.json"
            in_f.write_text("She go home.", encoding="utf-8")

            fake_res = RewriteResult(
                original="She go home.",
                revised="She goes home.",
                changed=True,
                mode="grammar",
                backend="gemini",
                model="gemini-2.5-flash",
                latency_ms=320,
            )
            with patch("quill_assist.cli.HybridRouter.rewrite", return_value=fake_res):
                rc = cli_main(
                    ["--ui", "inline", "--in-file", str(in_f), "--out-file", str(out_f), "--meta-file", str(meta_f)]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(out_f.read_text(encoding="utf-8"), "She goes home.")
            meta = json.loads(meta_f.read_text(encoding="utf-8"))
            self.assertEqual(meta["backend"], "gemini")

            unchanged_res = RewriteResult(
                original="She goes home.",
                revised="She goes home.",
                changed=False,
                mode="grammar",
                backend="gemini",
                model="gemini-2.5-flash",
                latency_ms=250,
            )
            with patch("quill_assist.cli.HybridRouter.rewrite", return_value=unchanged_res):
                rc2 = cli_main(
                    ["--ui", "inline", "--in-file", str(in_f), "--out-file", str(out_f), "--meta-file", str(meta_f)]
                )
            self.assertEqual(rc2, 3)


if __name__ == "__main__":
    unittest.main()
