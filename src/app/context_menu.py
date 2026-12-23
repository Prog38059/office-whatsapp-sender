"""Windows Explorer right-click context menu (HKCU) and SendTo shortcut manager."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from app.config import (
    APP_NAME,
    CONTEXT_MENU_TEXT,
    REGISTRY_SHELL_KEY,
    SENDTO_LINK_NAME,
    get_resource_path,
    is_frozen,
)


def _default_launch_spec() -> tuple[str, str, str, str]:
    """Return (target_exe, arguments, icon_location, working_dir)."""
    if is_frozen():
        exe = str(Path(sys.executable).resolve())
        return exe, '--send "%1"', f"{exe},0", str(Path(exe).parent)

    python_exe = Path(sys.executable).resolve()
    pythonw = python_exe.with_name("pythonw.exe")
    target = str(pythonw if pythonw.exists() else python_exe)
    main_script = str(Path(__file__).resolve().with_name("main.py"))
    icon_file = get_resource_path("assets/app_icon.ico")
    icon_loc = str(icon_file) if icon_file.exists() else f"{target},0"
    return target, f'"{main_script}" --send "%1"', icon_loc, str(Path(main_script).parents[2])


def _default_sendto_spec() -> tuple[str, str, str, str]:
    """Return (target_exe, arguments, icon_location, working_dir) for SendTo shortcut."""
    if is_frozen():
        exe = str(Path(sys.executable).resolve())
        return exe, "--send", f"{exe},0", str(Path(exe).parent)

    python_exe = Path(sys.executable).resolve()
    pythonw = python_exe.with_name("pythonw.exe")
    target = str(pythonw if pythonw.exists() else python_exe)
    main_script = str(Path(__file__).resolve().with_name("main.py"))
    icon_file = get_resource_path("assets/app_icon.ico")
    icon_loc = str(icon_file) if icon_file.exists() else f"{target},0"
    return target, f'"{main_script}" --send', icon_loc, str(Path(main_script).parents[2])


def is_context_menu_registered() -> bool:
    """Return True if HKCU right-click context menu entry exists."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_SHELL_KEY):
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def register_context_menu(
    *,
    command: str | None = None,
    icon_location: str | None = None,
) -> tuple[bool, str]:
    """Register 'Send via Office WhatsApp' in HKCU (no Administrator rights required)."""
    if sys.platform != "win32":
        return False, "Context menu integration is only supported on Windows."
    import winreg

    target, args, default_icon, _ = _default_launch_spec()
    final_command = command or f'"{target}" {args}'
    final_icon = icon_location or default_icon

    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            REGISTRY_SHELL_KEY,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, CONTEXT_MENU_TEXT)
            winreg.SetValueEx(key, "Icon", 0, winreg.REG_SZ, final_icon)

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            REGISTRY_SHELL_KEY + r"\command",
            0,
            winreg.KEY_SET_VALUE,
        ) as cmd_key:
            winreg.SetValueEx(cmd_key, "", 0, winreg.REG_SZ, final_command)

        return True, f"Registered '{CONTEXT_MENU_TEXT}' in Windows Explorer right-click menu."
    except OSError as exc:
        return False, f"Failed to register context menu: {exc}"


def remove_context_menu() -> tuple[bool, str]:
    """Remove 'Send via Office WhatsApp' entry from HKCU."""
    if sys.platform != "win32":
        return False, "Context menu integration is only supported on Windows."
    import winreg

    try:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, REGISTRY_SHELL_KEY + r"\command")
        except FileNotFoundError:
            pass
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, REGISTRY_SHELL_KEY)
        except FileNotFoundError:
            pass
        return True, "Removed right-click menu entry."
    except OSError as exc:
        return False, f"Failed to remove context menu: {exc}"


def get_sendto_shortcut_path() -> Path:
    """Return path to %APPDATA%\\Microsoft\\Windows\\SendTo\\Office WhatsApp.lnk."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "Microsoft" / "Windows" / "SendTo" / SENDTO_LINK_NAME
    return Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "SendTo" / SENDTO_LINK_NAME


def is_sendto_registered() -> bool:
    """Return True if the Windows SendTo shortcut exists."""
    return get_sendto_shortcut_path().exists()


def register_sendto_shortcut() -> tuple[bool, str]:
    """Create the 'Office WhatsApp.lnk' shortcut in the user's Windows SendTo folder."""
    if sys.platform != "win32":
        return False, "SendTo integration is only supported on Windows."

    link_path = get_sendto_shortcut_path()
    link_path.parent.mkdir(parents=True, exist_ok=True)
    target, args, icon_loc, workdir = _default_sendto_spec()

    env = os.environ.copy()
    env.update(
        {
            "OWS_LNK_PATH": str(link_path),
            "OWS_TARGET": target,
            "OWS_ARGS": args,
            "OWS_ICON": icon_loc,
            "OWS_WORKDIR": workdir,
            "OWS_DESC": APP_NAME,
        }
    )
    ps_script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        "$sc = $ws.CreateShortcut($env:OWS_LNK_PATH); "
        "$sc.TargetPath = $env:OWS_TARGET; "
        "$sc.Arguments = $env:OWS_ARGS; "
        "$sc.IconLocation = $env:OWS_ICON; "
        "$sc.WorkingDirectory = $env:OWS_WORKDIR; "
        "$sc.Description = $env:OWS_DESC; "
        "$sc.Save()"
    )
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=creationflags,
        )
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "Unknown error").strip()
            return False, f"Failed to create SendTo shortcut: {err}"
        return True, f"Created SendTo shortcut: {link_path.name}"
    except Exception as exc:
        return False, f"Failed to create SendTo shortcut: {exc}"


def remove_sendto_shortcut() -> tuple[bool, str]:
    """Delete the 'Office WhatsApp.lnk' shortcut from SendTo folder if present."""
    link_path = get_sendto_shortcut_path()
    try:
        if link_path.exists():
            link_path.unlink()
        return True, "Removed SendTo shortcut."
    except OSError as exc:
        return False, f"Failed to remove SendTo shortcut: {exc}"
