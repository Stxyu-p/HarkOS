"""Desktop input / UI Automation internals for hark tools.

Extracted mechanically from ``hark_tools.py`` (_UI_TREE_PS .. desktop_context,
lines 750-1081, plus the persistent UIA worker state, lines 1205-1220,
at rev ef0c193) — pure code motion, with the deliberate seam change
required for the facade contract: the window-title / clipboard / UI-tree
readers, the PowerShell bridge, the UIA worker provider, and the secret
clipboard regex are passed in by ``hark_tools`` wrappers at call time
(``active_window_title_fn``, ``uia_fn``, ``ps_file_fn``,
``active_window_fn``, ``read_clipboard_fn``, ``get_active_ui_tree_fn``,
``secret_clip_re``), so tests patching ``hark_tools._ps_file`` /
``_uia`` / ``_get_active_window_title`` / ``_get_active_ui_tree`` /
``active_window`` / ``read_clipboard`` / ``_SECRET_CLIP_RE`` still reach
the real consumers. ``_UIA_WORKER`` / ``_UIA_LOCK`` here are the single
shared instances behind the facade ``_uia()`` so the worker stays one
per process, and ``_UI_TREE_PS`` / ``_CLICK_PS`` / ``_SCROLL_PS`` are
likewise re-exported identically (tests assert ``script is tools._CLICK_PS``).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional


_UIA_WORKER: Any = None
_UIA_LOCK = threading.Lock()


def _uia() -> Any:
    """One persistent UI Automation worker per process; None where it cannot run."""
    global _UIA_WORKER
    if os.name != "nt":
        return None
    if _UIA_WORKER is None:
        with _UIA_LOCK:
            if _UIA_WORKER is None:
                from hark.tools.desktop import _UiaWorker

                _UIA_WORKER = _UiaWorker()
    return _UIA_WORKER


def _get_active_window_title_fallback() -> str:
    from hark.tools.desktop_local import _get_active_window_title
    return _get_active_window_title()


def _active_window_fallback(args: dict[str, Any]) -> dict[str, Any]:
    from hark.tools.desktop_local import active_window
    return active_window(args)


def _read_clipboard_fallback(args: dict[str, Any]) -> dict[str, Any]:
    from hark.tools.desktop_local import read_clipboard
    return read_clipboard(args)


def _secret_clip_re_fallback():
    from hark.tools.desktop_local import _SECRET_CLIP_RE
    return _SECRET_CLIP_RE


_UI_TREE_PS = r"""
param([string]$ArgFile)
$cfg = Get-Content -Raw -Encoding UTF8 $ArgFile | ConvertFrom-Json
$limit = [int]$cfg.limit
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class HarkWin32 {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
}
"@
$hwnd = [HarkWin32]::GetForegroundWindow()
if ($hwnd -eq [IntPtr]::Zero) { '[]'; exit 0 }
$root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
if ($null -eq $root) { '[]'; exit 0 }
$all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
$wanted = @('Button','Text','Edit','TabItem','MenuItem','Hyperlink','ListItem','Document')
$out = New-Object System.Collections.Generic.List[object]
foreach ($el in $all) {
    if ($out.Count -ge $limit) { break }
    try {
        $cur = $el.Current
        if ($cur.IsOffscreen -or $cur.IsPassword) { continue }
        $role = $cur.ControlType.ProgrammaticName -replace '^ControlType\.',''
        if ($wanted -notcontains $role) { continue }
        $name = [string]$cur.Name
        if ([string]::IsNullOrWhiteSpace($name)) { continue }
        $name = ($name -replace '\s+',' ').Trim()
        if ($name.Length -gt 120) { $name = $name.Substring(0, 120) }
        $out.Add([pscustomobject]@{ role = $role; name = $name })
    } catch {}
}
ConvertTo-Json -Compress -InputObject @($out | ForEach-Object { $_ }) -Depth 3
"""


def _clean_tree(rows: Any, limit: int, secret_clip_re=None) -> list[dict[str, str]]:
    """Visible, non-secret elements, one per role+name."""
    clean: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        role = str(row.get("role") or "")[:30]
        name = str(row.get("name") or "").strip()[:120]
        secret_re = secret_clip_re if secret_clip_re is not None else _secret_clip_re_fallback()
        if not name or secret_re.search(name):
            continue
        key = (role, name)
        if key not in seen:
            seen.add(key)
            item = {"role": role, "name": name}
            ident = str(row.get("id") or "").strip()[:80]
            if ident:
                item["id"] = ident
            clean.append(item)
    return clean[:limit]


def _get_active_ui_tree(limit: int = 40, active_window_title_fn=None, uia_fn=None, ps_file_fn=None, secret_clip_re=None) -> dict[str, Any]:
    """Read visible, non-password UI elements of the focused window via Windows UI Automation."""
    get_active_window_title = active_window_title_fn if callable(active_window_title_fn) else _get_active_window_title_fallback
    uia = uia_fn if callable(uia_fn) else _uia
    ps_file = ps_file_fn if callable(ps_file_fn) else _ps_file
    title = get_active_window_title()
    if os.name != "nt":
        return {"window": title or "(none)", "elements": [], "note": "UI tree reading is Windows-only; use look for vision."}
    limit = max(5, min(int(limit), 80))
    worker = uia()
    if worker is not None:
        out = worker.inspect(limit=limit)
        if out.get("ok"):
            clean = _clean_tree(out.get("elements"), limit, secret_clip_re=secret_clip_re)
            return {"window": title or "(none)", "elements": clean, "count": len(clean), "via": "worker"}
        # A dead worker is replaced on the next call; this one still answers from a fresh process.
    payload = {"limit": limit}
    raw = ps_file(_UI_TREE_PS, payload, timeout=15.0)
    if isinstance(raw, dict) and "error" in raw:
        return {"window": title or "(none)", "elements": [], "error": raw["error"]}
    clean = _clean_tree(raw, limit, secret_clip_re=secret_clip_re)
    return {"window": title or "(none)", "elements": clean, "count": len(clean)}
def _ps_file(script_body: str, payload: dict[str, Any], timeout: float = 15.0) -> Any:
    """Run a PowerShell script file with a JSON payload, sidestepping CP874 quoting damage.

    Windows PowerShell 5.1 writes stdout in the console code page (CP874 here), which turns
    Thai UI labels into replacement characters, so the child is told to emit UTF-8.
    """
    tmp = Path(tempfile.mkdtemp(prefix="hark-ps-"))
    try:
        ps1 = tmp / "run.ps1"
        argf = tmp / "args.json"
        # param() must stay the script's first statement, so the encoding lines go right after it.
        utf8 = ("[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
                "$OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n")
        body = script_body
        stripped = body.lstrip()
        if stripped.startswith("param"):
            lead = body[:len(body) - len(stripped)]
            head, sep, rest = stripped.partition("\n")
            body = lead + head + sep + utf8 + rest
        else:
            body = utf8 + body
        ps1.write_text(body, encoding="utf-8-sig")
        argf.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(ps1), str(argf)],
            capture_output=True, text=True, timeout=timeout,
            stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace",
        )
        raw = (proc.stdout or "").strip()
        if not raw:
            return {"error": (proc.stderr or "PowerShell returned nothing").strip()[:400]}
        try:
            return json.loads(raw.splitlines()[-1])
        except ValueError:
            return {"error": raw[:400]}
    except subprocess.TimeoutExpired:
        return {"error": f"PowerShell timed out after {timeout:.0f}s"}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


_CLICK_PS = r"""
param([string]$ArgFile)
$cfg = Get-Content -Raw -Encoding UTF8 $ArgFile | ConvertFrom-Json
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class HarkInput {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, int dx, int dy, int data, UIntPtr extra);
}
"@
if ($cfg.x -ne $null -and $cfg.y -ne $null) {
  [HarkInput]::SetCursorPos([int]$cfg.x, [int]$cfg.y) | Out-Null
  [HarkInput]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
  [HarkInput]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
  @{ status = 'clicked'; via = 'point'; x = [int]$cfg.x; y = [int]$cfg.y } | ConvertTo-Json -Compress
  exit 0
}
$hwnd = [HarkInput]::GetForegroundWindow()
if ($hwnd -eq [IntPtr]::Zero) { @{ error = 'no foreground window' } | ConvertTo-Json -Compress; exit 0 }
$root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
if ($null -eq $root) { @{ error = 'window has no accessibility tree' } | ConvertTo-Json -Compress; exit 0 }
$all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
$want = [string]$cfg.name
$wantRole = [string]$cfg.role
$found = New-Object System.Collections.Generic.List[object]
$exact = New-Object System.Collections.Generic.List[object]
$prefix = New-Object System.Collections.Generic.List[object]
$loose = New-Object System.Collections.Generic.List[object]
foreach ($el in $all) {
  try {
    $cur = $el.Current
    if ($cur.IsOffscreen -or $cur.IsPassword) { continue }
    $role = $cur.ControlType.ProgrammaticName -replace '^ControlType\.',''
    $nm = [string]$cur.Name
    if ([string]::IsNullOrWhiteSpace($nm)) { continue }
    if ($wantRole -and $role -ne $wantRole) { continue }
    if (-not $want) { $loose.Add($el); continue }
    $nm = $nm.Trim()
    if ([string]::Equals($nm, $want, [StringComparison]::OrdinalIgnoreCase)) { $exact.Add($el) }
    elseif ($nm.StartsWith($want, [StringComparison]::OrdinalIgnoreCase)) { $prefix.Add($el) }
    elseif ($nm.IndexOf($want, [StringComparison]::OrdinalIgnoreCase) -ge 0) { $loose.Add($el) }
  } catch {}
}
# Exact label first, then prefix, then a loose substring: "File" must not resolve to "Profiles".
foreach ($bucket in @($exact, $prefix, $loose)) {
  foreach ($el in $bucket) { $found.Add($el) }
}
if ($found.Count -eq 0) {
  @{ error = "no visible control matched name='$want' role='$wantRole'"; matched = 0 } | ConvertTo-Json -Compress
  exit 0
}
$idx = [int]$cfg.index
if ($idx -lt 0 -or $idx -ge $found.Count) { $idx = 0 }
$target = $found[$idx]
# Read identity before acting: Invoke() often destroys the element, so reading after gives ''.
$cur = $target.Current
$hitName = [string]$cur.Name
$hitRole = $cur.ControlType.ProgrammaticName -replace '^ControlType\.',''
$via = ''
try {
  $pat = $target.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
  $pat.Invoke()
  $via = 'invoke'
} catch {
  try {
    $sel = $target.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern)
    $sel.Select()
    $via = 'select'
  } catch {
    $r = $cur.BoundingRectangle
    if ($r.IsEmpty -or $r.Width -le 0 -or $r.Height -le 0) {
      @{ error = 'control has no invoke pattern and no clickable bounds' } | ConvertTo-Json -Compress
      exit 0
    }
    $cx = [int]($r.X + $r.Width / 2)
    $cy = [int]($r.Y + $r.Height / 2)
    [HarkInput]::SetCursorPos($cx, $cy) | Out-Null
    [HarkInput]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
    [HarkInput]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
    $via = 'mouse'
  }
}
@{ status = 'clicked'; via = $via; name = $hitName; role = $hitRole; matched = $found.Count } | ConvertTo-Json -Compress
"""

_SCROLL_PS = r"""
param([string]$ArgFile)
$cfg = Get-Content -Raw -Encoding UTF8 $ArgFile | ConvertFrom-Json
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class HarkWheel {
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, int dx, int dy, int data, UIntPtr extra);
}
"@
if ($cfg.x -ne $null -and $cfg.y -ne $null) { [HarkWheel]::SetCursorPos([int]$cfg.x, [int]$cfg.y) | Out-Null }
$dir = ([string]$cfg.direction).ToLower()
$notches = [int]$cfg.amount
if ($notches -lt 1) { $notches = 3 }
if ($notches -gt 50) { $notches = 50 }
if ($dir -eq 'up') { $data = 120 * $notches }
elseif ($dir -eq 'down') { $data = -120 * $notches }
elseif ($dir -eq 'left') { $data = 120 * $notches }
elseif ($dir -eq 'right') { $data = -120 * $notches }
else { @{ error = "direction must be up, down, left, or right" } | ConvertTo-Json -Compress; exit 0 }
$flag = 0x0800
if ($dir -eq 'left' -or $dir -eq 'right') { $flag = 0x01000 }
[HarkWheel]::mouse_event($flag, 0, 0, $data, [UIntPtr]::Zero)
@{ status = 'scrolled'; direction = $dir; amount = $notches } | ConvertTo-Json -Compress
"""


def desktop_click(args: dict[str, Any], _context: Optional[dict[str, Any]] = None, uia_fn=None, ps_file_fn=None) -> dict[str, Any]:
    """Click a visible control in the focused window by its accessible name (no screenshot)."""
    if os.name != "nt":
        return {"error": "Desktop clicking is Windows-only."}
    uia = uia_fn if callable(uia_fn) else _uia
    ps_file = ps_file_fn if callable(ps_file_fn) else _ps_file
    name = str(args.get("name") or "").strip()[:120]
    role = str(args.get("role") or "").strip()[:30]
    element_id = str(args.get("id") or "").strip()[:80]
    x, y = args.get("x"), args.get("y")
    has_point = isinstance(x, (int, float)) and isinstance(y, (int, float))
    if not name and not has_point and not element_id:
        return {"error": "Give the control's visible name or id, or x and y to click a point."}
    try:
        index = int(args.get("index") or 0)
    except (TypeError, ValueError):
        index = 0
    payload: dict[str, Any] = {"name": name, "role": role, "index": index, "id": element_id}
    if has_point:
        payload.update({"x": int(x), "y": int(y)})
    elif index == 0:
        # The persistent worker verifies the click; a one-shot process only reports that it ran.
        worker = uia()
        if worker is not None:
            out = worker.invoke(None, name, role, verify=True, element_id=element_id)
            if out.get("ok"):
                res = {"status": "clicked", "name": out.get("name") or name, "role": role,
                       "via": out.get("via") or "invoke", "verification": out.get("verification")}
                changed = (out.get("verification") or {}).get("changed")
                if changed is False:
                    res["note"] = ("The window looks unchanged after the click. Check with "
                                   "desktop_context what='ui' or look before clicking again.")
                return res
            # A worker timeout/error is ambiguous: Windows may have received the click
            # before the response was lost. Replaying through a one-shot process could
            # submit/pay/delete twice, so fail closed instead of retrying the side effect.
            return {"error": str(out.get("error") or
                                 "UI Automation could not confirm the click; it was not retried."),
                    "code": "desktop_action_not_confirmed", "via": "uia_worker",
                    "retry_safe": False}
    return ps_file(_CLICK_PS, payload)


def desktop_scroll(args: dict[str, Any], _context: Optional[dict[str, Any]] = None, ps_file_fn=None) -> dict[str, Any]:
    """Scroll the focused window's content without a screenshot."""
    if os.name != "nt":
        return {"error": "Desktop scrolling is Windows-only."}
    ps_file = ps_file_fn if callable(ps_file_fn) else _ps_file
    direction = str(args.get("direction") or "down").strip().lower()
    if direction not in {"up", "down", "left", "right"}:
        return {"error": "direction must be up, down, left, or right."}
    try:
        amount = int(args.get("amount") or 3)
    except (TypeError, ValueError):
        amount = 3
    payload: dict[str, Any] = {"direction": direction, "amount": amount}
    x, y = args.get("x"), args.get("y")
    if isinstance(x, (int, float)) and isinstance(y, (int, float)):
        payload.update({"x": int(x), "y": int(y)})
    return ps_file(_SCROLL_PS, payload)


def desktop_context(args: dict[str, Any], _context: Optional[dict[str, Any]] = None, active_window_fn=None, read_clipboard_fn=None, get_active_ui_tree_fn=None) -> dict[str, Any]:
    """Universal fast desktop sensing (no screenshot): window, clipboard, time, ui tree, or all."""
    what = str(args.get("what") or "all").strip().lower()
    active_window_local = active_window_fn if callable(active_window_fn) else _active_window_fallback
    read_clipboard_local = read_clipboard_fn if callable(read_clipboard_fn) else _read_clipboard_fallback
    get_active_ui_tree_local = get_active_ui_tree_fn if callable(get_active_ui_tree_fn) else _get_active_ui_tree
    if what == "window":
        res = active_window_local({})
        return {"status": "ok", "window": res.get("title", "(none)")} if "error" not in res else res
    if what == "clipboard":
        return read_clipboard_local({})
    if what == "time":
        import datetime as _dt
        return {"status": "ok", "time": _dt.datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M:%S %Z")}
    if what == "ui":
        try:
            tree = get_active_ui_tree_local(int(args.get("limit") or 40))
        except Exception as exc:
            return {"error": f"Could not inspect UI tree: {exc}"}
        return {"status": "ok", **tree}
    if what == "all":
        import datetime as _dt
        win = active_window_local({})
        clip = read_clipboard_local({})
        if clip.get("refused"):
            clip_preview, clip_chars = "[redacted secret]", 0
        elif clip.get("error"):
            clip_preview, clip_chars = "", 0
        else:
            raw_clip = str(clip.get("text") or "")
            clip_preview = raw_clip[:120] + ("…" if len(raw_clip) > 120 else "")
            clip_chars = len(raw_clip)
        return {
            "status": "ok",
            "window": win.get("title", "(none)"),
            "clipboard_preview": clip_preview,
            "clipboard_chars": clip_chars,
            "time": _dt.datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M"),
        }
    return {"error": "what must be all, window, clipboard, ui, or time."}
