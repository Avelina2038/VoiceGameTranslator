# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files


ROOT = Path(SPECPATH).resolve()

datas = [
    (str(ROOT / "assets"), "assets"),
]
binaries = []
hiddenimports = [
    "PySide6.QtMultimedia",
    "PySide6.QtSvg",
    "onnxruntime.capi._pybind_state",
    "scipy.signal",
]

for package in (
    "argostranslate",
    "rapidocr",
    "minisbd",
    "wordfreq",
    "pyaudiowpatch",
    "sounddevice",
    "hf_xet",
):
    package_datas, package_binaries, package_hidden = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hidden

native_publish = ROOT / "native" / "ProcessAudioCapture" / "publish"
for native_file in native_publish.iterdir():
    if native_file.suffix.lower() in {".exe", ".dll", ".json"}:
        datas.append(
            (
                str(native_file),
                "native/ProcessAudioCapture/publish",
            )
        )

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "matplotlib",
        "pandas",
        "spacy",
        "thinc",
        "blis",
        "tkinter",
    ],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="VoiceGameTranslator",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "icons" / "app.ico"),
    version=str(ROOT / "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="VoiceGameTranslator",
)
