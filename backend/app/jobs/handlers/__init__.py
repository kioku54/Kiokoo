"""Job handlers. Each module registers its handler with ``@register(JobKind.X)`` on import;
add new handler modules to the import list below."""

from app.jobs.handlers import delete_objects, parse_book

__all__ = ["delete_objects", "parse_book"]
