import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from src.services.airflow_logs import generate_failed_dag_run_logs


class DummyTaskInstance:
    def __init__(self, task_id: str, try_number: int):
        self.task_id = task_id
        self.try_number = try_number


class DummyTaskInstances:
    def __init__(self, task_instances: list[DummyTaskInstance]):
        self.task_instances = task_instances


@patch("src.services.airflow_logs.get_task_instance_api")
def test_generate_failed_dag_run_logs_success(mock_get_task_instance_api: MagicMock):
    # Setup dummy data
    task_instance = DummyTaskInstance("task1", 1)
    content = [
        "raw line",
        {"event": "event1"},
        {
            "event": "Task failed with exception",
            "timestamp": "2026-12-22T04:01:23Z",
            "level": "error",
            "error_detail": [
                {
                    "exc_type": "InternalError_",
                    "exc_value": "tuple concurrently updated",
                    "frames": [{"filename": "dag.py", "lineno": 161, "name": "run"}],
                }
            ],
        },
    ]
    dummy_task_instances = DummyTaskInstances([task_instance])

    # Mock API methods
    mock_api = MagicMock()
    mock_api.get_task_instances.return_value = dummy_task_instances
    mock_api.get_log_with_http_info.return_value.raw_data = json.dumps(
        {"content": content}
    ).encode()
    mock_get_task_instance_api.return_value = mock_api

    result = generate_failed_dag_run_logs("dag1", "run1")
    assert result == (
        "--- Logs for task: task1 (try: 1) ---\n"
        "raw line\n"
        "event1\n"
        "[2026-12-22T04:01:23Z] ERROR - Task failed with exception\n"
        "InternalError_: tuple concurrently updated\n"
        '  File "dag.py", line 161, in run'
    )


@patch("src.services.airflow_logs.get_task_instance_api")
def test_generate_failed_dag_run_logs_not_found(mock_get_task_instance_api: MagicMock):
    mock_api = MagicMock()
    mock_api.get_task_instances.side_effect = Exception("Not found")
    mock_get_task_instance_api.return_value = mock_api
    with pytest.raises(HTTPException):
        generate_failed_dag_run_logs("dag1", "run1")
