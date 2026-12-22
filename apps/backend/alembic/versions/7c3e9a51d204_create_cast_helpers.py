"""create the cast helper functions in the data database

Revision ID: 7c3e9a51d204
Revises: 69fffa1efda8
Create Date: 2026-12-22

"""

from collections.abc import Sequence

from sqlalchemy import text

from src.core.db import data_engine

# revision identifiers, used by Alembic.
revision: str = "7c3e9a51d204"
down_revision: str | None = "69fffa1efda8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CAST_HELPERS = """
CREATE FUNCTION public.datafeeder_to_numeric(v text)
RETURNS double precision AS $$
BEGIN
    RETURN v::double precision;
EXCEPTION WHEN others THEN
    RETURN NULL;
END;
$$ LANGUAGE plpgsql IMMUTABLE;

CREATE FUNCTION public.datafeeder_to_date(v text)
RETURNS timestamp without time zone AS $$
BEGIN
    RETURN v::timestamp without time zone;
EXCEPTION WHEN others THEN
    RETURN NULL;
END;
$$ LANGUAGE plpgsql IMMUTABLE;

CREATE FUNCTION public.datafeeder_to_bool(v text)
RETURNS boolean AS $$
DECLARE
    s text := lower(trim(v));
BEGIN
    IF s IN ('true', '1', 'yes', 'on', 't', 'y') THEN
        RETURN true;
    ELSIF s IN ('false', '0', 'no', 'off', 'f', 'n') THEN
        RETURN false;
    ELSE
        RETURN NULL;
    END IF;
END;
$$ LANGUAGE plpgsql IMMUTABLE;
"""


def upgrade() -> None:
    # Not op.execute: the data database can differ from the one Alembic migrates
    with data_engine.begin() as conn:
        # Previous versions created them on each transformation
        if conn.scalar(text("SELECT to_regproc('public.datafeeder_to_bool')")) is None:
            conn.execute(text(_CAST_HELPERS))


def downgrade() -> None:
    with data_engine.begin() as conn:
        for name in ("numeric", "date", "bool"):
            conn.execute(text(f"DROP FUNCTION IF EXISTS public.datafeeder_to_{name}(text)"))
