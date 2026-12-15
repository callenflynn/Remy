class ResourceNotFound(LookupError):
    """Raised when a requested domain object does not exist."""


class InvalidRequest(ValueError):
    """Raised when a request is valid JSON but breaks a domain rule."""
