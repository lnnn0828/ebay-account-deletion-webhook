"""Render entry point for the public Listing Watch service."""

import os
import secrets
from contextlib import contextmanager
from threading import Thread

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from watch_local import Watcher, create_local_app
from watch_matching import BrowseError


class PostgresConnection:
    """Adapt the watcher statements' parameter syntax to psycopg."""

    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, params=()):
        return self.connection.execute(sql.replace("?", "%s"), params)

    def executescript(self, sql):
        for statement in sql.split(";"):
            if statement.strip():
                self.execute(statement)


def create_app():
    names = ("DATABASE_URL", "RENDER_EXTERNAL_HOSTNAME", "EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET")
    if any(not os.environ.get(name) for name in names):
        missing = ", ".join(name for name in names if not os.environ.get(name))
        raise RuntimeError(f"Configure the cloud service environment variables: {missing}.")
    pool = ConnectionPool(
        os.environ["DATABASE_URL"], min_size=0, max_size=6, timeout=10,
        check=ConnectionPool.check_connection,
        kwargs={"row_factory": dict_row, "connect_timeout": 8},
        open=False, name="listing-watch",
    )
    pool.open()

    @contextmanager
    def database():
        with pool.connection() as connection:
            yield PostgresConnection(connection)

    try:
        watcher = Watcher(None, database=database)
        watcher.browse.connect(os.environ["EBAY_CLIENT_ID"], os.environ["EBAY_CLIENT_SECRET"])
        session_key = watcher.server_setting("session_key", lambda: secrets.token_bytes(32))
    except BrowseError as error:
        pool.close()
        raise RuntimeError("The cloud service could not connect to eBay Production.") from error
    except Exception:
        pool.close()
        raise RuntimeError("The cloud service could not initialize its database.") from None

    app = create_local_app(watcher, shared_host=os.environ["RENDER_EXTERNAL_HOSTNAME"],
                           session_key=session_key, public=True)
    Thread(target=watcher.run, kwargs={"interval": 5}, daemon=True, name="listing-watch-worker").start()
    return app
