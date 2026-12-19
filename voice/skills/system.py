"""The PC itself: sound, screen, media, apps, Windows settings, power."""
from __future__ import annotations

import ctypes
import difflib
import os
import subprocess
import winreg
from pathlib import Path

from . import skill

_user32 = ctypes.windll.user32


def _speakers():
    from pycaw.pycaw import AudioUtilities
    return AudioUtilities.GetSpeakers().EndpointVolume


@skill(risk="change", quick=True)
def set_volume(level: int | None = None, change: int | None = None, mute: bool | None = None) -> dict:
    """Change the speaker volume.

    Args:
        level: New volume from 0 to 100.
        change: Amount to raise (positive) or lower (negative) the current volume by, e.g. 10 or -10.
        mute: True to mute, False to unmute.
    """
    ep = _speakers()
    if level is not None or change is not None:
        now = round(ep.GetMasterVolumeLevelScalar() * 100)
        target = level if level is not None else now + (change or 0)
        target = max(0, min(100, int(target)))
        ep.SetMasterVolumeLevelScalar(target / 100, None)
        if target > 0 and mute is None:
            ep.SetMute(0, None)
    if mute is not None:
        ep.SetMute(1 if mute else 0, None)
    vol = round(ep.GetMasterVolumeLevelScalar() * 100)
    muted = bool(ep.GetMute())
    return {"volume": vol, "muted": muted, "message": "Muted." if muted else f"Volume {vol}%."}


def _brightness() -> int | None:
    try:
        import win32com.client
        wmi = win32com.client.GetObject(r"winmgmts:\\.\root\WMI")
        for m in wmi.InstancesOf("WmiMonitorBrightness"):
            return int(m.CurrentBrightness)
    except Exception:
        return None
    return None


@skill(risk="change", quick=True)
def set_brightness(level: int | None = None, change: int | None = None) -> dict:
    """Change the brightness of the built-in screen.

    Args:
        level: New brightness from 0 to 100.
        change: Amount to raise (positive) or lower (negative) the current brightness by.
    """
    import win32com.client
    now = _brightness()
    if now is None:
        return {"error": "This screen's brightness can't be changed from Windows (external monitors usually can't)."}
    target = max(0, min(100, int(level if level is not None else now + (change or 0))))
    wmi = win32com.client.GetObject(r"winmgmts:\\.\root\WMI")
    for m in wmi.InstancesOf("WmiMonitorBrightnessMethods"):
        m.WmiSetBrightness(1, target)
    return {"brightness": target, "message": f"Brightness {target}%."}


_MEDIA_KEYS = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "stop": 0xB2}


@skill(risk="change", quick=True)
def media_control(action: str) -> dict:
    """Control whatever music or video is playing.

    Args:
        action: One of play_pause, next, previous, stop.
    """
    vk = _MEDIA_KEYS.get(action.strip().lower().replace(" ", "_").replace("/", "_"))
    if vk is None:
        return {"error": f"Unknown media action {action!r}. Use play_pause, next, previous or stop."}
    _user32.keybd_event(vk, 0, 0, 0)
    _user32.keybd_event(vk, 0, 2, 0)
    return {"message": "Done."}


def _start_menu_apps() -> dict[str, str]:
    """Display name → shortcut path, from both Start menus."""
    roots = [Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
             Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs"]
    apps: dict[str, str] = {}
    for root in roots:
        for p in root.rglob("*.lnk"):
            name = p.stem
            if "uninstall" in name.lower():
                continue
            apps.setdefault(name, str(p))
    return apps


def _store_apps() -> dict[str, str]:
    """Store apps (Settings, Calculator, Photos...) → shell:AppsFolder ids."""
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-StartApps | ForEach-Object { $_.Name + '|' + $_.AppID }"],
                             capture_output=True, text=True, timeout=8, creationflags=0x08000000).stdout
    except Exception:
        return {}
    apps = {}
    for line in out.splitlines():
        if "|" in line:
            name, appid = line.rsplit("|", 1)
            apps[name.strip()] = "shell:AppsFolder\\" + appid.strip()
    return apps


@skill(risk="change", quick=True)
def open_app(name: str) -> dict:
    """Open an installed app by name, like "Spotify", "Word", "Calculator" or "File Explorer".

    Args:
        name: The app's name, roughly as it appears in the Start menu.
    """
    apps = _start_menu_apps()
    apps.update({k: v for k, v in _store_apps().items() if k not in apps})
    lowered = {k.lower(): k for k in apps}
    q = name.strip().lower()
    key = lowered.get(q) or next((lowered[k] for k in lowered if k.startswith(q)), None)
    if key is None:
        close = difflib.get_close_matches(q, list(lowered), n=1, cutoff=0.6)
        key = lowered[close[0]] if close else next((lowered[k] for k in lowered if q in k), None)
    if key is None:
        return {"error": f"No app called {name!r} is installed."}
    os.startfile(apps[key])
    return {"opened": key, "message": f"Opening {key}."}


# Windows Settings pages. The model picks the page; this is the list of what exists.
SETTINGS_PAGES = {
    "display": "ms-settings:display", "night light": "ms-settings:nightlight", "sound": "ms-settings:sound",
    "notifications": "ms-settings:notifications", "focus": "ms-settings:quiethours", "power and battery": "ms-settings:powersleep",
    "battery": "ms-settings:batterysaver", "storage": "ms-settings:storagesense", "multitasking": "ms-settings:multitasking",
    "about this pc": "ms-settings:about", "bluetooth and devices": "ms-settings:bluetooth", "printers": "ms-settings:printers",
    "mouse": "ms-settings:mousetouchpad", "touchpad": "ms-settings:devices-touchpad", "wifi": "ms-settings:network-wifi",
    "network": "ms-settings:network", "vpn": "ms-settings:network-vpn", "airplane mode": "ms-settings:network-airplanemode",
    "personalization": "ms-settings:personalization", "background": "ms-settings:personalization-background",
    "colors and dark mode": "ms-settings:colors", "themes": "ms-settings:themes", "lock screen": "ms-settings:lockscreen",
    "taskbar": "ms-settings:taskbar", "start menu": "ms-settings:personalization-start", "apps": "ms-settings:appsfeatures",
    "default apps": "ms-settings:defaultapps", "startup apps": "ms-settings:startupapps", "accounts": "ms-settings:yourinfo",
    "sign-in options": "ms-settings:signinoptions", "date and time": "ms-settings:dateandtime", "language": "ms-settings:regionlanguage",
    "keyboard": "ms-settings:keyboard", "speech": "ms-settings:speech", "gaming": "ms-settings:gaming-gamebar",
    "accessibility": "ms-settings:easeofaccess", "text size": "ms-settings:easeofaccess-display", "magnifier": "ms-settings:easeofaccess-magnifier",
    "narrator": "ms-settings:easeofaccess-narrator", "privacy": "ms-settings:privacy", "microphone privacy": "ms-settings:privacy-microphone",
    "camera privacy": "ms-settings:privacy-webcam", "location": "ms-settings:privacy-location", "windows update": "ms-settings:windowsupdate",
    "security": "windowsdefender:", "backup": "ms-settings:backup", "recovery": "ms-settings:recovery", "mobile hotspot": "ms-settings:network-mobilehotspot",
}


@skill(risk="change", quick=True)
def open_windows_settings(page: str) -> dict:
    """Open a page of Windows Settings, like wifi, bluetooth, display, sound, storage or windows update.

    Args:
        page: What the page is about.
    """
    q = page.strip().lower()
    key = q if q in SETTINGS_PAGES else next((k for k in SETTINGS_PAGES if q in k or k in q), None)
    if key is None:
        close = difflib.get_close_matches(q, list(SETTINGS_PAGES), n=1, cutoff=0.4)
        key = close[0] if close else None
    uri = SETTINGS_PAGES.get(key, "ms-settings:")
    os.startfile(uri)
    return {"opened": key or "Settings", "message": f"Opening {key or 'Settings'} settings."}


@skill(risk="change", quick=True)
def set_dark_mode(on: bool) -> dict:
    """Switch Windows and apps between dark mode and light mode.

    Args:
        on: True for dark mode, False for light mode.
    """
    path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "AppsUseLightTheme", 0, winreg.REG_DWORD, 0 if on else 1)
        winreg.SetValueEx(k, "SystemUsesLightTheme", 0, winreg.REG_DWORD, 0 if on else 1)
    # Tell open windows the theme changed.
    _user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, ctypes.c_wchar_p("ImmersiveColorSet"), 2, 1000, None)
    return {"message": "Dark mode on." if on else "Light mode on."}


@skill(risk="change", quick=True)
def lock_pc() -> dict:
    """Lock the PC (the user signs back in to continue)."""
    _user32.LockWorkStation()
    return {"message": "Locked."}


class _Power(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_byte), ("BatteryFlag", ctypes.c_byte), ("BatteryLifePercent", ctypes.c_byte),
                ("SystemStatusFlag", ctypes.c_byte), ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]


@skill(risk="read", quick=True)
def pc_status() -> dict:
    """Check the PC's battery, charging, volume, brightness, memory and disk space."""
    import shutil
    p = _Power()
    ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(p))
    status: dict = {}
    if p.BatteryLifePercent != 255:
        status["battery_percent"] = p.BatteryLifePercent
        status["charging"] = p.ACLineStatus == 1
        if p.BatteryLifeTime not in (0xFFFFFFFF, 4294967295):
            status["battery_minutes_left"] = p.BatteryLifeTime // 60
    try:
        ep = _speakers()
        status["volume"] = round(ep.GetMasterVolumeLevelScalar() * 100)
        status["muted"] = bool(ep.GetMute())
    except Exception:
        pass
    b = _brightness()
    if b is not None:
        status["brightness"] = b

    class _Mem(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong), ("a", ctypes.c_ulonglong), ("b", ctypes.c_ulonglong),
                    ("c", ctypes.c_ulonglong), ("d", ctypes.c_ulonglong), ("e", ctypes.c_ulonglong)]
    m = _Mem(dwLength=ctypes.sizeof(_Mem))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    status["memory_used_percent"] = m.dwMemoryLoad
    du = shutil.disk_usage("C:\\")
    status["disk_c_free_gb"] = round(du.free / 1e9, 1)
    parts = []
    if "battery_percent" in status:
        parts.append(f"Battery {status['battery_percent']}%{', charging' if status['charging'] else ''}")
    if "volume" in status:
        parts.append("sound muted" if status["muted"] else f"volume {status['volume']}%")
    if "brightness" in status:
        parts.append(f"brightness {status['brightness']}%")
    parts.append(f"{status['disk_c_free_gb']} GB free on C:")
    status["message"] = ", ".join(parts) + "."
    return status
