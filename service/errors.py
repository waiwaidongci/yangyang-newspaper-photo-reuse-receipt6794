"""Failures shared by the command line and HTTP transports."""

class ServiceError(Exception):
    def __init__(self, status, code, message, details=None):
        super().__init__(message)
        self.status = status
        self.code = code
        # Optional machine-readable context (for example the system's
        # re-preparation verdict for an unsigned evidence copy).
        self.details = details

    def response(self):
        error = {"code": self.code, "message": str(self)}
        if self.details is not None:
            error["details"] = self.details
        return {"error": error}
