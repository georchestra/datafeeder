import concurrent.futures
from datetime import UTC, datetime
from uuid import UUID

from airflow_client.client.models.dag_run_patch_body import DAGRunPatchBody
from data_manipulation.constants import DEFAULT_GEOMETRY_COLUMN, POSTGIS_TABLE_NAME_MAX_LENGTH
from data_manipulation.database import (
    create_schema,
    get_available_table_name,
    read_table_extent,
)
from data_manipulation.models import IntegrityTransformation
from data_manipulation.utils import (
    sanitize_name,
)
from data_manipulation.validators import validate_table_name
from fastapi import APIRouter, Header, HTTPException, Query
from sqlalchemy import MetaData, Table

from src.api.deps import (
    ConsoleServiceDep,
    DatafeederSessionDep,
    DataSessionDep,
    GeorchestraContextDep,
    GeoServerServiceDep,
    GroupIdsDep,
    MetadataServiceDep,
)
from src.core.callback import build_callback_url
from src.core.config import get_data_schema, get_settings, get_staging_schema
from src.core.db import data_engine
from src.core.logging import get_logger
from src.core.run_ids import make_manual_process_run_id
from src.core.security import AccessLevel, load_authorized_integrity_link
from src.models import (
    ProcessRequest,
    ProcessResponse,
)
from src.models.data_import import LastRunStatus
from src.models.integrity_link import IntegrityLink
from src.services.ai_service import generate_ai_metadata as generate_ai_metadata_with_llm
from src.services.airflow_client import get_dag_run_api
from src.services.executor_factory import get_task_executor
from src.services.join_target import joins_geom, resolve_join_target
from src.services.layer_publication import publish_data_db_table
from src.services.metadata_publication import publish_new_record
from src.services.schedule_service import clear_schedule

router = APIRouter(prefix="/ingestion/process", tags=["Ingestion"])

# Airflow-only callbacks; mounted under /internal (gateway restricts to ADMINISTRATOR).
# Excluded from the schema so the Angular client never generates wrappers for them.
internal_router = APIRouter(
    prefix="/ingestion/process", tags=["Ingestion"], include_in_schema=False
)

logger = get_logger()


def _is_geom_excluded(transformation: IntegrityTransformation | None) -> bool:
    """Return True when the geometry column is explicitly excluded in the transformation config."""
    if transformation is None or transformation.columns is None:
        return False
    return any(
        col.original_name == DEFAULT_GEOMETRY_COLUMN and col.excluded
        for col in transformation.columns
    )


def _has_xy_projection(transformation: IntegrityTransformation | None) -> bool:
    """Return True when the transformation config builds a geometry from X/Y columns."""
    if transformation is None or transformation.force_projection is None:
        return False
    fp = transformation.force_projection
    return bool(fp.x_column and fp.y_column)


def _normalize_title(raw: str | None, fallback: str = "No title") -> str:
    """Strip whitespace from title; return fallback when the result is empty."""
    if raw is not None:
        stripped = raw.strip()
        if stripped:
            return stripped
    return fallback


@router.post(
    "/",
    response_model=ProcessResponse,
    summary="Submit staging data for processing",
    description="Submit staging data for processing by triggering the Airflow process DAG.",
)
def process_staging_data(
    request: ProcessRequest,
    session: DatafeederSessionDep,
    geo_ctx: GeorchestraContextDep,
    group_ids: GroupIdsDep,
    geoserver_service: GeoServerServiceDep,
    metadata_service: MetadataServiceDep,
    console_service: ConsoleServiceDep,
    sec_username: str = Header(..., alias="sec-username", include_in_schema=False),
) -> ProcessResponse:
    """
    Submit staging data for processing.

    Creates GeoNetwork metadata immediately using pre-computed layer URLs, then triggers the
    Airflow DAG. GeoServer workspace/datastore/layer creation happens in dag_success_callback
    once the final table exists and the actual bbox can be computed.

    Args:
        request: Process configuration including integrity link ID and title
        geo_ctx: geOrchestra security context

    Returns:
        StagingResponse with integrity link ID, DAG ID, DAG run ID, and current DAG run status
    """

    # Load IntegrityLink and verify OWNER_ONLY permission (owner or admin)
    integrity_link, _ = load_authorized_integrity_link(
        request.integrity_link_id, AccessLevel.OWNER_ONLY, geo_ctx, session, group_ids
    )

    # Get staging table name from IntegrityLink
    staging_table_name = integrity_link.staging_table_name
    if not staging_table_name:
        raise HTTPException(status_code=400, detail="Staging table name not found in IntegrityLink")

    parsed_transformation = (
        IntegrityTransformation.model_validate(integrity_link.integrity_transformation)
        if integrity_link.integrity_transformation
        else None
    )
    # Before any side effect: the joined dataset must still be joinable.
    join_target = resolve_join_target(
        parsed_transformation.join if parsed_transformation else None, session
    )

    title = _normalize_title(request.title)
    dag_run_id = make_manual_process_run_id(
        str(integrity_link.id), int(datetime.now(UTC).timestamp())
    )
    workspace_name = integrity_link.integrity_organization.lower()
    target_schema = get_data_schema(workspace_name)
    final_table_name = (
        integrity_link.final_table_name
        if integrity_link.last_retrieval_timestamp is not None
        else get_available_table_name(
            data_engine,
            target_schema,
            sanitize_name(title, max_length=POSTGIS_TABLE_NAME_MAX_LENGTH),
        )
    )
    if not final_table_name:
        raise HTTPException(
            status_code=400,
            detail="Could not generate unique final table name",
        )

    # Validate the generated table name (defense in depth)
    try:
        validate_table_name(
            final_table_name, context="final", max_length=POSTGIS_TABLE_NAME_MAX_LENGTH
        )
    except ValueError as e:
        logger.error(f"Generated invalid final table name from title '{title}': {e}")
        raise HTTPException(
            status_code=400,
            detail=f"Title produces invalid table name: {e}",
        )

    # Set integrity_title
    integrity_link.integrity_title = title

    # Apply recurrence schedule if provided, or clear it
    if request.recurrence is not None:
        integrity_link.schedule = request.recurrence.cron
        integrity_link.schedule_enabled = True
        logger.info(
            f"Recurrence set for IntegrityLink {integrity_link.id}: "
            f"{request.recurrence} → {request.recurrence.cron}"
        )
    else:
        clear_schedule(integrity_link)

    # --- Prepare layer URLs and GeoNetwork metadata ---
    # Determine whether the data will end up geographic: either the staging table
    # already exposes a `geom` column, or the transformation config builds one
    # from X/Y columns during the process DAG (force_projection), or the join adds
    # the geometry of the joined dataset.
    try:
        staging_meta = MetaData(schema=get_staging_schema())
        staging_tbl = Table(staging_table_name, staging_meta, autoload_with=data_engine)
        has_staging_geom = DEFAULT_GEOMETRY_COLUMN in staging_tbl.c and not _is_geom_excluded(
            parsed_transformation
        )
    except Exception:
        has_staging_geom = False

    builds_geom_from_xy = _has_xy_projection(parsed_transformation)
    if builds_geom_from_xy:
        logger.info(
            f"force_projection with x/y is set for IntegrityLink {integrity_link.id}; "
            "treating as geographic for metadata publication"
        )

    is_geographic = has_staging_geom or builds_geom_from_xy or joins_geom(parsed_transformation)

    # Create and publish metadata to GeoNetwork, only if metadata_id is not already set (first time process, not re-run)
    if integrity_link.metadata_id is None:
        try:
            # Compute layer URLs — pure string building, no GeoServer API call
            layer_urls = geoserver_service.build_layer_urls_for_metadata(
                workspace_name=workspace_name,
                table_name=final_table_name,
                is_geographic=is_geographic,
            )
            publish_new_record(
                metadata_service, console_service, integrity_link, geo_ctx, layer_urls
            )
        except Exception as e:
            logger.error(
                f"Failed to publish metadata for IntegrityLink {integrity_link.id}: {e}",
                exc_info=True,
            )
            raise HTTPException(
                status_code=500,
                detail="import.metadataPublication.error",
            )

    # Generate AI metadata if requested (soft failure)
    if request.generate_metadata_with_ai:
        integrity_link.final_table_name = final_table_name
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(
                    generate_ai_metadata_with_llm,
                    integrity_link,
                    get_settings(),
                    request.ai_data_source,
                )
                future.result(timeout=120)  # 2 minutes
            logger.info(f"AI metadata generation completed for IntegrityLink {integrity_link.id}")
        except concurrent.futures.TimeoutError:
            logger.warning(
                "AI metadata generation timed out for IntegrityLink %s (>120s)",
                integrity_link.id,
            )
        except Exception as e:
            logger.warning(
                "AI metadata generation failed for IntegrityLink %s: %s",
                integrity_link.id,
                e,
                exc_info=True,
            )

    # Persist all changes before triggering the DAG
    integrity_link.final_table_name = final_table_name
    integrity_link.extra_config = {
        **(integrity_link.extra_config or {}),
        "generate_metadata_with_ai": request.generate_metadata_with_ai,
    }
    try:
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(integrity_link)

    # Build callback parameters (no user info needed — metadata already created)
    callback_params = {
        "integrity_link_id": str(integrity_link.id),
        "final_table_name": final_table_name,
        "dag_id": "process_dag",
        "dag_run_id": dag_run_id,
        "target_schema": target_schema,
    }

    # Build callback URLs
    success_callback_url = build_callback_url(
        "/internal/ingestion/process/dag_success", callback_params
    )
    failure_callback_url = build_callback_url(
        "/internal/ingestion/process/dag_failure", callback_params
    )

    try:
        executor = get_task_executor()
        task_info = executor.trigger_process_task(
            run_id=dag_run_id,
            staging_table_name=staging_table_name,
            final_table_name=final_table_name,
            integrity_transformation=integrity_link.integrity_transformation or {},
            success_callback_url=success_callback_url,
            failure_callback_url=failure_callback_url,
            last_retrieval_timestamp=integrity_link.last_retrieval_timestamp,
            target_schema=target_schema,
            join_target=join_target,
            generate_metadata_with_ai=request.generate_metadata_with_ai,
        )

        return ProcessResponse(
            integrity_link_id=request.integrity_link_id,
            dag_id=task_info.task_id,
            dag_run_id=task_info.run_id,
            status=task_info.status,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Task execution error: {e}")


@internal_router.post("/dag_success")
async def dag_success_callback(
    datafeeder_session: DatafeederSessionDep,
    geoserver_service: GeoServerServiceDep,
    metadata_service: MetadataServiceDep,
    integrity_link_id: str = Query(..., description="IntegrityLink ID"),
    final_table_name: str = Query(..., description="Final table name"),
    target_schema: str | None = Query(
        default=None,
        description="PostgreSQL schema of the final table (default: get_data_schema(organization))",
    ),
) -> None:
    """
    Success callback endpoint called by Airflow DAG on successful completion.
    Creates the GeoServer workspace/datastore/layer with the actual bbox now that the table exists.

    Args:
        datafeeder_session: Database session (injected)
        integrity_link_id: IntegrityLink UUID (required)
        final_table_name: Final table name created by the process DAG
        target_schema: PostgreSQL schema of the final table (default: get_data_schema(organization))
    """
    integrity_link = datafeeder_session.get(IntegrityLink, UUID(integrity_link_id))
    if not integrity_link:
        raise HTTPException(status_code=404, detail="IntegrityLink not found")
    # Not passed by scheduled runs
    target_schema = target_schema or get_data_schema(integrity_link.integrity_organization)

    workspace_name = integrity_link.integrity_organization.lower()
    is_geographic = False

    # Create PostgreSQL schema (idempotent) — uses target_schema, not always workspace_name
    try:
        create_schema(data_engine, target_schema)
        logger.info(f"Created/verified PostgreSQL schema: {target_schema}")
    except Exception as e:
        logger.error(
            f"Failed to create schema for IntegrityLink {integrity_link.id}: {e}", exc_info=True
        )

    # Create GeoServer workspace, datastore, and layer with actual bbox
    try:
        extent = read_table_extent(data_engine, target_schema, final_table_name)
        is_geographic = extent.is_geographic
        await publish_data_db_table(
            geoserver_service, integrity_link, final_table_name, target_schema, extent
        )
    except Exception as e:
        logger.error(
            f"Failed to publish to GeoServer for IntegrityLink {integrity_link.id}: {e}",
            exc_info=True,
        )

    # Update retrieval timestamp
    integrity_link.final_table_name = final_table_name
    integrity_link.last_retrieval_timestamp = datetime.now(UTC)
    integrity_link.last_run_status = LastRunStatus.SUCCESS

    datafeeder_session.commit()
    datafeeder_session.refresh(integrity_link)

    # Update revision date in GeoNetwork metadata (soft failure)
    if integrity_link.metadata_id is not None:
        try:
            layer_urls = geoserver_service.build_layer_urls_for_metadata(
                workspace_name=workspace_name,
                table_name=final_table_name,
                is_geographic=is_geographic,
            )
            metadata_service.read_schema_from_gn(
                str(integrity_link.metadata_id)
            ).update_revision_date(datetime.now(UTC)).add_online_resources_from_layer_urls_19115_3(
                layer_urls
            ).upload_to_gn()
        except Exception as e:
            logger.warning(
                "Failed to update revision date for IntegrityLink %s: %s",
                integrity_link.id,
                e,
                exc_info=True,
            )

    logger.info(
        f"Process DAG success for IntegrityLink {integrity_link.id} | "
        f"final_table={final_table_name}"
    )


@internal_router.post("/dag_failure")
async def dag_failure_callback(
    data_session: DataSessionDep,
    datafeeder_session: DatafeederSessionDep,
    integrity_link_id: str = Query(..., description="IntegrityLink ID"),
    dag_id: str = Query(..., description="DAG ID"),
    dag_run_id: str = Query(..., description="DAG run ID"),
    final_table_name: str = Query(None, description="Final table name (if created)"),
    target_schema: str | None = Query(
        default=None,
        description="PostgreSQL schema of the final table (default: get_data_schema(organization))",
    ),
    reason: str | None = Query(None, description="Failure reason from Airflow context"),
) -> None:
    """
    Failure callback endpoint called by Airflow DAG on failure.
    Drops the final table of a first run and marks the IntegrityLink as failed.

    Args:
        data_session: Data database session (injected)
        datafeeder_session: Datafeeder database session (injected)
        integrity_link_id: IntegrityLink UUID (required)
        final_table_name: Final table name (optional, in case it was partially created)

    Returns:
        Success message with cleanup details
    """
    # Query existing IntegrityLink
    integrity_link = datafeeder_session.get(IntegrityLink, UUID(integrity_link_id))
    if not integrity_link:
        raise HTTPException(status_code=404, detail="IntegrityLink not found")
    # Not passed by scheduled runs
    target_schema = target_schema or get_data_schema(integrity_link.integrity_organization)

    # A re-run keeps the table of the last successful run
    if final_table_name and integrity_link.last_retrieval_timestamp is None:
        try:
            # CRITICAL: Validate table name before using in SQL (defense in depth)
            validate_table_name(final_table_name, context="final")

            metadata = MetaData(schema=target_schema)
            table = Table(final_table_name, metadata)
            table.drop(data_session.get_bind(), checkfirst=True)
            data_session.commit()
        except ValueError as e:
            # Log validation error but continue with cleanup
            logger.error(f"Invalid table name in callback: {e}")
        except Exception as e:
            # Log the error but continue with IntegrityLink deletion
            logger.error(f"Error dropping final table {final_table_name}: {e}")

    # Mark the integrity link as failed (keep it for auditing purposes)
    integrity_link.last_run_status = LastRunStatus.FAILED
    datafeeder_session.commit()
    logger.error(
        f"Process DAG failure for IntegrityLink {integrity_link.id} | "
        f"final_table={final_table_name} | reason={reason!r}"
    )
    if reason:
        try:
            get_dag_run_api().patch_dag_run(
                dag_id=dag_id,
                dag_run_id=dag_run_id,
                dag_run_patch_body=DAGRunPatchBody(note=reason),
            )
        except Exception as e:
            logger.error(f"Failed to set dag_run note: {e}")
