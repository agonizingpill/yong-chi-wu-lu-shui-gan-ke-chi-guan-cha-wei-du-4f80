from collections.abc import Iterator

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .settings import DB_URL

# 既有数据卷增量补列：create_all 不会改动已存在的表。
ADDED_COLUMNS = (
    ("waves", "split_planned", "BOOLEAN NOT NULL DEFAULT FALSE"),
    ("cohorts", "split", "VARCHAR(10)"),
    ("factor_reports", "kind", "VARCHAR(8) NOT NULL DEFAULT 'fit'"),
)


class Base(DeclarativeBase):
    pass


engine = create_engine(DB_URL, pool_pre_ping=True)
open_session = sessionmaker(bind=engine, expire_on_commit=False)


def session_dependency() -> Iterator[Session]:
    with open_session() as db:
        yield db


def _add_missing_columns():
    inspector = inspect(engine)
    for table, column, ddl in ADDED_COLUMNS:
        if table not in inspector.get_table_names():
            continue
        existing = {entry["name"] for entry in inspector.get_columns(table)}
        if column not in existing:
            with engine.begin() as connection:
                connection.execute(text(f'ALTER TABLE {table} ADD COLUMN {column} {ddl}'))


def initialize():
    from . import cohort_models, identity_models, report_models, survey_models, form_models

    Base.metadata.create_all(engine)
    _add_missing_columns()
