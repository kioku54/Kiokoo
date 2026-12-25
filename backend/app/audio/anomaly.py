"""Duration sanity checks for rendered segments (Part II §8, "model produces broken audio")."""

from __future__ import annotations

# Rough Vietnamese narration speed (~150 words/min); used to size silence for failed segments.
DEFAULT_MS_PER_CHAR = 70


def is_anomalous(duration_ms: int, chars: int, low: float, high: float) -> bool:
    """True when ``duration_ms / chars`` (ms per character of TTS text) is outside [low, high].

    Too short suggests truncated or silent output; too long suggests repeats or long silences.
    """
    if chars <= 0:
        raise ValueError("chars must be positive")
    return not low <= duration_ms / chars <= high


def estimate_duration_ms(chars: int, ms_per_char: float = DEFAULT_MS_PER_CHAR) -> int:
    """Expected speech duration of ``chars`` characters (sizes a failed segment's silence)."""
    return max(0, round(chars * ms_per_char))
