"""Domain errors raised by services and turned into JSON errors by the API.

A service raises one of these instead of an HTTP exception, so it stays usable from jobs and
the CLI. ``app.api.errors`` renders them as ``{"error": {"code", "message"}}`` with
``status_code``. ``code`` is a stable snake_case identifier the app can branch on.
"""


class DomainError(Exception):
    status_code = 400

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class NotFoundError(DomainError):
    status_code = 404

    def __init__(self, message: str = "not found", code: str = "not_found") -> None:
        super().__init__(code, message)


class ConflictError(DomainError):
    """The resource is not in a state that allows the operation."""

    status_code = 409


class InvalidError(DomainError):
    """The request is well-formed but its content is not acceptable."""

    status_code = 422


class TooLargeError(DomainError):
    status_code = 413

    def __init__(self, message: str) -> None:
        super().__init__("payload_too_large", message)


class UnsupportedMediaError(DomainError):
    status_code = 415

    def __init__(self, message: str) -> None:
        super().__init__("unsupported_format", message)


class NotImplementedFeatureError(DomainError):
    status_code = 501

    def __init__(self, message: str) -> None:
        super().__init__("not_implemented", message)
