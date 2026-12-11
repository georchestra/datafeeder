from datetime import datetime, timedelta
from enum import Enum
from typing import Any
from uuid import UUID

from data_manipulation.models import CastType as CastType
from data_manipulation.models import ColumnConfig as ColumnConfig
from data_manipulation.models import ColumnFilter as ColumnFilter
from data_manipulation.models import FilterOperator as FilterOperator
from data_manipulation.models import JoinConfig as JoinConfig
from data_manipulation.validators import validate_table_name
from geojson_pydantic import Feature, FeatureCollection
from geojson_pydantic.geometries import Geometry
from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

from src.core.task_executor import TaskStatus
from src.models.integrity_link_rule import IntegrityLinkRule, RuleType, RuleValue
from src.models.recurrence import RecurrencePreset


class ImportType(str, Enum):
    """Supported import types"""

    URL = "url"
    FILE = "file"
    DATABASE = "database"
    API = "api"
    FTP = "ftp"
    EMPTY = "empty"
    PREFILLED = "prefilled"
    DIRECT_ACCESS = "direct_access"


# Distinct from EffectiveAccess (security.py, the caller's access level).
# Lives here, not in security.py, to avoid a circular import via ImportType.
class PublicAccess(str, Enum):
    """Public access level of a dataset, shown on the dashboard."""

    UNCONFIGURED = "unconfigured"
    RESTRICTED = "restricted"
    OPEN = "open"


class IntegrityLinkSortField(str, Enum):
    """Column the integrity link list can be sorted by."""

    TITLE = "title"
    CREATED_AT = "created_at"


class SortOrder(str, Enum):
    """Sort direction."""

    ASC = "asc"
    DESC = "desc"


class LastRunStatus(str, Enum):
    """Outcome of the last finished ingestion run of a dataset."""

    FAILED = "failed"
    SUCCESS = "success"


class FileType(str, Enum):
    """Supported file types"""

    CSV = "csv"
    GEOJSON = "geojson"
    JSON = "json"
    SHAPEFILE = "shapefile"
    GPKG = "gpkg"
    PARQUET = "parquet"
    ZIP = "zip"


EXTENSION_MAP: dict[str, FileType] = {
    "csv": FileType.CSV,
    "geojson": FileType.GEOJSON,
    "json": FileType.JSON,
    "shp": FileType.SHAPEFILE,
    "gpkg": FileType.GPKG,
    "parquet": FileType.PARQUET,
    "geoparquet": FileType.PARQUET,
    "zip": FileType.ZIP,
}


class ProcessRequest(BaseModel):
    """Request model for final import endpoint"""

    integrity_link_id: str
    title: str | None = None
    recurrence: RecurrencePreset | None = None


class UpdateMetadataGnRequest(BaseModel):
    """Payload sent by the frontend to save metadata to GeoNetwork and sync the title."""

    serialized_xml: str
    title: str


class StagingResponse(BaseModel):
    """Response model for import endpoint"""

    integrity_link_id: str
    dag_id: str
    dag_run_id: str
    status: TaskStatus


class ProcessResponse(BaseModel):
    """Response model for final import endpoint"""

    integrity_link_id: str
    dag_id: str
    dag_run_id: str
    status: TaskStatus


class StatusResponse(BaseModel):
    """Response model for status endpoint"""

    status: TaskStatus


class ColumnMetadata(BaseModel):
    """Metadata for a single column (legacy: use ColumnConfig for full configuration)"""

    name: str


class ForceProjection(BaseModel):
    """Force projection configuration for coordinate columns"""

    type: str = ""  # e.g., "EPSG:4326"
    y_column: str | None = None
    x_column: str | None = None


class StagingMetadata(BaseModel):
    """Metadata for staging data"""

    columns: list[ColumnConfig]
    title: str
    file_type: FileType | None
    force_projection: ForceProjection | None = None
    original_projection: str | None = None
    join: JoinConfig | None = None


class StagingMetadataResponse(StagingMetadata):
    """Metadata for staging data"""

    import_type: ImportType
    row_count: int
    has_final_table: bool
    layer_name: str | None = None


class StagingPreviewResponse(BaseModel):
    """Preview data from staging table"""

    data: list[dict[str, Any]]
    geojson: FeatureCollection[Feature[Geometry, dict[str, Any]]] | None = Field(
        default=None,
        description="GeoJSON FeatureCollection, only present for geographic data",
    )
    is_geographic: bool = Field(
        default=False,
        description="Indicates if the staging table contains geometry data",
    )


class IntegrityLinkListItem(BaseModel):
    """Response model for integrity link in list view (excludes sensitive fields)."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    integrity_title: str | None
    integrity_owner: str
    integrity_organization: str
    source_import_type: ImportType
    source_file_name: str | None
    source_file_type: FileType | None
    source_url: str | None
    source_layer: str | None = None
    source_protocol: str | None = None
    staging_table_name: str | None
    final_table_name: str | None
    metadata_id: str | None
    data_id: str | None
    created_at: datetime | None
    last_retrieval_timestamp: datetime | None
    last_run_status: LastRunStatus | None = None
    schedule: str | None
    schedule_enabled: bool
    preset_id: RecurrencePreset | None = None
    access_level: str | None = Field(
        default=None,
        description="User's effective access level: ADMIN, OWNER, WRITE, or READ",
    )
    gn_is_published: bool = False
    gs_is_published: bool = False
    public_access: PublicAccess = PublicAccess.UNCONFIGURED
    has_final_table: bool = False
    is_reference_dataset: bool = False
    owner_display_name: str | None = None
    organization_display_name: str | None = None

    @field_validator("id", mode="before")
    @classmethod
    def convert_uuid_to_str(cls, v: UUID | str | None) -> str:
        """Convert UUID to string for serialization."""
        return str(v) if v is not None else ""


class IntegrityLinkListResponse(BaseModel):
    """Response for integrity links list with lazy loading support."""

    items: list[IntegrityLinkListItem]
    has_more: bool
    offset: int
    next_offset: int  # raw DB offset to pass verbatim on the next page request
    total: int | None = None  # links matching the filters, all pages; first page only


class JoinableTable(BaseModel):
    """A table available as a join target."""

    id: UUID
    integrity_title: str | None
    table_schema: str
    table_name: str


class JoinableColumn(BaseModel):
    """A column of a joinable table."""

    column_name: str


class IntegrityLinkResponse(BaseModel):
    """Response model for IntegrityLink entity."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    data_id: str | None
    metadata_id: str | None
    integrity_title: str | None
    integrity_owner: str
    integrity_organization: str
    integrity_transformation: dict[str, Any] | None = None
    source_import_type: ImportType
    source_url: str | None
    source_layer: str | None = None
    source_protocol: str | None = None
    source_file_name: str | None
    source_file_type: FileType | None
    source_username: str | None
    staging_table_name: str | None
    staging_retrieve_time: timedelta | None
    final_table_name: str | None
    last_retrieval_timestamp: datetime | None
    schedule: str | None
    schedule_enabled: bool
    preset_id: RecurrencePreset | None = None
    created_at: datetime | None
    gn_is_published: bool | None
    gs_is_published: bool | None
    access_level: str | None = None
    is_reference_dataset: bool

    @computed_field
    @property
    def layer_qualified_name(self) -> str | None:
        if not self.final_table_name:
            return None
        return f"{self.integrity_organization.lower()}:{self.final_table_name}"


class IntegrityLinkGsPublishResponse(IntegrityLinkResponse):
    """IntegrityLinkResponse augmented with GeoServer ACL read roles after a publish/unpublish operation."""

    gs_read_roles: list[str] | None = None
    rules: list[IntegrityLinkRule] = []


# Lowercased, it names a GeoServer workspace and a PostgreSQL schema
ORGANIZATION_PATTERN = r"^[A-Za-z][A-Za-z0-9_]{0,62}$"


class ExportedRule(BaseModel):
    """Permission rule naming its group, whose Console UUID differs on each platform.

    The group is a role, or an organization for METADATA rules in GN_SYNC_MODE ORG.
    """

    rule_type: RuleType
    rule_value: RuleValue
    group_name: str = Field(min_length=1)


class IntegrityLinkExport(BaseModel):
    """Dataset definition, without its data, publication state or source password."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    metadata_id: str | None
    integrity_title: str | None
    integrity_owner: str
    integrity_organization: str = Field(pattern=ORGANIZATION_PATTERN)
    integrity_transformation: dict[str, Any] | None = None
    source_import_type: ImportType
    source_url: str | None
    source_layer: str | None = None
    source_protocol: str | None = None
    source_file_name: str | None = None
    source_file_type: FileType | None = None
    source_username: str | None = None
    has_source_password: bool = False
    final_table_name: str | None
    data_id: str | None = None
    last_retrieval_timestamp: datetime | None = None
    schedule: str | None = None
    preset_id: RecurrencePreset | None = None
    is_reference_dataset: bool = False
    # Without the "everyone" rules, which make the publication state
    rules: list[ExportedRule] = []

    @field_validator("final_table_name")
    @classmethod
    def validate_final_table_name(cls, v: str | None) -> str | None:
        return None if v is None else validate_table_name(v, context="final")


class IntegrityLinkImportMode(str, Enum):
    """How an imported dataset gets its data on the target platform."""

    ATTACH = "attach"  # final table already here (e.g. copied with PUT .../data)
    REPROCESS = "reprocess"  # re-ingested from the source (url, apis ..)


class IntegrityLinkImportRequest(BaseModel):
    """Import of a dataset exported from another platform."""

    link: IntegrityLinkExport
    copy_recurrence: bool = Field(
        default=False, description="Also set the recurrence schedule of the exported dataset"
    )
    source_password: str | None = Field(
        default=None,
        description="Source password, required when the exported dataset has one",
    )
    copy_rules: bool = Field(
        default=False,
        description="Also set the permission rules of the exported dataset: each role and "
        "organization must exist on this platform, under the same name",
    )


class IntegrityLinkImportResponse(BaseModel):
    """Result of a dataset import; DAG run fields are set in reprocess mode only."""

    integrity_link_id: str
    mode: IntegrityLinkImportMode
    dag_id: str | None = None
    dag_run_id: str | None = None
    status: TaskStatus | None = None


class TableDataStatus(BaseModel):
    """Where the data of a dataset exported from another platform would be created."""

    schema_name: str
    table_name: str
    exists: bool
    used_by: UUID | None = Field(default=None, description="Dataset using this table name")


class TableDataImportResponse(BaseModel):
    """Final table created from the data of a dataset exported from another platform."""

    schema_name: str
    table_name: str
    row_count: int


class IntegrityLinkOwnershipRequest(BaseModel):
    """New owner, and new organization if it changes."""

    owner: str = Field(min_length=1)
    organization: str | None = Field(default=None, pattern=ORGANIZATION_PATTERN)
