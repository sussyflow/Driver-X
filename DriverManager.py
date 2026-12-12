import csv
import ctypes
import datetime
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import winreg
from tkinter import filedialog, ttk

APP_NAME = "Driver Manager"
APP_VERSION = "1.0"

PROGRAM_DATA = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "DriverManager")
STATE_FILE = os.path.join(PROGRAM_DATA, "state.json")
ACTIVITY_FILE = os.path.join(PROGRAM_DATA, "activity.log")
UI_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "DriverManager")
UI_FILE = os.path.join(UI_DIR, "ui.json")

HKLM = winreg.HKEY_LOCAL_MACHINE
POLICY_KEY = r"SOFTWARE\Policies\Microsoft\Windows\DeviceInstall\Restrictions"
DENY_KEY = POLICY_KEY + "\\DenyDeviceIDs"
PERSONALIZE_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"

NO_WINDOW = 0x08000000
OK_CODES = (0, 3010)
MARK_ON = "[x]"
MARK_OFF = "[ ]"
CONTROL_H = 34
ALL_CLASSES = "All classes"
VIEWS = (("all", "All devices"), ("problems", "Problems"), ("paused", "Paused"), ("blocked", "Blocked"))
BACKUP_FIELDS = (
    "name", "device_id", "hwid", "class", "manufacturer", "provider",
    "version", "date", "inf", "signed", "location",
)
DETAIL_FIELDS = (
    ("Version", "version", False),
    ("Driver date", "date", False),
    ("Provider", "provider", False),
    ("Manufacturer", "manufacturer", False),
    ("INF file", "inf", False),
    ("Signed", "signed", False),
    ("Location", "location", False),
    ("Device ID", "device_id", True),
    ("Hardware ID", "hwid", True),
)

NUM_RE = re.compile(r"(\d+)")
OEM_RE = re.compile(r"oem\d+\.inf", re.IGNORECASE)
GEOM_RE = re.compile(r"^(\d+)x(\d+)(?:([+-]\d+)([+-]\d+))?$")

PALETTE_LIGHT = {
    "window": "#f2f4f7", "sidebar": "#e9edf2", "surface": "#ffffff", "heading": "#f6f8fa",
    "stripe": "#f9fafc", "text": "#171b20", "muted": "#58616e", "border": "#cfd6e0",
    "hover": "#e4e9f0", "press": "#d8dfe8", "select": "#e1ebfc", "nav": "#d9e6fb",
    "accent": "#2563eb", "accent_hover": "#1d4ed8", "accent_press": "#1e40af",
    "on_accent": "#ffffff", "problem": "#dc2626", "problem_hover": "#b91c1c",
    "problem_press": "#991b1b", "ok": "#15803d",
}
PALETTE_DARK = {
    "window": "#14161a", "sidebar": "#1a1d22", "surface": "#202329", "heading": "#1b1e24",
    "stripe": "#242830", "text": "#eaedf1", "muted": "#949ca8", "border": "#343a45",
    "hover": "#2a2f38", "press": "#333944", "select": "#253956", "nav": "#233250",
    "accent": "#5b8def", "accent_hover": "#76a0f4", "accent_press": "#497be0",
    "on_accent": "#0b1020", "problem": "#f87171", "problem_hover": "#ef4444",
    "problem_press": "#dc2626", "ok": "#4ade80",
}

DEVICE_SCRIPT = """
$errors = @{}
Get-CimInstance Win32_PnPEntity | ForEach-Object { $errors[$_.PNPDeviceID] = [int]$_.ConfigManagerErrorCode }
Get-CimInstance Win32_PnPSignedDriver | ForEach-Object {
    $code = $errors[$_.DeviceID]
    [pscustomobject]@{
        DeviceName         = $_.DeviceName
        DeviceID           = $_.DeviceID
        HardwareID         = $_.HardwareID
        DeviceClass        = $_.DeviceClass
        Manufacturer       = $_.Manufacturer
        DriverProviderName = $_.DriverProviderName
        DriverVersion      = $_.DriverVersion
        DriverDate         = $(if ($_.DriverDate) { $_.DriverDate.ToString('yyyy-MM-dd') } else { '' })
        InfName            = $_.InfName
        IsSigned           = $_.IsSigned
        Location           = $_.Location
        ErrorCode          = $(if ($null -eq $code) { 0 } else { $code })
    }
} | ConvertTo-Json -Compress
"""


# ------------------------------------------------------------------ System & Process Helpers

def resource_path(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def is_admin():
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def elevate():
    args = sys.argv[1:] if getattr(sys, "frozen", False) else [f'"{os.path.abspath(sys.argv[0])}"', *sys.argv[1:]]
    ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, " ".join(args), None, 1)


def enable_dpi_awareness():
    try:
        ctypes.windll.shell32.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass


def fatal_exit(message):
    if sys.stderr is None:
        try:
            ctypes.windll.user32.MessageBoxW(0, message, APP_NAME, 0x10)
        except Exception:
            pass
        sys.exit(1)
    sys.exit(message)


def norm(hwid):
    return (hwid or "").strip().lower()


def natural_key(value):
    return [int(p) if i % 2 else p for i, p in enumerate(NUM_RE.split(str(value).lower()))]


def preview_lines(items, limit=12, indent="    "):
    lines = [f"{indent}{item}" for item in items[:limit]]
    if len(items) > limit:
        lines.append(f"{indent}...and {len(items) - limit} more")
    return "\n".join(lines)


def format_backup_stamp(folder_name):
    try:
        return datetime.datetime.strptime(folder_name, "%Y%m%d-%H%M%S").strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return folder_name


def run(cmd, encoding="oem"):
    proc = subprocess.run(
        cmd, capture_output=True, encoding=encoding, errors="replace", creationflags=NO_WINDOW,
    )
    return proc.returncode, proc.stdout + proc.stderr


def ps_json(script):
    rc, out = run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
         "[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + script],
        encoding="utf-8",
    )
    if rc != 0:
        raise RuntimeError(f"PowerShell failed:\n{out.strip()}")
    out = out.strip()
    if not out:
        return []
    data = json.loads(out)
    return data if isinstance(data, list) else [data]


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data, silent=False):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except OSError:
        if not silent:
            raise


# ------------------------------------------------------------------ Registry & Persistent State

def reg_read(path, name=None, root=HKLM):
    try:
        with winreg.OpenKey(root, path) as key:
            return True if name is None else winreg.QueryValueEx(key, name)[0]
    except OSError:
        return False if name is None else None


def reg_enum(key):
    values, i = [], 0
    while True:
        try:
            values.append(winreg.EnumValue(key, i))
            i += 1
        except OSError:
            return values


def reg_delete_value(path, name):
    try:
        with winreg.OpenKey(HKLM, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, name)
    except OSError:
        pass


def reg_delete_if_empty(path):
    try:
        with winreg.OpenKey(HKLM, path) as key:
            subkeys, values, _ = winreg.QueryInfoKey(key)
        if subkeys == 0 and values == 0:
            winreg.DeleteKey(HKLM, path)
    except OSError:
        pass


def read_policy_hwids():
    if reg_read(POLICY_KEY, "DenyDeviceIDs") != 1:
        return set()
    try:
        with winreg.OpenKey(HKLM, DENY_KEY) as key:
            return {norm(str(data)) for _, data, _ in reg_enum(key)}
    except OSError:
        return set()


def load_state():
    state = {"paused": {}, "policy": None, "added_packages": []}
    data = read_json(STATE_FILE, None)
    if isinstance(data, dict):
        state.update(data)
    state["paused"] = {
        norm(h): (v if isinstance(v, dict) else {"value": v, "device": "", "since": ""})
        for h, v in state["paused"].items()
    }
    return state


def save_state(state):
    write_json(STATE_FILE, state)


def write_activity(message):
    line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  {message}"
    try:
        os.makedirs(PROGRAM_DATA, exist_ok=True)
        with open(ACTIVITY_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    return line


def read_activity(limit=500):
    try:
        with open(ACTIVITY_FILE, encoding="utf-8") as f:
            return [line.rstrip("\n") for line in f.readlines()[-limit:]]
    except OSError:
        return []


# ------------------------------------------------------------------ Driver & Device Operations

def load_devices():
    seen, devices = {}, []
    for r in ps_json(DEVICE_SCRIPT):
        device_id = r.get("DeviceID") or ""
        inf = r.get("InfName") or ""
        raw_hwid = r.get("HardwareID") or ""
        if isinstance(raw_hwid, list):
            raw_hwid = raw_hwid[0] if raw_hwid else ""
        base = f"{device_id}|{inf}"
        n = seen.get(base, 0)
        seen[base] = n + 1
        d = {
            "id": base if n == 0 else f"{base}#{n}",
            "name": r.get("DeviceName") or device_id or "(unnamed)",
            "device_id": device_id,
            "hwid": str(raw_hwid),
            "class": r.get("DeviceClass") or "",
            "manufacturer": r.get("Manufacturer") or "",
            "provider": r.get("DriverProviderName") or "",
            "version": r.get("DriverVersion") or "",
            "date": r.get("DriverDate") or "",
            "inf": inf,
            "signed": {True: "Yes", False: "No"}.get(r.get("IsSigned"), "Unknown"),
            "location": r.get("Location") or "",
            "error_code": int(r.get("ErrorCode") or 0),
        }
        d["search"] = " ".join(str(d[k]) for k in (
            "name", "device_id", "hwid", "class", "manufacturer", "provider", "version", "inf"
        )).lower()
        devices.append(d)
    devices.sort(key=lambda d: (d["class"].lower(), d["name"].lower()))
    return devices


def details_text(d):
    lines = [f"Device: {d['name']}", f"Class: {d['class']}"]
    lines.extend(f"{label}: {d.get(key, '')}" for label, key, _ in DETAIL_FIELDS)
    lines.append(f"Status: {d.get('status') or 'OK'}")
    return "\n".join(lines)


def pause_drivers(targets, state):
    targets = [d for d in targets if d["hwid"] and norm(d["hwid"]) not in state["paused"]]
    if not targets:
        return 0
    if state["policy"] is None:
        state["policy"] = {
            "key_existed": reg_read(POLICY_KEY),
            "deny_key_existed": reg_read(DENY_KEY),
            "flag_value": reg_read(POLICY_KEY, "DenyDeviceIDs"),
        }
    with winreg.CreateKeyEx(HKLM, POLICY_KEY, 0, winreg.KEY_ALL_ACCESS) as key:
        winreg.SetValueEx(key, "DenyDeviceIDs", 0, winreg.REG_DWORD, 1)

    now = datetime.datetime.now().isoformat(timespec="seconds")
    added = 0
    with winreg.CreateKeyEx(HKLM, DENY_KEY, 0, winreg.KEY_ALL_ACCESS) as deny:
        nxt = max((int(name) for name, _, _ in reg_enum(deny) if name.isdigit()), default=0) + 1
        for d in targets:
            key = norm(d["hwid"])
            if key in state["paused"]:
                continue
            name = str(nxt)
            nxt += 1
            winreg.SetValueEx(deny, name, 0, winreg.REG_SZ, d["hwid"])
            state["paused"][key] = {"value": name, "device": d["name"], "since": now}
            added += 1
    save_state(state)
    return added


def maybe_revert_policy(state):
    policy = state.get("policy")
    if state["paused"] or policy is None:
        return
    if policy["flag_value"] is None:
        reg_delete_value(POLICY_KEY, "DenyDeviceIDs")
    else:
        with winreg.CreateKeyEx(HKLM, POLICY_KEY, 0, winreg.KEY_ALL_ACCESS) as key:
            winreg.SetValueEx(key, "DenyDeviceIDs", 0, winreg.REG_DWORD, policy["flag_value"])
    if not policy["deny_key_existed"]:
        reg_delete_if_empty(DENY_KEY)
    if not policy["key_existed"]:
        reg_delete_if_empty(POLICY_KEY)
    state["policy"] = None


def resume_drivers(hwids, state, force=False):
    wanted = {norm(h) for h in hwids if h}
    removed = 0
    if force:
        try:
            with winreg.OpenKey(HKLM, DENY_KEY, 0, winreg.KEY_ALL_ACCESS) as key:
                for name, data, _ in reg_enum(key):
                    if norm(str(data)) in wanted:
                        winreg.DeleteValue(key, name)
                        removed += 1
        except OSError:
            pass
        for h in wanted:
            state["paused"].pop(h, None)
    else:
        for h in wanted:
            info = state["paused"].pop(h, None)
            if info:
                reg_delete_value(DENY_KEY, info["value"])
                removed += 1
    maybe_revert_policy(state)
    save_state(state)
    return removed


def backup_drivers(rows, target_dir):
    now = datetime.datetime.now()
    set_dir = os.path.join(target_dir, now.strftime("%Y%m%d-%H%M%S"))
    iso_now = now.isoformat(timespec="seconds")
    os.makedirs(set_dir, exist_ok=True)

    manifest, skipped, exported = [], [], set()
    for d in rows:
        inf = d["inf"]
        if not OEM_RE.fullmatch(inf):
            skipped.append(f"{d['name']}: built-in Windows driver")
            continue
        inf_lower = inf.lower()
        folder_name = inf_lower[:-4]
        folder = os.path.join(set_dir, folder_name)
        if inf_lower not in exported:
            os.makedirs(folder, exist_ok=True)
            rc, out = run(["pnputil", "/export-driver", inf, folder])
            if rc not in OK_CODES or not os.listdir(folder):
                shutil.rmtree(folder, ignore_errors=True)
                reason = out.strip()[:120] or f"exit code {rc}"
                skipped.append(f"{d['name']}: export failed ({reason})")
                continue
            exported.add(inf_lower)
        manifest.append({
            **{k: d.get(k, "") for k in BACKUP_FIELDS},
            "backup_folder": folder_name,
            "backed_up": iso_now,
        })

    if manifest:
        write_json(os.path.join(set_dir, "manifest.json"), manifest)
    else:
        shutil.rmtree(set_dir, ignore_errors=True)
    return set_dir, manifest, skipped


def list_backups(source_dir):
    if not source_dir or not os.path.isdir(source_dir):
        return []
    rows = []
    direct = read_json(os.path.join(source_dir, "manifest.json"), None)
    if isinstance(direct, list):
        rows.extend((source_dir, entry) for entry in direct)
    for name in sorted(os.listdir(source_dir), reverse=True):
        set_dir = os.path.join(source_dir, name)
        if not os.path.isdir(set_dir):
            continue
        entries = read_json(os.path.join(set_dir, "manifest.json"), None)
        if isinstance(entries, list):
            rows.extend((set_dir, entry) for entry in entries)
    return rows


def list_store_packages():
    _, out = run(["pnputil", "/enum-drivers"])
    return {m.lower() for m in OEM_RE.findall(out)}


def restore_drivers(pairs, state):
    before = list_store_packages()
    log, seen = [], {}
    for set_dir, entry in pairs:
        folder = os.path.join(set_dir, entry["backup_folder"])
        key = os.path.normcase(os.path.abspath(folder))
        if key not in seen:
            rc, _ = run(["pnputil", "/add-driver", os.path.join(folder, "*.inf"), "/install"])
            seen[key] = "installed" if rc in OK_CODES else f"failed (exit code {rc})"
        log.append(f"{entry['name']}: {seen[key]}")
    state["added_packages"] = sorted(set(state["added_packages"]) | (list_store_packages() - before))
    save_state(state)
    return log


def restore_defaults(state):
    log = []
    if state["paused"]:
        count = resume_drivers(list(state["paused"]), state)
        log.append(f"Resumed Windows Update for {count} device(s).")
    maybe_revert_policy(state)
    kept = []
    for inf in state["added_packages"]:
        rc, _ = run(["pnputil", "/delete-driver", inf, "/uninstall", "/force"])
        if rc in OK_CODES:
            log.append(f"Uninstalled driver package {inf}.")
        else:
            kept.append(inf)
            log.append(f"Could not uninstall {inf} (exit code {rc}).")
    state["added_packages"] = kept
    save_state(state)
    return log or ["Nothing to reset."]


# ------------------------------------------------------------------ Window Styling & Theme

def _colorref(hex_color):
    r, g, b = (int(hex_color.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    return ctypes.c_int(r | (g << 8) | (b << 16))


def clamp_geometry(window, geom, min_w, min_h, parent=None):
    if parent is not None:
        parent.update_idletasks()
        bx, by = parent.winfo_rootx(), parent.winfo_rooty()
        bw, bh = parent.winfo_width(), parent.winfo_height()
        max_w, max_h = max(240, bw - 16), max(180, bh - 16)
        min_w, min_h = min(min_w, max_w), min(min_h, max_h)
    else:
        bx, by = 0, 0
        bw, bh = window.winfo_screenwidth(), window.winfo_screenheight()
        max_w, max_h = max(min_w, bw - 24), max(min_h, bh - 56)

    m = GEOM_RE.match((geom or "").strip())
    if not m:
        w, h = min(1180, max_w), min(720, max_h)
        if parent is not None:
            return f"{w}x{h}+{bx + (bw - w) // 2}+{by + (bh - h) // 2}"
        return f"{w}x{h}"

    w = max(min_w, min(int(m.group(1)), max_w))
    h = max(min_h, min(int(m.group(2)), max_h))
    if parent is not None:
        return f"{w}x{h}+{bx + (bw - w) // 2}+{by + (bh - h) // 2}"
    if m.group(3) is not None and m.group(4) is not None:
        x = max(0, min(int(m.group(3)), max(0, bw - w)))
        y = max(0, min(int(m.group(4)), max(0, bh - h - 40)))
        return f"{w}x{h}+{x}+{y}"
    return f"{w}x{h}"


def _clear_focus_on_bg(event):
    w = event.widget
    if isinstance(w, (tk.Entry, ttk.Entry, tk.Text, ttk.Treeview)) or getattr(w, "_keep_focus", False):
        return
    top = w.winfo_toplevel()
    cur = top.focus_get()
    if cur is not None and cur is not top:
        top.focus_set()


def style_window(window, theme, parent=None, bg_key="window"):
    pal = theme["pal"]
    window.configure(background=pal[bg_key])
    window.bind("<ButtonPress-1>", _clear_focus_on_bg, add="+")
    window.update_idletasks()
    if parent is not None:
        parent.update_idletasks()
        bx, by = parent.winfo_rootx(), parent.winfo_rooty()
        bw, bh = parent.winfo_width(), parent.winfo_height()
        w = window.winfo_width() if window.winfo_width() > 1 else window.winfo_reqwidth()
        h = window.winfo_height() if window.winfo_height() > 1 else window.winfo_reqheight()
        x = max(bx + 8, min(bx + (bw - w) // 2, bx + max(8, bw - w - 8)))
        y = max(by + 8, min(by + (bh - h) // 3, by + max(8, bh - h - 8)))
        window.geometry(f"+{x}+{y}")
    try:
        user32 = ctypes.windll.user32
        user32.GetParent.restype = ctypes.c_void_p
        user32.GetParent.argtypes = [ctypes.c_void_p]
        hwnd = user32.GetParent(window.winfo_id()) or window.winfo_id()
        dwm = ctypes.windll.dwmapi
        flag = ctypes.c_int(1 if theme["dark"] else 0)
        if dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(flag), ctypes.sizeof(flag)) != 0:
            dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(flag), ctypes.sizeof(flag))
        for attr, color in ((35, pal[bg_key]), (36, pal["text"])):
            val = _colorref(color)
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val))
    except (AttributeError, OSError, ValueError):
        pass


def focus_window(win):
    if win is None:
        return False
    try:
        if win.winfo_exists():
            win.lift()
            win.focus_force()
            return True
    except tk.TclError:
        pass
    return False


def build_theme(root):
    dark = reg_read(PERSONALIZE_KEY, "AppsUseLightTheme", winreg.HKEY_CURRENT_USER) == 0
    scale = max(1.0, root.winfo_fpixels("1i") / 96.0)
    sc = lambda px: max(1, round(px * scale))
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        tkfont.nametofont(name).configure(family="Segoe UI", size=10)
    fonts = {
        "body": tkfont.nametofont("TkDefaultFont"),
        "small": tkfont.Font(root, family="Segoe UI", size=9),
        "semibold": tkfont.Font(root, family="Segoe UI Semibold", size=10),
        "heading": tkfont.Font(root, family="Segoe UI Semibold", size=12),
        "title": tkfont.Font(root, family="Segoe UI Semibold", size=16),
        "mono": tkfont.Font(root, family="Consolas", size=10),
    }
    return {
        "pal": PALETTE_DARK if dark else PALETTE_LIGHT,
        "fonts": fonts,
        "dark": dark,
        "sc": sc,
        "row_height": fonts["body"].metrics("linespace") + sc(14),
    }


def apply_theme(style, theme):
    p, f, sc = theme["pal"], theme["fonts"], theme["sc"]
    style.theme_use("clam")
    style.configure(".", background=p["window"], foreground=p["text"], font=f["body"],
                    bordercolor=p["border"], troughcolor=p["surface"], focuscolor=p["accent"],
                    arrowcolor=p["muted"], fieldbackground=p["surface"], insertcolor=p["text"],
                    lightcolor=p["window"], darkcolor=p["window"])

    for name, opts in (
        ("TFrame", {"background": p["window"]}),
        ("Surface.TFrame", {"background": p["surface"]}),
        ("Sidebar.TFrame", {"background": p["sidebar"]}),
        ("TSeparator", {"background": p["border"]}),
        ("TLabel", {"background": p["window"], "foreground": p["text"]}),
        ("Muted.TLabel", {"background": p["window"], "foreground": p["muted"]}),
        ("Small.Muted.TLabel", {"background": p["window"], "foreground": p["muted"], "font": f["small"]}),
        ("Title.TLabel", {"background": p["window"], "foreground": p["text"], "font": f["title"]}),
        ("Sidebar.Muted.TLabel", {"background": p["sidebar"], "foreground": p["muted"], "font": f["small"]}),
        ("Surface.TLabel", {"background": p["surface"], "foreground": p["text"]}),
        ("Surface.Muted.TLabel", {"background": p["surface"], "foreground": p["muted"]}),
        ("Surface.Title.TLabel", {"background": p["surface"], "foreground": p["text"], "font": f["heading"]}),
        ("Surface.Problem.TLabel", {"background": p["surface"], "foreground": p["problem"], "font": f["semibold"]}),
        ("Surface.Accent.TLabel", {"background": p["surface"], "foreground": p["accent"], "font": f["semibold"]}),
        ("Surface.Ok.TLabel", {"background": p["surface"], "foreground": p["ok"], "font": f["semibold"]}),
    ):
        style.configure(name, **opts)

    flat_surface = dict(fieldbackground=p["surface"], foreground=p["text"], background=p["surface"],
                        bordercolor=p["surface"], lightcolor=p["surface"], darkcolor=p["surface"])

    style.configure("Treeview", rowheight=theme["row_height"], relief="flat",
                    focuscolor=p["surface"], **flat_surface)
    style.map("Treeview", background=[("selected", p["select"])], foreground=[("selected", p["text"])])
    style.configure("Treeview.Heading", background=p["heading"], foreground=p["muted"],
                    bordercolor=p["surface"], lightcolor=p["heading"], darkcolor=p["heading"],
                    relief="flat", font=f["semibold"], padding=(sc(8), sc(7)))
    style.map("Treeview.Heading", background=[("active", p["hover"])])

    for orient in ("Vertical", "Horizontal"):
        name = f"{orient}.TScrollbar"
        style.layout(name, [(f"{orient}.Scrollbar.trough", {
            "sticky": "ns" if orient == "Vertical" else "ew",
            "children": [(f"{orient}.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})],
        })])
        style.configure(name, gripcount=0, background=p["border"], troughcolor=p["surface"],
                        bordercolor=p["surface"], lightcolor=p["border"], darkcolor=p["border"])
        style.map(name, background=[("pressed", p["muted"]), ("active", p["muted"])])

    style.configure("Horizontal.TProgressbar", background=p["accent"], troughcolor=p["window"],
                    bordercolor=p["window"], lightcolor=p["accent"], darkcolor=p["accent"])

# ------------------------------------------------------------------ UI Components

def _unbind_one(widget, seq, funcid):
    try:
        cur = widget.bind(seq) or ""
        updated = "\n".join(line for line in cur.splitlines() if funcid not in line)
        widget.bind(seq, updated)
        widget.deletecommand(funcid)
    except tk.TclError:
        pass


class SlimScrollbar(tk.Canvas):

    def __init__(self, master, theme, orient="vertical", command=None):
        pal, sc = theme["pal"], theme["sc"]
        self._pal = pal
        self._sc = sc
        self._vertical = orient == "vertical"
        self._command = command
        self._first = 0.0
        self._last = 1.0
        self._hovered = False
        self._drag_offset = None
        self._thumb = (0, 0, 0, 0)

        thick = sc(10)
        extra = {"width": thick} if self._vertical else {"height": thick}
        super().__init__(master, background=pal["surface"], highlightthickness=0, bd=0, **extra)
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", self._on_release)

    def set(self, first, last):
        self._first = max(0.0, float(first))
        self._last = min(1.0, float(last))
        self._draw()

    def _set_hover(self, on):
        if self._hovered != on:
            self._hovered = on
            self._draw()

    def _draw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 4 or h < 4 or (self._first <= 0.0 and self._last >= 1.0):
            self._thumb = (0, 0, 0, 0)
            return

        sc = self._sc
        pad = sc(2)
        min_len = sc(24)
        color = self._pal["accent"] if self._drag_offset is not None else (
            self._pal["muted"] if self._hovered else self._pal["border"]
        )

        if self._vertical:
            track = max(1, h - 2 * pad)
            length = max(min_len, round((self._last - self._first) * track))
            length = min(length, track)
            span = max(0, track - length)
            frac = self._first / max(1e-6, 1.0 - (self._last - self._first))
            y1 = pad + round(frac * span)
            y2 = y1 + length
            x1, x2 = pad, max(pad + 2, w - pad)
            self._thumb = (x1, y1, x2, y2)
            r = x2 - x1
            if y2 - y1 > r:
                self.create_oval(x1, y1, x2, y1 + r, fill=color, outline="")
                self.create_oval(x1, y2 - r, x2, y2, fill=color, outline="")
                self.create_rectangle(x1, y1 + r // 2, x2, y2 - r // 2, fill=color, outline="")
            else:
                self.create_oval(x1, y1, x2, y2, fill=color, outline="")
        else:
            track = max(1, w - 2 * pad)
            length = max(min_len, round((self._last - self._first) * track))
            length = min(length, track)
            span = max(0, track - length)
            frac = self._first / max(1e-6, 1.0 - (self._last - self._first))
            x1 = pad + round(frac * span)
            x2 = x1 + length
            y1, y2 = pad, max(pad + 2, h - pad)
            self._thumb = (x1, y1, x2, y2)
            r = y2 - y1
            if x2 - x1 > r:
                self.create_oval(x1, y1, x1 + r, y2, fill=color, outline="")
                self.create_oval(x2 - r, y1, x2, y2, fill=color, outline="")
                self.create_rectangle(x1 + r // 2, y1, x2 - r // 2, y2, fill=color, outline="")
            else:
                self.create_oval(x1, y1, x2, y2, fill=color, outline="")

    def _on_press(self, event):
        if self._first <= 0.0 and self._last >= 1.0 or not self._command:
            return
        x1, y1, x2, y2 = self._thumb
        if x1 <= event.x <= x2 and y1 <= event.y <= y2:
            self._drag_offset = (event.y - y1) if self._vertical else (event.x - x1)
            self._draw()
        elif self._vertical:
            self._command("scroll", -1 if event.y < y1 else 1, "pages")
        else:
            self._command("scroll", -1 if event.x < x1 else 1, "pages")

    def _on_drag(self, event):
        if self._drag_offset is None or not self._command:
            return
        pad = self._sc(2)
        x1, y1, x2, y2 = self._thumb
        if self._vertical:
            track = max(1, self.winfo_height() - 2 * pad)
            span = max(1, track - (y2 - y1))
            pos = max(0.0, min(1.0, (event.y - self._drag_offset - pad) / span))
        else:
            track = max(1, self.winfo_width() - 2 * pad)
            span = max(1, track - (x2 - x1))
            pos = max(0.0, min(1.0, (event.x - self._drag_offset - pad) / span))
        self._command("moveto", pos * max(0.0, 1.0 - (self._last - self._first)))

    def _on_release(self, _event):
        if self._drag_offset is not None:
            self._drag_offset = None
            self._draw()


def attach_scrollbars(parent, widget, theme=None, horizontal=True):
    sb_cls = (lambda p, o, c: SlimScrollbar(p, theme, orient=o, command=c)) if theme else (
        lambda p, o, c: ttk.Scrollbar(p, orient=o, command=c)
    )
    ysb = sb_cls(parent, "vertical", widget.yview)
    widget.configure(yscrollcommand=ysb.set)
    widget.grid(row=0, column=0, sticky="nsew")
    ysb.grid(row=0, column=1, sticky="ns")
    if horizontal:
        xsb = sb_cls(parent, "horizontal", widget.xview)
        widget.configure(xscrollcommand=xsb.set)
        xsb.grid(row=1, column=0, sticky="ew")
    parent.columnconfigure(0, weight=1)
    parent.rowconfigure(0, weight=1)

class Card(tk.Frame):
    def __init__(self, master, theme, pad=1, width=None, height=None):
        pal, sc = theme["pal"], theme["sc"]
        extra = {k: v for k, v in (("width", width), ("height", height)) if v}
        super().__init__(
            master, background=pal["surface"], highlightthickness=1,
            highlightbackground=pal["border"], highlightcolor=pal["border"], bd=0, **extra,
        )
        if width or height:
            self.pack_propagate(False)
            self.grid_propagate(False)
        p = sc(pad)
        self.body = tk.Frame(self, background=pal["surface"], bd=0)
        self.body.pack(fill="both", expand=True, padx=p, pady=p)

    def set_outline(self, color):
        self.configure(highlightbackground=color, highlightcolor=color)


class Button(tk.Frame):
    def __init__(self, master, text, command, theme, kind="normal", bg=None, align="center",
                 height=CONTROL_H, badge="", suffix="", outlined=None):
        sc = theme["sc"]
        self._sc = sc
        self._pal = theme["pal"]
        self._font = theme["fonts"]["semibold" if kind == "primary" else "body"]
        self._badge_font = theme["fonts"]["small"]
        self._text = text
        self._badge = str(badge) if badge != "" else ""
        self._suffix = suffix
        self._command = command
        self._kind = kind
        self._bg = bg or self._pal["window"]
        self._align = align
        self._outlined = (kind == "normal") if outlined is None else outlined
        self._enabled = True
        self._selected = False
        self._hovered = False
        self._pressed = False

        h = sc(height)
        extra = {"height": h}
        if align == "center":
            label_text = f"{text}  {suffix}" if suffix else text
            extra["width"] = max(sc(72), self._font.measure(label_text) + sc(26))

        super().__init__(master, highlightthickness=1, bd=0, cursor="hand2", **extra)
        self.pack_propagate(False)

        self._parts = [self]
        if align == "w":
            self._lbl = tk.Label(self, anchor="w", font=self._font, bd=0)
            self._lbl.pack(side="left", fill="both", expand=True, padx=(sc(12), sc(4)))
            self._parts.append(self._lbl)

            self._right_lbl = None
            if badge != "" or suffix:
                self._right_lbl = tk.Label(
                    self, anchor="e",
                    font=self._font if suffix else self._badge_font, bd=0,
                )
                self._right_lbl.pack(side="right", padx=(0, sc(12)))
                self._parts.append(self._right_lbl)
            self.bind("<Configure>", lambda e: self._refresh_text())
        else:
            self._lbl = tk.Label(self, anchor="center", font=self._font, bd=0)
            self._lbl.pack(fill="both", expand=True, padx=sc(8))
            self._parts.append(self._lbl)
            self._right_lbl = None

        for w in self._parts:
            w.bind("<Enter>", self._on_enter)
            w.bind("<Leave>", self._on_leave)
            w.bind("<ButtonPress-1>", self._on_press)
            w.bind("<ButtonRelease-1>", self._on_release)

        self._refresh_text()
        self._apply_style()

    def set_text(self, text, badge=None):
        self._text = text
        if badge is not None:
            self._badge = str(badge) if badge != "" else ""
        if self._align == "center":
            label_text = f"{text}  {self._suffix}" if self._suffix else text
            self.configure(width=max(self._sc(72), self._font.measure(label_text) + self._sc(26)))
        self._refresh_text()
        self._apply_style()

    def set_state(self, enabled):
        if self._enabled == enabled:
            return
        self._enabled = enabled
        self._pressed = False
        cur = "hand2" if enabled else ""
        for w in self._parts:
            w.configure(cursor=cur)
        self._apply_style()

    def set_selected(self, selected):
        if self._selected != selected:
            self._selected = selected
            self._apply_style()

    def _fit_text(self, text, max_w):
        if max_w <= 16 or self._font.measure(text) <= max_w:
            return text
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._font.measure(text[:mid] + "...") <= max_w:
                lo = mid
            else:
                hi = mid - 1
        return text[:lo] + "..."

    def _refresh_text(self):
        if self._align == "w":
            right_text = self._suffix or self._badge
            if self._right_lbl is not None:
                self._right_lbl.configure(text=right_text)
            w = self.winfo_width()
            if w > 20:
                right_w = (self._badge_font.measure(right_text) + self._sc(12)) if right_text else 0
                self._lbl.configure(text=self._fit_text(self._text, w - self._sc(28) - right_w))
            else:
                self._lbl.configure(text=self._text)
        else:
            self._lbl.configure(text=f"{self._text}  {self._suffix}" if self._suffix else self._text)

    def _on_enter(self, _event):
        if not self._hovered:
            self._hovered = True
            self._apply_style()

    def _on_leave(self, event):
        target = self.winfo_containing(event.x_root, event.y_root)
        if target in self._parts:
            return
        if self._hovered:
            self._hovered = False
            self._apply_style()

    def _on_press(self, _event):
        if self._enabled:
            self._pressed = True
            self._apply_style()

    def _on_release(self, event):
        if not self._pressed:
            return
        self._pressed = False
        target = self.winfo_containing(event.x_root, event.y_root)
        inside = target in self._parts
        self._hovered = inside
        self._apply_style()
        if self._enabled and self._command and inside:
            self._command()

    def _apply_style(self):
        p = self._pal
        hot = self._hovered and self._enabled
        down = self._pressed and hot
        if self._kind == "primary":
            fill = outline = p["accent_press"] if down else (p["accent_hover"] if hot else p["accent"])
            fg = p["on_accent"]
        elif self._kind == "danger":
            fill = outline = p["problem_press"] if down else (p["problem_hover"] if hot else p["problem"])
            fg = p["on_accent"]
        elif self._kind == "nav":
            fill = p["nav"] if self._selected else (p["press"] if down else (p["hover"] if hot else self._bg))
            outline = p["border"] if self._outlined else fill
            fg = p["accent"] if self._selected else p["text"]
        else:
            fill = p["press"] if down else (p["hover"] if hot else p["surface"])
            outline = p["border"]
            fg = p["text"]
        if not self._enabled:
            fg = p["muted"]
            if self._kind in ("primary", "danger"):
                fill = outline = p["border"]

        self.configure(background=fill, highlightbackground=outline, highlightcolor=outline)
        self._lbl.configure(background=fill, foreground=fg)
        if self._right_lbl is not None:
            rfg = p["accent"] if (self._selected and not self._suffix) else p["muted"]
            if not self._enabled:
                rfg = p["muted"]
            self._right_lbl.configure(background=fill, foreground=rfg)


class SearchBox(Card):
    def __init__(self, parent, theme, var, placeholder="Search", width=240, on_escape=None):
        sc, pal = theme["sc"], theme["pal"]
        super().__init__(parent, theme, pad=1, width=sc(width), height=sc(CONTROL_H))
        self.entry = tk.Entry(
            self.body, textvariable=var, font=theme["fonts"]["body"],
            background=pal["surface"], foreground=pal["text"],
            insertbackground=pal["text"], insertwidth=max(1, sc(2)),
            selectbackground=pal["select"], selectforeground=pal["text"],
            relief="flat", bd=0, highlightthickness=0,
        )
        self.entry.pack(side="left", fill="both", expand=True, padx=(sc(9), sc(2)))
        self.entry.bind("<FocusIn>", lambda e: self.set_outline(pal["accent"]), add="+")
        self.entry.bind("<FocusOut>", lambda e: self.set_outline(pal["border"]), add="+")
        if on_escape:
            self.entry.bind("<Escape>", on_escape)

        clear_lbl = tk.Label(
            self.body, text="x", font=theme["fonts"]["semibold"],
            background=pal["surface"], foreground=pal["muted"],
            padx=sc(7), cursor="hand2",
        )
        clear_lbl._keep_focus = True
        clear_lbl.bind("<Enter>", lambda e: clear_lbl.configure(foreground=pal["text"]))
        clear_lbl.bind("<Leave>", lambda e: clear_lbl.configure(foreground=pal["muted"]))
        clear_lbl.bind("<Button-1>", lambda e: (var.set(""), self.entry.focus_set()))

        ph = tk.Label(
            self.body, text=placeholder, font=theme["fonts"]["body"],
            background=pal["surface"], foreground=pal["muted"], bd=0,
        )
        ph._keep_focus = True
        ph.bind("<Button-1>", lambda e: self.entry.focus_set())

        def sync(*_):
            if var.get():
                ph.place_forget()
                clear_lbl.pack(side="right", padx=(0, sc(2)))
            else:
                clear_lbl.pack_forget()
                ph.place(in_=self.entry, x=sc(2), rely=0.5, anchor="w")

        var.trace_add("write", sync)
        sync()

def popup_menu(app, anchor, items, min_width=0):
    now = time.monotonic()
    last_anchor, last_t = getattr(app, "_popup_closed", (None, 0.0))
    if last_anchor == anchor and now - last_t < 0.18:
        return

    prev = getattr(app, "_popup", None)
    if prev is not None:
        try:
            prev.destroy()
        except tk.TclError:
            pass

    pal, font, sc = app.pal, app.theme["fonts"]["body"], app.theme["sc"]
    root = app.winfo_toplevel()
    root.update_idletasks()
    pad = sc(6)
    rx1 = root.winfo_rootx() + pad
    ry1 = root.winfo_rooty() + pad
    rx2 = root.winfo_rootx() + root.winfo_width() - pad
    ry2 = root.winfo_rooty() + root.winfo_height() - pad
    max_w = max(sc(100), rx2 - rx1)
    max_h = max(sc(80), min(ry2 - ry1, sc(240)))

    win = tk.Toplevel(app)
    win.withdraw()
    win.overrideredirect(True)
    win.configure(background=pal["border"])
    app._popup = win

    outer = tk.Frame(win, background=pal["surface"], padx=sc(4), pady=sc(4))
    outer.pack(padx=1, pady=1, fill="both", expand=True)

    has_checks = any(isinstance(it, tuple) and len(it) > 2 for it in items)
    canvas = tk.Canvas(outer, background=pal["surface"], highlightthickness=0, bd=0)
    ysb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
    box = tk.Frame(canvas, background=pal["surface"])
    cwin = canvas.create_window((0, 0), window=box, anchor="nw")
    box.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))

    bindings = []

    def close(_event=None):
        app._popup_closed = (anchor, time.monotonic())
        for seq, funcid in bindings:
            _unbind_one(app, seq, funcid)
        bindings.clear()
        if win.winfo_exists():
            win.destroy()

    def on_outside(event):
        if win.winfo_exists() and not str(event.widget).startswith(str(win)):
            close()

    def pick(command):
        close()
        command()

    wheel_targets = [canvas, box]
    for item in items:
        if item is None:
            sep = tk.Frame(box, height=1, background=pal["border"])
            sep.pack(fill="x", padx=sc(8), pady=sc(4))
            wheel_targets.append(sep)
            continue
        label, command = item[0], item[1]
        checked = item[2] if len(item) > 2 else False
        row = tk.Frame(box, background=pal["surface"], cursor="hand2")
        row.pack(fill="x")
        parts = [row]
        if has_checks:
            chk = tk.Label(
                row, text="x" if checked else "", width=2, anchor="center",
                font=app.theme["fonts"]["semibold"],
                background=pal["surface"], foreground=pal["accent"],
            )
            chk.pack(side="left", padx=(sc(6), 0), pady=sc(5))
            parts.append(chk)
        lbl = tk.Label(
            row, text=label, anchor="w",
            padx=sc(4) if has_checks else sc(12), pady=sc(5),
            font=app.theme["fonts"]["semibold"] if checked else font,
            background=pal["surface"], foreground=pal["accent"] if checked else pal["text"],
        )
        lbl.pack(side="left", fill="x", expand=True)
        parts.append(lbl)

        for w in parts:
            w.bind("<Enter>", lambda e, ps=parts: [p.configure(background=pal["hover"]) for p in ps])
            w.bind("<Leave>", lambda e, ps=parts: [p.configure(background=pal["surface"]) for p in ps])
            w.bind("<Button-1>", lambda e, c=command: pick(c))
            wheel_targets.append(w)

    box.update_idletasks()
    chrome = sc(10)
    req_w, req_h = box.winfo_reqwidth(), box.winfo_reqheight()
    scrollable = (req_h + chrome) > max_h
    if scrollable:
        sb_w = ysb.winfo_reqwidth() + sc(2)
        inner_w = max(sc(80), min(max_w - chrome - sb_w, max(min_width - chrome - sb_w, req_w)))
        inner_h = max(sc(60), max_h - chrome)
        canvas.configure(width=inner_w, height=inner_h, yscrollcommand=ysb.set)
        canvas.pack(side="left", fill="both", expand=True)
        ysb.pack(side="right", fill="y", padx=(sc(2), 0))
        on_wheel = lambda e: canvas.yview_scroll(int(-e.delta / 120), "units")
        for w in wheel_targets:
            w.bind("<MouseWheel>", on_wheel)
    else:
        inner_w = max(sc(80), min(max_w - chrome, max(min_width - chrome, req_w)))
        canvas.configure(width=inner_w, height=req_h)
        canvas.pack(side="left", fill="both", expand=True)

    canvas.itemconfigure(cwin, width=inner_w)
    for seq in ("<ButtonPress-1>", "<ButtonPress-3>"):
        bindings.append((seq, app.bind(seq, on_outside, add="+")))
    bindings.append(("<Unmap>", app.bind("<Unmap>", close, add="+")))
    bindings.append(("<Configure>", app.bind("<Configure>", close, add="+")))
    win.bind("<Escape>", close)
    win.bind("<FocusOut>", lambda e: close() if e.widget is win else None)

    win.update_idletasks()
    w, h = win.winfo_reqwidth(), win.winfo_reqheight()
    if isinstance(anchor, tuple):
        x, y = anchor
    else:
        x = anchor.winfo_rootx()
        below_y = anchor.winfo_rooty() + anchor.winfo_height() + sc(4)
        above_y = anchor.winfo_rooty() - h - sc(4)
        y = below_y if below_y + h <= ry2 else (above_y if above_y >= ry1 else ry2 - h)

    x = max(rx1, min(x, rx2 - w))
    y = max(ry1, min(y, ry2 - h))
    win.geometry(f"{w}x{h}+{x}+{y}")
    win.deiconify()
    win.focus_force()


def build_header(parent, theme, title, subtitle="", pad=(20, 14, 20, 12)):
    sc = theme["sc"]
    head = ttk.Frame(parent, padding=tuple(sc(v) for v in pad))
    head.pack(fill="x")
    titles = ttk.Frame(head)
    titles.pack(side="left")
    ttk.Label(titles, text=title, style="Title.TLabel").pack(anchor="w")
    if subtitle:
        ttk.Label(titles, text=subtitle, style="Small.Muted.TLabel").pack(anchor="w")
    right = ttk.Frame(head)
    right.pack(side="right")
    return right


def build_footer(parent, theme, left_var=None, buttons=(), pad=(20, 12, 20, 14)):
    sc = theme["sc"]
    foot = ttk.Frame(parent, padding=tuple(sc(v) for v in pad))
    foot.pack(side="bottom", fill="x")
    if left_var is not None:
        ttk.Label(foot, textvariable=left_var, style="Muted.TLabel").pack(side="left")
    built = []
    for idx, (label, cmd, kind) in enumerate(reversed(buttons)):
        btn = Button(foot, label, cmd, theme, kind=kind)
        btn.pack(side="right", padx=(0, sc(8)) if idx else 0)
        built.append(btn)
    built.reverse()
    return built


class DataTable(ttk.Frame):
    CHECK = "sel"

    def __init__(self, master, spec, theme, on_change=None, on_context=None,
                 empty_title="No items to display", empty_hint="", on_clear_filters=None):
        super().__init__(master, style="Surface.TFrame")
        sc, pal = theme["sc"], theme["pal"]
        self.spec = spec
        self.col_keys = [self.CHECK] + [k for k, _, _ in spec]
        self.titles = {k: t for k, t, _ in spec}
        self.theme = theme
        self.on_change = on_change
        self.on_context = on_context
        self._source, self._rows, self._checked = [], {}, set()
        self._sort_key, self._sort_desc = None, False

        self.tree = ttk.Treeview(self, columns=self.col_keys, show="headings", selectmode="extended")
        self.tree.column(self.CHECK, width=sc(44), minwidth=sc(44), stretch=False, anchor="center")
        self.tree.heading(self.CHECK, text=MARK_OFF)
        for key, title, width in spec:
            last = key == spec[-1][0]
            w = sc(width)
            self.tree.column(key, width=w, minwidth=w if last else sc(60), anchor="w", stretch=last)
            self.tree.heading(key, text=title)
        self.tree.tag_configure("odd", background=pal["stripe"])
        self.tree.tag_configure("problem", foreground=pal["problem"])
        self.tree.tag_configure("paused", foreground=pal["accent"])
        self.tree.tag_configure("blocked", foreground=pal["muted"])

        attach_scrollbars(self, self.tree)

        self._empty = ttk.Frame(self, style="Surface.TFrame")
        self._empty_title = ttk.Label(self._empty, text=empty_title, style="Surface.Title.TLabel", justify="center")
        self._empty_title.pack()
        self._empty_hint = ttk.Label(self._empty, text=empty_hint, style="Surface.Muted.TLabel", justify="center")
        self._empty_hint.pack(pady=(sc(4), 0))
        self._clear_btn = None
        if on_clear_filters:
            self._clear_btn = Button(self._empty, "Clear filters", on_clear_filters, theme, bg=pal["surface"])

        self.bind("<Configure>", self._on_resize)
        self.tree.bind("<Button-1>", self._on_click)
        self.tree.bind("<Double-Button-1>", self._on_double)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Button-3>", self._on_right)
        self.tree.bind("<Control-a>", lambda e: (self.select_all(), "break")[1])
        self.tree.bind("<Control-A>", lambda e: (self.select_all(), "break")[1])
        self.tree.bind("<Escape>", lambda e: self.select_none())

    def _on_resize(self, event):
        wrap = max(140, event.width - self.theme["sc"](32))
        self._empty_title.configure(wraplength=wrap)
        self._empty_hint.configure(wraplength=wrap)

    @property
    def row_count(self):
        return len(self._rows)

    def set_empty_state(self, title, hint="", show_clear=False):
        self._empty_title.configure(text=title)
        self._empty_hint.configure(text=hint)
        if self._clear_btn is not None:
            if show_clear:
                self._clear_btn.pack(pady=(self.theme["sc"](12), 0))
            else:
                self._clear_btn.pack_forget()

    def set_rows(self, rows):
        self._source = list(rows)
        keep = {self._rows[i]["id"] for i in self.tree.selection() if i in self._rows}
        ordered = list(self._source)
        if self._sort_key:
            ordered.sort(key=lambda r: natural_key(r.get(self._sort_key, "")), reverse=self._sort_desc)

        children = self.tree.get_children()
        if children:
            self.tree.delete(*children)
        self._rows, self._checked, pick = {}, set(), []
        for n, row in enumerate(ordered):
            iid = str(n)
            self._rows[iid] = row
            values = (MARK_OFF, *(str(row.get(k, "")) for k in self.col_keys[1:]))
            tags = (("odd",) if n % 2 else ()) + tuple(row.get("tags", ()))
            self.tree.insert("", "end", iid=iid, values=values, tags=tags)
            if row["id"] in keep:
                pick.append(iid)
        self.tree.selection_set(tuple(pick))
        self._update_headings()
        self._sync_checks()
        if self._rows:
            self._empty.place_forget()
        else:
            self._empty.place(relx=0.5, rely=0.52, anchor="center")

    def selected_rows(self):
        return [self._rows[i] for i in self.tree.selection() if i in self._rows]

    def visible_rows(self):
        return [self._rows[i] for i in self.tree.get_children() if i in self._rows]

    def select_all(self):
        self.tree.selection_set(self.tree.get_children())

    def select_none(self):
        self.tree.selection_set(())

    def toggle_all(self):
        if self._rows and len(self.tree.selection()) == len(self._rows):
            self.select_none()
        else:
            self.select_all()

    def _sync_checks(self):
        current = set(self.tree.selection())
        for iid in current.symmetric_difference(self._checked):
            if iid in self._rows:
                self.tree.set(iid, self.CHECK, MARK_ON if iid in current else MARK_OFF)
        self._checked = current
        all_on = bool(self._rows) and len(current) == len(self._rows)
        self.tree.heading(self.CHECK, text=MARK_ON if all_on else MARK_OFF)

    def _update_headings(self):
        for key, title, _ in self.spec:
            arrow = ("  v" if self._sort_desc else "  ^") if key == self._sort_key else ""
            self.tree.heading(key, text=title + arrow)

    def _sort_by(self, key):
        if self._sort_key == key:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_key, self._sort_desc = key, False
        self.set_rows(self._source)

    def autosize(self, key, cap=620):
        sc = self.theme["sc"]
        best = self.theme["fonts"]["semibold"].measure(self.titles[key] + "   v")
        cell = self.theme["fonts"]["body"]
        for iid in self.tree.get_children():
            best = max(best, cell.measure(str(self.tree.set(iid, key))))
        self.tree.column(key, width=min(best + sc(26), sc(cap)))

    def autosize_all(self):
        for key, _, width in self.spec:
            self.autosize(key, cap=max(width + 110, 240))

    def get_widths(self):
        return {k: int(self.tree.column(k, "width")) for k, _, _ in self.spec}

    def set_widths(self, widths):
        for key, _, _ in self.spec:
            if key in widths:
                try:
                    self.tree.column(key, width=int(widths[key]))
                except (TypeError, ValueError):
                    pass

    def _key_at(self, col):
        try:
            return self.col_keys[int(col.lstrip("#")) - 1]
        except (ValueError, IndexError):
            return None

    def _column_left_of(self, x):
        edge = 0
        for key in self.col_keys:
            edge += int(self.tree.column(key, "width"))
            if abs(x - edge) <= 6:
                return key
        return None

    def _on_click(self, event):
        region = self.tree.identify_region(event.x, event.y)
        key = self._key_at(self.tree.identify_column(event.x))
        if region == "heading":
            if key == self.CHECK:
                self.toggle_all()
            elif key:
                self._sort_by(key)
            return "break"
        if region == "cell" and key == self.CHECK:
            iid = self.tree.identify_row(event.y)
            if iid:
                (self.tree.selection_remove if iid in self.tree.selection() else self.tree.selection_add)((iid,))
            return "break"
        return None

    def _on_double(self, event):
        if self.tree.identify_region(event.x, event.y) == "separator":
            key = self._column_left_of(event.x)
            if key and key != self.CHECK:
                self.autosize(key)
                return "break"
        return None

    def _on_select(self, _event=None):
        self._sync_checks()
        if self.on_change:
            self.on_change()

    def _on_right(self, event):
        iid = self.tree.identify_row(event.y)
        if iid:
            if iid not in self.tree.selection():
                self.tree.selection_set((iid,))
            if self.on_context:
                self.on_context(event)
        return "break"


class DetailsPanel(ttk.Frame):
    def __init__(self, master, theme, on_copy):
        sc = theme["sc"]
        super().__init__(master, style="Surface.TFrame", padding=(sc(16), sc(14), sc(16), sc(14)))
        self.theme = theme
        self.on_copy = on_copy
        self._wide, self._value_labels = [], []
        self._shown_key = None

        self._header = ttk.Frame(self, style="Surface.TFrame")
        self._header.pack(fill="x")
        self._sep = ttk.Separator(self)
        self._footer = ttk.Frame(self, style="Surface.TFrame")

        surface = theme["pal"]["surface"]
        self._scroll_box = ttk.Frame(self, style="Surface.TFrame")
        self._scroll_box.pack(fill="both", expand=True)
        self._scroll_box.columnconfigure(0, weight=1)
        self._scroll_box.rowconfigure(0, weight=1)

        self._canvas = tk.Canvas(self._scroll_box, background=surface, highlightthickness=0, bd=0)
        self._ysb = ttk.Scrollbar(self._scroll_box, orient="vertical", command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._ysb.set)
        self._canvas.grid(row=0, column=0, sticky="nsew")

        self._inner = ttk.Frame(self._canvas, style="Surface.TFrame")
        self._win = self._canvas.create_window((0, 0), window=self._inner, anchor="nw")

        self._inner.bind("<Configure>", self._sync_scroll)
        self._canvas.bind("<Configure>", self._on_canvas_resize)
        self.bind("<Configure>", self._rewrap)
        self.show([])

    def _on_canvas_resize(self, event):
        self._canvas.itemconfigure(self._win, width=event.width)
        self._sync_scroll()

    def _sync_scroll(self, _event=None):
        self._canvas.configure(scrollregion=self._canvas.bbox("all"))
        if self._inner.winfo_reqheight() > self._canvas.winfo_height() + 2:
            self._ysb.grid(row=0, column=1, sticky="ns", padx=(self.theme["sc"](4), 0))
        else:
            self._ysb.grid_remove()

    def _on_wheel(self, event):
        if self._inner.winfo_reqheight() > self._canvas.winfo_height() + 2:
            self._canvas.yview_scroll(int(-event.delta / 120), "units")

    def _bind_wheel(self, widget):
        widget.bind("<MouseWheel>", self._on_wheel, add="+")
        for child in widget.winfo_children():
            self._bind_wheel(child)

    def show(self, rows):
        key = tuple((r["id"], r.get("status", "")) for r in rows)
        if key == self._shown_key:
            return
        self._shown_key = key
        for area in (self._header, self._inner, self._footer):
            for child in area.winfo_children():
                child.destroy()
        self._sep.pack_forget()
        self._footer.pack_forget()
        self._wide, self._value_labels = [], []
        self._canvas.yview_moveto(0)

        if not rows:
            self._wrap_label(self._header, "No device selected", "Surface.Title.TLabel").pack(anchor="w")
            self._wrap_label(
                self._header,
                "Select a device from the list to inspect its driver details, back it up, or pause updates.",
                "Surface.Muted.TLabel",
            ).pack(anchor="w", pady=(self.theme["sc"](8), 0))
        elif len(rows) == 1:
            self._single(rows[0])
        else:
            self._multi(rows)

        self._bind_wheel(self)
        self._rewrap()
        self.after_idle(self._sync_scroll)

    def _rewrap(self, _event=None):
        sc = self.theme["sc"]
        width = max(sc(140), self.winfo_width() - sc(36))
        for label in self._wide:
            label.configure(wraplength=width)
        for label in self._value_labels:
            label.configure(wraplength=max(sc(90), width - sc(105)))

    def _wrap_label(self, parent, text, style):
        label = ttk.Label(parent, text=text, style=style, justify="left")
        self._wide.append(label)
        return label

    def _single(self, d):
        sc, pal = self.theme["sc"], self.theme["pal"]
        surface = pal["surface"]
        self._wrap_label(self._header, d["name"], "Surface.Title.TLabel").pack(anchor="w")
        self._wrap_label(self._header, d["class"] or "Unclassified", "Surface.Muted.TLabel").pack(anchor="w", pady=(sc(2), 0))

        if d["status"]:
            bar_color = pal["problem"] if d["error"] else pal["accent"]
            style = "Surface.Problem.TLabel" if d["error"] else "Surface.Accent.TLabel"
            status_text = d["status"]
        else:
            bar_color = pal["ok"]
            style = "Surface.Ok.TLabel"
            status_text = "Working properly"

        pill = tk.Frame(self._header, background=surface)
        pill.pack(fill="x", pady=(sc(8), 0))
        tk.Frame(pill, width=sc(3), background=bar_color).pack(side="left", fill="y", padx=(0, sc(8)))
        lbl = ttk.Label(pill, text=status_text, style=style, justify="left")
        lbl.pack(side="left", fill="x", expand=True)
        self._wide.append(lbl)

        self._sep.pack(fill="x", pady=sc(10), after=self._header)

        grid = ttk.Frame(self._inner, style="Surface.TFrame")
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        for r, (label_text, field, mono) in enumerate(DETAIL_FIELDS):
            ttk.Label(grid, text=label_text, style="Surface.Muted.TLabel").grid(
                row=r, column=0, sticky="nw", padx=(0, sc(10)), pady=sc(3))
            raw = d.get(field, "")
            value = raw.replace("&", " &") if mono and raw else raw
            opts = {"font": self.theme["fonts"]["mono"]} if mono else {}
            val_lbl = ttk.Label(grid, text=value or "-", style="Surface.TLabel", justify="left", **opts)
            val_lbl.grid(row=r, column=1, sticky="w", pady=sc(3))
            self._value_labels.append(val_lbl)

        self._footer.pack(side="bottom", fill="x", pady=(sc(10), 0))
        Button(self._footer, "Copy details", lambda: self.on_copy(details_text(d), "Details copied"),
               self.theme, bg=surface).pack(fill="x")
        if d["hwid"]:
            Button(self._footer, "Copy hardware ID", lambda: self.on_copy(d["hwid"], "Hardware ID copied"),
                   self.theme, bg=surface).pack(fill="x", pady=(sc(6), 0))

    def _multi(self, rows):
        sc = self.theme["sc"]
        self._wrap_label(self._header, f"{len(rows)} devices selected", "Surface.Title.TLabel").pack(anchor="w")
        self._wrap_label(self._header, "Toolbar and context actions apply to all selected devices.",
                         "Surface.Muted.TLabel").pack(anchor="w", pady=(sc(6), 0))
        self._sep.pack(fill="x", pady=sc(10), after=self._header)
        for d in rows[:24]:
            self._wrap_label(self._inner, f"-  {d['name']}", "Surface.TLabel").pack(anchor="w", pady=sc(2))
        if len(rows) > 24:
            self._wrap_label(self._inner, f"...and {len(rows) - 24} more",
                             "Surface.Muted.TLabel").pack(anchor="w", pady=(sc(6), 0))


# ------------------------------------------------------------------ Dialogs

class Dialog(tk.Toplevel):
    def __init__(self, parent, title, message, buttons):
        super().__init__(parent)
        self.withdraw()
        self.title(title)
        self.transient(parent)
        self.resizable(False, False)
        self.result = None
        theme = parent.theme
        sc, surface = theme["sc"], theme["pal"]["surface"]

        body = ttk.Frame(self, style="Surface.TFrame", padding=(sc(24), sc(20), sc(24), sc(18)))
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=title, style="Surface.Title.TLabel").pack(anchor="w")
        ttk.Label(body, text=message, style="Surface.TLabel", justify="left",
                  wraplength=sc(430)).pack(anchor="w", pady=(sc(10), sc(20)))
        row = ttk.Frame(body, style="Surface.TFrame")
        row.pack(fill="x")
        for label, value, kind in reversed(buttons):
            Button(row, label, lambda v=value: self._finish(v), theme,
                   kind=kind, bg=surface).pack(side="right", padx=(sc(8), 0))

        self.protocol("WM_DELETE_WINDOW", lambda: self._finish(None))
        self.bind("<Escape>", lambda e: self._finish(None))
        self.bind("<Return>", lambda e: self._finish(buttons[-1][1]))
        style_window(self, theme, parent=parent, bg_key="surface")
        self.deiconify()
        self.wait_visibility()
        self.grab_set()
        self.wait_window(self)

    def _finish(self, value):
        self.result = value
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()


def ask(parent, title, message, confirm, kind="primary"):
    return bool(Dialog(parent, title, message, [("Cancel", False, "normal"), (confirm, True, kind)]).result)


def notify(parent, title, message):
    Dialog(parent, title, message, [("OK", True, "primary")])


def confirm_force_resume(parent, names, intro, outro):
    message = f"{intro}\n\n{preview_lines(names)}\n\n{outro}"
    return bool(Dialog(parent, "Blocked by policy", message,
                       [("Force resume", True, "danger"), ("OK", False, "primary")]).result)


class RestoreDialog(tk.Toplevel):
    SPEC = [
        ("set_display", "Backup", 132),
        ("name", "Device", 240),
        ("class", "Class", 120),
        ("version", "Version", 105),
        ("date", "Date", 88),
        ("provider", "Provider", 155),
        ("inf", "INF", 85),
        ("signed", "Signed", 66),
        ("status", "Status", 150),
    ]

    def __init__(self, parent, backups, blocked, theme, on_confirm):
        super().__init__(parent)
        self.withdraw()
        self.title("Restore drivers")
        self.transient(parent)
        sc = theme["sc"]
        min_w = min(sc(640), max(320, parent.winfo_width() - 16))
        min_h = min(sc(380), max(240, parent.winfo_height() - 16))
        self.geometry(clamp_geometry(self, f"{sc(1060)}x{sc(580)}", min_w, min_h, parent=parent))
        self.minsize(min_w, min_h)
        self.theme = theme
        self.on_confirm = on_confirm

        self._all = []
        for n, (set_dir, entry) in enumerate(backups):
            held = norm(entry.get("hwid")) in blocked
            row = {
                **{k: entry.get(k, "") for k in ("name", "class", "version", "date", "provider", "inf", "signed")},
                "id": str(n),
                "set_display": format_backup_stamp(os.path.basename(set_dir)),
                "status": "Resume device first" if held else "",
                "held": held,
                "tags": ("blocked",) if held else (),
                "set_dir": set_dir,
                "entry": entry,
            }
            row["search"] = " ".join(str(row[k]) for k in (
                "set_display", "name", "class", "version", "provider", "inf"
            )).lower()
            self._all.append(row)

        right = build_header(self, theme, "Restore drivers", "Select backed-up driver packages to install")
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._apply_filter())
        SearchBox(right, theme, self.search_var, placeholder="Search backups", width=240,
                  on_escape=lambda e: (self.search_var.set(""), "break")[1]).pack(side="right")

        self.count_var = tk.StringVar()
        self.restore_btn, _ = build_footer(self, theme, self.count_var, [
            ("Restore selected", self._confirm, "primary"),
            ("Close", self.destroy, "normal"),
        ])

        table_card = Card(self, theme)
        table_card.pack(fill="both", expand=True, padx=sc(20))
        self.table = DataTable(
            table_card.body, self.SPEC, theme, on_change=self._update_buttons,
            empty_title="No matching backups", empty_hint="Try clearing your search filter.",
            on_clear_filters=lambda: self.search_var.set(""),
        )
        self.table.pack(fill="both", expand=True)
        self.table.set_rows(self._all)
        self._update_buttons()
        self.bind("<Escape>", lambda e: self.destroy())
        style_window(self, theme, parent=parent)
        self.deiconify()

    def _apply_filter(self):
        term = self.search_var.get().strip().lower()
        self.table.set_rows([r for r in self._all if not term or term in r["search"]])
        self._update_buttons()

    def _update_buttons(self):
        n = len(self.table.selected_rows())
        self.count_var.set(f"{n} selected of {self.table.row_count} shown")
        self.restore_btn.set_state(n > 0)

    def _confirm(self):
        chosen = self.table.selected_rows()
        if not chosen:
            return
        force_hwids = []
        held = [r for r in chosen if r["held"]]
        if held:
            if not confirm_force_resume(
                self, [r["name"] for r in held],
                "These devices are paused or blocked, so their drivers can't be replaced yet:",
                "Force resume removes the block on these hardware IDs, then the restore continues.",
            ):
                return
            force_hwids = [r["entry"]["hwid"] for r in held]
        if not ask(self, "Restore drivers",
                   f"Install {len(chosen)} driver package(s)? Affected devices will switch to these versions.",
                   "Restore"):
            return
        pairs = [(r["set_dir"], r["entry"]) for r in chosen]
        self.destroy()
        self.on_confirm(pairs, force_hwids)


# ------------------------------------------------------------------ Main Application

class App(tk.Tk):
    SPEC = [
        ("name", "Device", 250),
        ("class", "Class", 125),
        ("version", "Version", 110),
        ("date", "Date", 88),
        ("provider", "Provider", 165),
        ("inf", "INF", 90),
        ("signed", "Signed", 66),
        ("status", "Status", 170),
    ]

    def __init__(self):
        super().__init__()
        self.withdraw()
        self.title(APP_NAME)
        self.theme = build_theme(self)
        self.pal = self.theme["pal"]
        self.sc = self.theme["sc"]

        icon = resource_path("DriverManager.ico")
        if os.path.exists(icon):
            try:
                self.iconbitmap(icon)
            except tk.TclError:
                pass

        for path in (PROGRAM_DATA, UI_DIR):
            os.makedirs(path, exist_ok=True)

        apply_theme(ttk.Style(self), self.theme)

        self.ui = read_json(UI_FILE, {})
        self.state_data = load_state()
        self.devices = []
        self.classes = []
        self.enforced = set()
        self.view = "all"
        self.selected_class = ALL_CLASSES
        self._info_visible = bool(self.ui.get("show_info", True))
        self._busy = False
        self._results = queue.Queue()
        self._filter_job = None
        self._autosize_pending = "widths" not in self.ui
        self._popup = None
        self._activity_window = None
        self._activity_text = None
        self._restore_window = None
        self._global_actions = []
        self._nav = {}
        self._hints_shown = True

        min_w, min_h = self.sc(740), self.sc(460)
        self.minsize(min_w, min_h)
        self._build_header()
        self._build_statusbar()
        self._build_body()
        self._bind_keys()

        self.geometry(clamp_geometry(self, self.ui.get("geometry"), min_w, min_h))
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.bind("<Configure>", self._on_window_resize)
        style_window(self, self.theme)
        self.deiconify()
        if isinstance(self.ui.get("widths"), dict):
            self.table.set_widths(self.ui["widths"])
        self._sync_action_states()
        self.refresh()

    def _build_header(self):
        sc = self.sc
        tools = build_header(
            self, self.theme, APP_NAME,
            "Devices, driver backups, and update controls", pad=(20, 14, 20, 12),
        )
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._schedule_filter())
        search_box = SearchBox(tools, self.theme, self.search_var, placeholder="Search devices",
                               width=240, on_escape=self._clear_search)
        search_box.pack(side="left")
        self.search_entry = search_box.entry
        self.search_entry.bind("<Down>", self._focus_table_from_search)

        refresh_btn = Button(tools, "Refresh", self.refresh, self.theme)
        refresh_btn.pack(side="left", padx=(sc(8), 0))
        self._global_actions.append(refresh_btn)

        self.info_btn = Button(
            tools, "Info", self.toggle_info_pane, self.theme,
            kind="nav", outlined=True,
        )
        self.info_btn.set_selected(self._info_visible)
        self.info_btn.pack(side="left", padx=(sc(6), 0))

        more_btn = Button(tools, "More", lambda: self.open_more(more_btn), self.theme, suffix="v")
        more_btn.pack(side="left", padx=(sc(6), 0))

        ttk.Separator(self).pack(fill="x")

    def open_more(self, widget):
        popup_menu(self, widget, [
            ("Backup all drivers...", self.backup_all),
            ("Export visible rows...", self.export_csv),
            None,
            ("Show info pane", self.toggle_info_pane, self._info_visible),
            ("Auto-fit columns", self.table.autosize_all),
            ("Activity log", self.show_activity),
            ("Open Device Manager", self.open_device_manager),
            None,
            ("About", self.open_about),
            ("Exit", self.on_close),
        ])

    def _build_statusbar(self):
        sc = self.sc
        bar = ttk.Frame(self, padding=(sc(20), sc(8), sc(20), sc(10)))
        bar.pack(side="bottom", fill="x")
        self.status_text = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.status_text, style="Small.Muted.TLabel").pack(side="left")
        self.hint_label = ttk.Label(
            bar, text="F5 Refresh  |  Ctrl+F Search  |  Ctrl+B Backup  |  Ctrl+I Info",
            style="Small.Muted.TLabel",
        )
        self.hint_label.pack(side="right")
        self.progress = ttk.Progressbar(bar, mode="indeterminate", length=sc(120))
        ttk.Separator(self).pack(side="bottom", fill="x")

    def _build_body(self):
        sc = self.sc
        self._body = ttk.Frame(self, padding=(sc(16), sc(14), sc(16), sc(12)))
        self._body.pack(fill="both", expand=True)
        self._body.columnconfigure(0, minsize=sc(192))
        self._body.columnconfigure(1, weight=1, minsize=sc(320))
        self._body.rowconfigure(0, weight=1)

        self._build_sidebar(self._body)

        self._main = ttk.Frame(self._body)
        self._main.grid(row=0, column=1, sticky="nsew")
        self._main.rowconfigure(1, weight=1)
        self._main.columnconfigure(0, weight=1)

        bar = ttk.Frame(self._main)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, sc(8)))
        self.selection_text = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.selection_text, style="Muted.TLabel").pack(side="left")
        actions = ttk.Frame(bar)
        actions.pack(side="right")
        self.btn_backup = Button(actions, "Backup", self.backup_selected, self.theme, kind="primary")
        self.btn_backup.pack(side="left")
        self.btn_pause = Button(actions, "Pause", lambda: self.pause_selected(True), self.theme)
        self.btn_pause.pack(side="left", padx=(sc(6), 0))
        self.btn_resume = Button(actions, "Resume", lambda: self.pause_selected(False), self.theme)
        self.btn_resume.pack(side="left", padx=(sc(6), 0))

        card = Card(self._main, self.theme)
        card.grid(row=1, column=0, sticky="nsew")
        self.table = DataTable(
            card.body, self.SPEC, self.theme,
            on_change=self._on_selection_changed, on_context=self._show_context,
            empty_title="Scanning devices...", empty_hint="Reading Windows device and driver inventory.",
            on_clear_filters=self.reset_filters,
        )
        self.table.pack(fill="both", expand=True)

        self.side_card = Card(self._body, self.theme, width=sc(290))
        self.details = DetailsPanel(self.side_card.body, self.theme, self.copy_text)
        self.details.pack(fill="both", expand=True)
        self._apply_info_pane_state()

    def _build_sidebar(self, body):
        sc = self.sc
        side = ttk.Frame(body, style="Sidebar.TFrame", padding=(sc(10), sc(12), sc(10), sc(12)))
        side.grid(row=0, column=0, sticky="nsew", padx=(0, sc(12)))

        ttk.Label(side, text="SHOW", style="Sidebar.Muted.TLabel").pack(anchor="w", padx=sc(10), pady=(0, sc(6)))
        for key, label in VIEWS:
            button = Button(side, label, lambda k=key: self.set_view(k), self.theme,
                            kind="nav", bg=self.pal["sidebar"], align="w", badge="0")
            button.pack(fill="x", pady=sc(2))
            self._nav[key] = button
        self._nav["all"].set_selected(True)

        ttk.Separator(side).pack(fill="x", pady=sc(14))

        ttk.Label(side, text="CLASS", style="Sidebar.Muted.TLabel").pack(anchor="w", padx=sc(10), pady=(0, sc(6)))
        self.class_btn = Button(side, ALL_CLASSES, self.open_classes, self.theme,
                                kind="normal", bg=self.pal["sidebar"], align="w", suffix="v")
        self.class_btn.pack(fill="x")

        ttk.Frame(side, style="Sidebar.TFrame").pack(fill="both", expand=True)

        for label, cmd in (("Restore drivers", self.open_restore), ("Reset to defaults", self.restore_defaults_prompt)):
            btn = Button(side, label, cmd, self.theme, kind="nav", bg=self.pal["sidebar"], align="w")
            btn.pack(fill="x", pady=sc(2))
            self._global_actions.append(btn)

    def _apply_info_pane_state(self):
        sc = self.sc
        if self._info_visible:
            self._main.grid_configure(padx=(0, sc(12)))
            self._body.columnconfigure(2, minsize=sc(290))
            self.side_card.grid(row=0, column=2, sticky="nsew")
        else:
            self.side_card.grid_remove()
            self._body.columnconfigure(2, minsize=0)
            self._main.grid_configure(padx=0)
        self.info_btn.set_selected(self._info_visible)

    def toggle_info_pane(self):
        self._info_visible = not self._info_visible
        self._apply_info_pane_state()

    def _on_window_resize(self, event):
        if event.widget is not self:
            return
        wide_enough = event.width >= self.sc(960)
        if wide_enough != self._hints_shown and not self._busy:
            self._hints_shown = wide_enough
            if wide_enough:
                self.hint_label.pack(side="right")
            else:
                self.hint_label.pack_forget()

    def open_classes(self):
        cur = self.selected_class
        items = [(ALL_CLASSES, lambda: self.set_class(ALL_CLASSES), cur == ALL_CLASSES)]
        if self.classes:
            items.append(None)
            items.extend((c, lambda v=c: self.set_class(v), cur == c) for c in self.classes)
        popup_menu(self, self.class_btn, items, min_width=self.class_btn.winfo_width())

    def set_class(self, value):
        self.selected_class = value
        self.class_btn.set_text(value)
        self.apply_filters()

    def _bind_keys(self):
        def run_shortcut(fn):
            if self.grab_current() is None:
                fn()

        for key, fn in (
            ("f", self._focus_search),
            ("b", self.backup_selected),
            ("r", self.open_restore),
            ("p", lambda: self.pause_selected(True)),
            ("i", self.toggle_info_pane),
            ("l", self.show_activity),
        ):
            self.bind_all(f"<Control-{key}>", lambda e, f=fn: run_shortcut(f))
            self.bind_all(f"<Control-{key.upper()}>", lambda e, f=fn: run_shortcut(f))
        self.bind_all("<F5>", lambda e: run_shortcut(self.refresh))
        self.table.tree.bind("<Control-c>", self._copy_selection_shortcut)
        self.table.tree.bind("<Control-C>", self._copy_selection_shortcut)

    def _run(self, message, work, done):
        if self._busy:
            self.bell()
            return
        self._busy = True
        self.status_text.set(message)
        self._sync_action_states()
        self.hint_label.pack_forget()
        self.progress.pack(side="right", padx=(0, self.sc(4)))
        self.progress.start(14)
        self.config(cursor="watch")

        def worker():
            try:
                self._results.put((done, work(), None))
            except Exception as exc:
                self._results.put((done, None, exc))

        threading.Thread(target=worker, daemon=True).start()
        self.after(60, self._poll)

    def _poll(self):
        try:
            done, value, error = self._results.get_nowait()
        except queue.Empty:
            self.after(60, self._poll)
            return
        self._busy = False
        self.progress.stop()
        self.progress.pack_forget()
        if self.winfo_width() >= self.sc(960):
            self._hints_shown = True
            self.hint_label.pack(side="right")
        else:
            self._hints_shown = False
        self.config(cursor="")
        self._sync_action_states()
        if error:
            self.status_text.set("The last operation failed.")
            self.log(f"Error: {error}")
            notify(self, "Something went wrong", str(error))
        else:
            done(value)

    def _sync_action_states(self):
        rows = self.table.selected_rows() if hasattr(self, "table") else []
        idle = not self._busy
        for btn in self._global_actions:
            btn.set_state(idle)
        if hasattr(self, "btn_backup"):
            self.btn_backup.set_state(idle and bool(rows))
            self.btn_pause.set_state(idle and any(d["hwid"] and not d["paused"] and not d["blocked"] for d in rows))
            self.btn_resume.set_state(idle and any(d["hwid"] and (d["paused"] or d["blocked"]) for d in rows))

    def log(self, message):
        line = write_activity(message)
        if self._activity_text is not None:
            try:
                self._activity_text.config(state="normal")
                self._activity_text.insert("end", line + "\n")
                self._activity_text.see("end")
                self._activity_text.config(state="disabled")
            except tk.TclError:
                self._activity_text = None

    def _complete_task(self, status, log_lines=(), dialog=None, refresh=False, refilter=False):
        for line in log_lines:
            self.log(line)
        self.status_text.set(status)
        if refilter:
            self._annotate()
            self.apply_filters()
        if dialog:
            notify(self, dialog[0], dialog[1])
        if refresh:
            self.refresh()

    def refresh(self):
        self._run("Reading devices...", lambda: (load_devices(), read_policy_hwids()), self._on_scanned)

    def _on_scanned(self, result):
        self.devices, enforced = result
        self.enforced = {norm(h) for h in enforced}
        self.classes = sorted({d["class"] for d in self.devices if d["class"]})
        if self.selected_class != ALL_CLASSES and self.selected_class not in self.classes:
            self.selected_class = ALL_CLASSES
            self.class_btn.set_text(ALL_CLASSES)
        self._annotate()
        self.apply_filters()
        if self._autosize_pending and self.table.row_count:
            self._autosize_pending = False
            self.table.autosize_all()
        self.status_text.set(f"Ready  |  Updated {datetime.datetime.now():%H:%M}")

    def _annotate(self):
        paused = self.state_data["paused"]
        counts = {"all": len(self.devices), "problems": 0, "paused": 0, "blocked": 0}
        for d in self.devices:
            key = norm(d["hwid"])
            d["paused"] = key in paused
            d["blocked"] = (not d["paused"]) and key in self.enforced
            d["error"] = d["error_code"] != 0
            parts = []
            if d["error"]:
                counts["problems"] += 1
                parts.append(f"Problem (code {d['error_code']})")
            if d["paused"]:
                counts["paused"] += 1
                parts.append("Paused by tool")
            elif d["blocked"]:
                counts["blocked"] += 1
                parts.append("Blocked by policy")
            d["status"] = ", ".join(parts)
            d["tags"] = (("problem",) if d["error"] else
                         ("paused",) if d["paused"] else
                         ("blocked",) if d["blocked"] else ())
        for key, label in VIEWS:
            self._nav[key].set_text(label, counts[key])

    def _schedule_filter(self):
        if self._filter_job is not None:
            self.after_cancel(self._filter_job)
        self._filter_job = self.after(80, self.apply_filters)

    def apply_filters(self):
        self._filter_job = None
        term = self.search_var.get().strip().lower()
        cls = self.selected_class
        view_key = {"problems": "error", "paused": "paused", "blocked": "blocked"}.get(self.view)
        has_filter = bool(term or cls != ALL_CLASSES or self.view != "all")
        if self.devices:
            self.table.set_empty_state(
                "No devices match the current filters",
                "Try adjusting your search, class, or sidebar view.",
                show_clear=has_filter,
            )
        rows = [
            d for d in self.devices
            if (view_key is None or d[view_key])
            and (cls == ALL_CLASSES or d["class"] == cls)
            and (not term or term in d["search"])
        ]
        self.table.set_rows(rows)
        self._on_selection_changed()
        if self.devices and not rows:
            self.status_text.set("No devices match the current filters.")

    def reset_filters(self):
        self.search_var.set("")
        self.selected_class = ALL_CLASSES
        self.class_btn.set_text(ALL_CLASSES)
        self.set_view("all")

    def set_view(self, key):
        self.view = key
        for name, button in self._nav.items():
            button.set_selected(name == key)
        self.apply_filters()

    def _on_selection_changed(self):
        rows = self.table.selected_rows()
        shown = self.table.row_count
        self.selection_text.set(
            f"{len(rows)} selected of {shown}" if rows else f"{shown} device{'' if shown == 1 else 's'}"
        )
        self.details.show(rows)
        self._sync_action_states()

    def _focus_search(self):
        self.search_entry.focus_set()
        self.search_entry.select_range(0, "end")

    def _focus_table_from_search(self, _event=None):
        children = self.table.tree.get_children()
        if children:
            self.table.tree.focus_set()
            if not self.table.tree.selection():
                self.table.tree.selection_set((children[0],))
            self.table.tree.focus(children[0])
        return "break"

    def _clear_search(self, _event=None):
        self.search_var.set("")
        self.apply_filters()
        self.table.tree.focus_set()
        return "break"

    def _copy_selection_shortcut(self, _event=None):
        rows = self.table.selected_rows()
        if len(rows) == 1:
            self.copy_text(details_text(rows[0]), "Details copied")
        elif rows:
            self.copy_text("\n".join(d["name"] for d in rows), f"Copied {len(rows)} device names")
        return "break"

    def _show_context(self, event):
        rows = self.table.selected_rows()
        items = []
        if len(rows) == 1:
            d = rows[0]
            items.extend([
                ("Copy device name", lambda: self.copy_text(d["name"], "Name copied")),
                ("Copy hardware ID", lambda: self.copy_text(d["hwid"], "Hardware ID copied")),
                ("Copy INF name", lambda: self.copy_text(d["inf"], "INF name copied")),
                ("Copy details", lambda: self.copy_text(details_text(d), "Details copied")),
                None,
            ])
        items.append(("Backup", self.backup_selected))
        has_pausable = any(d["hwid"] and not d["paused"] and not d["blocked"] for d in rows)
        has_paused = any(d["hwid"] and d["paused"] for d in rows)
        has_blocked = any(d["hwid"] and d["blocked"] for d in rows)
        if has_pausable or has_paused or has_blocked:
            items.append(None)
            if has_pausable:
                items.append(("Pause updates", lambda: self.pause_selected(True)))
            if has_paused:
                items.append(("Resume updates", lambda: self.pause_selected(False)))
            elif has_blocked:
                items.append(("Force resume updates", lambda: self.pause_selected(False)))
        popup_menu(self, (event.x_root, event.y_root), items)

    def copy_text(self, text, message="Copied"):
        self.clipboard_clear()
        self.clipboard_append(text)
        self.status_text.set(message)

    def _selected_or_warn(self, require_hwid=False):
        rows = self.table.selected_rows()
        if require_hwid:
            rows = [d for d in rows if d["hwid"]]
        if not rows:
            notify(
                self, "No devices selected",
                "Select one or more devices first. Ctrl+click or Shift+click selects several at once.",
            )
            return None
        return rows

    def backup_selected(self):
        rows = self._selected_or_warn()
        if rows:
            self._start_backup(rows)

    def backup_all(self):
        if self.devices and ask(
            self, "Back up all drivers",
            f"Back up the driver packages for all {len(self.devices)} devices? This may take several minutes.",
            "Back up",
        ):
            self._start_backup(self.devices)

    def _start_backup(self, rows):
        target_dir = filedialog.askdirectory(parent=self, title="Choose backup destination folder")
        if not target_dir:
            return
        rows = list(rows)
        self._run(
            f"Backing up {len(rows)} device(s)...",
            lambda: backup_drivers(rows, target_dir),
            self._on_backup_done,
        )

    def _on_backup_done(self, result):
        set_dir, manifest, skipped = result
        if not manifest:
            return self._complete_task("Nothing was backed up.", dialog=("Backup failed", "No drivers could be exported."))
        logs = [f"Backed up {len(manifest)} driver(s) to {set_dir}"]
        message = f"{len(manifest)} driver(s) saved to:\n{set_dir}"
        if skipped:
            logs.append(f"Skipped {len(skipped)} device(s) during backup")
            message += "\n\nSkipped:\n" + preview_lines(skipped, indent="")
        self._complete_task(f"Backed up {len(manifest)} driver(s).", logs, ("Backup complete", message))

    def open_restore(self):
        if focus_window(self._restore_window):
            return
        source_dir = filedialog.askdirectory(parent=self, title="Choose backup source folder")
        if not source_dir:
            return
        backups = list_backups(source_dir)
        if not backups:
            return notify(
                self, "No backups found",
                f"No driver backups were found in:\n{source_dir}\n\nSelect a folder created by Backup.",
            )
        blocked = set(self.state_data["paused"]) | self.enforced
        self._restore_window = RestoreDialog(self, backups, blocked, self.theme, self._restore_pairs)

    def _restore_pairs(self, pairs, force_hwids=()):
        def work():
            if force_hwids:
                resume_drivers(force_hwids, self.state_data, force=True)
            return restore_drivers(pairs, self.state_data)

        self._run(
            f"Installing {len(pairs)} driver(s)...", work,
            lambda log: self._complete_task(
                "Restore finished.", log,
                ("Restore complete", "\n".join(log) + "\n\nSome drivers take effect after a restart."),
                refresh=True,
            ),
        )

    def pause_selected(self, pause):
        rows = self._selected_or_warn(require_hwid=True)
        if not rows:
            return

        if pause:
            targets = [d for d in rows if not d["paused"] and not d["blocked"]]
            if not targets:
                return notify(self, "Nothing to pause",
                              "The selected devices are already paused or blocked by policy.")
            if not ask(self, "Pause driver updates",
                       f"Windows Update will stop replacing the drivers for {len(targets)} device(s) until "
                       "you resume them. Windows also won't install new drivers for these devices, "
                       "including a replacement device.", "Pause"):
                return
            self._run("Updating policy...", lambda: pause_drivers(targets, self.state_data),
                      lambda n: self._on_pause_done(n, True, targets))
            return

        targets = [d for d in rows if d["paused"]]
        if targets:
            hwids = [d["hwid"] for d in targets]
            self._run("Resuming updates...", lambda: resume_drivers(hwids, self.state_data),
                      lambda n: self._on_pause_done(n, False, targets))
            return

        blocked = [d for d in rows if d["blocked"]]
        if blocked:
            if confirm_force_resume(
                self, [d["name"] for d in blocked],
                "These devices are blocked by a Windows policy that this tool did not create:",
                "Force resume removes every block on these hardware IDs, including blocks set by "
                "other tools or administrators.",
            ):
                hwids = [d["hwid"] for d in blocked]
                self._run("Force resuming...", lambda: resume_drivers(hwids, self.state_data, force=True),
                          lambda n: self._complete_task(
                              f"Force resumed {len(blocked)} device(s).",
                              [f"Force resumed {len(blocked)} device(s), removed {n} policy entr{'y' if n == 1 else 'ies'}"],
                              refresh=True,
                          ))
            return

        notify(self, "Nothing to resume", "None of the selected devices are paused.")

    def _on_pause_done(self, count, paused, targets):
        verb = "Paused" if paused else "Resumed"
        names = ", ".join(d["name"] for d in targets[:10]) + ("..." if len(targets) > 10 else "")
        self._complete_task(
            f"{verb} {count} device(s).",
            [f"{verb} Windows Update for {count} device(s): {names}"],
            refilter=True,
        )

    def restore_defaults_prompt(self):
        paused = list(self.state_data["paused"].values())
        packages = list(self.state_data["added_packages"])
        policy = self.state_data["policy"] is not None
        if not paused and not packages and not policy:
            return notify(self, "Nothing to reset", "This tool has not changed anything on this computer.")

        lines = ["The following changes made by this tool will be reverted:", ""]
        if paused:
            lines.append(f"Resume Windows Update for {len(paused)} device(s):")
            lines.append(preview_lines([info.get("device") or info.get("value") for info in paused]))
        if packages:
            lines.append(f"Uninstall {len(packages)} driver package(s) installed by Restore:")
            lines.append(preview_lines(packages))
        if policy:
            lines.append("Remove the policy values created by this tool.")
        lines.extend(["", "Backup folders are kept."])
        if ask(self, "Reset to defaults", "\n".join(lines), "Reset", kind="danger"):
            self._run("Reverting changes...", lambda: restore_defaults(self.state_data),
                      lambda log: self._complete_task(
                          "Reset finished.", log, ("Reset complete", "\n".join(log)), refresh=True))

    def export_csv(self):
        rows = self.table.visible_rows()
        if not rows:
            return notify(self, "Nothing to export", "There are no visible rows.")
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        path = filedialog.asksaveasfilename(
            parent=self, defaultextension=".csv",
            filetypes=[("CSV file", "*.csv")],
            initialfile=f"drivers-{stamp}.csv",
        )
        if not path:
            return
        fields = [*BACKUP_FIELDS[:-1], "status", "location"]
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
        except OSError as exc:
            return notify(self, "Export failed", str(exc))
        self.log(f"Exported {len(rows)} row(s) to {path}")
        self.status_text.set(f"Exported {len(rows)} row(s).")

    def open_device_manager(self):
        try:
            os.startfile("devmgmt.msc")
        except OSError as exc:
            notify(self, "Could not open Device Manager", str(exc))

    def show_activity(self):
        if focus_window(self._activity_window):
            return
        sc = self.sc
        win = tk.Toplevel(self)
        win.withdraw()
        win.title("Activity")
        win.transient(self)
        min_w = min(sc(420), max(300, self.winfo_width() - 16))
        min_h = min(sc(260), max(220, self.winfo_height() - 16))
        win.geometry(clamp_geometry(win, f"{sc(740)}x{sc(440)}", min_w, min_h, parent=self))
        win.minsize(min_w, min_h)

        build_header(win, self.theme, "Activity log", "Recorded backup, restore, and policy actions")

        def close():
            self._activity_window = None
            self._activity_text = None
            win.destroy()

        build_footer(win, self.theme, buttons=[
            ("Copy log", lambda: self.copy_text(text.get("1.0", "end-1c"), "Activity log copied"), "normal"),
            ("Close", close, "normal"),
        ])

        card = Card(win, self.theme)
        card.pack(fill="both", expand=True, padx=sc(20))
        text = tk.Text(
            card.body, wrap="none", relief="flat", borderwidth=0, highlightthickness=0,
            padx=sc(12), pady=sc(8), background=self.pal["surface"], foreground=self.pal["text"],
            selectbackground=self.pal["select"], selectforeground=self.pal["text"],
            font=self.theme["fonts"]["mono"],
        )
        attach_scrollbars(card.body, text)
        for line in read_activity():
            text.insert("end", line + "\n")
        text.see("end")
        text.config(state="disabled")

        win.protocol("WM_DELETE_WINDOW", close)
        win.bind("<Escape>", lambda e: close())
        self._activity_window = win
        self._activity_text = text
        style_window(win, self.theme, parent=self)
        win.deiconify()

    def open_about(self):
        notify(
            self, f"About {APP_NAME}",
            f"{APP_NAME} {APP_VERSION}\n\nRecords: {PROGRAM_DATA}",
        )

    def on_close(self):
        ui = {"widths": self.table.get_widths(), "show_info": self._info_visible}
        if self.state() == "normal":
            ui["geometry"] = self.winfo_geometry()
        elif "geometry" in self.ui:
            ui["geometry"] = self.ui["geometry"]
        write_json(UI_FILE, ui, silent=True)
        self.destroy()


if __name__ == "__main__":
    if sys.platform != "win32":
        fatal_exit("Driver Manager runs on Windows only.")
    if sys.getwindowsversion().major < 10:
        fatal_exit("Windows 10 or later is required.")
    if not is_admin():
        elevate()
        sys.exit()
    enable_dpi_awareness()
    App().mainloop()
