"""Vercel entrypoint (also works with ``uvicorn index:app``).

The ASGI app is built lazily on the first request; see ``app.main._LazyApp``.
"""
from app.main import app  # noqa: F401
