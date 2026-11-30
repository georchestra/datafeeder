from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Column, ColumnElement, desc, func, select
from src.core.config import get_data_schema, get_staging_schema
from src.core.db import data_engine

# from sqlalchemy.engine import Engine
# from sqlalchemy import MetaData, Table, func, select, text, desc
# from data_manipulation.validators import validate_schema_name, validate_table_name
from src.core.logging import get_logger
from src.models.integrity_link import IntegrityLink

from data_manipulation.ingestion import get_table_from_name
from data_manipulation.models import IntegrityTransformation
from data_manipulation.transformation.filter_sql import build_sql_column_ops

NUMERIC_TYPES = [int, float, Decimal]
DATE_TYPES = [date, datetime]
SAMPLE_LIMIT = 5

logger = get_logger()


def get_python_type(col: Column[Any]) -> type | None:
    try:
        return col.type.python_type
    except NotImplementedError:
        return None


def get_sample_table(
    cols: Sequence[Column[Any]], where_clauses: Sequence[ColumnElement[Any]]
) -> str:
    form_text = f"Attribute name,Attribute type,samples{',' * 9}\n"
    for col in cols:
        sample = (
            select(
                col,
                func.count().label("number"),
            )
            .where(*where_clauses)
            .group_by(col)
            .order_by(desc("number"))
            .limit(SAMPLE_LIMIT)
        )
        with data_engine.begin() as tr:
            frequent_samples = list(tr.execute(sample).all())
            form_text += (
                f"{col.name},{col.type!s},{','.join(str(value) for value, _ in frequent_samples)}"
            )
            form_text += f",,{','.join(str(count) for _, count in frequent_samples)}"

    return form_text


def get_cat_sample(col: Column[Any], where_clauses: Sequence[ColumnElement[Any]]) -> str:
    sample = (
        select(
            col,
            func.count().label("number"),
        )
        .where(*where_clauses)
        .group_by(col)
        .order_by(desc("number"))
        .limit(SAMPLE_LIMIT)
    )
    with data_engine.begin() as tr:
        frequent_samples = tr.execute(sample).all()
        # frequent_samples = tr.execute(sample).mappings().all()
    samples = "\n".join(f"    {value}: {number}" for value, number in frequent_samples)
    return f"""
Attribute name: {col.name}
Attribute type: {col.type!s}
Attribute samples:
{samples}
    """


def get_numeric_stats(
    columns: Sequence[Column[Any]], whereclause: Sequence[ColumnElement[Any]]
) -> list[str]:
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
) -> list[str]:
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


def format_stats(
    cols: Sequence[Column[Any]], stats: Mapping[Any, Any], tabular: bool = True
) -> list[str]:
    if tabular:
        form_text = "Attribute name,Attribute type,min,max,avg\n"
        form_text += "\n".join(
            f"{col.name},{col.type!s},{stats.get(colmin)},{stats.get(colmax)},{stats.get(colavg)}"
            for col in cols
            for colmin, colmax, colavg in [
                (f"{col.name}_min", f"{col.name}_max", f"{col.name}_avg")
            ]
        )
        return [form_text]
    else:
        return [
            # colmin, colmax, colavg = f"{col.name}_min", f"{col.name}_max", f"{col.name}_avg"
            f"""
Attribute name: {col.name}
Attribute type: {col.type!s}
Attribute stats:
    min: {stats.get(colmin)}
    max: {stats.get(colmax)}
    avg: {stats.get(colavg)}
    """
            for col in cols
            for colmin, colmax, colavg in [
                (f"{col.name}_min", f"{col.name}_max", f"{col.name}_avg")
            ]
        ]


def get_sample(integrity_link: IntegrityLink, final: bool = False, limit: int = SAMPLE_LIMIT):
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

    table = get_table_from_name(table_name, data_engine, schema)
    select_cols: list[Column[Any]]
    where_clauses: list[ColumnElement[Any]]
    if not final:
        columns = config.columns if config and config.columns else []
        select_cols, where_clauses = build_sql_column_ops(columns, table)
    else:
        select_cols = list(table.columns)
        where_clauses = []

    numeric_cols = [col for col in select_cols if get_python_type(col) in NUMERIC_TYPES]
    numeric_stats = get_numeric_stats(numeric_cols, where_clauses)

    date_cols = [col for col in select_cols if get_python_type(col) in DATE_TYPES]
    date_stats = get_date_stats(date_cols, where_clauses)

    other_cols = [
        col
        for col in select_cols
        if get_python_type(col) not in [None] + NUMERIC_TYPES + DATE_TYPES
    ]
    other_samples = [get_sample_table(other_cols, where_clauses)]

    out = "Summary for numeric attributes\n"
    out += ("\n").join(numeric_stats)

    out += "\nSummary for date attributes\n"
    out += ("\n").join(date_stats)

    out += (
        "Samples for categoric attributes "
        "(alternatively one line with samples followed by one line with sample counts)\n"
    )
    out += ("\n").join(other_samples)
    return out

    return ("\n").join([*numeric_stats, *date_stats, *other_samples])


# class DataExtractor:
#     def __init__(self, table_name, schema_name, config):
#         self.table_name = table_name
#         self.schema_name = schema_name
#         self.config = config

# def get_extract(self):
#     pass

# def get_column_extract(self, column_name: str, column_type: type | None = None):
#     if column_type is date:
#         self.get_date_extract(column_name)

# def get_query(self, column_name):
#     return


# def script():
#     from src.models.integrity_link import IntegrityLink
#     from src.services.ai_service import get_metadata_suggestions
#     from src.core.config import Settings

#     transf = {
#         "columns": [
#             {'filter': None, "excluded": True, "original_name": "int"},
#             {'original_name': 'int', 'filter': {'value': '5', "operator": "starts_with"}}
#         ],
#         "force_projection": {"type": "EPSG:3857", "x_column": None, "y_column": None}
#     }

#     ss = Settings()

#     ii = IntegrityLink(
#         id='edf9c114-fa3e-44d8-92cc-23200deb056f',
#         integrity_title='T',
#         staging_table_name='layer_2f207d6d_eee8_4f3c_a676_b76541c1712c',
#         final_table_name='parcels_in_geneve',
#         integrity_transformation=transf
#     )

#     get_metadata_suggestions(ii, ss)


# def get_integrity():
#     from src.models.integrity_link import IntegrityLink

#     transf = {
#         "columns": [
#             {'filter': None, "excluded": True, "original_name": "int"},
#             {'original_name': 'int', 'filter': {'value': '5', "operator": "starts_with"}}
#         ],
#         "force_projection": {"type": "EPSG:3857", "x_column": None, "y_column": None}
#     }

#     ii = IntegrityLink(
#         id='edf9c114-fa3e-44d8-92cc-23200deb056f',
#         integrity_title='T',
#         staging_table_name='layer_2f207d6d_eee8_4f3c_a676_b76541c1712c',
#         final_table_name='parcels_in_geneve',
#         integrity_transformation=transf
#     )
#     return ii


# def run_meta(ii):
#     from src.services.ai_service import get_metadata_suggestions
#     from src.core.config import Settings

#     ss = Settings()

#     return get_metadata_suggestions(ii, ss)
