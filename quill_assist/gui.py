"""Dark-mode floating diff review popup for Quill Assist (pure stdlib tkinter)."""

from __future__ import annotations

import ctypes
import threading
import tkinter as tk
from dataclasses import dataclass
from typing import Optional

from .backends import BackendError, HybridRouter, RewriteResult
from .config import AppConfig
from .diff_utils import compute_word_diff, summarize_changes
from .prompts import MODES

# Palette (clean slate dark theme)
BG_MAIN = "#12141A"
BG_PANEL = "#1B1F2A"
BG_INPUT = "#151821"
BG_BTN = "#262C3B"
BG_BTN_HOVER = "#323A4E"
BG_ACCENT = "#3B82F6"
BG_ACCENT_HOVER = "#2563EB"
BG_ACTIVE_PILL = "#2B59C3"
FG_TEXT = "#E8ECF4"
FG_MUTED = "#94A3B8"
FG_SUCCESS = "#4ADE80"
FG_WARN = "#FBBF24"
FG_ERR = "#F87171"
DEL_BG = "#4C1D24"
DEL_FG = "#FCA5A5"
INS_BG = "#143D2B"
INS_FG = "#86EFAC"
BORDER = "#2B3245"


@dataclass
class PopupOutcome:
    action: str  # "replace" | "copy" | "cancel"
    text: str = ""
    result: Optional[RewriteResult] = None


def _enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def show_review_popup(
    original_text: str,
    cfg: AppConfig,
    initial_mode: str = "grammar",
    initial_backend: Optional[str] = None,
) -> PopupOutcome:
    """Display the floating review popup and return the user's decision."""
    _enable_dpi_awareness()

    router = HybridRouter(cfg)
    outcome = PopupOutcome(action="cancel")
    state = {
        "mode": initial_mode if initial_mode in MODES else "grammar",
        "backend": (initial_backend or cfg.backend or "hybrid").lower(),
        "request_id": 0,
        "result": None,
        "busy": False,
    }

    root = tk.Tk()
    root.title("Quill Assist — Review Edit")
    root.configure(bg=BG_MAIN)
    root.attributes("-topmost", True)
    root.minsize(640, 480)

    # Size and center cleanly on screen
    win_w, win_h = 780, 560
    screen_w = root.winfo_screenwidth()
    screen_h = root.winfo_screenheight()
    pos_x = max(20, (screen_w - win_w) // 2)
    pos_y = max(20, (screen_h - win_h) // 2 - 30)
    root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")

    font_ui = ("Segoe UI", 10)
    font_ui_bold = ("Segoe UI", 10, "bold")
    font_small = ("Segoe UI", 9)
    font_text = ("Segoe UI", 11)

    # --- Top Bar: Mode Pills + Backend Selector ---
    top_bar = tk.Frame(root, bg=BG_MAIN, padx=14, pady=10)
    top_bar.pack(fill=tk.X)

    mode_frame = tk.Frame(top_bar, bg=BG_MAIN)
    mode_frame.pack(side=tk.LEFT)

    mode_buttons: dict[str, tk.Button] = {}

    def _style_mode_buttons() -> None:
        for k, btn in mode_buttons.items():
            if k == state["mode"]:
                btn.configure(bg=BG_ACTIVE_PILL, fg="#FFFFFF", activebackground=BG_ACCENT)
            else:
                btn.configure(bg=BG_BTN, fg=FG_MUTED, activebackground=BG_BTN_HOVER)

    def _select_mode(mode_key: str) -> None:
        if state["mode"] == mode_key and state["result"] is not None:
            return
        state["mode"] = mode_key
        _style_mode_buttons()
        _run_rewrite()

    for m_key, m_obj in MODES.items():
        b = tk.Button(
            mode_frame,
            text=m_obj.label,
            font=font_ui_bold,
            relief=tk.FLAT,
            bd=0,
            padx=12,
            pady=6,
            cursor="hand2",
            command=lambda k=m_key: _select_mode(k),
        )
        b.pack(side=tk.LEFT, padx=(0, 8))
        mode_buttons[m_key] = b

    backend_frame = tk.Frame(top_bar, bg=BG_MAIN)
    backend_frame.pack(side=tk.RIGHT)
    tk.Label(backend_frame, text="Engine:", bg=BG_MAIN, fg=FG_MUTED, font=font_small).pack(
        side=tk.LEFT, padx=(0, 6)
    )

    backend_var = tk.StringVar(value=state["backend"])
    backend_menu = tk.OptionMenu(
        backend_frame,
        backend_var,
        "hybrid",
        "gemini",
        "ollama",
        command=lambda val: _on_backend_change(val),
    )
    backend_menu.configure(
        bg=BG_BTN,
        fg=FG_TEXT,
        activebackground=BG_BTN_HOVER,
        activeforeground="#FFFFFF",
        relief=tk.FLAT,
        highlightthickness=0,
        font=font_small,
        padx=8,
        pady=3,
    )
    backend_menu["menu"].configure(bg=BG_PANEL, fg=FG_TEXT, font=font_small)
    backend_menu.pack(side=tk.LEFT)

    # --- Status Banner ---
    status_var = tk.StringVar(value="Starting…")
    status_label = tk.Label(
        root,
        textvariable=status_var,
        bg=BG_PANEL,
        fg=FG_MUTED,
        font=font_small,
        anchor="w",
        padx=14,
        pady=6,
    )
    status_label.pack(fill=tk.X, padx=14, pady=(0, 10))

    # --- Main Content Panes (Diff on top, Editable Revised Text below) ---
    content = tk.Frame(root, bg=BG_MAIN, padx=14)
    content.pack(fill=tk.BOTH, expand=True)

    diff_hdr = tk.Label(
        content,
        text="Changes (red = removed, green = added)",
        bg=BG_MAIN,
        fg=FG_MUTED,
        font=font_small,
        anchor="w",
    )
    diff_hdr.pack(fill=tk.X, pady=(0, 4))

    diff_wrap = tk.Frame(content, bg=BORDER, bd=1)
    diff_wrap.pack(fill=tk.BOTH, expand=True, pady=(0, 10))
    diff_text = tk.Text(
        diff_wrap,
        wrap=tk.WORD,
        bg=BG_INPUT,
        fg=FG_TEXT,
        font=font_text,
        relief=tk.FLAT,
        padx=10,
        pady=8,
        height=8,
        state=tk.DISABLED,
        cursor="arrow",
    )
    diff_scroll = tk.Scrollbar(diff_wrap, command=diff_text.yview)
    diff_text.configure(yscrollcommand=diff_scroll.set)
    diff_scroll.pack(side=tk.RIGHT, fill=tk.Y)
    diff_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    diff_text.tag_configure("delete", background=DEL_BG, foreground=DEL_FG, overstrike=True)
    diff_text.tag_configure("insert", background=INS_BG, foreground=INS_FG)
    diff_text.tag_configure("equal", foreground=FG_TEXT)

    edit_hdr = tk.Label(
        content,
        text="Revised text (editable before accepting)",
        bg=BG_MAIN,
        fg=FG_MUTED,
        font=font_small,
        anchor="w",
    )
    edit_hdr.pack(fill=tk.X, pady=(0, 4))

    edit_wrap = tk.Frame(content, bg=BORDER, bd=1)
    edit_wrap.pack(fill=tk.BOTH, expand=True)
    edit_text = tk.Text(
        edit_wrap,
        wrap=tk.WORD,
        bg=BG_INPUT,
        fg=FG_TEXT,
        insertbackground="#FFFFFF",
        selectbackground=BG_ACTIVE_PILL,
        font=font_text,
        relief=tk.FLAT,
        padx=10,
        pady=8,
        height=7,
    )
    edit_scroll = tk.Scrollbar(edit_wrap, command=edit_text.yview)
    edit_text.configure(yscrollcommand=edit_scroll.set)
    edit_scroll.pack(side=tk.RIGHT, fill=tk.Y)
    edit_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    # --- Action Bar ---
    footer = tk.Frame(root, bg=BG_MAIN, padx=14, pady=12)
    footer.pack(fill=tk.X)

    hint_label = tk.Label(
        footer,
        text="Ctrl+Enter: Accept & Replace   ·   Esc: Cancel",
        bg=BG_MAIN,
        fg=FG_MUTED,
        font=font_small,
    )
    hint_label.pack(side=tk.LEFT)

    btn_row = tk.Frame(footer, bg=BG_MAIN)
    btn_row.pack(side=tk.RIGHT)

    def _finish(action: str) -> None:
        final_txt = edit_text.get("1.0", "end-1c")
        outcome.action = action
        outcome.text = final_txt
        outcome.result = state["result"]
        root.destroy()

    cancel_btn = tk.Button(
        btn_row,
        text="Cancel (Esc)",
        bg=BG_BTN,
        fg=FG_TEXT,
        activebackground=BG_BTN_HOVER,
        activeforeground="#FFFFFF",
        relief=tk.FLAT,
        font=font_ui,
        padx=12,
        pady=6,
        cursor="hand2",
        command=lambda: _finish("cancel"),
    )
    cancel_btn.pack(side=tk.LEFT, padx=(0, 8))

    retry_btn = tk.Button(
        btn_row,
        text="Retry",
        bg=BG_BTN,
        fg=FG_TEXT,
        activebackground=BG_BTN_HOVER,
        activeforeground="#FFFFFF",
        relief=tk.FLAT,
        font=font_ui,
        padx=12,
        pady=6,
        cursor="hand2",
        command=lambda: _run_rewrite(),
    )
    retry_btn.pack(side=tk.LEFT, padx=(0, 8))

    copy_btn = tk.Button(
        btn_row,
        text="Copy Only",
        bg=BG_BTN,
        fg=FG_TEXT,
        activebackground=BG_BTN_HOVER,
        activeforeground="#FFFFFF",
        relief=tk.FLAT,
        font=font_ui,
        padx=12,
        pady=6,
        cursor="hand2",
        state=tk.DISABLED,
        command=lambda: _finish("copy"),
    )
    copy_btn.pack(side=tk.LEFT, padx=(0, 8))

    accept_btn = tk.Button(
        btn_row,
        text="Accept & Replace",
        bg=BG_ACCENT,
        fg="#FFFFFF",
        activebackground=BG_ACCENT_HOVER,
        activeforeground="#FFFFFF",
        relief=tk.FLAT,
        font=font_ui_bold,
        padx=14,
        pady=6,
        cursor="hand2",
        state=tk.DISABLED,
        command=lambda: _finish("replace"),
    )
    accept_btn.pack(side=tk.LEFT)

    def _set_diff_text(revised: str) -> None:
        spans = compute_word_diff(original_text, revised)
        diff_text.configure(state=tk.NORMAL)
        diff_text.delete("1.0", tk.END)
        for sp in spans:
            diff_text.insert(tk.END, sp.text, sp.tag)
        diff_text.configure(state=tk.DISABLED)
        return

    def _on_backend_change(val: str) -> None:
        state["backend"] = val
        _run_rewrite()

    def _on_success(req_id: int, res: RewriteResult) -> None:
        if req_id != state["request_id"]:
            return
        state["busy"] = False
        state["result"] = res
        _set_diff_text(res.revised)
        edit_text.delete("1.0", tk.END)
        edit_text.insert("1.0", res.revised)
        accept_btn.configure(state=tk.NORMAL)
        copy_btn.configure(state=tk.NORMAL)

        spans = compute_word_diff(original_text, res.revised)
        d_cnt, i_cnt = summarize_changes(spans)
        sec = res.latency_ms / 1000.0
        engine_label = f"{res.backend.capitalize()} ({res.model}) · {sec:.2f}s"
        if not res.changed:
            msg = f"No changes needed  |  {engine_label}"
            status_label.configure(fg=FG_SUCCESS)
        else:
            msg = f"-{d_cnt} / +{i_cnt} words changed  |  {engine_label}"
            status_label.configure(fg=FG_SUCCESS)
        if res.fallback_reason:
            msg += f"  |  Fallback: {res.fallback_reason}"
            status_label.configure(fg=FG_WARN)
        status_var.set(msg)

    def _on_error(req_id: int, err_msg: str) -> None:
        if req_id != state["request_id"]:
            return
        state["busy"] = False
        status_label.configure(fg=FG_ERR)
        status_var.set(f"Error: {err_msg}")
        # Keep original text editable so user isn't stranded
        if not edit_text.get("1.0", "end-1c"):
            edit_text.insert("1.0", original_text)
        accept_btn.configure(state=tk.NORMAL)
        copy_btn.configure(state=tk.NORMAL)

    def _run_rewrite() -> None:
        state["request_id"] += 1
        req_id = state["request_id"]
        state["busy"] = True
        mode_key = state["mode"]
        backend_choice = state["backend"]
        accept_btn.configure(state=tk.DISABLED)
        copy_btn.configure(state=tk.DISABLED)
        status_label.configure(fg=FG_MUTED)
        status_var.set(f"Running {MODES[mode_key].label} via {backend_choice}…")

        def worker() -> None:
            try:
                res = router.rewrite(
                    original_text,
                    mode_key=mode_key,
                    backend_override=backend_choice,
                )
                root.after(0, lambda: _on_success(req_id, res))
            except (BackendError, ValueError, Exception) as exc:
                msg = str(exc)
                root.after(0, lambda: _on_error(req_id, msg))

        threading.Thread(target=worker, daemon=True).start()

    # Live-update diff if user tweaks text inside the editable box
    def _on_edit_key(_event: tk.Event) -> None:
        if not state["busy"]:
            _set_diff_text(edit_text.get("1.0", "end-1c"))

    edit_text.bind("<KeyRelease>", _on_edit_key)
    root.bind("<Escape>", lambda _e: _finish("cancel"))
    root.bind("<Control-Return>", lambda _e: _finish("replace") if accept_btn["state"] == tk.NORMAL else None)
    root.protocol("WM_DELETE_WINDOW", lambda: _finish("cancel"))

    _style_mode_buttons()
    # Show original text in diff pane immediately while request runs
    _set_diff_text(original_text)
    _run_rewrite()

    root.after(50, lambda: (root.lift(), root.focus_force()))
    root.mainloop()
    return outcome
