from uuid import UUID

from data_manipulation.database import read_table_extent, schema_exists, table_exists
from data_manipulation.utils import build_db_uri, sanitize_name
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import col, select

from src.api.deps import (
    ConsoleServiceDep,
    DatafeederSessionDep,
    GeorchestraContextDep,
    GeoServerServiceDep,
    GroupIdsDep,
    MetadataServiceDep,
)
from src.api.routes.ingestion.integrity_link_admin import (
    _sync_data_sharing_safe,  # pyright: ignore[reportPrivateUsage]
)
from src.core.config import DirectAccessSourceDatabase, get_settings
from src.core.db import get_source_engine
from src.core.logging import get_logger
from src.core.security import AccessLevel, load_authorized_integrity_link
from src.models.data_import import ImportType, IntegrityLinkResponse
from src.models.integrity_link import IntegrityLink
from src.services.dataset_deletion_service import DatasetDeletionService
from src.services.georchestra import GeorchestraContext
from src.services.layer_publication import direct_access_datastore_name, publish_table
from src.services.metadata_publication import publish_new_record

router = APIRouter(prefix="/ingestion/integrity-link", tags=["Ingestion"])
logger = get_logger()


class CreateDirectAccessDatasetRequest(BaseModel):
    db_key: str = Field(min_length=1, description="Key of a direct_access SOURCE_DATABASES entry")
    schema_name: str = Field(min_length=1)
    table_name: str = Field(min_length=1)
    title: str | None = None
    integrity_link_id: UUID | None = Field(
        default=None,
        description="Dataset switched to direct access: its copied data is replaced by the table, "
        "keeping its link, record and rules",
    )


# Fields of a copied source, staging or processing, cleared when switching to direct access
_COPIED_SOURCE_FIELDS = (
    "data_id",
    "source_file_name",
    "source_file_type",
    "source_layer",
    "source_protocol",
    "source_username",
    "source_password_encrypted",
    "integrity_transformation",
    "staging_table_name",
    "staging_retrieve_time",
    "final_table_name",
    "last_retrieval_timestamp",
    "schedule",
)


def _get_direct_access_database(
    db_key: str, geo_ctx: GeorchestraContext
) -> DirectAccessSourceDatabase:
    db = get_settings().SOURCE_DATABASES.get(db_key)
    if not isinstance(db, DirectAccessSourceDatabase):
        raise HTTPException(status_code=404, detail=f"Unknown direct access database '{db_key}'")
    if not db.is_available_to(geo_ctx):
        raise HTTPException(status_code=403, detail="Not allowed to use this database")
    return db


@router.post(
    "/direct-access",
    response_model=IntegrityLinkResponse,
    status_code=201,
    summary="Create a direct access dataset",
    description=(
        "Publish a table of a direct_access source database in place, without copy: "
        "creates the integrity link, its GeoNetwork metadata record and its GeoServer layer, "
        "in a datastore of the organization workspace reading the table schema through the "
        "database JNDI reference. No staging or processing DAG is triggered. With "
        "integrity_link_id, the dataset switches to direct access instead: its processing DAG, "
        "layer and tables are deleted and its record layer links point to the new layer."
    ),
)
async def create_direct_access_dataset(
    request: CreateDirectAccessDatasetRequest,
    session: DatafeederSessionDep,
    geo_ctx: GeorchestraContextDep,
    group_ids: GroupIdsDep,
    geoserver_service: GeoServerServiceDep,
    metadata_service: MetadataServiceDep,
    console_service: ConsoleServiceDep,
) -> IntegrityLinkResponse:
    existing = None
    if request.integrity_link_id:
        existing, _ = load_authorized_integrity_link(
            str(request.integrity_link_id), AccessLevel.OWNER_ONLY, geo_ctx, session, group_ids
        )
        # A direct access dataset without layer is a switch that failed at publication
        if existing.data_id and existing.source_import_type in (
            ImportType.PREFILLED,
            ImportType.DIRECT_ACCESS,
        ):
            raise HTTPException(status_code=422, detail="Dataset without copied data")
    # Deleted before publication: does not take the name of the table
    old_layer = existing.final_table_name if existing else None

    db = _get_direct_access_database(request.db_key, geo_ctx)
    schema, table = request.schema_name, request.table_name

    # GeoServer names the layer and reads the table under its sanitized name
    if sanitize_name(table) != table:
        raise HTTPException(
            status_code=422,
            detail=f"Table name '{table}' cannot be published as is: "
            "lowercase letters, digits and underscores only",
        )

    if db.schema_name and schema != db.schema_name:
        raise HTTPException(
            status_code=422,
            detail=f"Schema '{schema}' is not allowed for this source database",
        )

    engine = get_source_engine(request.db_key)
    if engine is None or not schema_exists(engine, schema):
        raise HTTPException(status_code=422, detail=f"Schema '{schema}' not found")
    if not table_exists(engine, schema, table):
        raise HTTPException(
            status_code=422, detail=f"Table '{table}' not found in schema '{schema}'"
        )

    source_url = build_db_uri(request.db_key, schema, table)
    workspace_name = geo_ctx.organization.lower()
    duplicate = session.exec(
        select(IntegrityLink.id).where(
            col(IntegrityLink.source_import_type) == ImportType.DIRECT_ACCESS,
            col(IntegrityLink.source_url) == source_url,
            col(IntegrityLink.integrity_organization) == geo_ctx.organization,
        )
    ).first()
    if duplicate is not None:
        logger.info("%s already published by dataset %s", source_url, duplicate)
        raise HTTPException(status_code=409, detail="i18nerror.directAccess.tableAlreadyPublished")

    # Layer names are unique per workspace: another store may already publish this name
    if table != old_layer and geoserver_service.workspace_layer_exists(workspace_name, table):
        logger.info("Layer '%s' already exists in workspace '%s'", table, workspace_name)
        raise HTTPException(status_code=409, detail="i18nerror.directAccess.layerNameTaken")

    try:
        extent = read_table_extent(engine, schema, table)
    except Exception as e:
        logger.error("Failed to read extent of %s: %s", source_url, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to read the table extent")

    title = (request.title or "").strip() or table
    if existing is None:
        integrity_link = IntegrityLink(
            integrity_owner=geo_ctx.username,
            integrity_organization=geo_ctx.organization,
            source_import_type=ImportType.DIRECT_ACCESS,
            source_url=source_url,
            integrity_title=title,
        )
        session.add(integrity_link)
        session.flush()
        session.refresh(integrity_link)
    else:
        integrity_link = existing
        try:
            DatasetDeletionService(geoserver_service, metadata_service).delete_dataset(
                integrity_link, session, delete_metadata=False, delete_link=False
            )
        except Exception as e:
            logger.error("Failed to delete the data of %s: %s", integrity_link.id, e, exc_info=True)
            raise HTTPException(status_code=500, detail="Failed to delete the processing DAG")
        for field in _COPIED_SOURCE_FIELDS:
            setattr(integrity_link, field, None)
        integrity_link.schedule_enabled = False
        integrity_link.source_import_type = ImportType.DIRECT_ACCESS
        integrity_link.source_url = source_url
        integrity_link.integrity_title = integrity_link.integrity_title or title
        # The copied data is gone: the switch is kept even if the publication fails, to be retried
        session.commit()

    layer_urls = geoserver_service.build_layer_urls_for_metadata(
        workspace_name=workspace_name, table_name=table, is_geographic=extent.is_geographic
    )
    new_record = not integrity_link.metadata_id
    try:
        if new_record:
            publish_new_record(
                metadata_service,
                console_service,
                integrity_link,
                geo_ctx,
                layer_urls,
            )
    except Exception as e:
        logger.error(
            "Failed to publish metadata for direct access dataset %s: %s",
            integrity_link.id,
            e,
            exc_info=True,
        )
        session.rollback()
        raise HTTPException(status_code=500, detail="import.metadataPublication.error")

    # One datastore per database schema in the organization workspace
    try:
        await publish_table(
            geoserver_service,
            integrity_link,
            table,
            extent,
            datastore_name=direct_access_datastore_name(request.db_key, schema),
            pg_schema=schema,
            jndi_reference=db.jndi_reference,
        )
    except Exception as e:
        logger.error(
            "Failed to publish direct access dataset %s to GeoServer: %s",
            integrity_link.id,
            e,
            exc_info=True,
        )
        if new_record:
            metadata_service.delete_record(str(integrity_link.metadata_id))
        session.rollback()
        raise HTTPException(status_code=500, detail="Failed to publish the layer to GeoServer")

    session.commit()
    session.refresh(integrity_link)

    if existing is not None:
        _sync_data_sharing_safe(session, integrity_link, geoserver_service, console_service)
    if old_layer and integrity_link.metadata_id:
        try:
            metadata_service.read_schema_from_gn(
                integrity_link.metadata_id
            ).replace_layer_online_resources(
                f"{workspace_name}:{old_layer}", layer_urls
            ).upload_to_gn()
        except Exception as e:
            logger.warning("Failed to update the layer links of %s: %s", integrity_link.id, e)

    logger.info(
        "%s direct access dataset %s: %s published as %s",
        "Created" if existing is None else "Switched to",
        integrity_link.id,
        source_url,
        integrity_link.data_id,
    )
    return IntegrityLinkResponse.model_validate(integrity_link)
