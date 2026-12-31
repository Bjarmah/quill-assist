#Requires AutoHotkey v2.0
#SingleInstance Force
A_MenuMaskKey := "vkE8"
SendMode("Input")

; ============================================================================
; Quill Assist — Zero-Lag Hybrid AI Writing Assistant (AutoHotkey v2)
; ----------------------------------------------------------------------------
; Event-driven global hotkeys (0% idle CPU, ~2 MB RAM, zero UIA/Explorer hooks):
;   Alt + 1 -> Instant Inline Grammar Fix (undoable via Ctrl+Z)
;   Alt + 2 -> Floating Review Popup (Diff + Grammar / Academic)
;   Alt + 3 -> Instant Inline Academic / MPhil Polish (undoable via Ctrl+Z)
; ============================================================================

global gEnabled := true
global gIsBusy := false
global gProjectDir := ResolveProjectDir()
global gPythonW := ResolvePythonExe(true)
global gPython := ResolvePythonExe(false)
global gStartupRegKey := "HKCU\Software\Microsoft\Windows\CurrentVersion\Run"
global gStartupRegVal := "QuillAssist"
global gTempDir := A_Temp "\quill_assist"

DirCreate(gTempDir)
SetupTrayMenu()
ShowToast("Quill Assist ready  |  Alt+1 (Grammar)  ·  Alt+2 (Review)  ·  Alt+3 (MPhil)", 2600)
return

; ============================================================================
; Hotkeys ($ forces keyboard hook so other apps cannot silently block it)
; ============================================================================
#HotIf gEnabled && !gIsBusy
$!1::RunQuill("inline", "grammar")
$!2::RunQuill("popup", "grammar")
$!3::RunQuill("inline", "academic")
#HotIf

; ============================================================================
; Core Workflow
; ============================================================================
RunQuill(uiMode, writingMode) {
    global gIsBusy, gProjectDir, gPythonW, gTempDir

    gIsBusy := true
    savedClip := ""
    hasSavedClip := false

    try {
        activeHwnd := WinGetID("A")

        ; Save current clipboard so user never loses copied images/links
        savedClip := ClipboardAll()
        hasSavedClip := true

        ; Wait briefly for hotkey modifiers (Ctrl/Alt/Shift) to settle before sending Ctrl+C
        KeyWait("Alt", "T0.5")
        KeyWait("Ctrl", "T0.5")
        KeyWait("Shift", "T0.5")

        A_Clipboard := ""
        Send("^c")
        if !ClipWait(0.8) {
            RestoreClipSafe(savedClip, hasSavedClip)
            ShowToast("Quill Assist: Highlight some text first.", 1800)
            return
        }

        selectedText := A_Clipboard
        if (Trim(selectedText) = "") {
            RestoreClipSafe(savedClip, hasSavedClip)
            ShowToast("Quill Assist: Highlighted selection is empty.", 1800)
            return
        }

        ; Write selection to UTF-8 temp file
        inFile := gTempDir "\input.txt"
        outFile := gTempDir "\output.txt"
        metaFile := gTempDir "\meta.json"
        TryDelete(inFile)
        TryDelete(outFile)
        TryDelete(metaFile)
        FileAppend(selectedText, inFile, "UTF-8-RAW")

        if (uiMode = "inline") {
            label := (writingMode = "academic") ? "Polishing (Academic / MPhil)…" : "Fixing grammar…"
            ShowToast("Quill Assist: " label, 0)
        }

        cmd := '"' gPythonW '" -m quill_assist.cli'
            . ' --ui ' uiMode
            . ' --mode ' writingMode
            . ' --in-file "' inFile '"'
            . ' --out-file "' outFile '"'
            . ' --meta-file "' metaFile '"'

        exitCode := RunWait(cmd, gProjectDir, "Hide")
        ToolTip() ; Clear any persistent "Fixing..." toast

        metaText := FileExist(metaFile) ? FileRead(metaFile, "UTF-8") : ""

        if (exitCode = 3) {
            ; Already clean — restore original clipboard and notify
            RestoreClipSafe(savedClip, hasSavedClip)
            ShowToast("Quill Assist: Already clean ✓  " FormatMetaBrief(metaText), 2000)
            return
        }

        if (exitCode = 0 && FileExist(outFile)) {
            revised := FileRead(outFile, "UTF-8")
            ; Reactivate original target window before pasting
            if WinExist("ahk_id " activeHwnd) {
                WinActivate("ahk_id " activeHwnd)
                WinWaitActive("ahk_id " activeHwnd, , 1.0)
                Sleep(45)
            }
            A_Clipboard := revised
            Sleep(40)
            Send("^v")
            Sleep(140)
            RestoreClipSafe(savedClip, hasSavedClip)
            ShowToast("Quill Assist: Updated ✓  " FormatMetaBrief(metaText), 2200)
            return
        }

        if (exitCode = 2 && FileExist(outFile)) {
            ; User clicked "Copy Only" — intentionally keep revised text on clipboard
            revised := FileRead(outFile, "UTF-8")
            A_Clipboard := revised
            ShowToast("Quill Assist: Copied to clipboard ✓", 2000)
            return
        }

        ; Cancelled or error
        RestoreClipSafe(savedClip, hasSavedClip)
        if !InStr(metaText, '"cancelled": true') {
            err := ExtractJsonField(metaText, "error")
            if (err != "")
                ShowToast("Quill Assist error: " err, 3500)
        }
    } catch as e {
        ToolTip()
        RestoreClipSafe(savedClip, hasSavedClip)
        ShowToast("Quill Assist error: " e.Message, 3500)
    } finally {
        gIsBusy := false
    }
}

; ============================================================================
; Tray Menu & Helpers
; ============================================================================
SetupTrayMenu() {
    A_IconTip := "Quill Assist (Alt+1 Grammar / Alt+2 Review / Alt+3 MPhil)"
    tray := A_TrayMenu
    tray.Delete()

    tray.Add("Enabled (Alt+1 / Alt+2 / Alt+3)", ToggleEnabled)
    tray.Check("Enabled (Alt+1 / Alt+2 / Alt+3)")
    tray.Add()

    backendMenu := Menu()
    backendMenu.Add("Hybrid (Gemini + Ollama fallback)", (*) => SetBackend("hybrid"))
    backendMenu.Add("Gemini API only", (*) => SetBackend("gemini"))
    backendMenu.Add("Local Ollama only", (*) => SetBackend("ollama"))
    tray.Add("AI Engine", backendMenu)

    tray.Add("Run Health Check (Doctor)", (*) => RunDoctor())
    tray.Add("Open config.json", (*) => Run('notepad.exe "' gProjectDir '\config.json"'))
    tray.Add("Open .env (Gemini API Key)", (*) => OpenEnvFile())
    tray.Add()
    tray.Add("Start with Windows", ToggleStartup)
    if IsStartupEnabled()
        tray.Check("Start with Windows")
    tray.Add()
    tray.Add("Reload", (*) => Reload())
    tray.Add("Exit", (*) => ExitApp())
}

ToggleEnabled(itemName, *) {
    global gEnabled
    gEnabled := !gEnabled
    if gEnabled {
        A_TrayMenu.Check(itemName)
        ShowToast("Quill Assist enabled", 1500)
    } else {
        A_TrayMenu.Uncheck(itemName)
        ShowToast("Quill Assist paused", 1500)
    }
}

SetBackend(choice) {
    global gPythonW, gProjectDir
    RunWait('"' gPythonW '" -m quill_assist.cli --set-backend ' choice, gProjectDir, "Hide")
    ShowToast("Quill Assist engine set to: " choice, 2000)
}

RunDoctor() {
    global gPython, gProjectDir
    psCmd := "& '" gPython "' -m quill_assist.cli --doctor"
    Run('powershell.exe -NoExit -Command "' psCmd '"', gProjectDir)
}

OpenEnvFile() {
    global gProjectDir
    envPath := gProjectDir "\.env"
    if !FileExist(envPath) {
        FileAppend("# Paste your Google AI Studio key below (get one free at https://aistudio.google.com/apikey)`nGEMINI_API_KEY=`n", envPath, "UTF-8-RAW")
    }
    Run('notepad.exe "' envPath '"')
}

IsStartupEnabled() {
    global gStartupRegKey, gStartupRegVal
    try {
        val := RegRead(gStartupRegKey, gStartupRegVal)
        return val != ""
    } catch {
        return false
    }
}

ToggleStartup(itemName, *) {
    global gStartupRegKey, gStartupRegVal
    if IsStartupEnabled() {
        try RegDelete(gStartupRegKey, gStartupRegVal)
        A_TrayMenu.Uncheck(itemName)
        ShowToast("Removed Quill Assist from Windows startup", 1800)
    } else {
        cmd := '"' A_AhkPath '" "' A_ScriptFullPath '"'
        RegWrite(cmd, "REG_SZ", gStartupRegKey, gStartupRegVal)
        A_TrayMenu.Check(itemName)
        ShowToast("Added Quill Assist to Windows startup", 1800)
    }
}

ResolveProjectDir() {
    SplitPath(A_ScriptDir, , &parentDir)
    return parentDir
}

ResolvePythonExe(windowless := true) {
    exeName := windowless ? "pythonw.exe" : "python.exe"
    candidates := [
        EnvGet("LOCALAPPDATA") "\Programs\Python\Python312\" exeName,
        EnvGet("LOCALAPPDATA") "\Programs\Python\Python311\" exeName,
        EnvGet("LOCALAPPDATA") "\Programs\Python\Python313\" exeName
    ]
    for path in candidates {
        if FileExist(path)
            return path
    }
    return exeName
}

RestoreClipSafe(savedClip, hasSavedClip) {
    if hasSavedClip {
        try A_Clipboard := savedClip
    }
}

TryDelete(path) {
    if FileExist(path) {
        try FileDelete(path)
    }
}

ExtractJsonField(jsonText, field) {
    if RegExMatch(jsonText, '"' field '"\s*:\s*"([^"]*)"', &m)
        return m[1]
    if RegExMatch(jsonText, '"' field '"\s*:\s*([0-9.]+)', &m)
        return m[1]
    return ""
}

FormatMetaBrief(metaText) {
    if (metaText = "")
        return ""
    backend := ExtractJsonField(metaText, "backend")
    ms := ExtractJsonField(metaText, "latency_ms")
    if (backend = "")
        return ""
    if (ms != "") {
        sec := Format("{:.1f}s", Number(ms) / 1000.0)
        return "(" backend " · " sec ")"
    }
    return "(" backend ")"
}

ShowToast(msg, durationMs := 2000) {
    ToolTip(msg)
    if (durationMs > 0)
        SetTimer(() => ToolTip(), -durationMs)
}
