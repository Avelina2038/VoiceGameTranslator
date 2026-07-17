import argostranslate.package
import argostranslate.translate
import re


CHAT_SPEAKER_PATTERN = re.compile(
    r"^(\s*(?:(?:\([^)]{1,40}\)|\[[^]]{1,40}\])\s*)?"
    r"[^:\n]{1,50}\s*:\s*)(.+)$",
    re.DOTALL,
)

ENGLISH_GAME_REPLACEMENTS = (
    (r"\bnt\b", "nice try"),
    (r"\bgg\b", "good game"),
    (r"\bwp\b", "well played"),
    (r"\bgl\b", "good luck"),
    (r"\bhf\b", "have fun"),
    (r"\bidk\b", "I do not know"),
    (r"\bimo\b", "in my opinion"),
    (r"\bbrb\b", "be right back"),
    (r"\bafk\b", "away from keyboard"),
    (r"\bpls\b|\bplz\b", "please"),
    (r"\bthx\b|\bty\b", "thank you"),
    (r"\brn\b", "right now"),
    (r"\bu\b", "you"),
    (r"\br\b", "are"),
)

VALORANT_AGENTS = (
    "astra", "breach", "brimstone", "chamber", "clove", "cypher",
    "deadlock", "fade", "gekko", "harbor", "iso", "jett", "kayo",
    "killjoy", "neon", "omen", "phoenix", "raze", "reyna", "sage",
    "skye", "sova", "tejo", "viper", "vyse", "waylay", "yoru",
)


def _normalize_english_game_message(message):
    """Make terse gaming slang understandable to the offline MT model."""
    value = re.sub(r"\s+", " ", message).strip()
    letters = [character for character in value if character.isalpha()]
    if letters:
        uppercase_ratio = sum(character.isupper() for character in letters) / len(letters)
        if uppercase_ratio >= 0.72:
            value = value.lower()

    # Common Valorant phrasing and OCR mistakes. "blind" means the Viper
    # ability here, while "my in plan" is a frequent OCR reading of
    # "me on site" when the chat line overlaps a player label.
    value = re.sub(
        r"\bur\s+blind\b",
        "your flash ability",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(
        r"\bmy\s+in\s+plan(?:t)?\b|\bme\s+in\s+plant\b",
        "me at the bomb site",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(r"\bur\b", "your", value, flags=re.IGNORECASE)
    for pattern, replacement in ENGLISH_GAME_REPLACEMENTS:
        value = re.sub(pattern, replacement, value, flags=re.IGNORECASE)

    agent_pattern = r"^(" + "|".join(VALORANT_AGENTS) + r")\b[ ,:-]*"
    value = re.sub(
        agent_pattern,
        lambda match: f"Agent {match.group(1).title()}, ",
        value,
        flags=re.IGNORECASE,
    )

    # Separate the complaint/question clauses used in compact all-caps chat.
    value = re.sub(r"\s+(how\s+did\b)", r". \1", value, flags=re.IGNORECASE)
    value = re.sub(r"\s+", " ", value).strip(" .")
    if re.search(r"\b(?:how|why|what|where|when|who)\b", value, re.IGNORECASE):
        value += "?"
    if value:
        value = value[0].upper() + value[1:]
    return value


class OfflineTranslator:
    def __init__(self):
        self.refresh()

    def refresh(self):
        self.installed_languages = argostranslate.translate.get_installed_languages()

    def translate(self, text, source_code, target_code):
        return self.translate_many([text], source_code, target_code)[0]

    def translate_many(self, texts, source_code, target_code):
        if source_code == target_code:
            return list(texts)

        self.refresh()

        from_lang = None
        to_lang = None

        for lang in self.installed_languages:
            if lang.code == source_code:
                from_lang = lang
            if lang.code == target_code:
                to_lang = lang

        if not from_lang or not to_lang:
            raise Exception(f"Language model {source_code} → {target_code} is not installed")

        translation = from_lang.get_translation(to_lang)
        translated_texts = []

        for text in texts:
            speaker_match = CHAT_SPEAKER_PATTERN.match(text)
            if speaker_match:
                prefix, message = speaker_match.groups()
                if source_code == "en":
                    message = _normalize_english_game_message(message)
                translated_texts.append(
                    prefix + translation.translate(message)
                )
            else:
                translated_texts.append(translation.translate(text))

        return translated_texts
