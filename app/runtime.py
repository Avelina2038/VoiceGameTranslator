import os
import sys
from pathlib import Path


_DLL_DIRECTORY_HANDLES = []


def _candidate_cuda_directories():
    """Return optional CUDA runtime directories from safest to dev fallback."""
    appdata = Path(os.getenv("APPDATA", Path.home())) / "VoiceGameTranslator"
    bundled_roots = [
        appdata / "runtime" / "cuda",
        Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
        / "runtime"
        / "cuda",
    ]

    site_packages = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    packaged_roots = [
        site_packages / "cublas" / "bin",
        site_packages / "cudnn" / "bin",
        site_packages / "cuda_runtime" / "bin",
    ]

    system_roots = [
        Path(r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12.9\bin"),
        Path(r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12.8\bin"),
        # Development fallback on the current PC. Release builds will carry
        # their own runtime and therefore will not depend on DaVinci Resolve.
        Path(r"C:\Program Files\Blackmagic Design\DaVinci Resolve"),
    ]

    directories = []
    for root in (*bundled_roots, *packaged_roots, *system_roots):
        if not root.is_dir():
            continue
        if root in bundled_roots:
            directories.extend(
                path.parent
                for path in root.rglob("*.dll")
                if path.parent not in directories
            )
        elif root not in directories:
            directories.append(root)
    return directories


def configure_acceleration_runtime():
    """Make optional NVIDIA runtime DLLs visible before CTranslate2 imports."""
    directories = _candidate_cuda_directories()
    if not directories:
        return []

    current_path = os.environ.get("PATH", "")
    existing = {item.casefold() for item in current_path.split(os.pathsep) if item}
    additions = []
    for directory in directories:
        text = str(directory)
        if text.casefold() not in existing:
            additions.append(text)
            existing.add(text.casefold())
        if hasattr(os, "add_dll_directory"):
            try:
                _DLL_DIRECTORY_HANDLES.append(os.add_dll_directory(text))
            except OSError:
                pass

    if additions:
        os.environ["PATH"] = os.pathsep.join([*additions, current_path])
    return directories
