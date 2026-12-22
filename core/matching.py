import re
import unicodedata


def normalize_exact(value: str) -> str:
    """Normalize labels for exact comparison without allowing partial matches."""
    normalized = unicodedata.normalize("NFKC", value or "")
    return " ".join(normalized.split()).casefold()


def phrase_matches(text: str, phrase: str) -> bool:
    """Case-insensitive phrase match with word boundaries around the whole phrase."""
    phrase = " ".join((phrase or "").split())
    if not phrase:
        return False

    escaped = re.escape(phrase)
    escaped = re.sub(r"\\\s+", r"\\s+", escaped)
    pattern = rf"(?<!\w){escaped}(?!\w)"
    return re.search(pattern, text or "", flags=re.IGNORECASE | re.UNICODE) is not None
