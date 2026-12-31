# Quill Assist

Lightweight, hotkey-triggered hybrid AI grammar & academic writing assistant for Windows—built to replace Grammarly Desktop with **~2 MB idle RAM, 0% idle CPU, and zero Windows UI Automation or Explorer hooks**.

## Hotkeys
* **`Alt + 1`** — **Instant Inline Fix** (Fix Grammar & Spelling directly in-place; undoable via `Ctrl + Z`; preserves your previous clipboard).
* **`Alt + 2`** — **Floating Review Popup** (color-coded word-level diff, switch between **Fix Grammar** and **Academic / MPhil Polish**, editable output, and **Accept & Replace** / **Copy Only**).
* **`Alt + 3`** — **Instant Inline Academic / MPhil Polish** (tight, natural scholarly prose directly in-place; undoable via `Ctrl + Z`).

## Hybrid Architecture
1. **AutoHotkey v2 (`ahk/quill_assist.ahk`)**: Always-on tray listener (~2 MB RAM, 0% CPU idle). Never polls text boxes or injects into `explorer.exe`.
2. **Pure-stdlib Python 3.12 (`quill_assist/`)**: Runs on demand only when you press a hotkey (0 MB idle RAM, zero third-party pip packages).
3. **Hybrid Router (`backends.py`)**:
   * **Primary:** Google **Gemini 3.5 Flash-Lite** REST API (sub-second response, 0 MB local RAM).
   * **Offline Fallback:** Local **Ollama** (`qwen3.5:4b` with `think=false` for fast CPU edits; auto-starts `ollama serve` on demand if not already running).

## Setup (Gemini API Key — Optional)
Right-click the **Quill Assist** tray icon → **Open .env (Gemini API Key)** and paste your key:
```env
GEMINI_API_KEY=your_key_here
```
Without an API key (or when offline), Quill Assist automatically falls back to local Ollama (`qwen3.5:4b`).

## CLI & Tests
```powershell
# Health check
python -m quill_assist.cli --doctor

# Run unit tests
python -m unittest discover -s tests -v

# Quick CLI test
python -m quill_assist.cli --mode academic --text "this paper basically delves into a bunch of stuff about vision models."
```
