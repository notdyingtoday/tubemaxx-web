"""Application error types."""


class AppError(Exception):
    """An error that maps to a machine-readable API response.

    ``code`` is stable and suitable for clients to branch on. ``message`` is a
    safe, human-readable description. Internal details must never be placed in
    either field. ``headers`` is for protocol-level hints such as Retry-After.
    """

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.headers = headers or {}
