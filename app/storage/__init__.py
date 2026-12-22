"""Persistence behind one small interface (``Store``):

* ``SqliteStore``  local runs, Docker, tests: a single file, no setup
* ``MongoStore``   MongoDB Atlas, used when ``MONGODB_URI`` is set (Vercel)

Callers describe what they want with plain dicts (``app.storage.query``), never with SQL or
MongoDB syntax, so the two backends stay interchangeable.
"""
from app.storage.base import Store
from app.storage.sqlite import SqliteStore


def open_store(settings) -> Store:
    if settings.mongodb_uri:
        from app.storage.mongo import MongoStore  # imported lazily: local runs don't need a MongoDB driver loaded

        return MongoStore.connect(settings.mongodb_uri, settings.mongodb_db)
    return SqliteStore(settings.db_path)


__all__ = ["SqliteStore", "Store", "open_store"]
