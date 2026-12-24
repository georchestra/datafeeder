from data_manipulation.utils import parse_db_uri
from sqlalchemy import MetaData, Table, text
from sqlmodel import Session, select

from src.core.config import get_data_schema, get_settings, is_shared_schema
from src.core.db import data_engine
from src.core.logging import get_logger
from src.core.task_executor import TaskExecutorType
from src.models.data_import import ImportType
from src.models.integrity_link import IntegrityLink
from src.services.airflow_client import (
    cancel_dataset_runs,
    delete_dag,
    purge_dataset_dag_runs,
)
from src.services.geoserver import GeoServerService
from src.services.layer_publication import direct_access_datastore_name
from src.services.metadata_service import MetadataService

logger = get_logger()


class DatasetDeletionService:
    """Orchestrates full deletion of a dataset and all associated resources."""

    def __init__(
        self,
        geoserver_service: GeoServerService,
        metadata_service: MetadataService,
    ):
        self.geoserver_service = geoserver_service
        self.metadata_service = metadata_service

    def delete_dataset(
        self,
        integrity_link: IntegrityLink,
        session: Session,
        delete_layer: bool = True,
        delete_metadata: bool = True,
        delete_link: bool = True,
    ) -> None:
        """Delete a dataset and all associated resources.

        Cleanup sequence:
        0. Cancel in-flight DAG runs — best-effort
        1. Delete Airflow DAG — BLOCKING: raises on failure
        2. Delete GeoServer layer + its ACL rules (and, for a direct access dataset, its
           datastore once unused) — best-effort, if delete_layer
        3. Drop final data table — best-effort, if delete_layer
        4. Drop staging table — best-effort
        5. Delete GeoNetwork record (if delete_metadata), Airflow run history — best-effort
        6. Delete IntegrityLink from DB (cascades to IntegrityLinkRule)
        7. If last dataset of the org: delete empty GeoServer datastore/workspace
           and drop the empty org schema — best-effort

        Args:
            integrity_link: The IntegrityLink to delete
            session: Datafeeder database session for deleting the IntegrityLink row
            delete_layer: Also delete the published data: GeoServer layer and final table
            delete_metadata: Also delete the GeoNetwork record
            delete_link: Also delete the IntegrityLink (steps 6 and 7), else only its data

        Raises:
            Exception: If Airflow DAG deletion fails (other cleanup is skipped)
        """
        # Steps 0, 1 and 5b are Airflow-only concepts (this service bypasses the
        # BaseTaskExecutor abstraction on purpose). Other executors (e.g. LOCAL)
        # have no DAGs or run history to clean up, and Airflow may not even be
        # reachable in that setup.
        is_airflow = get_settings().TASK_EXECUTOR == TaskExecutorType.AIRFLOW

        # Step 0: Cancel in-flight DAG runs for this dataset (best-effort) so a
        # run completing after deletion cannot recreate the staging/final table.
        if is_airflow:
            try:
                cancel_dataset_runs(str(integrity_link.id))
            except Exception as e:
                logger.warning(
                    f"Failed to cancel in-flight DAG runs for IntegrityLink {integrity_link.id}: {e}",
                    exc_info=True,
                )

        # Step 1: Delete Airflow DAG (blocking). Attempted even when no schedule
        # is currently set: a previously cleared schedule leaves a stale
        # ingestion_<id> DAG in Airflow, and delete_dag tolerates 404.
        if is_airflow:
            dag_id = f"ingestion_{integrity_link.id}"
            try:
                delete_dag(dag_id)
                logger.info(f"Deleted Airflow DAG {dag_id}")
            except Exception as e:
                logger.error(f"Failed to delete Airflow DAG {dag_id}: {e}", exc_info=True)
                raise

        workspace_name = integrity_link.integrity_organization.lower()
        datastore_name = f"{workspace_name}_ds"

        # Step 2: Delete GeoServer layer and its ACL rules (best-effort),
        # first for datasets ingested into a final table
        if delete_layer and integrity_link.final_table_name:
            parts = integrity_link.parse_data_id()
            layer_name = parts[1] if parts else integrity_link.final_table_name
            self.geoserver_service.delete_layer(
                workspace_name=workspace_name,
                datastore_name=datastore_name,
                layer_name=layer_name,
            )
            self.geoserver_service.delete_layer_acl(
                workspace_name=workspace_name,
                layer_name=layer_name,
            )
            # Step 3: Drop final data table (best-effort), once its layer is gone
            self._drop_table_safe(get_data_schema(workspace_name), integrity_link.final_table_name)
        # Step 4: Drop staging table (best-effort)
        if integrity_link.staging_table_name:
            self._drop_table_safe("staging", integrity_link.staging_table_name)

        # Step 2, continued: PREFILLED (layer published outside datafeeder) and DIRECT_ACCESS
        # (table read in place from a source database) datasets reference their layer through data_id
        if delete_layer and integrity_link.source_import_type in (
            ImportType.PREFILLED,
            ImportType.DIRECT_ACCESS,
        ):
            if parts := integrity_link.parse_data_id():
                workspace, layer = parts
                direct_access_datastore = None
                if integrity_link.source_import_type == ImportType.DIRECT_ACCESS:
                    # source_url may be missing or malformed on an imported link
                    try:
                        db_key, pg_schema, _ = parse_db_uri(str(integrity_link.source_url))
                    except ValueError as e:
                        logger.warning(
                            f"Cannot clean up the direct access datastore of IntegrityLink "
                            f"{integrity_link.id}: {e}"
                        )
                    else:
                        direct_access_datastore = direct_access_datastore_name(db_key, pg_schema)
                # ACL rules are synced on the lowercased names (see _resolve_gs_layer)
                self.geoserver_service.delete_layer_acl(workspace.lower(), layer.lower())
                if direct_access_datastore:
                    # The feature type of a direct access dataset was created by datafeeder:
                    # delete it with its layer, so its datastore can be cleaned up once unused
                    self.geoserver_service.delete_layer(workspace, direct_access_datastore, layer)
                    self.geoserver_service.delete_datastore_if_empty(
                        workspace.lower(), direct_access_datastore
                    )
                else:
                    self.geoserver_service.delete_workspace_layer(workspace, layer)

        # Step 5: Delete GeoNetwork record (best-effort)
        if delete_metadata and integrity_link.metadata_id:
            self.metadata_service.delete_record(integrity_link.metadata_id)

        # Step 5b: Purge Airflow run history (dag runs, task instances, XComs)
        # for this dataset (best-effort). Failed-run log files on the Airflow
        # volume are out of reach from the backend and are not removed.
        if is_airflow:
            try:
                purge_dataset_dag_runs(str(integrity_link.id))
            except Exception as e:
                logger.warning(
                    f"Failed to purge Airflow run history for IntegrityLink {integrity_link.id}: {e}",
                    exc_info=True,
                )

        if not delete_link:
            return

        # Step 6: Delete IntegrityLink from DB (ON DELETE CASCADE removes IntegrityLinkRule rows)
        integrity_link_id = integrity_link.id
        organization = integrity_link.integrity_organization
        session.delete(integrity_link)
        session.commit()
        logger.info(f"Deleted IntegrityLink {integrity_link_id}")

        # Step 7: If this was the org's last dataset, clean up the shared org
        # resources (best-effort). GeoServer deletes are non-recursive and the
        # schema drop uses RESTRICT, so anything still in use survives.
        remaining = session.exec(
            select(IntegrityLink).where(IntegrityLink.integrity_organization == organization)
        ).first()
        if remaining is None:
            self.geoserver_service.delete_datastore_if_empty(workspace_name, datastore_name)
            self.geoserver_service.delete_workspace_if_empty(workspace_name)
            self._drop_schema_if_empty(get_data_schema(workspace_name))

    def _drop_schema_if_empty(self, schema: str) -> None:
        """Drop an org-specific schema only when empty (RESTRICT).

        Never touches shared schemas. Best-effort: a RESTRICT refusal
        (schema not empty) is the expected harmless outcome.
        """
        if is_shared_schema(schema):
            return
        try:
            with data_engine.connect() as conn:
                conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" RESTRICT'))
                conn.commit()
            logger.info(f"Dropped empty schema {schema}")
        except Exception as e:
            logger.info(f"Schema {schema} not dropped (likely not empty): {e}")

    def _drop_table_safe(self, schema: str, table_name: str) -> None:
        """Drop a table in the given schema; log and suppress any errors."""
        try:
            metadata = MetaData(schema=schema)
            table = Table(table_name, metadata)
            table.drop(data_engine, checkfirst=True)
            logger.info(f"Dropped table {schema}.{table_name}")
        except Exception as e:
            logger.error(f"Failed to drop table {schema}.{table_name}: {e}", exc_info=True)
