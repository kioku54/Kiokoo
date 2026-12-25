"""Build ``{chapter_id}-{chapter_key[:8]}.timings.json`` (architecture Part I §8).

Schema (``words`` is added later by ``align_chapter``)::

    {"chapter_id", "chapter_key", "duration_ms",
     "segments": [{"idx", "para", "kind", "start_ms", "end_ms", "text"}, ...]}

* ``end_ms`` is the end of the speech; the pause follows. The app switches the highlight at the
  next ``start_ms`` (§9.3), so pauses never drop it.
* The intro segment keeps ``para: -1``.
* Continuation pieces (empty ``text``, see ``app.textnorm.segmenter``) are not emitted: their time
  range extends the previous entry. A continuation with no previous entry is dropped.
* Failed segments (silence, gap G7) are emitted normally so the text still shows.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from app.audio.concat import SegmentTiming


def build_timings(
    timings: Sequence[SegmentTiming],
    *,
    chapter_id: UUID | str,
    chapter_key: str,
    duration_ms: int,
    offset_ms: int = 0,
) -> dict[str, Any]:
    def shift(ms: int) -> int:
        return min(max(ms + offset_ms, 0), duration_ms)

    segments: list[dict[str, Any]] = []
    for t in timings:
        if not t.text:
            if segments:
                segments[-1]["end_ms"] = shift(t.end_ms)
            continue
        segments.append(
            {
                "idx": t.idx,
                "para": t.para_idx,
                "kind": t.kind,
                "start_ms": shift(t.start_ms),
                "end_ms": shift(t.end_ms),
                "text": t.text,
            }
        )
    return {
        "chapter_id": str(chapter_id),
        "chapter_key": chapter_key,
        "duration_ms": duration_ms,
        "segments": segments,
    }


def timings_json_bytes(timings: dict[str, Any]) -> bytes:
    """Compact UTF-8 JSON (Vietnamese text kept readable, not ``\\u`` escaped)."""
    return json.dumps(timings, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
