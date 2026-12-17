"""Ingestion task group."""

import logging
import os
from typing import Any, Literal

from airflow.exceptions import AirflowException
from airflow.sdk import Variable, task, task_group
from callback import FAILURE_CODE_XCOM_KEY, SOURCE_DRIVER_XCOM_KEY
from data_manipulation.encryption import decrypt_credentials
from data_manipulation.ingestion import (
    IngestionError,
    ingest_data_from_database_into_postgis,
    ingest_data_from_file_into_postgis,
    ingest_data_from_ftp_into_postgis,
    ingest_data_from_ogc_service_into_postgis,
    ingest_data_from_url_into_postgis,
)
from data_manipulation.utils import parse_db_uri
from utils import (
    get_data_sql_engine,
    get_datafeeder_sql_engine,
    get_source_sql_engine,
    get_staging_schema,
)

logger = logging.getLogger(__name__)


def _resolve_staging_table_name(context: dict[str, Any], params: dict[str, Any]) -> str:
    ti = context.get("ti")

    # Try to get staging_table_name from params first (staging_dag case)
    target_table_name = params.get("staging_table_name")

    # If not in params, try XCom from generate_staging_table_name (process_dag scheduled case)
    if not target_table_name and ti:
        target_table_name = ti.xcom_pull(task_ids="generate_staging_table_name")
        logger.info(f"Using staging_table_name from XCom: {target_table_name}")
    else:
        logger.info(f"Using staging_table_name from params: {target_table_name}")

    if not target_table_name:
        raise AirflowException("staging_table_name is not provided")

    return target_table_name


def _push_driver(context: dict[str, Any], driver: str | None) -> None:
    """Hand the GDAL driver that read the source file, or jq, to the DAG's success callback."""
    context["ti"].xcom_push(key=SOURCE_DRIVER_XCOM_KEY, value=driver)


def _push_failure_code(context: dict[str, Any], error: Exception) -> None:
    """Hand the code of a failure the user can fix to the DAG's failure callback."""
    if isinstance(error, IngestionError):
        context["ti"].xcom_push(key=FAILURE_CODE_XCOM_KEY, value=error.code)


def _resolve_auth_credentials(
    params: dict[str, Any], label: str = "Basic Auth credentials"
) -> tuple[str, str] | None:
    encrypted_credentials = params.get("encrypted_credentials")
    if not encrypted_credentials:
        return None

    try:
        encryption_key = Variable.get("datafeeder_encryption_key", default=None)
        if not encryption_key:
            raise AirflowException(
                "Encryption key not found in Airflow Variables under 'datafeeder_encryption_key'"
            )

        engine = get_datafeeder_sql_engine()

        with engine.connect() as conn:
            username, password = decrypt_credentials(conn, encrypted_credentials, encryption_key)
            logger.info(f"Successfully decrypted {label}")
            return (username, password)
    except Exception as e:
        logger.error(f"Failed to decrypt {label}: {e}")
        raise AirflowException(f"Failed to decrypt credentials: {e}")


# GeoPackages holding several layers are rejected unless REJECT_MULTI_LAYER_GPKG=false:
# ogr2ogr would otherwise keep only the last layer. Other formats are never checked.
_REJECT_MULTI_LAYER_GPKG = os.environ.get(
    "REJECT_MULTI_LAYER_GPKG", "true"
).strip().lower() not in {
    "0",
    "false",
    "no",
}


def ingestion_group(group_id: Literal["initial_ingestion", "refresh_ingestion"]):
    """Factory function that creates an ingestion task group.

    Args:
        group_id: Identifier for the task group (initial_ingestion or refresh_ingestion)

    Returns:
        A task group for data ingestion
    """

    @task_group(group_id=group_id)  # type: ignore[misc]
    def _ingestion_impl() -> None:
        """Task group for ingestion tasks.

        Tasks can access runtime configuration via context.
        """

        @task.branch(task_id="select_ingestion_mode")  # type: ignore[misc]
        def do_branching(**context: dict[str, Any]) -> str | bool:
            params = context.get("params", {})
            source_type = params.get("source_type")
            logger.info(f"Ingestion source_type: {source_type}")
            match source_type:
                case "FILE":
                    return f"{group_id}.file_ingest_step"
                case "URL":
                    return f"{group_id}.url_ingest_step"
                case "FTP":
                    return f"{group_id}.ftp_ingest_step"
                case "DATABASE":
                    return f"{group_id}.database_ingest_step"
                case "API":
                    return f"{group_id}.api_ingest_step"
                case _:
                    raise AirflowException(f"Unsupported source_type: {source_type}")

        @task(task_id="file_ingest_step")
        def file_ingest_step(**context: dict[str, Any]) -> None:
            params = context.get("params", {})
            target_table_name = _resolve_staging_table_name(context, params)
            engine = get_data_sql_engine()
            try:
                driver = ingest_data_from_file_into_postgis(
                    params.get("source", ""),
                    target_table_name,
                    engine,
                    schema=get_staging_schema(),
                    reject_multi_layer_gpkg=_REJECT_MULTI_LAYER_GPKG,
                )
                _push_driver(context, driver)
            except Exception as e:
                _push_failure_code(context, e)
                raise AirflowException(f"Failed to ingest data from file: {e}")

        @task(task_id="url_ingest_step")
        def url_ingest_step(**context: dict[str, Any]) -> None:
            params = context.get("params", {})
            target_table_name = _resolve_staging_table_name(context, params)
            auth = _resolve_auth_credentials(params)
            engine = get_data_sql_engine()
            try:
                driver = ingest_data_from_url_into_postgis(
                    params.get("source", ""),
                    target_table_name,
                    engine,
                    schema=get_staging_schema(),
                    auth=auth,
                    reject_multi_layer_gpkg=_REJECT_MULTI_LAYER_GPKG,
                )
                _push_driver(context, driver)
            except Exception as e:
                _push_failure_code(context, e)
                raise AirflowException(f"Failed to ingest data from URL: {e}")

        @task(task_id="ftp_ingest_step")
        def ftp_ingest_step(**context: dict[str, Any]) -> None:
            params = context.get("params", {})
            target_table_name = _resolve_staging_table_name(context, params)
            auth = _resolve_auth_credentials(params, label="Ftp credentials")
            try:
                engine = get_data_sql_engine()
                schema = get_staging_schema()
                driver = ingest_data_from_ftp_into_postgis(
                    params.get("source", ""),
                    target_table_name,
                    engine,
                    schema,
                    auth,
                    reject_multi_layer_gpkg=_REJECT_MULTI_LAYER_GPKG,
                )
                _push_driver(context, driver)
            except Exception as e:
                _push_failure_code(context, e)
                raise AirflowException(f"Failed to ingest data from FTP: {e}")

        @task(task_id="database_ingest_step")
        def database_ingest_step(**context: dict[str, Any]) -> None:
            params = context.get("params", {})
            target_table_name = _resolve_staging_table_name(context, params)
            source = params.get("source", "")
            try:
                db_key, source_schema, source_table = parse_db_uri(source)
            except ValueError as e:
                raise AirflowException(str(e))

            try:
                source_engine = get_source_sql_engine(db_key)
                target_engine = get_data_sql_engine()

                ingest_data_from_database_into_postgis(
                    source_schema=source_schema,
                    source_table=source_table,
                    source_engine=source_engine,
                    target_table=target_table_name,
                    target_engine=target_engine,
                    target_schema=get_staging_schema(),
                )
            except AirflowException:
                raise
            except Exception as e:
                raise AirflowException(f"Failed to ingest data from database {source}: {e}")

        @task(task_id="api_ingest_step")
        def api_ingest_step(**context: dict[str, Any]) -> None:
            params = context.get("params", {})
            target_table_name = _resolve_staging_table_name(context, params)
            source = params.get("source", "")
            source_layer = params.get("source_layer", "")
            source_protocol = params.get("source_protocol", "wfs") or "wfs"
            if not source_layer:
                raise AirflowException("source_layer is required for API import")

            # Decrypt Basic Auth credentials if provided (e.g. protected WFS/OAPIF services)
            auth = _resolve_auth_credentials(params)

            engine = get_data_sql_engine()
            try:
                ingest_data_from_ogc_service_into_postgis(
                    source,
                    source_layer,
                    source_protocol,
                    target_table_name,
                    engine,
                    schema=get_staging_schema(),
                    auth=auth,
                )
            except Exception as e:
                raise AirflowException(f"Failed to ingest data from OGC service: {e}")

        do_branching() >> [
            file_ingest_step(),
            ftp_ingest_step(),
            url_ingest_step(),
            database_ingest_step(),
            api_ingest_step(),
        ]

    return _ingestion_impl
