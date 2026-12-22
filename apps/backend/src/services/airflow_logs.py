import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, List, Tuple

from airflow_client.client.exceptions import NotFoundException
from airflow_client.client.models.task_instance_collection_response import (
    TaskInstanceCollectionResponse,
)
from airflow_client.client.models.task_instance_response import TaskInstanceResponse
from fastapi import HTTPException

from .airflow_client import get_task_instance_api


def _format_log_entry(entry: str | dict[str, Any]) -> str:
    if isinstance(entry, str):
        return entry
    level = f"{entry['level'].upper()} - " if entry.get("level") else ""
    timestamp = f"[{entry['timestamp']}] " if entry.get("timestamp") else ""
    lines = [f"{timestamp}{level}{entry.get('event', '')}"]
    for error in entry.get("error_detail") or []:
        lines.append(f"{error['exc_type']}: {error['exc_value']}")
        lines.extend(
            f'  File "{frame["filename"]}", line {frame["lineno"]}, in {frame["name"]}'
            for frame in error.get("frames") or []
        )
    return "\n".join(lines)


def generate_failed_dag_run_logs(dag_id: str, dag_run_id: str) -> str:
    try:
        failed_task_instances: TaskInstanceCollectionResponse = (
            get_task_instance_api().get_task_instances(
                dag_id=dag_id, dag_run_id=dag_run_id, state=["failed"]
            )
        )
        all_logs: List[str] = []
        task_instances: List[TaskInstanceResponse] = failed_task_instances.task_instances

        def fetch_log(
            task_instance: TaskInstanceResponse,
        ) -> Tuple[TaskInstanceResponse, list[str | dict[str, Any]]]:
            # The client model drops the extra fields (level, error_detail): read the raw JSON
            response = get_task_instance_api().get_log_with_http_info(
                dag_id=dag_id,
                dag_run_id=dag_run_id,
                task_id=task_instance.task_id,
                try_number=task_instance.try_number,
                full_content=True,
            )
            return (task_instance, json.loads(response.raw_data)["content"])

        with ThreadPoolExecutor() as executor:
            future_to_task = {executor.submit(fetch_log, ti): ti for ti in task_instances}
            for future in as_completed(future_to_task):
                task_instance, log_entries = future.result()
                all_logs.append(
                    f"--- Logs for task: {task_instance.task_id} (try: {task_instance.try_number}) ---\n"
                    + "\n".join(_format_log_entry(entry) for entry in log_entries)
                )
        return "\n\n".join(all_logs)
    except NotFoundException:
        raise HTTPException(
            status_code=404, detail=f"Logs not found for DAG run: {dag_id}/{dag_run_id}"
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Airflow error: {e}")
