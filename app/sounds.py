import sys
from pathlib import Path

from PySide6.QtCore import QObject, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer


def resource_path(relative_path: str) -> Path:
    """Return an asset path in development and in a PyInstaller bundle."""
    bundle_dir = getattr(sys, "_MEIPASS", None)
    base_dir = Path(bundle_dir) if bundle_dir else Path(__file__).resolve().parent.parent
    return base_dir / relative_path


class SoundManager(QObject):
    SOUND_FILES = {
        "record_start": "assets/sounds/record_start.mp3",
        "processing": "assets/sounds/processing.mp3",
        "done": "assets/sounds/done.mp3",
        "denied": "assets/sounds/denied.mp3",
    }

    def __init__(self, enabled=True, volume=70, parent=None):
        super().__init__(parent)
        self.enabled = bool(enabled)
        self.players = {}
        self.audio_outputs = {}

        for name, relative_path in self.SOUND_FILES.items():
            audio_output = QAudioOutput(self)
            player = QMediaPlayer(self)
            player.setAudioOutput(audio_output)
            player.setSource(QUrl.fromLocalFile(str(resource_path(relative_path))))

            self.audio_outputs[name] = audio_output
            self.players[name] = player

        self.set_volume(volume)

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        if not self.enabled:
            self.stop()

    def set_volume(self, volume):
        normalized_volume = max(0, min(100, int(volume))) / 100
        for audio_output in self.audio_outputs.values():
            audio_output.setVolume(normalized_volume)

    def stop(self):
        for player in self.players.values():
            player.stop()

    def play(self, name):
        if not self.enabled or name not in self.players:
            return

        self.stop()
        player = self.players[name]
        player.setPosition(0)
        player.play()
