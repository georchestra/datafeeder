import re
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any, ClassVar
from uuid import UUID

from data_manipulation.validators import validate_table_name
from pydantic import field_validator
from sqlalchemy import JSON, Column
from sqlalchemy import Enum as SqlEnum
from sqlmodel import Field, SQLModel

from src.models.data_import import FileType, ImportType, LastRunStatus


def get_enum_values(enum_cls: type[Enum]) -> list[str]:
    """Helper function to extract string values from an Enum class for SQLAlchemy Enum column."""
    return [member.value for member in enum_cls]


class IntegrityLink(SQLModel, table=True):
    __tablename__: ClassVar[str] = "integrity_link"  # type: ignore[misc]
    __table_args__ = {"schema": "datafeeder"}

    id: UUID | None = Field(
        default=None, primary_key=True, sa_column_kwargs={"server_default": "gen_random_uuid()"}
    )
    data_id: str | None = Field(default=None, max_length=256)
    metadata_id: str | None = Field(default=None, max_length=256)
    integrity_title: str | None = Field(default=None, max_length=256)
    integrity_owner: str = Field(max_length=256)
    integrity_organization: str = Field(max_length=63)
    # See data_manipulation.IntegrityTransformation for the full typed schema.
    integrity_transformation: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON),
        description="Full IntegrityTransformation config: columns, force_projection, join",
    )
    extra_config: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON),
        description="Arbitrary extra configuration (e.g. generate_metadata_with_ai)",
    )
    source_import_type: ImportType = Field(
        sa_column=Column(SqlEnum(ImportType, values_callable=get_enum_values), nullable=False)
    )
    source_url: str | None = None
    source_file_name: str | None = None
    source_file_type: FileType | None = Field(
        default=None,
        sa_column=Column(SqlEnum(FileType, values_callable=get_enum_values), nullable=True),
    )
    source_layer: str | None = Field(default=None, max_length=256)
    source_protocol: str | None = Field(default=None, max_length=32)
    source_username: str | None = None
    source_password_encrypted: str | None = None
    staging_table_name: str | None = Field(default=None, max_length=63)
    staging_retrieve_time: timedelta | None = None
    final_table_name: str | None = Field(default=None, max_length=63, unique=True)
    last_retrieval_timestamp: datetime | None = None
    # None until a first run has finished
    last_run_status: LastRunStatus | None = Field(
        default=None,
        sa_column=Column(SqlEnum(LastRunStatus, values_callable=get_enum_values), nullable=True),
    )
    schedule: str | None = Field(default=None, max_length=63)
    schedule_enabled: bool = Field(default=False)
    gn_is_published: bool = Field(default=False)
    gs_is_published: bool = Field(default=False)
    created_at: datetime | None = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column_kwargs={"server_default": "current_timestamp"},
    )
    is_reference_dataset: bool = Field(default=False)

    def parse_data_id(self) -> tuple[str, str] | None:
        """Split data_id formatted as 'workspace:layer' into its two components.

        Returns (workspace, layer) or None if data_id is absent or has no ':'.
        """
        if self.data_id and ":" in self.data_id:
            workspace, layer = self.data_id.split(":", 1)
            return workspace, layer
        return None

    @field_validator("integrity_organization")
    @classmethod
    def validate_organization(cls, v: str) -> str:
        """
        Validate organization name to prevent SQL injection.

        Organization names are used as PostgreSQL schema names, so they must
        follow strict naming rules to prevent SQL injection attacks.

        Args:
            v: The organization name to validate

        Returns:
            The validated organization name

        Raises:
            ValueError: If the organization name contains invalid characters
        """
        if not re.match(r"^[a-z][a-z0-9_]{0,62}$", v):
            raise ValueError(
                f"Invalid organization name '{v}'. "
                "Organization names must start with a lowercase letter and contain only "
                "lowercase letters, numbers, and underscores (max 63 characters)."
            )
        return v

    @field_validator("staging_table_name")
    @classmethod
    def validate_staging_table_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return validate_table_name(v, context="staging")

    @field_validator("final_table_name")
    @classmethod
    def validate_final_table_name(cls, v: str | None) -> str | None:
        """
        Validate final table name to prevent SQL injection.

        Final table names are used in SQL queries, so they must follow
        strict naming rules to prevent SQL injection attacks.

        Args:
            v: The final table name to validate (can be None)

        Returns:
            The validated final table name or None

        Raises:
            ValueError: If the final table name contains invalid characters
        """
        if v is None:
            return v
        return validate_table_name(v, context="final")
