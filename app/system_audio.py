import math
import threading
from collections import deque

import numpy as np
import pyaudiowpatch as pyaudio
from scipy.signal import resample_poly


TARGET_SAMPLE_RATE = 16000


class SystemAudioCaptureError(RuntimeError):
    pass


def get_loopback_devices():
    """Return output devices that Windows exposes as WASAPI loopbacks."""
    devices = []
    try:
        with pyaudio.PyAudio() as audio:
            default_index = None
            try:
                default_index = int(
                    audio.get_default_wasapi_loopback()["index"]
                )
            except Exception:
                pass

            for device in audio.get_loopback_device_info_generator():
                devices.append(
                    {
                        "index": int(device["index"]),
                        "name": str(device["name"]).replace(
                            " [Loopback]", ""
                        ),
                        "channels": max(
                            1, min(2, int(device["maxInputChannels"]))
                        ),
                        "sample_rate": int(device["defaultSampleRate"]),
                        "default": int(device["index"]) == default_index,
                    }
                )
    except Exception as error:
        raise SystemAudioCaptureError(str(error)) from error
    return devices


class SystemAudioListener:
    """Capture system output and emit speech-sized mono 16 kHz chunks."""

    MIN_RMS = 0.007
    MIN_PHRASE_SECONDS = 0.75
    MAX_PHRASE_SECONDS = 12.0
    END_SILENCE_SECONDS = 0.85
    PRE_ROLL_SECONDS = 0.25

    def __init__(self):
        self._thread = None
        self._stop_event = threading.Event()
        self._running = False

    @property
    def running(self):
        return self._running

    def start(self, device_index, on_segment, on_error=None):
        if self._running:
            raise SystemAudioCaptureError(
                "System audio listening is already running."
            )
        self._stop_event.clear()
        self._running = True
        self._thread = threading.Thread(
            target=self._capture_loop,
            args=(int(device_index), on_segment, on_error),
            daemon=True,
            name="system-audio-loopback",
        )
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.5)
        self._thread = None

    @staticmethod
    def _to_mono_16k(raw_data, channels, source_rate):
        samples = np.frombuffer(raw_data, dtype=np.int16)
        if not samples.size:
            return np.empty(0, dtype=np.float32)
        usable = samples.size - (samples.size % channels)
        samples = samples[:usable].reshape(-1, channels).astype(np.float32)
        mono = samples.mean(axis=1) / 32768.0
        if source_rate != TARGET_SAMPLE_RATE:
            divisor = math.gcd(int(source_rate), TARGET_SAMPLE_RATE)
            mono = resample_poly(
                mono,
                TARGET_SAMPLE_RATE // divisor,
                int(source_rate) // divisor,
            ).astype(np.float32, copy=False)
        return mono

    def _capture_loop(self, device_index, on_segment, on_error):
        phrase = []
        active = False
        silent_samples = 0
        noise_floor = 0.001

        try:
            with pyaudio.PyAudio() as audio:
                device = audio.get_device_info_by_index(device_index)
                if not device.get("isLoopbackDevice"):
                    raise SystemAudioCaptureError(
                        "The selected device is not a WASAPI loopback device."
                    )

                channels = max(1, min(2, int(device["maxInputChannels"])))
                source_rate = int(device["defaultSampleRate"])
                frames_per_buffer = max(512, int(source_rate * 0.04))
                pre_roll_chunks = max(
                    1,
                    int(self.PRE_ROLL_SECONDS / (frames_per_buffer / source_rate)),
                )
                pre_roll = deque(maxlen=pre_roll_chunks)

                with audio.open(
                    format=pyaudio.paInt16,
                    channels=channels,
                    rate=source_rate,
                    frames_per_buffer=frames_per_buffer,
                    input=True,
                    input_device_index=device_index,
                ) as stream:
                    while not self._stop_event.is_set():
                        raw_data = stream.read(
                            frames_per_buffer,
                            exception_on_overflow=False,
                        )
                        chunk = self._to_mono_16k(
                            raw_data,
                            channels,
                            source_rate,
                        )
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
                        if rms < threshold:
                            silent_samples += chunk.size
                        else:
                            silent_samples = 0

                        phrase_seconds = (
                            sum(part.size for part in phrase)
                            / TARGET_SAMPLE_RATE
                        )
                        silence_seconds = silent_samples / TARGET_SAMPLE_RATE
                        should_emit = (
                            phrase_seconds >= self.MAX_PHRASE_SECONDS
                            or (
                                phrase_seconds >= self.MIN_PHRASE_SECONDS
                                and silence_seconds >= self.END_SILENCE_SECONDS
                            )
                        )
                        if should_emit:
                            audio_segment = np.concatenate(phrase).astype(
                                np.float32,
                                copy=False,
                            )
                            on_segment(audio_segment)
                            phrase = []
                            pre_roll.clear()
                            active = False
                            silent_samples = 0

                    if phrase:
                        duration = sum(part.size for part in phrase) / TARGET_SAMPLE_RATE
                        if duration >= self.MIN_PHRASE_SECONDS:
                            on_segment(
                                np.concatenate(phrase).astype(
                                    np.float32,
                                    copy=False,
                                )
                            )
        except Exception as error:
            if not self._stop_event.is_set() and on_error:
                on_error(str(error))
        finally:
            self._running = False
