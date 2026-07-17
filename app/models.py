import shutil
import tempfile
from pathlib import Path

import argostranslate.package
import argostranslate.translate
import requests
from faster_whisper.utils import download_model as find_cached_whisper_model
from hf_xet import XetFileInfo
from huggingface_hub import HfApi, get_hf_file_metadata, hf_hub_download, hf_hub_url
from huggingface_hub.utils._xet import get_xet_session, xet_headers_without_auth

from app.config import SPEECH_MODELS_DIR


LANGUAGES = {
    "ru": "Russian",
    "en": "English",
    "pl": "Polish",
    "uk": "Ukrainian",
    "de": "German",
    "fr": "French",
    "es": "Spanish",
    "it": "Italian",
    "tr": "Turkish",
    "cs": "Czech",
}

SPEECH_MODELS = {
    "tiny": "~75 MB",
    "base": "~142 MB",
    "small": "~462 MB",
}

SPEECH_REPOSITORIES = {
    "tiny": "Systran/faster-whisper-tiny",
    "base": "Systran/faster-whisper-base",
    "small": "Systran/faster-whisper-small",
}

WHISPER_FILE_NAMES = {
    "config.json",
    "preprocessor_config.json",
    "model.bin",
    "tokenizer.json",
    "vocabulary.json",
    "vocabulary.txt",
}

_LEGACY_SPEECH_PATHS = {}


class DownloadCancelledError(RuntimeError):
    pass


def _directory_size(path):
    path = Path(path)
    if not path.exists():
        return 0
    return sum(
        file.stat().st_size
        for file in path.rglob("*")
        if file.is_file()
    )


def format_bytes(size):
    size = float(max(0, size))
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}"
        size /= 1024


def _valid_speech_model(path):
    path = Path(path)
    return all(
        (path / file_name).exists()
        for file_name in ("config.json", "model.bin", "tokenizer.json")
    )


def get_speech_model_path(model_name, include_legacy=True):
    local_path = SPEECH_MODELS_DIR / model_name
    if _valid_speech_model(local_path):
        return local_path

    if not include_legacy:
        return None

    if model_name not in _LEGACY_SPEECH_PATHS:
        try:
            cached = find_cached_whisper_model(
                model_name,
                local_files_only=True,
            )
            cached_path = Path(cached)
            _LEGACY_SPEECH_PATHS[model_name] = (
                cached_path if _valid_speech_model(cached_path) else None
            )
        except Exception:
            _LEGACY_SPEECH_PATHS[model_name] = None

    return _LEGACY_SPEECH_PATHS[model_name]


def is_speech_model_installed(model_name):
    return get_speech_model_path(model_name) is not None


def get_speech_model_size(model_name):
    path = get_speech_model_path(model_name)
    return _directory_size(path) if path else 0


def _whisper_remote_files(model_name):
    repo_id = SPEECH_REPOSITORIES[model_name]
    info = HfApi().model_info(repo_id, files_metadata=True)
    files = []
    for sibling in info.siblings:
        file_name = sibling.rfilename
        if Path(file_name).name not in WHISPER_FILE_NAMES:
            continue
        size = int(sibling.size or 0)
        files.append((file_name, size))
    if not files or not any(name == "model.bin" for name, _ in files):
        raise RuntimeError("The speech model files could not be found.")
    return repo_id, files


def _download_xet_file(
    repo_id,
    file_name,
    target_path,
    expected_size,
    progress_callback=None,
    cancel_event=None,
):
    """Download a Hugging Face Xet file with real byte progress."""
    headers = {"user-agent": "VoiceGameTranslator/1.0"}
    metadata = get_hf_file_metadata(
        hf_hub_url(repo_id, file_name),
        headers=headers,
    )
    if metadata.xet_file_data is None:
        return False

    file_size = int(metadata.size or expected_size or 0)
    if not file_size:
        return False

    incomplete_path = target_path.with_suffix(target_path.suffix + ".incomplete")
    incomplete_path.unlink(missing_ok=True)
    group_holder = {}

    def on_progress(report, _item_reports):
        if cancel_event and cancel_event.is_set():
            task = group_holder.get("task")
            if task is not None:
                task.cancel()
            group = group_holder.get("group")
            if group is not None:
                group.abort()
            return

        # Xet's logical completion counter can stay at zero until the final
        # assembly. Its transfer counter is the live network byte count.
        transferred = int(report.total_transfer_bytes_completed)
        assembled = int(report.total_bytes_completed)
        current = min(file_size, max(transferred, assembled))
        if progress_callback:
            progress_callback(current, file_size)

    session = get_xet_session()
    try:
        with session.new_file_download_group(
            token_refresh_url=metadata.xet_file_data.refresh_route,
            token_refresh_headers=headers,
            custom_headers=xet_headers_without_auth(headers),
            progress_callback=on_progress,
        ) as group:
            group_holder["group"] = group
            group_holder["task"] = group.start_download_file(
                XetFileInfo(metadata.xet_file_data.file_hash, file_size),
                str(incomplete_path.absolute()),
            )
    except Exception:
        incomplete_path.unlink(missing_ok=True)
        if cancel_event and cancel_event.is_set():
            raise DownloadCancelledError(
                "Speech model download was cancelled."
            )
        raise

    if cancel_event and cancel_event.is_set():
        incomplete_path.unlink(missing_ok=True)
        raise DownloadCancelledError("Speech model download was cancelled.")
    if not incomplete_path.exists() or incomplete_path.stat().st_size != file_size:
        incomplete_path.unlink(missing_ok=True)
        raise RuntimeError(f"Incomplete model file: {file_name}. Please retry.")

    incomplete_path.replace(target_path)
    if progress_callback:
        progress_callback(file_size, file_size)
    return True


def download_speech_model(
    model_name,
    progress_callback=None,
    cancel_event=None,
):
    if model_name not in SPEECH_REPOSITORIES:
        raise ValueError(f"Unknown speech model: {model_name}")

    existing_path = get_speech_model_path(model_name)
    if existing_path is not None:
        return existing_path

    repo_id, files = _whisper_remote_files(model_name)
    target_dir = SPEECH_MODELS_DIR / model_name
    target_dir.mkdir(parents=True, exist_ok=True)
    total_size = sum(size for _, size in files)
    completed_size = 0

    for file_name, expected_size in files:
        if cancel_event and cancel_event.is_set():
            raise DownloadCancelledError("Speech model download was cancelled.")

        target_path = (target_dir / file_name).resolve()
        if target_dir.resolve() not in target_path.parents:
            raise RuntimeError("Unsafe speech model file path.")
        target_path.parent.mkdir(parents=True, exist_ok=True)

        if target_path.exists() and (
            not expected_size or target_path.stat().st_size == expected_size
        ):
            completed_size += target_path.stat().st_size
            continue

        file_completed_before_download = completed_size

        def report_file_progress(current_bytes, file_size):
            downloaded = file_completed_before_download + min(
                int(current_bytes), int(file_size)
            )
            if progress_callback and total_size:
                progress_callback(
                    min(100, int(downloaded * 100 / total_size)),
                    downloaded / 1024 / 1024,
                    total_size / 1024 / 1024,
                )

        downloaded_with_xet = _download_xet_file(
            repo_id,
            file_name,
            target_path,
            expected_size,
            report_file_progress,
            cancel_event,
        )
        if not downloaded_with_xet:
            # Small regular repository files do not use Xet storage.
            hf_hub_download(
                repo_id=repo_id,
                filename=file_name,
                local_dir=target_dir,
                user_agent="VoiceGameTranslator/1.0",
            )

        if cancel_event and cancel_event.is_set():
            raise DownloadCancelledError(
                "Speech model download was cancelled."
            )
        if expected_size and target_path.stat().st_size != expected_size:
            raise RuntimeError(
                f"Incomplete model file: {file_name}. Please retry."
            )
        completed_size += target_path.stat().st_size

    if not _valid_speech_model(target_dir):
        raise RuntimeError("The downloaded speech model is incomplete.")
    _LEGACY_SPEECH_PATHS[model_name] = target_dir
    return target_dir


def delete_speech_model(model_name):
    path = get_speech_model_path(model_name)
    if path is None:
        return False

    path = Path(path).resolve()
    speech_root = SPEECH_MODELS_DIR.resolve()
    if path == speech_root / model_name:
        shutil.rmtree(path, ignore_errors=False)
    else:
        # Legacy faster-whisper cache: remove only this Systran repository.
        repo_root = path.parents[1]
        if not repo_root.name.startswith("models--Systran--faster-whisper-"):
            raise RuntimeError("The legacy speech model path is not safe to delete.")
        shutil.rmtree(repo_root, ignore_errors=False)

    _LEGACY_SPEECH_PATHS[model_name] = None
    return True


def update_translation_index():
    argostranslate.package.update_package_index()


def get_available_translation_packages():
    update_translation_index()
    return [
        package
        for package in argostranslate.package.get_available_packages()
        if package.from_code in LANGUAGES and package.to_code in LANGUAGES
    ]


def get_installed_translation_packages():
    return list(argostranslate.package.get_installed_packages())


def get_installed_translation_pairs():
    return [
        (package.from_code, package.to_code)
        for package in get_installed_translation_packages()
    ]


def get_translation_model_size(source_code, target_code):
    for package in get_installed_translation_packages():
        if package.from_code == source_code and package.to_code == target_code:
            return _directory_size(package.package_path)
    return 0


def uninstall_translation_pair(source_code, target_code):
    for package in get_installed_translation_packages():
        if package.from_code == source_code and package.to_code == target_code:
            argostranslate.package.uninstall(package)
            return True
    return False


def install_translation_pair(
    source_code,
    target_code,
    progress_callback=None,
    cancel_event=None,
):
    update_translation_index()
    packages = argostranslate.package.get_available_packages()

    for package in packages:
        if package.from_code != source_code or package.to_code != target_code:
            continue

        url = package.links[0]
        final_path = Path(tempfile.gettempdir()) / (
            f"{source_code}-{target_code}.argosmodel"
        )
        part_path = final_path.with_suffix(".argosmodel.part")
        part_path.unlink(missing_ok=True)

        try:
            with requests.get(
                url,
                stream=True,
                timeout=(15, 60),
                headers={"User-Agent": "VoiceGameTranslator/1.0"},
            ) as response:
                response.raise_for_status()
                total = int(response.headers.get("content-length", 0))
                downloaded = 0

                with part_path.open("wb") as output:
                    for chunk in response.iter_content(1024 * 1024):
                        if cancel_event and cancel_event.is_set():
                            raise DownloadCancelledError(
                                "Translation model download was cancelled."
                            )
                        if not chunk:
                            continue
                        output.write(chunk)
                        downloaded += len(chunk)
                        if progress_callback and total:
                            progress_callback(
                                int(downloaded * 100 / total),
                                downloaded / 1024 / 1024,
                                total / 1024 / 1024,
                            )
            part_path.replace(final_path)
            argostranslate.package.install_from_path(final_path)
            final_path.unlink(missing_ok=True)
            return True
        except Exception:
            part_path.unlink(missing_ok=True)
            raise

    raise RuntimeError(
        f"Translation package {source_code.upper()} → "
        f"{target_code.upper()} was not found."
    )


def get_total_models_size():
    paths = []
    for model_name in SPEECH_MODELS:
        path = get_speech_model_path(model_name)
        if path:
            paths.append(Path(path).resolve())
    for package in get_installed_translation_packages():
        paths.append(Path(package.package_path).resolve())

    unique_paths = []
    for path in paths:
        if path not in unique_paths:
            unique_paths.append(path)
    return sum(_directory_size(path) for path in unique_paths)
