class IngestError(Exception):
    """The uploaded file cannot be ingested (invalid, DRM-protected or without readable text).

    The message is human-readable and may be shown to the user as-is. ``code`` is a stable
    snake_case identifier the app can branch on (e.g. ``pdf_no_text_layer``).
    """

    def __init__(self, message: str, code: str = "invalid_book") -> None:
        super().__init__(message)
        self.code = code
