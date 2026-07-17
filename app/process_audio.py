import ctypes
import os
import subprocess
import sys
import threading
from collections import deque
from ctypes import wintypes
from pathlib import Path

import numpy as np


TARGET_SAMPLE_RATE = 16000


class ProcessAudioCaptureError(RuntimeError):
    pass


def _process_details(process_id):
    """Return (parent pid, executable name) without external utilities."""
    kernel32 = ctypes.windll.kernel32
    ntdll = ctypes.windll.ntdll
    process_query_limited_information = 0x1000

    class ProcessBasicInformation(ctypes.Structure):
        _fields_ = [
            ("Reserved1", ctypes.c_void_p),
            ("PebBaseAddress", ctypes.c_void_p),
            ("Reserved2_0", ctypes.c_void_p),
            ("Reserved2_1", ctypes.c_void_p),
            ("UniqueProcessId", ctypes.c_size_t),
            ("InheritedFromUniqueProcessId", ctypes.c_size_t),
        ]

    kernel32.OpenProcess.argtypes = [
        wintypes.DWORD, wintypes.BOOL, wintypes.DWORD
    ]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    ntdll.NtQueryInformationProcess.argtypes = [
        wintypes.HANDLE,
        wintypes.ULONG,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
    ]
    ntdll.NtQueryInformationProcess.restype = wintypes.LONG

    handle = kernel32.OpenProcess(
        process_query_limited_information, False, int(process_id)
    )
    if not handle:
        return 0, ""
    try:
        info = ProcessBasicInformation()
        returned = wintypes.ULONG()
        status = ntdll.NtQueryInformationProcess(
            handle,
            0,
            ctypes.byref(info),
            ctypes.sizeof(info),
            ctypes.byref(returned),
        )
        parent_pid = (
            int(info.InheritedFromUniqueProcessId) if status == 0 else 0
        )
        size = wintypes.DWORD(32768)
        path_buffer = ctypes.create_unicode_buffer(size.value)
        name = ""
        if kernel32.QueryFullProcessImageNameW(
            handle, 0, path_buffer, ctypes.byref(size)
        ):
            name = Path(path_buffer.value).stem.lower()
        return parent_pid, name
    finally:
        kernel32.CloseHandle(handle)


def resolve_process_capture_root(process_id):
    """Include a game's wrapper parent, e.g. VALORANT.exe + its renderer."""
    current_pid = int(process_id)
    _parent, current_name = _process_details(current_pid)
    for _ in range(3):
        parent_pid, child_name = _process_details(current_pid)
        if not parent_pid:
            break
        _grandparent, parent_name = _process_details(parent_pid)
        if not child_name or not parent_name:
            break
        related = (
            child_name == parent_name
            or child_name.startswith(parent_name)
            or parent_name.startswith(child_name)
        )
        if not related:
            break
        current_pid = parent_pid
        current_name = parent_name
    return current_pid


def _helper_path():
    bundle_dir = getattr(sys, "_MEIPASS", None)
    root = Path(bundle_dir) if bundle_dir else Path(__file__).resolve().parent.parent
    return root / "native" / "ProcessAudioCapture" / "publish" / "ProcessAudioCapture.exe"


def get_capturable_windows(exclude_pid=None):
    """Return visible top-level windows in Windows z-order."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [
        wintypes.DWORD, wintypes.BOOL, wintypes.DWORD
    ]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    result = []
    process_query_limited_information = 0x1000

    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        title_buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title_buffer, length + 1)
        title = title_buffer.value.strip()
        if not title:
            return True

        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pid_value = int(pid.value)
        if not pid_value or pid_value == exclude_pid:
            return True

        executable = "application"
        handle = kernel32.OpenProcess(
            process_query_limited_information, False, pid_value
        )
        if handle:
            try:
                size = wintypes.DWORD(32768)
                path_buffer = ctypes.create_unicode_buffer(size.value)
                if kernel32.QueryFullProcessImageNameW(
                    handle, 0, path_buffer, ctypes.byref(size)
                ):
                    executable = Path(path_buffer.value).name
            finally:
                kernel32.CloseHandle(handle)

        result.append(
            {
                "hwnd": int(hwnd),
                "pid": pid_value,
                "exe": executable,
                "title": title,
                "label": f"[{executable}]: {title}",
            }
        )
        return True

    callback_ref = enum_proc_type(callback)
    user32.EnumWindows(callback_ref, 0)
    return result


def get_foreground_application(exclude_pid=None):
    """Return the highest z-order user window, excluding this application."""
    windows = get_capturable_windows(exclude_pid=exclude_pid)
    return windows[0] if windows else None


def get_fullscreen_application(exclude_pid=None):
    """Return the highest z-order window that covers its monitor."""
    user32 = ctypes.windll.user32
    monitor_default_to_nearest = 2

    class MonitorInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    for window in get_capturable_windows(exclude_pid=exclude_pid):
        rect = wintypes.RECT()
        if not user32.GetWindowRect(window["hwnd"], ctypes.byref(rect)):
            continue
        monitor = user32.MonitorFromWindow(
            window["hwnd"], monitor_default_to_nearest
        )
        info = MonitorInfo()
        info.cbSize = ctypes.sizeof(MonitorInfo)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            continue
        tolerance = 3
        if (
            rect.left <= info.rcMonitor.left + tolerance
            and rect.top <= info.rcMonitor.top + tolerance
            and rect.right >= info.rcMonitor.right - tolerance
            and rect.bottom >= info.rcMonitor.bottom - tolerance
        ):
            return window
    return None


class ProcessAudioListener:
    """Capture only one Windows process tree and emit speech-sized chunks."""

    MIN_RMS = 0.007
    MIN_PHRASE_SECONDS = 0.75
    MAX_PHRASE_SECONDS = 12.0
    END_SILENCE_SECONDS = 0.85
    PRE_ROLL_SECONDS = 0.25

    def __init__(self):
        self._thread = None
        self._stop_event = threading.Event()
        self._process = None
        self._running = False

    @property
    def running(self):
        return self._running

    def start(self, process_id, on_segment, on_error=None):
        if self._running:
            raise ProcessAudioCaptureError(
                "Application audio listening is already running."
            )
        if not process_id:
            raise ProcessAudioCaptureError("No application was selected.")
        helper = _helper_path()
        if not helper.exists():
            raise ProcessAudioCaptureError(
                "The application audio capture component is missing."
            )
        self._stop_event.clear()
        self._running = True
        self._thread = threading.Thread(
            target=self._capture_loop,
            args=(int(process_id), on_segment, on_error, helper),
            daemon=True,
            name="process-audio-loopback",
        )
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        process = self._process
        if process and process.poll() is None:
            process.terminate()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.5)
        if process and process.poll() is None:
            process.kill()
        self._process = None
        self._thread = None

    def _capture_loop(self, process_id, on_segment, on_error, helper):
        phrase = []
        active = False
        silent_samples = 0
        noise_floor = 0.001
        pre_roll = deque(maxlen=max(1, int(self.PRE_ROLL_SECONDS / 0.1)))

        try:
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._process = subprocess.Popen(
                [str(helper), str(process_id)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=creation_flags,
            )
            ready = self._process.stderr.readline().decode("utf-8", "replace").strip()
            if not ready.startswith("READY"):
                raise ProcessAudioCaptureError(
                    ready.removeprefix("ERROR ") or "Application audio capture failed."
                )

            while not self._stop_event.is_set():
                raw = self._process.stdout.read(3200)
                if not raw:
                    if self._process.poll() is not None:
                        details = self._process.stderr.read().decode(
                            "utf-8", "replace"
                        ).strip()
                        raise ProcessAudioCaptureError(
                            details.removeprefix("ERROR ")
                            or "The selected application stopped producing audio."
                        )
                    continue
                chunk = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                if not chunk.size:
                    continue
                rms = float(np.sqrt(np.mean(np.square(chunk))))
                threshold = max(self.MIN_RMS, noise_floor * 2.6)

                if not active:
                    if rms >= threshold:
                        active = True
                        phrase = list(pre_roll)
                        phrase.append(chunk)
                        silent_samples = 0
                    else:
                        noise_floor = 0.98 * noise_floor + 0.02 * rms
                        pre_roll.append(chunk)
                    continue

                phrase.append(chunk)
                silent_samples = silent_samples + chunk.size if rms < threshold else 0
                phrase_seconds = sum(part.size for part in phrase) / TARGET_SAMPLE_RATE
                silence_seconds = silent_samples / TARGET_SAMPLE_RATE
                if (
                    phrase_seconds >= self.MAX_PHRASE_SECONDS
                    or (
                        phrase_seconds >= self.MIN_PHRASE_SECONDS
                        and silence_seconds >= self.END_SILENCE_SECONDS
                    )
                ):
                    on_segment(np.concatenate(phrase).astype(np.float32, copy=False))
                    phrase = []
                    pre_roll.clear()
                    active = False
                    silent_samples = 0

            if phrase:
                duration = sum(part.size for part in phrase) / TARGET_SAMPLE_RATE
                if duration >= self.MIN_PHRASE_SECONDS:
                    on_segment(np.concatenate(phrase).astype(np.float32, copy=False))
        except Exception as error:
            if not self._stop_event.is_set() and on_error:
                on_error(str(error))
        finally:
            process = self._process
            if process and process.poll() is None:
                process.terminate()
            self._process = None
            self._running = False
