import os
import subprocess
import sys
from pathlib import Path


REGISTRY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
REGISTRY_NAME = "VoiceGameTranslator"


def _startup_command():
    if getattr(sys, "frozen", False):
        executable = Path(sys.executable).resolve()
        arguments = [str(executable), "--background"]
    else:
        project_root = Path(__file__).resolve().parent.parent
        python = Path(sys.executable).resolve()
        pythonw = python.with_name("pythonw.exe")
        if pythonw.exists():
            python = pythonw
        arguments = [str(python), str(project_root / "main.py"), "--background"]
    return subprocess.list2cmdline(arguments)


def set_autostart(enabled):
    """Enable or disable per-user Windows startup without administrator rights."""
    if os.name != "nt":
        return False

    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REGISTRY_PATH) as key:
        if enabled:
            winreg.SetValueEx(
                key,
                REGISTRY_NAME,
                0,
                winreg.REG_SZ,
                _startup_command(),
            )
        else:
            try:
                winreg.DeleteValue(key, REGISTRY_NAME)
            except FileNotFoundError:
                pass
    return True


def is_autostart_enabled():
    if os.name != "nt":
        return False

    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_PATH) as key:
            value, _value_type = winreg.QueryValueEx(key, REGISTRY_NAME)
        return bool(value)
    except FileNotFoundError:
        return False


def sync_autostart(enabled):
    enabled = bool(enabled)
    if is_autostart_enabled() != enabled:
        set_autostart(enabled)
    return is_autostart_enabled() == enabled
