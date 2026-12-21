"""Service-level errors; the API layer maps them to HTTP status codes."""


class NotFound(Exception):
    """No such conversation / chat token / NDR (HTTP 404)."""


class Conflict(Exception):
    """The action is not allowed in the conversation's current state (HTTP 409)."""


class Busy(Exception):
    """Another instance has been working on this conversation for too long (HTTP 503)."""
