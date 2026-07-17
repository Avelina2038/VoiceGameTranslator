import tempfile
import unittest
from pathlib import Path

import numpy as np
from scipy.io.wavfile import read as read_wav

from app.models import format_bytes
from app.recorder import AudioRecorder, RecordingTooShortError, SilentRecordingError
from app.screen_translate import _is_game_chat_line, _is_ignored_screen_text
from app.translations import TRANSLATIONS, tr
from app.translator import _normalize_english_game_message


class _FakeStream:
    def stop(self):
        pass

    def close(self):
        pass


class LocalizationTests(unittest.TestCase):
    def test_all_languages_have_the_same_keys(self):
        expected = set(TRANSLATIONS["en"])
        for language, values in TRANSLATIONS.items():
            self.assertEqual(expected, set(values), language)

    def test_translation_formatting(self):
        self.assertIn("7", tr("en", "wizard_step", step=2, total=7))


class GameTextTests(unittest.TestCase):
    def test_valorant_chat_is_detected(self):
        self.assertTrue(_is_game_chat_line("(Team) Viper: nt"))
        self.assertTrue(_is_game_chat_line("Maatijit: VIPER UR BLIND"))

    def test_performance_hud_is_not_chat(self):
        self.assertTrue(_is_ignored_screen_text("FPS: 192"))
        self.assertFalse(_is_game_chat_line("FPS: 192"))
        self.assertFalse(_is_game_chat_line("YNLA: SKYE"))

    def test_gaming_slang_is_expanded(self):
        normalized = _normalize_english_game_message(
            "VIPER UR BLIND HOW DID U NOT SEE MY IN PLAN"
        )
        self.assertIn("Agent Viper", normalized)
        self.assertIn("your flash ability", normalized)
        self.assertIn("me at the bomb site", normalized)


class RecorderTests(unittest.TestCase):
    @staticmethod
    def _prepared_recorder(samples):
        recorder = AudioRecorder(sample_rate=16000)
        recorder.recording = True
        recorder.stream = _FakeStream()
        recorder.audio_data = [samples.reshape(-1, 1).astype(np.float32)]
        return recorder

    def test_short_recording_is_rejected(self):
        recorder = self._prepared_recorder(np.ones(1000, dtype=np.float32) * 0.1)
        with self.assertRaises(RecordingTooShortError):
            recorder.stop(Path(tempfile.gettempdir()) / "vgt-short.wav")

    def test_silence_is_rejected(self):
        recorder = self._prepared_recorder(np.zeros(16000, dtype=np.float32))
        with self.assertRaises(SilentRecordingError):
            recorder.stop(Path(tempfile.gettempdir()) / "vgt-silent.wav")

    def test_valid_recording_is_written_as_pcm16(self):
        tone = np.sin(np.linspace(0, 100, 16000, dtype=np.float32)) * 0.2
        recorder = self._prepared_recorder(tone)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "voice.wav"
            self.assertTrue(recorder.stop(path))
            sample_rate, audio = read_wav(path)
            self.assertEqual(16000, sample_rate)
            self.assertEqual(np.int16, audio.dtype)


class ModelDisplayTests(unittest.TestCase):
    def test_format_bytes(self):
        self.assertEqual("1.0 MB", format_bytes(1024 * 1024))


if __name__ == "__main__":
    unittest.main()
