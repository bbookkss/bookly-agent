"""Where Bookly's data lives. Two interchangeable backends behind the same methods:

- LocalBackend: the seed data in memory. Used by tests and by anyone without a database.
- PostgresBackend: the five Supabase schemas.

Only the Bookly API (bookly/api) calls these. The agent never does.
"""

from __future__ import annotations

from bookly import config


def make_backend():
    url = config.database_url()
    if url:
        from bookly.backend.postgres import PostgresBackend

        return PostgresBackend(url)
    from bookly.backend.local import LocalBackend

    return LocalBackend.from_seed()
