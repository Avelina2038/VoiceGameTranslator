# Voice Game Translator 1.0

Voice Game Translator is a Windows desktop app for offline translation while
playing games, watching streams, or chatting. Speech recognition and language
models are downloaded once and then work without sending voice, screenshots, or
text to an online translation service.

## Main features

- Voice translator with a configurable global hotkey.
- Full-screen OCR translator with game-chat filtering and an in-game overlay.
- Continuous translation of audio from a selected application or output device.
- Text translator with clipboard, file, and voice-dictation input.
- Offline Whisper speech recognition and Argos Translate language packages.
- Download progress, cancellation, deletion, and disk-usage reporting for models.
- Movable overlay, sound notifications, system tray mode, and Windows autostart.
- English, Russian, Polish, and Ukrainian interface languages.

## Installation

Run `VoiceGameTranslator-Setup-1.0.0.exe` and follow the setup wizard. On the
first app launch, choose the interface language, microphone, recognition model,
and first translation direction. The required models are downloaded once.

Whisper Small is recommended for gaming speech. Tiny uses less memory but is
less accurate with slang and fast speech.

## Privacy and offline use

Recognition and translation run on the computer. Internet access is needed only
to download the selected offline models. Settings and translation history are
stored in `%APPDATA%\VoiceGameTranslator`.

## Compatibility notes

- Windows 10 or newer, 64-bit.
- Borderless-windowed mode usually gives overlays the best compatibility.
- Some anti-cheat systems block simulated paste or overlays. Clipboard-only
  operation remains available.
- GPU acceleration is used when a compatible local CUDA runtime is available;
  otherwise the application automatically uses the CPU.
