from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from data_manipulation.models import IntegrityTransformation
from data_manipulation.transformation.filter_sql import build_sql_column_ops
from sqlalchemy import Column, ColumnElement, MetaData, Table, desc, func, select

from src.core.config import get_data_schema, get_staging_schema
from src.core.db import data_engine
from src.core.logging import get_logger
from src.models.integrity_link import IntegrityLink

NUMERIC_TYPES = [int, float, Decimal]
DATE_TYPES = [date, datetime]
SAMPLE_LIMIT = 5
# Technical columns of the final table, irrelevant for the dataset description
_FINAL_EXCLUDED_COLUMNS = {"id_datafeeder"}

logger = get_logger()


def get_python_type(col: Column[Any]) -> type | None:
    try:
        return col.type.python_type
    except NotImplementedError:
        return None


def get_sample_table(
    cols: Sequence[Column[Any]],
    where_clauses: Sequence[ColumnElement[Any]],
    limit: int = SAMPLE_LIMIT,
) -> str:
    """One line per column: name, type, its most frequent values, an empty field, their counts."""
    lines = ["Attribute name,Attribute type,samples,,counts"]
    for col in cols:
        sample = (
            select(col, func.count().label("number"))
            .where(*where_clauses)
            .group_by(col)
            .order_by(desc("number"))
            .limit(limit)
        )
        with data_engine.begin() as tr:
            frequent_samples = tr.execute(sample).all()
        values = ",".join(str(value) for value, _ in frequent_samples)
        counts = ",".join(str(count) for _, count in frequent_samples)
        lines.append(f"{col.name},{col.type!s},{values},,{counts}")
    return "\n".join(lines)


def get_numeric_stats(
    columns: Sequence[Column[Any]], whereclause: Sequence[ColumnElement[Any]]
) -> str:
    if not columns:
        return format_stats(columns, {})
    selection = [
        expr
        for c in columns
        for expr in (
            func.min(c).label(f"{c.name}_min"),
            func.max(c).label(f"{c.name}_max"),
            func.avg(c).label(f"{c.name}_avg"),
        )
    ]
    with data_engine.begin() as tr:
        stats = tr.execute(select(*selection).where(*whereclause)).mappings().one()

    return format_stats(columns, stats)


def get_date_stats(
    columns: Sequence[Column[Any]], whereclause: Sequence[ColumnElement[Any]]
) -> str:
    if not columns:
        return format_stats(columns, {})
    selection = [
        expr
        for c in columns
        for expr in (
            func.min(c).label(f"{c.name}_min"),
            func.max(c).label(f"{c.name}_max"),
            func.to_timestamp(func.avg(func.extract("epoch", c))).label(f"{c.name}_avg"),
        )
    ]
    with data_engine.begin() as tr:
        stats = tr.execute(select(*selection).where(*whereclause)).mappings().one()

    return format_stats(columns, stats)


def format_stats(cols: Sequence[Column[Any]], stats: Mapping[Any, Any]) -> str:
    lines = ["Attribute name,Attribute type,min,max,avg"]
    lines += [
        f"{col.name},{col.type!s},"
        f"{stats.get(f'{col.name}_min')},{stats.get(f'{col.name}_max')},"
        f"{stats.get(f'{col.name}_avg')}"
        for col in cols
    ]
    return "\n".join(lines)


def get_sample(
    integrity_link: IntegrityLink, final: bool = False, limit: int = SAMPLE_LIMIT
) -> str:
    """Summarize the table columns for the LLM: statistics and most frequent values."""
    config: IntegrityTransformation | None = None
    if integrity_link.integrity_transformation:
        try:
            config = IntegrityTransformation.model_validate(integrity_link.integrity_transformation)
        except Exception as err:
            logger.warning("Could not parse transformation config: %s", err)

    if not final:
        table_name = integrity_link.staging_table_name
        schema = get_staging_schema()
    else:
        table_name = integrity_link.final_table_name
        schema = get_data_schema(integrity_link.integrity_organization)

    if table_name is None:
        raise ValueError(f"IntegrityLink {integrity_link.id} has no table to sample")

    table = Table(table_name, MetaData(schema=schema), autoload_with=data_engine)
    select_cols: list[Column[Any]]
    where_clauses: list[ColumnElement[Any]]
    if not final:
        columns = config.columns if config and config.columns else []
        select_cols, where_clauses = build_sql_column_ops(columns, table)
    else:
        select_cols = [c for c in table.columns if c.name not in _FINAL_EXCLUDED_COLUMNS]
        where_clauses = []

    # Columns without a python type (e.g. geometry) are left out
    numeric_cols = [col for col in select_cols if get_python_type(col) in NUMERIC_TYPES]
    date_cols = [col for col in select_cols if get_python_type(col) in DATE_TYPES]
    other_cols = [
        col
        for col in select_cols
        if get_python_type(col) not in [None, *NUMERIC_TYPES, *DATE_TYPES]
    ]

    return "\n".join(
        [
            "Summary for numeric attributes",
            get_numeric_stats(numeric_cols, where_clauses),
            "Summary for date attributes",
            get_date_stats(date_cols, where_clauses),
            "Samples for categoric attributes",
            get_sample_table(other_cols, where_clauses, limit),
        ]
    )
