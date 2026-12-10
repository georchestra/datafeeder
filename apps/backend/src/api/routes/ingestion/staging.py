import re
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import urlparse
from uuid import UUID, uuid4

import requests
from airflow_client.client.models.dag_run_patch_body import DAGRunPatchBody
from data_manipulation import (
    IntegrityTransformation,
    detect_column_type_from_sqla,
    detect_table_srid,
    joined_column_clashes,
    read_transformed_preview,
)
from data_manipulation.constants import FID_COLUMN
from data_manipulation.database import schema_exists, table_exists
from data_manipulation.ingestion import GEOJSON_DRIVERS, JQ_DRIVER
from data_manipulation.logging import configure_logging
from data_manipulation.models import ForceProjection as DataManipulationForceProjection
from data_manipulation.utils import build_db_uri, sanitize_name
from data_manipulation.validators import validate_schema_name, validate_table_name
from fastapi import APIRouter, Body, File, Form, Header, HTTPException, Query, UploadFile
from pydantic import ValidationError
from sqlalchemy import MetaData, Table, func, inspect, select
from sqlalchemy.orm.attributes import flag_modified
from starlette.concurrency import run_in_threadpool

from src.api.deps import DatafeederSessionDep, DataSessionDep, GeorchestraContextDep, GroupIdsDep
from src.core.callback import build_callback_url
from src.core.config import get_staging_schema
from src.core.db import data_engine, get_copy_source_database, get_source_engine
from src.core.encryption import encrypt_basic_auth
from src.core.logging import get_logger
from src.core.run_ids import make_initial_staging_run_id, make_staging_rerun_id
from src.core.security import AccessLevel, load_authorized_integrity_link
from src.models import (
    StagingResponse,
)
from src.models.data_import import (
    EXTENSION_MAP,
    ColumnConfig,
    FileType,
    ForceProjection,
    ImportType,
    LastRunStatus,
    StagingMetadata,
    StagingMetadataResponse,
    StagingPreviewResponse,
)
from src.models.integrity_link import IntegrityLink
from src.services.airflow_client import get_dag_run_api
from src.services.executor_factory import get_task_executor
from src.services.files import delete_temp_file, strip_file_extension, upload_file_to_temp
from src.services.georchestra import GeorchestraContext
from src.services.join_target import joins_geom, resolve_join_target

logger = get_logger()
configure_logging(logger)

router = APIRouter(prefix="/ingestion/staging", tags=["Ingestion"])

# Airflow-only callbacks; mounted under /internal (gateway restricts to ADMINISTRATOR).
# Excluded from the schema so the Angular client never generates wrappers for them.
internal_router = APIRouter(
    prefix="/ingestion/staging", tags=["Ingestion"], include_in_schema=False
)

_OAPIF_COLLECTIONS_RE = re.compile(r"/collections(/.*)?$")


def _generate_staging_table_name() -> str:
    """Generate a unique, readable staging table name.

    Returns:
        A unique uuid staging table name
    """
    return sanitize_name(str(uuid4()))


def _remove_staging_table(staging_table_name: str) -> None:
    """Remove a staging table from the data database.

    Args:
        staging_table_name: The name of the staging table to remove

    Raises:
        Logs errors but does not raise exceptions
    """
    try:
        validate_table_name(staging_table_name, context="staging")

        schema = get_staging_schema()
        metadata = MetaData(schema=schema)
        table = Table(staging_table_name, metadata)
        table.drop(data_engine, checkfirst=True)

        logger.info(f"Successfully removed staging table: {staging_table_name}")
    except Exception as e:
        logger.error(f"Error removing staging table {staging_table_name}: {e}")


def _staged_file_type(integrity_link: IntegrityLink) -> FileType | None:
    """File type of the GDAL driver ingestion recorded in the staging table's comment,
    which replaces the one guessed from the extension or MIME type; None unless the
    driver is of the GeoJSON family, or jq for a tabular JSON.

    Only file sources record one: a database or OGC table may bring its own comment along.
    """
    if not integrity_link.staging_table_name or integrity_link.source_import_type not in (
        ImportType.FILE,
        ImportType.URL,
        ImportType.FTP,
    ):
        return None
    try:
        comment = inspect(data_engine).get_table_comment(
            integrity_link.staging_table_name, schema=get_staging_schema()
        )["text"]
    except Exception as e:
        logger.warning(
            f"Could not read the comment of staging table {integrity_link.staging_table_name}: {e}"
        )
        return None
    if comment == JQ_DRIVER:
        return FileType.JSON
    return FileType.GEOJSON if comment in GEOJSON_DRIVERS else None


class _ImportSourceResult:
    def __init__(
        self,
        source: str | None,
        url: str | None,
        source_file_name: str | None,
        source_file_type: "FileType | None",
        auth_enabled: bool,
        source_layer: str | None = None,
        source_protocol: str | None = None,
    ) -> None:
        self.source = source
        self.url = url
        self.source_file_name = source_file_name
        self.source_file_type = source_file_type
        self.auth_enabled = auth_enabled
        self.source_layer = source_layer
        self.source_protocol = source_protocol


async def _process_import_source(
    type: "ImportType",
    geo_ctx: GeorchestraContext,
    url: Optional[str] = None,
    file: Optional[UploadFile] = None,
    auth_enabled: bool = False,
    username: Optional[str] = None,
    password: Optional[str] = None,
    ftp_host: Optional[str] = None,
    ftp_port: Optional[int] = None,
    ftp_path: Optional[str] = None,
    db_key: Optional[str] = None,
    db_schema: Optional[str] = None,
    db_table: Optional[str] = None,
    service_url: Optional[str] = None,
    layer_name: Optional[str] = None,
    service_protocol: Optional[str] = None,
) -> _ImportSourceResult:
    """Process the import source and extract file metadata.

    Returns:
        _ImportSourceResult containing source, url, source_file_name, source_file_type, auth_enabled
    """
    source = None
    source_file_name = None
    source_file_type = None

    match type:
        case ImportType.FILE:
            if file is None:
                raise HTTPException(status_code=400, detail="File is required")

            try:
                source_file_name, source_file_type, file_url = await upload_file_to_temp(
                    file, rand_id=str(uuid4())
                )
                source = file_url
                url = file_url
            except Exception as e:
                logger.error(f"Error processing uploaded file: {e}")
                raise HTTPException(
                    status_code=500, detail="i18nerror.import.dataSource.failedError"
                )

        case ImportType.URL:
            if not url:
                logger.error("URL is required for URL import type")
                raise HTTPException(status_code=400, detail="URL is required for URL import type")

            source = url
            source_file_name, source_file_type = _extract_url_metadata(
                url, auth_enabled, username, password
            )

        case ImportType.FTP:
            ftp_host = ftp_host.strip() if ftp_host else None
            ftp_path = ftp_path.strip() if ftp_path else None

            if not ftp_host or not ftp_port or not ftp_path or not username or not password:
                logger.error(
                    "FTP host, port, path, username and password are required for FTP import type"
                )
                raise HTTPException(
                    status_code=400,
                    detail="FTP host, port, path, username and password are required for FTP import type",
                )

            source = f"ftp://{ftp_host}:{ftp_port}/{ftp_path}"
            url = source
            source_file_name = ftp_path.rsplit("/", 1)[-1]
            source_file_type = _extract_filetype(source_file_name)
            auth_enabled = True

        case ImportType.DATABASE:
            if not db_key or not db_schema or not db_table:
                raise HTTPException(
                    status_code=400,
                    detail="Source database, schema and table are required for database import type",
                )
            try:
                validate_schema_name(db_schema)
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e))

            try:
                validate_table_name(db_table)
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e))

            source_db = get_copy_source_database(db_key)
            if not source_db or not source_db.is_available_to(geo_ctx):
                raise HTTPException(
                    status_code=422, detail=f"Unknown copy source database '{db_key}'"
                )
            source_engine = get_source_engine(db_key)
            assert source_engine is not None

            if source_db.schema_name and db_schema != source_db.schema_name:
                raise HTTPException(
                    status_code=422,
                    detail=f"Schema '{db_schema}' is not allowed for this source database",
                )

            if not schema_exists(source_engine, db_schema):
                raise HTTPException(
                    status_code=422,
                    detail=f"Schema '{db_schema}' not found in source database",
                )
            if not table_exists(source_engine, db_schema, db_table):
                raise HTTPException(
                    status_code=422,
                    detail=f"Table '{db_table}' not found in schema '{db_schema}'",
                )

            source = build_db_uri(db_key, db_schema, db_table)
            url = source
            auth_enabled = False

        case ImportType.API:
            if not service_url or not layer_name:
                raise HTTPException(
                    status_code=400,
                    detail="Service URL and layer name are required for API import type",
                )
            valid_protocols = {"wfs", "ogcFeatures"}
            if service_protocol and service_protocol.strip() not in valid_protocols:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid service_protocol '{service_protocol}': must be 'wfs' or 'ogcFeatures'",
                )
            raw_url = service_url.strip()
            if service_protocol == "ogcFeatures":
                raw_url = _OAPIF_COLLECTIONS_RE.sub("", raw_url.rstrip("/"))
            source = raw_url
            url = source
            auth_enabled = False
            return _ImportSourceResult(
                source=source,
                url=url,
                source_file_name=None,
                source_file_type=None,
                auth_enabled=auth_enabled,
                source_layer=layer_name.strip(),
                source_protocol=(service_protocol or "wfs").strip(),
            )

        case ImportType.EMPTY:
            raise HTTPException(status_code=422, detail="EMPTY datasets do not use staging import")

        case ImportType.PREFILLED:
            raise HTTPException(
                status_code=422, detail="PREFILLED datasets do not use staging import"
            )

        case ImportType.DIRECT_ACCESS:
            raise HTTPException(
                status_code=422, detail="DIRECT_ACCESS datasets do not use staging import"
            )

    return _ImportSourceResult(
        source=source,
        url=url,
        source_file_name=source_file_name,
        source_file_type=source_file_type,
        auth_enabled=auth_enabled,
    )


def _trigger_staging_task(
    integrity_link: "IntegrityLink",
    staging_table_name: str,
    source: str,
    import_type: "ImportType",
    encrypted_password: Optional[str],
    dag_run_id: str,
    source_layer: Optional[str] = None,
    source_protocol: Optional[str] = None,
) -> "StagingResponse":
    """Trigger the Airflow staging DAG and return the response.

    Returns:
        StagingResponse with integrity link ID, DAG ID, DAG run ID, and current status
    """
    callback_params = {
        "integrity_link_id": str(integrity_link.id),
        "dag_id": "staging_dag",
        "dag_run_id": dag_run_id,
    }
    success_callback_url = build_callback_url(
        "/internal/ingestion/staging/dag_success", callback_params
    )
    failure_callback_url = build_callback_url(
        "/internal/ingestion/staging/dag_failure", callback_params
    )

    logger.info(f"Success callback URL: {success_callback_url}")
    logger.info(f"Failure callback URL: {failure_callback_url}")
    logger.info(
        f"Triggering staging_dag with source_type: {import_type.value.upper()} and source: {source}"
    )

    try:
        executor = get_task_executor()
        task_info = executor.trigger_staging_task(
            run_id=dag_run_id,
            staging_table_name=staging_table_name,
            source=str(source),
            source_type=import_type.value.upper(),
            success_callback_url=success_callback_url,
            failure_callback_url=failure_callback_url,
            encrypted_credentials=encrypted_password,
            source_layer=source_layer,
            source_protocol=source_protocol,
        )

        return StagingResponse(
            integrity_link_id=str(integrity_link.id),
            dag_id=task_info.task_id,
            dag_run_id=task_info.run_id,
            status=task_info.status,
        )
    except Exception as e:
        logger.error(f"Error triggering task: {e}")
        raise HTTPException(status_code=500, detail=f"Task execution error: {e}")


def _extract_filetype(filename: str) -> FileType | None:
    """Extract file type from filename extension.

    Args:
        filename: The filename or path to extract the type from

    Returns:
        The FileType enum value or None if extension is not recognized
    """
    if not filename:
        return None

    # Extract extension and convert to lowercase
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

    return EXTENSION_MAP.get(extension)


def _extract_url_metadata(
    url: str, auth_enabled: bool = False, username: str | None = None, password: str | None = None
) -> tuple[str | None, FileType | None]:
    """Extract file name and file type from a URL using a HEAD request, falling back to GET
    if the server doesn't support HEAD.

    Args:
        url: The URL to inspect
        auth_enabled: Whether to use Basic Auth for the request
        username: Basic Auth username (if auth_enabled is True)
        password: Basic Auth password (if auth_enabled is True)

    Returns:
        A tuple of (source_file_name, source_file_type)

    Raises:
        HTTPException: If the URL cannot be accessed or has unsupported content type
    """
    try:
        headers = {
            "Accept": "*/*",
        }
        auth = (username, password) if auth_enabled and username and password else None

        try:
            head_response = requests.head(url, headers=headers, allow_redirects=True, auth=auth)
            head_response.raise_for_status()
        except requests.RequestException as head_error:
            # Some servers (e.g. certain WFS endpoints) don't support HEAD requests
            # properly and error out even though a GET on the same URL works fine.
            logger.warning(f"HEAD request failed for URL {url} ({head_error}); retrying with GET")
            head_response = requests.get(
                url, headers=headers, allow_redirects=True, auth=auth, stream=True
            )
            head_response.raise_for_status()
            head_response.close()

        source_file_name = None
        content_disposition = head_response.headers.get("content-disposition")
        if content_disposition:
            fname = re.findall("filename=(.+)", content_disposition)

            # Some servers use the filename* syntax for UTF-8 filenames, so check that if regular filename is not found
            if not fname:
                fname = re.findall("filename\\*=UTF-8''(.+)", content_disposition)

            # If filename is found, strip quotes and extract base name without extension
            if fname:
                source_file_name = fname[0].strip('"').rsplit(".", 1)[0]

        # Extract url stem and extension as fallback
        url_basename = urlparse(url).path.rsplit("/", 1)[-1]
        url_stem, url_ext = (
            url_basename.rsplit(".", 1) if "." in url_basename else (url_basename, "")
        )
        url_ext = url_ext.lower()

        # Falling back to URL-based extraction
        if not source_file_name and url_stem:
            source_file_name = url_stem

        if not source_file_name:
            logger.warning(
                f"Filename not found for URL {url} in content-disposition header or URL path"
            )

        source_file_type = None
        content_type = head_response.headers.get("content-type")
        if content_type:
            # Extract the MIME type without parameters (e.g., charset)
            mime_type = content_type.split(";")[0].strip().lower()
            if mime_type in (
                "application/vnd.geo+json",
                "application/geo+json",
                "application/json",
            ):
                source_file_type = FileType.GEOJSON
            elif mime_type in ("text/csv", "application/csv"):
                source_file_type = FileType.CSV
            elif mime_type in ("application/geopackage+sqlite3", "application/x-sqlite3"):
                source_file_type = FileType.GPKG
            elif mime_type in (
                "application/vnd.apache.parquet",
                "application/x-parquet",
                "application/parquet",
            ):
                source_file_type = FileType.PARQUET
            elif "application/zip" in content_type:
                # TODO: could be shapefile or zipped CSV, need better detection
                source_file_type = FileType.SHAPEFILE

        # Fall back to extension-based detection for generic MIME types
        if source_file_type is None and url_ext:
            source_file_type = EXTENSION_MAP.get(url_ext)

        if source_file_type is None:
            logger.warning(
                f"Un-detected content type for URL {url}: content-type='{content_type}', url_ext='{url_ext}'"
            )

        return source_file_name, source_file_type

    except Exception as e:
        logger.error(f"Error accessing URL {url}: {e}")
        raise HTTPException(status_code=400, detail=f"Error accessing URL: {e}")


@router.post(
    "/",
    response_model=StagingResponse,
    summary="Submit data for staging import",
    description="Submit data for staging import by triggering the Airflow staging DAG.",
)
async def submit_staging(
    session: DatafeederSessionDep,
    geo_ctx: GeorchestraContextDep,
    type: ImportType = Form(...),
    url: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    auth_enabled: bool = Form(False),
    username: Optional[str] = Form(None),
    password: Optional[str] = Form(None),
    ftp_host: Optional[str] = Form(None),
    ftp_port: Optional[int] = Form(None),
    ftp_path: Optional[str] = Form(None),
    db_key: Optional[str] = Form(None),
    db_schema: Optional[str] = Form(None),
    db_table: Optional[str] = Form(None),
    service_url: Optional[str] = Form(None),
    layer_name: Optional[str] = Form(None),
    service_protocol: Optional[str] = Form(None),
    sec_username: str = Header(..., alias="sec-username", include_in_schema=False),
    sec_org: str = Header(..., alias="sec-org", include_in_schema=False),
) -> StagingResponse:
    """
    Submit data for staging import.

    Args:
        type: Import type (file, URL, FTP, database, etc.)
        url: Optional URL if import type is URL
        file: Optional file upload if import type is file
        auth_enabled: Whether authentication is enabled for the source
        username: Optional username for authentication
        password: Optional password for authentication
        ftp_host: Optional FTP host if import type is FTP
        ftp_port: Optional FTP port if import type is FTP
        ftp_path: Optional FTP path if import type is FTP
        db_key: Optional SOURCE_DATABASES key of a copy entry if import type is database
        db_schema: Optional schema name if import type is database
        db_table: Optional table name if import type is database
        service_url: Optional service URL if import type is API (WFS/OGC API Features)
        layer_name: Optional layer/collection name if import type is API
        service_protocol: Optional protocol if import type is API ('wfs' or 'ogcFeatures')
        sec_username: Username from geOrchestra security headers
        sec_org: Organization from geOrchestra security headers

    Returns:
        StagingResponse with integrity link ID, DAG ID, DAG run ID, and current DAG run status
    """
    url = url.strip() if url else None
    username = username.strip() if username else None
    password = password.strip() if password else None

    import_source = await _process_import_source(
        type=type,
        geo_ctx=geo_ctx,
        url=url,
        file=file,
        auth_enabled=auth_enabled,
        username=username,
        password=password,
        ftp_host=ftp_host,
        ftp_port=ftp_port,
        ftp_path=ftp_path,
        db_key=db_key.strip() if db_key else None,
        db_schema=db_schema.strip() if db_schema else None,
        db_table=db_table.strip() if db_table else None,
        service_url=service_url,
        layer_name=layer_name,
        service_protocol=service_protocol,
    )

    staging_table_name = _generate_staging_table_name()

    encrypted_password = None
    if import_source.auth_enabled and username and password:
        try:
            encrypted_password = encrypt_basic_auth(session.connection(), username, password)
        except Exception as e:
            logger.error(f"Failed to encrypt credentials: {e}")
            raise HTTPException(status_code=500, detail="Failed to encrypt credentials")

    integrity_link = IntegrityLink(
        integrity_owner=sec_username,
        integrity_organization=sec_org,
        source_import_type=type,
        source_url=import_source.url,
        source_file_name=import_source.source_file_name,
        source_file_type=import_source.source_file_type,
        source_layer=import_source.source_layer,
        source_protocol=import_source.source_protocol,
        source_username=username if import_source.auth_enabled else None,
        source_password_encrypted=encrypted_password if import_source.auth_enabled else None,
        staging_table_name=staging_table_name,
    )
    session.add(integrity_link)
    session.commit()
    session.refresh(integrity_link)

    integrity_link_id_as_string = str(integrity_link.id)

    logger.info(
        f"Created IntegrityLink {integrity_link.id} for DAG run {integrity_link_id_as_string} | "
        f"owner={sec_username} | org={sec_org} | table={staging_table_name}"
    )

    # Off the event loop: the local executor downloads uploaded files from this backend
    return await run_in_threadpool(
        _trigger_staging_task,
        integrity_link=integrity_link,
        staging_table_name=staging_table_name,
        source=import_source.source or "",
        import_type=type,
        encrypted_password=encrypted_password,
        dag_run_id=make_initial_staging_run_id(integrity_link_id_as_string),
        source_layer=import_source.source_layer,
        source_protocol=import_source.source_protocol,
    )


@router.put(
    "/{integrity_link_id}",
    response_model=StagingResponse,
    summary="Submit data for existing staging import",
    description="Submit data for existing staging import by triggering the Airflow staging DAG.",
)
async def edit_staging(
    session: DatafeederSessionDep,
    geo_ctx: GeorchestraContextDep,
    integrity_link_id: str,
    type: ImportType = Form(...),
    url: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    auth_enabled: bool = Form(False),
    username: Optional[str] = Form(None),
    password: Optional[str] = Form(None),
    ftp_host: Optional[str] = Form(None),
    ftp_port: Optional[int] = Form(None),
    ftp_path: Optional[str] = Form(None),
    db_key: Optional[str] = Form(None),
    db_schema: Optional[str] = Form(None),
    db_table: Optional[str] = Form(None),
    service_url: Optional[str] = Form(None),
    layer_name: Optional[str] = Form(None),
    service_protocol: Optional[str] = Form(None),
    sec_username: str = Header(..., alias="sec-username", include_in_schema=False),
    sec_org: str = Header(..., alias="sec-org", include_in_schema=False),
) -> StagingResponse:
    """
    Submit data for existing staging import.

    Args:
        integrity_link_id: IntegrityLink UUID to update
        type: Import type (file, URL, FTP, database, etc.)
        url: Optional URL if import type is URL
        file: Optional file upload if import type is file
        auth_enabled: Whether authentication is enabled for the source
        username: Optional username for authentication
        password: Optional password for authentication
        ftp_host: Optional FTP host if import type is FTP
        ftp_port: Optional FTP port if import type is FTP
        ftp_path: Optional FTP path if import type is FTP
        db_key: Optional SOURCE_DATABASES key of a copy entry if import type is database
        db_schema: Optional schema name if import type is database
        db_table: Optional table name if import type is database
        service_url: Optional service URL if import type is API (WFS/OGC API Features)
        layer_name: Optional layer/collection name if import type is API
        service_protocol: Optional protocol if import type is API ('wfs' or 'ogcFeatures')
        sec_username: Username from geOrchestra security headers
        sec_org: Organization from geOrchestra security headers

    Returns:
        StagingResponse with integrity link ID, DAG ID, DAG run ID, and current DAG run status
    """
    url = url.strip() if url else None
    username = username.strip() if username else None
    password = password.strip() if password else None

    import_source = await _process_import_source(
        type=type,
        geo_ctx=geo_ctx,
        url=url,
        file=file,
        auth_enabled=auth_enabled,
        username=username,
        password=password,
        ftp_host=ftp_host,
        ftp_port=ftp_port,
        ftp_path=ftp_path,
        db_key=db_key.strip() if db_key else None,
        db_schema=db_schema.strip() if db_schema else None,
        db_table=db_table.strip() if db_table else None,
        service_url=service_url,
        layer_name=layer_name,
        service_protocol=service_protocol,
    )

    staging_table_name = _generate_staging_table_name()

    encrypted_password = None
    if import_source.auth_enabled and username and password:
        try:
            encrypted_password = encrypt_basic_auth(session.connection(), username, password)
        except Exception as e:
            logger.error(f"Failed to encrypt credentials: {e}")
            raise HTTPException(status_code=500, detail="Failed to encrypt credentials")

    integrity_link = session.get(IntegrityLink, UUID(integrity_link_id))
    if not integrity_link:
        raise HTTPException(status_code=404, detail="IntegrityLink not found")

    old_staging_table_name = integrity_link.staging_table_name

    integrity_link.source_import_type = type
    integrity_link.source_url = import_source.url
    integrity_link.source_file_name = import_source.source_file_name
    integrity_link.source_file_type = import_source.source_file_type
    integrity_link.source_layer = import_source.source_layer
    integrity_link.source_protocol = import_source.source_protocol
    integrity_link.source_username = username if import_source.auth_enabled else None
    integrity_link.source_password_encrypted = (
        encrypted_password if import_source.auth_enabled else None
    )
    integrity_link.staging_table_name = staging_table_name
    integrity_link.integrity_transformation = None  # Clear any existing transformations on edit !! warning this may break process if recurrent edits are needed, need to find better way to handle this

    session.commit()
    session.refresh(integrity_link)

    if old_staging_table_name:
        _remove_staging_table(old_staging_table_name)

    dag_run_id = make_staging_rerun_id(
        str(integrity_link.id), int(datetime.now(timezone.utc).timestamp())
    )

    logger.info(
        f"Updated IntegrityLink {integrity_link.id} | "
        f"owner={integrity_link.integrity_owner} | org={integrity_link.integrity_organization} | table={staging_table_name}"
    )

    # Off the event loop: the local executor downloads uploaded files from this backend
    return await run_in_threadpool(
        _trigger_staging_task,
        integrity_link=integrity_link,
        staging_table_name=staging_table_name,
        source=import_source.source or "",
        import_type=type,
        encrypted_password=encrypted_password,
        dag_run_id=dag_run_id,
        source_layer=import_source.source_layer,
        source_protocol=import_source.source_protocol,
    )


def _delete_temp_source_file(integrity_link: IntegrityLink) -> None:
    """Delete the temp upload file of a FILE-sourced dataset, best-effort.

    Only FILE imports create a temp file; URL/FTP/DATABASE/API source_urls
    point at external sources and must not be touched.
    """
    if integrity_link.source_url and integrity_link.source_import_type == ImportType.FILE:
        try:
            delete_temp_file(integrity_link.source_url)
        except Exception as e:
            logger.error(f"Error deleting temp file: {e}")


@internal_router.post("/dag_success")
def dag_success_callback(
    session: DatafeederSessionDep,
    integrity_link_id: str = Query(..., description="IntegrityLink ID"),
) -> None:
    """
    Success callback endpoint called by Airflow DAG on successful completion.
    Updates the existing IntegrityLink record with job duration.

    Args:
        session: Database session (injected)
        integrity_link_id: IntegrityLink UUID (required)
    """
    integrity_link = session.get(IntegrityLink, UUID(integrity_link_id))
    if not integrity_link:
        raise HTTPException(status_code=404, detail="IntegrityLink not found")

    if integrity_link.created_at is None:
        raise HTTPException(status_code=500, detail="IntegrityLink created_at is missing")

    now = datetime.now(timezone.utc)
    created_at = (
        integrity_link.created_at.replace(tzinfo=timezone.utc)
        if integrity_link.created_at.tzinfo is None
        else integrity_link.created_at
    )
    integrity_link.staging_retrieve_time = now - created_at
    integrity_link.source_file_type = (
        _staged_file_type(integrity_link) or integrity_link.source_file_type
    )
    session.commit()
    session.refresh(integrity_link)

    _delete_temp_source_file(integrity_link)


@internal_router.post("/dag_failure")
def dag_failure_callback(
    datafeeder_session: DatafeederSessionDep,
    data_session: DataSessionDep,
    integrity_link_id: str = Query(..., description="IntegrityLink ID"),
    dag_id: str = Query(..., description="DAG ID"),
    dag_run_id: str = Query(..., description="DAG run ID"),
    reason: str | None = Query(None, description="Failure reason from Airflow context"),
) -> None:
    """
    Failure callback endpoint called by Airflow DAG on failure.
    Deletes the IntegrityLink and drops the staging table.

    Args:
        datafeeder_session: Datafeeder database session (injected)
        data_session: Data database session (injected)
        integrity_link_id: IntegrityLink UUID (required)
    """
    logger.info(
        f"dag_failure_callback | integrity_link_id={integrity_link_id} dag_run_id={dag_run_id} reason={reason!r}"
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
    integrity_link = datafeeder_session.get(IntegrityLink, UUID(integrity_link_id))
    if not integrity_link:
        raise HTTPException(status_code=404, detail="IntegrityLink not found")

    _delete_temp_source_file(integrity_link)

    is_rerun = integrity_link.last_retrieval_timestamp is not None  # it is a rerun/reconfig

    if not is_rerun:
        if integrity_link.staging_table_name:
            try:
                validate_table_name(integrity_link.staging_table_name, context="staging")
                schema = get_staging_schema()
                table = Table(integrity_link.staging_table_name, MetaData(schema=schema))
                table.drop(data_engine, checkfirst=True)
                data_session.commit()
            except ValueError as e:
                logger.error(f"Invalid staging table name in database: {e}")
            except Exception as e:
                logger.error(
                    f"Error dropping staging table {integrity_link.staging_table_name}: {e}"
                )

        datafeeder_session.delete(integrity_link)
        datafeeder_session.commit()
    else:
        integrity_link.last_run_status = LastRunStatus.FAILED
        datafeeder_session.commit()


def _detect_original_projection(
    staging_table_name: str,
    engine: Any,
    schema: str | None,
) -> str | None:
    """Return the CRS string if the staging table contains geographic data."""
    try:
        return detect_table_srid(staging_table_name, engine, schema)
    except Exception as e:
        logger.warning(f"Could not detect original projection: {e}")
    return None


def _source_name(link: IntegrityLink) -> str | None:
    if link.source_import_type == ImportType.DATABASE and link.source_url:
        # source_url format: db://{db_key}/{schema}/{table} — take the last segment
        return link.source_url.rsplit("/", 1)[-1]
    if link.source_import_type == ImportType.API:
        return link.source_layer
    return None


def _resolve_columns(
    saved_columns: list[ColumnConfig] | None,
    table: Table,
) -> list[ColumnConfig]:
    """Return the saved column configs (with live original types), or the live DB schema.

    The primary key of the staging table is left out: the final table gets its own.
    """
    if saved_columns:
        column_sqla_types = {col.name: col.type for col in table.columns}
        columns: list[ColumnConfig] = []
        for col_cfg in saved_columns:
            if col_cfg.original_name == FID_COLUMN:
                continue
            sqla_type = column_sqla_types.get(col_cfg.original_name)
            if sqla_type is not None:
                col_cfg = col_cfg.model_copy(
                    update={"original_type": detect_column_type_from_sqla(sqla_type)}
                )
            columns.append(col_cfg)
        return columns

    return [
        ColumnConfig(
            original_name=col.name,
            original_type=detect_column_type_from_sqla(col.type),
        )
        for col in table.columns
        if col.name != FID_COLUMN
    ]


@router.get("/{integrity_link_id}/metadata")
def get_staging_metadata(
    data_session: DataSessionDep,
    datafeeder_session: DatafeederSessionDep,
    geo_ctx: GeorchestraContextDep,
    integrity_link_id: str,
    group_ids: GroupIdsDep,
) -> StagingMetadataResponse:
    """
    Get metadata of the staging table.

    If a transformation configuration has been saved via PUT metadata, the saved
    column configurations (with rename/exclude/cast/filter settings) are returned.
    Otherwise, columns are built from the staging table schema (original names only).

    Args:
        data_session: Data database session (injected)
        datafeeder_session: Datafeeder database session (injected)
        geo_ctx: geOrchestra security context
        integrity_link_id: IntegrityLink UUID (required)

    Returns:
        Metadata of the staging table
    """
    integrity_link, _ = load_authorized_integrity_link(
        integrity_link_id, AccessLevel.METADATA_WRITE, geo_ctx, datafeeder_session, group_ids
    )

    staging_table_name = integrity_link.staging_table_name
    if not staging_table_name:
        raise HTTPException(status_code=422, detail="No staging table available for this dataset")

    source_import_type = integrity_link.source_import_type
    source_file_type = integrity_link.source_file_type
    title = (
        integrity_link.integrity_title
        or strip_file_extension(integrity_link.source_file_name)
        or _source_name(integrity_link)
        or ""
    )
    transformation: IntegrityTransformation | None = None
    if integrity_link.integrity_transformation:
        try:
            transformation = IntegrityTransformation.model_validate(
                integrity_link.integrity_transformation
            )
        except ValidationError as e:
            logger.warning(f"Could not deserialize saved transformation config: {e}")

    schema = get_staging_schema()
    table = Table(
        staging_table_name,
        MetaData(schema=schema),
        autoload_with=data_engine,
    )
    row_count = data_session.scalar(select(func.count()).select_from(table)) or 0
    original_projection = _detect_original_projection(
        staging_table_name,
        data_engine,
        schema,
    )

    return StagingMetadataResponse(
        title=title,
        import_type=source_import_type,
        file_type=source_file_type,
        columns=_resolve_columns(transformation.columns if transformation else None, table),
        row_count=row_count,
        force_projection=ForceProjection.model_validate(
            transformation.force_projection, from_attributes=True
        )
        if transformation and transformation.force_projection
        else None,
        original_projection=original_projection,
        join=transformation.join if transformation else None,
        has_final_table=integrity_link.final_table_name is not None,
        layer_name=integrity_link.source_layer
        if integrity_link.source_import_type == ImportType.API
        else None,
    )


@router.put("/{integrity_link_id}/metadata")
def edit_staging_metadata(
    data_session: DataSessionDep,
    datafeeder_session: DatafeederSessionDep,
    geo_ctx: GeorchestraContextDep,
    integrity_link_id: str,
    group_ids: GroupIdsDep,
    config: StagingMetadata = Body(
        ...,
        description="Staging configuration including columns, file type, projection, and title",
    ),
) -> StagingMetadataResponse:
    """
    Configure staging data endpoint called by frontend to update IntegrityLink
    with any additional configuration before finalizing the import.

    Validates column names (empty or duplicate new_name values are rejected).
    Persists the full IntegrityTransformation (columns + force_projection + join) to the DB.

    Args:
        data_session: Data database session (injected)
        datafeeder_session: Datafeeder database session (injected)
        geo_ctx: geOrchestra security context
        integrity_link_id: IntegrityLink UUID (required)
        config: Staging configuration with columns (ColumnConfig list), file_type,
                force_projection, join, and title

    Returns:
        Updated staging metadata with saved column configurations
    """
    integrity_link, _ = load_authorized_integrity_link(
        integrity_link_id, AccessLevel.METADATA_WRITE, geo_ctx, datafeeder_session, group_ids
    )

    if config.columns:
        # Validate column names: no empty names and no duplicates (after rename).
        # `name` is the *effective* output name for each column: new_name if set,
        # original_name otherwise.  Checking effective names catches all collision
        # scenarios including new_name of one column clashing with original_name of
        # another (when that column has no new_name).
        seen: set[str] = set()
        for col in config.columns:
            name = col.new_name or col.original_name
            if not name or not name.strip():
                raise HTTPException(
                    status_code=422,
                    detail=f"Column '{col.original_name}' has an empty name. "
                    "Column names cannot be empty.",
                )
            if name in seen:
                raise HTTPException(
                    status_code=422,
                    detail=f"Duplicate column name '{name}'. Each column must have a unique name.",
                )
            seen.add(name)

    if config.join:
        # Checked again on each preview and process, where a bad name would only
        # surface as a failed preview or a failed DAG run.
        for joined in config.join.columns:
            if not joined.output_name().strip():
                raise HTTPException(
                    status_code=422,
                    detail=f"Joined column '{joined.original_name}' has an empty name. "
                    "Column names cannot be empty.",
                )
        projection = config.force_projection
        build_point = bool(projection and projection.x_column and projection.y_column)
        clashes = joined_column_clashes(config.columns, config.join, build_point)
        if clashes:
            raise HTTPException(
                status_code=422,
                detail=f"Joined column names {clashes} are already used or reserved. "
                "Each column must have a unique name.",
            )

    if config.title:
        integrity_link.source_file_name = config.title
    if config.file_type:
        integrity_link.source_file_type = config.file_type

    force_proj = (
        DataManipulationForceProjection(
            type=config.force_projection.type,
            x_column=config.force_projection.x_column,
            y_column=config.force_projection.y_column,
        )
        if config.force_projection
        else None
    )
    # Its own final table is dropped before being recreated on each process.
    if config.join and config.join.integrity_link_id == integrity_link.id:
        raise HTTPException(status_code=422, detail="A dataset cannot be joined with itself")
    # Only the joined dataset's id is saved: preview and process check it can be joined.
    transformation = IntegrityTransformation(
        columns=config.columns or None,
        force_projection=force_proj,
        join=config.join,
    )
    integrity_link.integrity_transformation = transformation.model_dump(mode="json")
    flag_modified(integrity_link, "integrity_transformation")

    datafeeder_session.commit()
    datafeeder_session.refresh(integrity_link)

    return get_staging_metadata(
        data_session=data_session,
        datafeeder_session=datafeeder_session,
        geo_ctx=geo_ctx,
        integrity_link_id=integrity_link_id,
        group_ids=group_ids,
    )


@router.get("/{integrity_link_id}/preview")
def get_staging_preview(
    data_session: DataSessionDep,
    datafeeder_session: DatafeederSessionDep,
    geo_ctx: GeorchestraContextDep,
    integrity_link_id: str,
    group_ids: GroupIdsDep,
    limit: int = Query(10, description="Number of rows to preview"),
    raw: bool = Query(
        False,
        description=(
            "When true, return original data ignoring saved transformation config. "
            "Used as fallback when transformation causes an error."
        ),
    ),
    include_excluded: bool = Query(
        False,
        description=(
            "When true, return all columns including those flagged as excluded "
            "in the transformation config. Other transformations (rename, cast, "
            "filter, projection) are still applied."
        ),
    ),
) -> StagingPreviewResponse:
    """
    Get a preview of the data in the staging table.

    Returns both tabular data (for table display) and GeoJSON (for map display).

    When raw=false (default): applies saved transformation config (exclusion, filters,
    rename, cast, projection). When raw=true: returns original data without any
    transformation applied (useful as fallback on preview error).

    When include_excluded=true: returns all columns including those flagged as
    excluded, while still applying other transformations (rename, cast, filter,
    projection).

    Args:
        data_session: Data database session (injected)
        datafeeder_session: Datafeeder database session (injected)
        integrity_link_id: IntegrityLink UUID (required)
        limit: Number of rows to preview (optional, default is 10)
        raw: When true, bypass all transformations and return original data
        include_excluded: When true, return all columns even if flagged as excluded

    Returns:
        Preview data from the staging table, transformed based on saved config
    """

    integrity_link, _ = load_authorized_integrity_link(
        integrity_link_id, AccessLevel.METADATA_WRITE, geo_ctx, datafeeder_session, group_ids
    )

    staging_table_name = integrity_link.staging_table_name
    if not staging_table_name:
        raise HTTPException(status_code=500, detail="Staging table name is missing")

    # Load transformation config from DB
    schema = get_staging_schema()
    engine = data_engine
    config: IntegrityTransformation | None = None

    if not raw and integrity_link.integrity_transformation:
        try:
            config = IntegrityTransformation.model_validate(integrity_link.integrity_transformation)
        except Exception as e:
            logger.warning(f"Could not deserialize transformation config, using raw: {e}")
    # SECURITY NOTE: when raw=True, config remains None and read_transformed_preview
    # returns ALL columns including those marked as excluded in the saved config.
    # This is intentional — raw mode is a debug/fallback path used when the
    # transformation itself causes a preview error. If excluded columns contain
    # sensitive data, access to this endpoint should be restricted at the
    # infrastructure level (authentication / authorisation) rather than relying
    # on the exclusion flag alone.

    # A joined geom replaces the excluded staging geom: it is the one to map.
    joined_geom = joins_geom(config)
    # Excluded staging columns replaced by a joined one stay excluded even with
    # include_excluded: they would clash with it.
    joined_columns: set[str] = (
        {col.output_name() for col in config.join.columns}
        if config is not None and config.join
        else set()
    )

    # Track whether the geom column is explicitly excluded in the saved config.
    # Used below to suppress map data even when include_excluded=True.
    geom_excluded_in_config = (
        not raw
        and config is not None
        and config.columns is not None
        and any(col.original_name == "geom" and col.excluded for col in config.columns)
        and not joined_geom
    )

    # When include_excluded is requested, strip excluded=True from all columns
    # so SQL-level filtering keeps them in the query results.
    if include_excluded and config is not None and config.columns:
        config = config.model_copy(
            update={
                "columns": [
                    ColumnConfig(
                        original_name=col.original_name,
                        original_type=col.original_type,
                        new_name=col.new_name,  # renaming should still apply to excluded columns in preview
                        excluded=False,  # override to False to include in preview
                        cast_type=None,  # cast is not supported in preview, so ignore any cast_type in config
                        filter=None,  # filter is not supported in preview, so ignore any filter_expression in config
                    )
                    if col.excluded and col.output_name() not in joined_columns
                    else col
                    for col in config.columns
                ]
            }
        )

    join_target = resolve_join_target(config.join if config else None, datafeeder_session)

    try:
        preview = read_transformed_preview(
            staging_table_name, engine, config, schema=schema, limit=limit, join_target=join_target
        )

        data = preview.rows
        geojson_data = preview.geojson
        is_geographic = preview.is_geographic

        # If the geom column was excluded in the saved config, suppress map data
        # regardless of include_excluded. Raw mode bypasses this rule.
        if geom_excluded_in_config:
            is_geographic = False
            geojson_data = None

        return StagingPreviewResponse.model_validate(
            {"data": data, "geojson": geojson_data, "is_geographic": is_geographic}
        )

    except Exception as e:
        logger.error(f"Error applying transformations for preview: {e}")
        raise HTTPException(status_code=500, detail=f"{e}")
