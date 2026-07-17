import threading

import numpy as np
import sounddevice as sd
from scipy.io.wavfile import write


class AudioRecordingError(RuntimeError):
    """A user-facing microphone or recording problem."""

    def __init__(self, message_key, fallback_message):
        super().__init__(fallback_message)
        self.message_key = message_key


class RecordingTooShortError(AudioRecordingError):
    pass


class SilentRecordingError(AudioRecordingError):
    pass


class AudioRecorder:
    MIN_DURATION_SECONDS = 0.45
    SILENCE_RMS_THRESHOLD = 0.0015
    SILENCE_PEAK_THRESHOLD = 0.008

    def __init__(self, sample_rate=16000):
        self.sample_rate = sample_rate
        self.recording = False
        self.audio_data = []
        self.stream = None
        self.stream_status = None
        self._lock = threading.RLock()

    def _validate_input_device(self, device):
        try:
            sd.check_input_settings(
                device=device,
                channels=1,
                samplerate=self.sample_rate,
                dtype="float32",
            )
        except Exception as error:
            raise AudioRecordingError(
                "microphone_unavailable",
                "The selected microphone is unavailable or does not support "
                "voice recording. Choose another microphone in Settings."
            ) from error

    @staticmethod
    def _close_stream(stream, abort=False):
        if stream is None:
            return

        try:
            if abort:
                stream.abort()
            else:
                stream.stop()
        finally:
            stream.close()

    def start(self, device=None):
        with self._lock:
            if self.recording or self.stream is not None:
                raise AudioRecordingError(
                    "recording_already_active",
                    "Voice recording is already active.",
                )

            self._validate_input_device(device)
            self.audio_data = []
            self.stream_status = None

            def callback(indata, frames, time_info, status):
                del frames, time_info
                if status:
                    self.stream_status = str(status)
                if self.recording:
                    self.audio_data.append(indata.copy())

            stream = None
            try:
                stream = sd.InputStream(
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="float32",
                    callback=callback,
                    device=device,
                )
                self.stream = stream
                self.recording = True
                stream.start()
            except Exception as error:
                self.recording = False
                self.stream = None
                self.audio_data = []
                try:
                    self._close_stream(stream, abort=True)
                except Exception:
                    pass
                raise AudioRecordingError(
                    "microphone_open_failed",
                    "The microphone could not be opened. Check that it is "
                    "connected and not blocked by Windows privacy settings."
                ) from error

    def stop(self, filename):
        with self._lock:
            if not self.recording and self.stream is None:
                raise AudioRecordingError(
                    "recording_not_active",
                    "Voice recording is not active.",
                )

            self.recording = False
            stream = self.stream
            self.stream = None

        try:
            self._close_stream(stream)
        except Exception as error:
            raise AudioRecordingError(
                "microphone_stopped",
                "The microphone stopped unexpectedly. Please try again."
            ) from error

        with self._lock:
            chunks = self.audio_data
            self.audio_data = []

        if not chunks:
            raise SilentRecordingError(
                "no_sound_recorded",
                "No sound was recorded. Check the selected microphone."
            )

        audio = np.concatenate(chunks, axis=0).reshape(-1).astype(np.float32)
        duration = len(audio) / float(self.sample_rate)

        if duration < self.MIN_DURATION_SECONDS:
            raise RecordingTooShortError(
                "recording_too_short",
                "The recording was too short. Hold the recording for at least "
                "half a second and try again."
            )

        rms = float(np.sqrt(np.mean(np.square(audio), dtype=np.float64)))
        peak = float(np.max(np.abs(audio)))
        if (
            rms < self.SILENCE_RMS_THRESHOLD
            and peak < self.SILENCE_PEAK_THRESHOLD
        ):
            raise SilentRecordingError(
                "silence_recorded",
                "Only silence was recorded. Check the microphone and try again."
            )

        pcm_audio = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)
        write(filename, self.sample_rate, pcm_audio)
        return True

    def abort(self):
        """Stop immediately and discard the current recording."""
        with self._lock:
            self.recording = False
            stream = self.stream
            self.stream = None
            self.audio_data = []

        try:
            self._close_stream(stream, abort=True)
        except Exception:
            pass


def get_microphones():
    try:
        devices = sd.query_devices()
    except Exception:
        return []

    result = []
    for index, device in enumerate(devices):
        if int(device.get("max_input_channels", 0)) > 0:
            result.append({
                "index": index,
                "name": str(device.get("name", f"Microphone {index}")),
            })

    return result
