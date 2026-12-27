"""Job handlers. Each module registers its handler with ``@register(JobKind.X)`` on import;
add new handler modules to the import list below."""

from app.jobs.handlers import (
    assemble_chapter,
    delete_objects,
    parse_book,
    resegment_book,
    send_push,
    synth_chapter,
    voice_preview,
)

__all__ = [
    "assemble_chapter",
    "delete_objects",
    "parse_book",
    "resegment_book",
    "send_push",
    "synth_chapter",
    "voice_preview",
]
