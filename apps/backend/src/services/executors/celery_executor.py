"""Celery task executor implementation.

Sends the staging/process runs to the Celery worker of celery_app, which runs them
with the LOCAL executor's logic. Celery beat runs the recurrence schedules. No task
logs (get_task_logs returns an empty string) and no timeout note.
"""

from datetime import datetime
from typing import Any

from data_manipulation.models import JoinTarget

from src.core.constants import DEFAULT_DATA_SCHEMA
from src.core.task_executor import BaseTaskExecutor, ProcessSource, TaskRunInfo, TaskStatus
from src.services.executors.celery_app import (
    PROCESS_DAG_ID,
    PROCESS_TASK,
    STAGING_DAG_ID,
    STAGING_TASK,
    run_state,
    send_run,
)

# Unknown task ids are PENDING too
_CELERY_STATES: dict[str, TaskStatus] = {
    "PENDING": TaskStatus.QUEUED,
    "RECEIVED": TaskStatus.QUEUED,
    "STARTED": TaskStatus.RUNNING,
    "SUCCESS": TaskStatus.SUCCESS,
    "FAILURE": TaskStatus.FAILED,
    "RETRY": TaskStatus.UP_FOR_RETRY,
    "REVOKED": TaskStatus.REMOVED,
}


class CeleryTaskExecutor(BaseTaskExecutor):
    """Runs staging/process in a Celery worker instead of via Airflow."""

    def trigger_staging_task(
        self,
        run_id: str,
        staging_table_name: str,
        source: str,
        source_type: str,
        success_callback_url: str | None = None,
        failure_callback_url: str | None = None,
        encrypted_credentials: str | None = None,
        source_layer: str | None = None,
        source_protocol: str | None = None,
    ) -> TaskRunInfo:
        send_run(
            STAGING_TASK,
            STAGING_DAG_ID,
            run_id,
            {
                "run_id": run_id,
                "staging_table_name": staging_table_name,
                "source": source,
                "source_type": source_type,
                "success_callback_url": success_callback_url,
                "failure_callback_url": failure_callback_url,
                "encrypted_credentials": encrypted_credentials,
                "source_layer": source_layer,
                "source_protocol": source_protocol,
            },
        )
        return TaskRunInfo(task_id=STAGING_DAG_ID, run_id=run_id, status=TaskStatus.QUEUED)

    def trigger_process_task(
        self,
        run_id: str,
        staging_table_name: str | None = None,
        final_table_name: str = "",
        integrity_transformation: dict[str, Any] | None = None,
        success_callback_url: str | None = None,
        failure_callback_url: str | None = None,
        last_retrieval_timestamp: datetime | None = None,
        target_schema: str = DEFAULT_DATA_SCHEMA,
        source: ProcessSource | None = None,
        join_target: JoinTarget | None = None,
    ) -> TaskRunInfo:
        send_run(
            PROCESS_TASK,
            PROCESS_DAG_ID,
            run_id,
            {
                "run_id": run_id,
                "staging_table_name": staging_table_name,
                "final_table_name": final_table_name,
                "integrity_transformation": integrity_transformation or {},
                "success_callback_url": success_callback_url,
                "failure_callback_url": failure_callback_url,
                "last_retrieval_timestamp": (
                    last_retrieval_timestamp.isoformat() if last_retrieval_timestamp else None
                ),
                "target_schema": target_schema,
                "source": source.model_dump() if source else None,
                "join_target": join_target.model_dump() if join_target else None,
            },
        )
        return TaskRunInfo(task_id=PROCESS_DAG_ID, run_id=run_id, status=TaskStatus.QUEUED)

    def get_task_status(self, task_id: str, run_id: str) -> TaskRunInfo:
        status = _CELERY_STATES.get(run_state(task_id, run_id), TaskStatus.QUEUED)
        return TaskRunInfo(task_id=task_id, run_id=run_id, status=status)

    def get_task_logs(self, task_id: str, run_id: str) -> str:
        del task_id, run_id  # unused: logs stay in the worker
        return ""

    def get_task_note(self, task_id: str, run_id: str) -> str | None:
        del task_id, run_id  # unused: no timeout mechanism to report a note for
        return None
