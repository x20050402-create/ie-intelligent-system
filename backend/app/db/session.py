from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from sqlalchemy import Connection, Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import database_url, readonly_database_url


@lru_cache(maxsize=1)
def session_factory() -> sessionmaker[Session]:
    return sessionmaker(create_engine(database_url(), pool_pre_ping=True), expire_on_commit=False)


def get_session() -> Iterator[Session]:
    with session_factory()() as session:
        yield session


Database = Annotated[Session, Depends(get_session)]


@lru_cache(maxsize=1)
def readonly_engine() -> Engine:
    return create_engine(readonly_database_url(), pool_pre_ping=True, hide_parameters=True)


@contextmanager
def readonly_transaction() -> Iterator[Connection]:
    with readonly_engine().connect() as connection, connection.begin():
        connection.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        connection.exec_driver_sql("SET LOCAL statement_timeout = '5000ms'")
        connection.exec_driver_sql("SET LOCAL search_path = pg_catalog")
        connection.exec_driver_sql("SET LOCAL standard_conforming_strings = on")
        yield connection
