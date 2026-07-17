import gc
import logging
import re
import threading

import numpy as np

from faster_whisper import WhisperModel

from app.models import get_speech_model_path


LOGGER = logging.getLogger("voice_game_translator.speech")


class SpeechModelNotInstalledError(RuntimeError):
    pass


COMMON_WHISPER_HALLUCINATIONS = {
    "thank you for watching",
    "thanks for watching",
    "thank you for listening",
    "please subscribe",
    "subscribe to the channel",
    "subtitles by",
    "translated by",
    "amara org",
    "to be continued",
    "the end",
}


def is_common_whisper_hallucination(text):
    normalized = re.sub(r"[^a-z0-9а-яёіїєąćęłńóśźż ]+", " ", text.lower())
    normalized = " ".join(normalized.split())
    return any(
        normalized == phrase or normalized.startswith(f"{phrase} ")
        for phrase in COMMON_WHISPER_HALLUCINATIONS
    )


class SpeechRecognizer:
    def __init__(self):
        self.model = None
        self.model_name = None
        self.device = "cpu"
        self.compute_type = "int8"
        self.last_language_probability = 0.0
        self.last_rejected_segments = 0
        self._model_lock = threading.RLock()

    @staticmethod
    def cuda_available():
        try:
            import ctranslate2

            return ctranslate2.get_cuda_device_count() > 0
        except Exception:
            return False

    def load_model(self, model_name="small"):
        with self._model_lock:
            if self.model and self.model_name == model_name:
                return

            model_path = get_speech_model_path(model_name)
            if model_path is None:
                raise SpeechModelNotInstalledError(
                    f"Whisper {model_name.capitalize()} is not installed. "
                    "Download it in Languages & Models."
                )

            self.unload_model()
            if self.cuda_available():
                try:
                    self._create_model(model_path, model_name, "cuda", "float16")
                    LOGGER.info("Whisper %s loaded on CUDA in FP16", model_name)
                    return
                except Exception as error:
                    LOGGER.warning(
                        "CUDA model loading failed; using CPU: %s", error
                    )
                    self.unload_model()

            self._create_model(model_path, model_name, "cpu", "int8")
            LOGGER.info("Whisper %s loaded on CPU in INT8", model_name)

    def _create_model(self, model_path, model_name, device, compute_type):
        self.model_name = model_name
        self.device = device
        self.compute_type = compute_type
        self.model = WhisperModel(
            str(model_path),
            device=device,
            compute_type=compute_type,
            local_files_only=True,
        )

    def warm_up(self):
        """Prepare GPU kernels before the first real phrase arrives."""
        with self._model_lock:
            if self.model is None or self.device != "cuda":
                return
            segments, _ = self.model.transcribe(
                np.zeros(16000, dtype=np.float32),
                language="en",
                beam_size=1,
                vad_filter=False,
                condition_on_previous_text=False,
                no_speech_threshold=0.1,
            )
            list(segments)

    def unload_model(self):
        with self._model_lock:
            self.model = None
            self.model_name = None
            self.device = "cpu"
            self.compute_type = "int8"
            gc.collect()

    def transcribe(
        self,
        audio_file,
        language=None,
        vad_filter=False,
        strict_speech=False,
    ):
        with self._model_lock:
            if not self.model:
                self.load_model("small")

            try:
                return self._transcribe_once(
                    audio_file,
                    language,
                    vad_filter,
                    strict_speech,
                )
            except RuntimeError as error:
                message = str(error).lower()
                if self.device != "cuda" or not any(
                    marker in message
                    for marker in ("cuda", "cublas", "cudnn")
                ):
                    raise

                model_name = self.model_name or "small"
                model_path = get_speech_model_path(model_name)
                LOGGER.warning(
                    "CUDA transcription failed; retrying on CPU: %s", error
                )
                self.unload_model()
                self._create_model(model_path, model_name, "cpu", "int8")
                return self._transcribe_once(
                    audio_file,
                    language,
                    vad_filter,
                    strict_speech,
                )

    def _transcribe_once(
        self,
        audio_file,
        language,
        vad_filter,
        strict_speech,
    ):

        vad_parameters = None
        if vad_filter:
            vad_parameters = {
                "threshold": 0.65 if strict_speech else 0.5,
                "min_speech_duration_ms": 250 if strict_speech else 0,
                "min_silence_duration_ms": 350,
                "speech_pad_ms": 150 if strict_speech else 400,
            }

        segments, info = self.model.transcribe(
            audio_file,
            language=language if language != "auto" else None,
            vad_filter=vad_filter,
            vad_parameters=vad_parameters,
            condition_on_previous_text=not strict_speech,
            compression_ratio_threshold=2.0 if strict_speech else 2.4,
            log_prob_threshold=-0.75 if strict_speech else -1.0,
            no_speech_threshold=0.45 if strict_speech else 0.6,
            hallucination_silence_threshold=1.0 if strict_speech else None,
        )

        accepted_text = []
        self.last_rejected_segments = 0
        for segment in segments:
            if strict_speech and (
                float(getattr(segment, "no_speech_prob", 0.0)) > 0.45
                or float(getattr(segment, "avg_logprob", 0.0)) < -0.75
                or float(getattr(segment, "compression_ratio", 0.0)) > 2.0
            ):
                self.last_rejected_segments += 1
                continue
            accepted_text.append(segment.text)

        text = " ".join(accepted_text).strip()
        detected_language = getattr(info, "language", language)
        self.last_language_probability = float(
            getattr(info, "language_probability", 0.0) or 0.0
        )

        return text, detected_language
