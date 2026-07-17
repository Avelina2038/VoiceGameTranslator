import threading
import math
import re
from difflib import SequenceMatcher

import mss
import numpy as np
from rapidocr import EngineType, LangRec, ModelType, OCRVersion, RapidOCR
from wordfreq import zipf_frequency


LATIN_LANGUAGES = {"en", "pl", "de", "fr", "es", "it", "tr", "cs"}
CYRILLIC_LANGUAGES = {"ru", "uk"}
WORD_PATTERN = re.compile(r"[^\W\d_]+", re.UNICODE)
CHAT_SPEAKER_PREFIX = re.compile(
    r"^\s*(?:(?:\([^)]{1,40}\)|\[[^]]{1,40}\])\s*)?"
    r"[^:\n]{1,50}\s*:\s*"
)
GAME_CHAT_COMPONENTS = re.compile(
    r"^\s*(?:(?P<channel>\([^)]{1,30}\)|\[[^]]{1,30}\])\s*)?"
    r"(?P<speaker>[^:\n]{1,40}?)\s*:\s*"
)
IGNORED_SCREEN_TEXT = (
    re.compile(r"^fps\s*[:=]?\s*\d+(?:\.\d+)?$", re.IGNORECASE),
    re.compile(r"^screen translation$", re.IGNORECASE),
    re.compile(r"^recognizing(?: and translating)? screen text", re.IGNORECASE),
    re.compile(r"^no (?:readable )?text (?:was )?found", re.IGNORECASE),
    re.compile(r"^ошибка\s*:\s*на экране не найден", re.IGNORECASE),
    re.compile(r"^błąd\s*:\s*na ekranie nie znaleziono", re.IGNORECASE),
    re.compile(r"^помилка\s*:\s*на екрані не знайдено", re.IGNORECASE),
    # Common game HUD labels and network diagnostics. They contain a colon,
    # so a loose chat detector otherwise mistakes them for player messages.
    re.compile(
        r"^(?:fps|ping|latency|packet loss|client fps|network round trip|"
        r"average.*latency|round trip time|фпс|ср\.|потери пакетов|"
        r"колебания.*задержк|круговая задержка)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:killer|combat report|damage dealt|damage received|ability|"
        r"показать|скрыть|отобразить|убийца|боевая сводка|нанесено|"
        r"получено|время|умение)\s*:?\b",
        re.IGNORECASE,
    ),
)

NON_SPEAKER_LABELS = {
    "fps", "ping", "latency", "killer", "ability", "time", "command",
    "фпс", "убийца", "время", "умение", "команда",
}
ENGLISH_CHAT_SLANG = {
    "afk", "brb", "btw", "cuz", "gg", "gl", "hf", "idk", "imo",
    "lol", "nt", "pls", "plz", "rn", "thx", "ty", "u", "ur", "wp",
}

CYRILLIC_LOOKALIKE_MAP = str.maketrans({
    "A": "А", "a": "а", "B": "В", "C": "С", "c": "с",
    "E": "Е", "e": "е", "H": "Н", "K": "К", "M": "М",
    "O": "О", "o": "о", "P": "Р", "p": "р", "T": "Т",
    "X": "Х", "x": "х", "y": "у",
})


def _repair_mixed_cyrillic_words(text):
    def repair(match):
        word = match.group(0)
        has_cyrillic = any(
            character.lower() in "абвгдеёжзийклмнопрстуфхцчшщъыьэюяіїєґ"
            for character in word
        )
        return word.translate(CYRILLIC_LOOKALIKE_MAP) if has_cyrillic else word

    return re.sub(r"[A-Za-zА-Яа-яЁёІіЇїЄєҐґ]+", repair, text)


def _is_ignored_screen_text(text):
    return any(pattern.match(text.strip()) for pattern in IGNORED_SCREEN_TEXT)


def _game_chat_match(text):
    """Return a validated game-chat prefix match, not a generic HUD label."""
    if _is_ignored_screen_text(text):
        return None

    match = GAME_CHAT_COMPONENTS.match(text)
    if not match or not text[match.end():].strip():
        return None

    channel = (match.group("channel") or "").strip()
    speaker = match.group("speaker").strip()
    speaker_words = WORD_PATTERN.findall(speaker)
    if not speaker_words:
        return None

    # A channel marker such as (Team), (All), (Команда) or [Group] is a
    # strong chat signal. Without it, keep the speaker deliberately narrow so
    # labels like "Round trip latency:" are not accepted as player names.
    if not channel:
        if len(speaker_words) > 2 or len(speaker) > 26:
            return None
        if speaker.casefold() in NON_SPEAKER_LABELS:
            return None
        message = text[match.end():].strip()
        speaker_letters = [char for char in speaker if char.isalpha()]
        message_letters = [char for char in message if char.isalpha()]
        speaker_is_upper = bool(speaker_letters) and all(
            not char.islower() for char in speaker_letters
        )
        message_is_upper = bool(message_letters) and all(
            not char.islower() for char in message_letters
        )
        message_words = WORD_PATTERN.findall(message)
        # Valorant's combat report often becomes a fake short line such as
        # "KILLER: SKYE" (or an OCR-corrupted variant). Real unlabelled player
        # messages are normally mixed case or contain a longer sentence.
        if (
            speaker_is_upper
            and message_is_upper
            and len(message_words) <= 2
            and message.casefold() not in ENGLISH_CHAT_SLANG
        ):
            return None

    return match


def _is_game_chat_line(text):
    return _game_chat_match(text) is not None


def _normalized_ocr_text(text):
    return re.sub(r"[^a-zа-яіїєґ0-9]+", "", text.casefold())


def _line_similarity(first, second):
    first = _normalized_ocr_text(first)
    second = _normalized_ocr_text(second)
    if not first or not second:
        return 0.0
    return SequenceMatcher(None, first, second).ratio()


def _same_chat_speaker(first, second):
    first_match = _game_chat_match(first)
    second_match = _game_chat_match(second)
    if not first_match or not second_match:
        return False
    return _line_similarity(
        first_match.group("speaker"), second_match.group("speaker")
    ) >= 0.78


def merge_ocr_lines(base_lines, detailed_lines):
    """Merge a native-resolution chat pass into the downscaled full frame."""
    merged = list(base_lines)
    for detailed in detailed_lines:
        detailed_center = (detailed["top"] + detailed["bottom"]) / 2
        duplicate_index = None
        for index, existing in enumerate(merged):
            existing_center = (existing["top"] + existing["bottom"]) / 2
            line_height = max(
                12.0,
                detailed["bottom"] - detailed["top"],
                existing["bottom"] - existing["top"],
            )
            if abs(detailed_center - existing_center) > line_height * 0.9:
                continue
            if abs(detailed["left"] - existing["left"]) > 90:
                continue
            if (
                _line_similarity(detailed["text"], existing["text"]) >= 0.55
                or _same_chat_speaker(detailed["text"], existing["text"])
            ):
                duplicate_index = index
                break

        if duplicate_index is None:
            merged.append(detailed)
        else:
            # The cropped pass keeps the original game resolution and is more
            # reliable for small chat text and wrapped continuations.
            replacement = detailed.copy()
            existing = merged[duplicate_index]
            existing_prefix = CHAT_SPEAKER_PREFIX.match(existing["text"])
            detailed_prefix = CHAT_SPEAKER_PREFIX.match(detailed["text"])
            if existing_prefix and detailed_prefix:
                old_prefix = existing["text"][:existing_prefix.end()]
                new_prefix = detailed["text"][:detailed_prefix.end()]
                old_has_cyrillic = any("\u0400" <= char <= "\u04ff" for char in old_prefix)
                new_has_cyrillic = any("\u0400" <= char <= "\u04ff" for char in new_prefix)
                if old_has_cyrillic and not new_has_cyrillic:
                    replacement["text"] = (
                        old_prefix + detailed["text"][detailed_prefix.end():]
                    )
            merged[duplicate_index] = replacement

    merged.sort(key=lambda item: (round(item["top"] / 12), item["left"]))
    return merged


def get_monitor_options():
    with mss.mss() as capture:
        monitors = []
        for index, monitor in enumerate(capture.monitors[1:], start=1):
            monitors.append({
                "index": index,
                "name": (
                    f"Monitor {index} — {monitor['width']}×{monitor['height']} "
                    f"({monitor['left']}, {monitor['top']})"
                ),
            })
        return monitors


class ScreenTextRecognizer:
    """Capture one complete monitor and recognize its visible text offline."""

    def __init__(self):
        self._engines = {}
        self._engine_lock = threading.Lock()

    @staticmethod
    def _recognition_language(language_code):
        if language_code in CYRILLIC_LANGUAGES:
            return LangRec.CYRILLIC
        if language_code == "en":
            return LangRec.EN
        if language_code in LATIN_LANGUAGES:
            return LangRec.LATIN
        return LangRec.EN

    def _get_engine(self, language_code):
        recognition_language = self._recognition_language(language_code)
        cache_key = recognition_language.value

        with self._engine_lock:
            if cache_key not in self._engines:
                self._engines[cache_key] = RapidOCR(
                    params={
                        # 1600px keeps small 2560x1440 game chat readable while
                        # reducing a full-screen OCR pass from tens of seconds
                        # to a few seconds on a typical CPU.
                        "Global.max_side_len": 1600,
                        "Rec.engine_type": EngineType.ONNXRUNTIME,
                        "Rec.lang_type": recognition_language,
                        "Rec.model_type": ModelType.MOBILE,
                        "Rec.ocr_version": OCRVersion.PPOCRV5,
                    }
                )
            return self._engines[cache_key]

    @staticmethod
    def capture_monitor(monitor_index):
        with mss.mss() as capture:
            monitors = capture.monitors
            if len(monitors) <= 1:
                raise RuntimeError("No monitor was found.")

            monitor_index = max(1, min(int(monitor_index), len(monitors) - 1))
            screenshot = capture.grab(monitors[monitor_index])
            # MSS returns BGRA; RapidOCR/OpenCV expects BGR.
            return np.asarray(screenshot, dtype=np.uint8)[:, :, :3].copy()

    def recognize_image(self, image, language_code):
        engine = self._get_engine(language_code)
        result = engine(image)

        if result is None or not result.txts:
            return []

        lines = []
        boxes = result.boxes if result.boxes is not None else []
        scores = result.scores if result.scores is not None else []

        for index, text in enumerate(result.txts):
            text = str(text).strip()
            score = float(scores[index]) if index < len(scores) else 1.0
            if not text or score < 0.45:
                continue

            box = boxes[index] if index < len(boxes) else None
            if box is not None:
                top = float(min(point[1] for point in box))
                left = float(min(point[0] for point in box))
                bottom = float(max(point[1] for point in box))
                right = float(max(point[0] for point in box))
            else:
                top = float(index)
                left = 0.0
                bottom = top + 1.0
                right = float(len(text))

            lines.append({
                "text": text,
                "score": score,
                "top": top,
                "left": left,
                "bottom": bottom,
                "right": right,
            })

        lines.sort(key=lambda item: (round(item["top"] / 12), item["left"]))
        return lines

    def recognize_monitor(self, monitor_index, language_code):
        image = self.capture_monitor(monitor_index)
        return self.recognize_image(image, language_code)

    def recognize_game_chat_region(self, image, language_code, seed_lines):
        """Repeat OCR at native resolution around a detected game chat."""
        if image is None or not getattr(image, "shape", None):
            return []

        height, width = image.shape[:2]
        candidates = [
            line for line in seed_lines
            if _is_game_chat_line(line.get("text", ""))
            and line.get("left", width) <= width * 0.62
            and line.get("top", 0) >= height * 0.42
        ]
        if not candidates:
            return []

        crop_top = max(
            0,
            int(min(line["top"] for line in candidates) - height * 0.10),
        )
        crop_right = min(
            width,
            max(
                int(width * 0.58),
                int(max(line["right"] for line in candidates) + width * 0.10),
            ),
        )
        crop = image[crop_top:height, 0:crop_right]
        if crop.size == 0:
            return []

        raw_detailed = self.recognize_image(crop, language_code)
        detailed = []
        previous_chat = None
        for line in raw_detailed:
            if _is_game_chat_line(line["text"]) and _is_relevant_line(
                line, language_code
            ):
                detailed.append(line)
                previous_chat = line
            elif previous_chat and _is_chat_continuation(
                line, previous_chat, language_code
            ):
                detailed.append(line)
                previous_chat = line

        for line in detailed:
            line["top"] += crop_top
            line["bottom"] += crop_top
            line["detailed_chat_pass"] = True
        return detailed


def _language_score(text, language_code):
    raw_tokens = [token.lower() for token in WORD_PATTERN.findall(text)]
    raw_tokens = [token for token in raw_tokens if len(token) > 1]
    if not raw_tokens:
        return 0.0, 0, 0

    tokens = raw_tokens
    if len(raw_tokens) >= 3:
        tokens = [token for token in raw_tokens if len(token) >= 3]
    if not tokens:
        return 0.0, 0, len(raw_tokens)

    frequency_language = "ru" if language_code == "uk" else language_code
    known = 0
    score_sum = 0.0
    for token in tokens:
        score = zipf_frequency(token, frequency_language)
        score_sum += score
        if score >= 2.5:
            known += 1

    return score_sum / len(tokens), known, len(tokens)


def _is_relevant_line(line, language_code):
    text = line["text"].strip()
    if len(text) < 3 or line.get("score", 0) < 0.62:
        return False

    if _is_ignored_screen_text(text):
        return False

    # Remove game channel/name prefixes such as
    # "(Team) Player123:" before judging the message language. User names
    # and localized channel labels otherwise make valid chat look like noise.
    language_text = CHAT_SPEAKER_PREFIX.sub("", text)
    is_game_chat = _is_game_chat_line(text)

    # Game chat is frequently short and deliberately non-dictionary ("nt",
    # "gg", "u", "ur"). Script validation is more appropriate than a word
    # frequency threshold for those lines.
    if is_game_chat and _looks_like_language_script(language_text, language_code):
        chat_tokens = [token.casefold() for token in WORD_PATTERN.findall(language_text)]
        if language_code == "en":
            _average, known, count = _language_score(language_text, language_code)
            slang_found = any(token in ENGLISH_CHAT_SLANG for token in chat_tokens)
            if slang_found or (count and known >= max(1, math.ceil(count * 0.35))):
                return True

    mixed_tokens = re.findall(
        r"\b(?=\w*[A-Za-z])(?=\w*\d)\w{2,}\b",
        language_text,
    )
    if mixed_tokens:
        return False

    all_tokens = WORD_PATTERN.findall(language_text)
    if len(all_tokens) >= 4:
        short_ratio = sum(len(token) <= 2 for token in all_tokens) / len(all_tokens)
        # Natural chat often contains several short words ("to", "us",
        # "is"). Only reject a line when they clearly dominate it.
        if short_ratio > 0.55:
            return False

    average_score, known_words, word_count = _language_score(
        language_text, language_code
    )
    if word_count == 0:
        return False

    if language_code == "en":
        ascii_letters = sum(
            character.isascii() and character.isalpha()
            for character in language_text
        )
        all_letters = sum(character.isalpha() for character in language_text)
        if all_letters and ascii_letters / all_letters < 0.85:
            return False

    required_known = max(1, math.ceil(word_count * 0.7))
    if word_count <= 2:
        return known_words == word_count and average_score >= 3.0
    return known_words >= required_known and average_score >= 3.0


def _looks_like_language_script(text, language_code):
    language_text = CHAT_SPEAKER_PREFIX.sub("", text)
    letters = [character for character in language_text if character.isalpha()]
    if not letters:
        return False
    if language_code in CYRILLIC_LANGUAGES:
        cyrillic = sum(
            character.lower() in "абвгдеёжзийклмнопрстуфхцчшщъыьэюяіїєґ"
            for character in letters
        )
        return cyrillic / len(letters) >= 0.25
    if language_code in LATIN_LANGUAGES:
        latin = sum(character.isascii() and character.isalpha() for character in letters)
        return latin / len(letters) >= 0.8
    return False


def _known_chat_speakers(lines):
    speakers = set()
    for line in lines:
        match = _game_chat_match(line.get("text", ""))
        if match:
            speaker = re.sub(r"\s*\([^)]{1,20}\)\s*$", "", match.group("speaker"))
            speaker = re.sub(r"\W+", "", speaker, flags=re.UNICODE)
            if len(speaker) >= 3:
                speakers.add(speaker.casefold())
    return sorted(speakers, key=len, reverse=True)


def _clean_chat_continuation(text, speaker_names):
    cleaned = text.strip()
    compact = re.sub(r"\W+", "", cleaned, flags=re.UNICODE)
    compact_folded = compact.casefold()
    for speaker in speaker_names:
        if compact_folded.endswith(speaker) and len(compact_folded) > len(speaker):
            # Kill-feed/player labels sometimes overlap a wrapped chat line.
            # Remove only the trailing speaker-shaped OCR fragment.
            remove_count = len(speaker)
            while remove_count and cleaned:
                if cleaned[-1].isalnum():
                    remove_count -= 1
                cleaned = cleaned[:-1]
            cleaned = cleaned.rstrip(" -_:|/")
            break
    return cleaned


def _is_chat_continuation(line, previous_chat, language_code):
    text = line.get("text", "").strip()
    if (
        not text
        or _is_game_chat_line(text)
        or _is_ignored_screen_text(text)
        or line.get("score", 0) < 0.66
    ):
        return False

    previous_height = max(1.0, previous_chat["bottom"] - previous_chat["top"])
    line_height = max(1.0, line["bottom"] - line["top"])
    vertical_gap = line["top"] - previous_chat["bottom"]
    aligned = abs(line["left"] - previous_chat["left"]) <= max(75.0, line_height * 4)
    if vertical_gap < -line_height or vertical_gap > max(42.0, previous_height * 2.0):
        return False
    if not aligned:
        return False
    return _looks_like_language_script(text, language_code)


def _deduplicate_chat_paragraphs(paragraphs):
    result = []
    identities = []
    for paragraph in paragraphs:
        match = _game_chat_match(paragraph.get("text", ""))
        if not match:
            result.append(paragraph)
            identities.append(None)
            continue

        speaker = _normalized_ocr_text(match.group("speaker"))
        message = paragraph["text"][match.end():]
        duplicate = False
        for identity in identities:
            if not identity or _line_similarity(identity[0], speaker) < 0.78:
                continue
            if _line_similarity(identity[1], message) >= 0.55:
                duplicate = True
                break
        if not duplicate:
            result.append(paragraph)
            identities.append((speaker, message))
    return result


def prepare_ocr_paragraphs(
    lines,
    language_code,
    image_height=None,
    preserve_chat_language=None,
    with_languages=False,
):
    """Remove OCR garbage and combine wrapped screen lines into paragraphs."""
    relevant = []
    speaker_names = _known_chat_speakers(lines)
    previous_chat = None
    for line in lines:
        source_match = _is_relevant_line(line, language_code)
        preserve_match = (
            not source_match
            and preserve_chat_language
            and _is_game_chat_line(line["text"])
            and not _is_ignored_screen_text(line["text"])
            and _looks_like_language_script(
                line["text"], preserve_chat_language
            )
        )
        continuation_language = None
        if not source_match and not preserve_match and previous_chat is not None:
            previous_language = previous_chat["language"]
            if _is_chat_continuation(line, previous_chat, previous_language):
                continuation_language = previous_language

        if not source_match and not preserve_match:
            if continuation_language is None:
                continue
        if (
            image_height is not None
            and line.get("bottom", 0) >= image_height * 0.94
        ):
            continue
        item = line.copy()
        item["is_chat"] = _is_game_chat_line(item["text"])
        item["chat_continuation"] = continuation_language is not None
        item["language"] = (
            continuation_language
            or (language_code if source_match else preserve_chat_language)
        )
        if continuation_language is not None:
            item["text"] = _clean_chat_continuation(item["text"], speaker_names)
            if not item["text"]:
                continue
        if preserve_match and preserve_chat_language in CYRILLIC_LANGUAGES:
            item["text"] = _repair_mixed_cyrillic_words(item["text"])
        relevant.append(item)
        if item["is_chat"] or item["chat_continuation"]:
            previous_chat = item
    if not relevant:
        return []

    # In games, player chat is the user's intent. Once real chat is detected,
    # exclude the scoreboard, kill feed, telemetry and unrelated menu labels.
    if any(line.get("is_chat") for line in relevant):
        game_chat = [
            line for line in relevant
            if line.get("is_chat") or line.get("chat_continuation")
        ]
        if game_chat:
            relevant = game_chat

    # When a real paragraph exists, discard tiny menu labels and browser chrome.
    has_long_content = any(
        len(WORD_PATTERN.findall(line["text"])) >= 5 for line in relevant
    )
    if has_long_content:
        focused = [
            line for line in relevant
            if line.get("is_chat")
            or len(WORD_PATTERN.findall(line["text"])) >= 3
            or len(line["text"]) >= 24
        ]
        if focused:
            relevant = focused

    paragraphs = []
    current = None
    for line in relevant[:80]:
        height = max(1.0, line["bottom"] - line["top"])
        if current is None:
            current = {**line, "text": line["text"].strip()}
            continue

        vertical_gap = line["top"] - current["bottom"]
        aligned = abs(line["left"] - current["left"]) <= max(90.0, height * 5)
        continues_sentence = (
            not current["text"].rstrip().endswith((".", "!", "?", ":"))
            or line["text"][:1].islower()
        )

        if (
            vertical_gap <= height * 2.2
            and aligned
            and continues_sentence
            and line["language"] == current["language"]
            and not (line.get("is_chat") and current.get("is_chat"))
        ):
            current["text"] += " " + line["text"].strip()
            current["bottom"] = max(current["bottom"], line["bottom"])
            current["right"] = max(current["right"], line["right"])
        else:
            paragraphs.append(current)
            current = {**line, "text": line["text"].strip()}

    if current is not None:
        paragraphs.append(current)

    paragraphs = [
        paragraph for paragraph in paragraphs
        if paragraph["text"].strip()
    ]
    paragraphs = _deduplicate_chat_paragraphs(paragraphs)
    if any(len(paragraph["text"]) >= 80 for paragraph in paragraphs):
        focused_paragraphs = [
            paragraph for paragraph in paragraphs
            if len(paragraph["text"]) >= 40 or paragraph.get("is_chat")
        ]
        if focused_paragraphs:
            paragraphs = focused_paragraphs

    paragraphs = paragraphs[:25]
    if with_languages:
        return [
            {"text": item["text"], "language": item["language"]}
            for item in paragraphs
        ]
    return [item["text"] for item in paragraphs]
