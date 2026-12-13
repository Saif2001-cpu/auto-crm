class ApplicationError(Exception):
    """An expected application failure that API and worker boundaries can report."""

    def __init__(self, status_code: int, detail: str | dict):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
