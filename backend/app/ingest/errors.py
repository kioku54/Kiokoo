class IngestError(Exception):
    """The uploaded file cannot be ingested (invalid, DRM-protected or without readable text).

    The message is human-readable and may be shown to the user as-is.
    """
