"""Job handlers. Each module registers its handler with ``@register(JobKind.X)`` on import;
add new handler modules to the import list below."""

from app.jobs.handlers import assemble_chapter, delete_objects, parse_book, send_push

__all__ = ["assemble_chapter", "delete_objects", "parse_book", "send_push"]
