import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from data_manipulation.models import JoinTarget

from src.core.task_executor import ProcessSource, TaskStatus
from src.models.data_import import ImportType
from src.models.integrity_link import IntegrityLink
from src.services.executors.celery_app import (
    TaskRunFailedError,
    celery_app,
    cron_matches,
    run_staging,
    trigger_scheduled_run,
)
from src.services.executors.celery_executor import CeleryTaskExecutor


class TestCeleryTaskExecutor:
    def test_trigger_process_task_sends_json_kwargs(self) -> None:
        with patch.object(celery_app, "send_task") as mock_send:
            info = CeleryTaskExecutor().trigger_process_task(
                run_id="run1",
                final_table_name="final",
                last_retrieval_timestamp=datetime(2026, 1, 2, tzinfo=timezone.utc),
                source=ProcessSource(source="http://x", source_type="URL"),
                join_target=JoinTarget(table_schema="data", table_name="ref"),
            )

        assert info.status == TaskStatus.QUEUED
        assert info.task_id == "process_dag"
        assert mock_send.call_args.args == ("datafeeder.process",)
        kwargs = mock_send.call_args.kwargs["kwargs"]
        json.dumps(kwargs)  # sent with Celery's JSON serializer
        assert kwargs["last_retrieval_timestamp"] == "2026-01-02T00:00:00+00:00"
        assert kwargs["source"]["source"] == "http://x"
        assert kwargs["join_target"] == {"table_schema": "data", "table_name": "ref"}
        assert mock_send.call_args.kwargs["task_id"] == "process_dag:run1"

    def test_trigger_staging_task(self) -> None:
        with patch.object(celery_app, "send_task") as mock_send:
            info = CeleryTaskExecutor().trigger_staging_task(
                run_id="run1", staging_table_name="stg", source="/tmp/f", source_type="FILE"
            )

        assert info.status == TaskStatus.QUEUED
        assert mock_send.call_args.args == ("datafeeder.staging",)
        assert mock_send.call_args.kwargs["task_id"] == "staging_dag:run1"

    @pytest.mark.parametrize(
        ("state", "expected"),
        [
            ("PENDING", TaskStatus.QUEUED),
            ("STARTED", TaskStatus.RUNNING),
            ("SUCCESS", TaskStatus.SUCCESS),
            ("FAILURE", TaskStatus.FAILED),
        ],
    )
    def test_get_task_status(self, state: str, expected: TaskStatus) -> None:
        with patch.object(celery_app, "AsyncResult") as mock_result:
            mock_result.return_value.state = state
            info = CeleryTaskExecutor().get_task_status("process_dag", "run1")

        mock_result.assert_called_once_with("process_dag:run1")
        assert info.status == expected


class TestWorkerTasks:
    def test_run_staging_success_calls_callback(self) -> None:
        with (
            patch(
                "src.services.executors.local_executor.ingest_data_from_file_into_postgis",
                return_value="CSV",
            ),
            patch("src.services.executors.local_executor.requests.post") as mock_post,
        ):
            run_staging(
                run_id="run-ok",
                staging_table_name="stg",
                source="/tmp/f",
                source_type="FILE",
                success_callback_url="http://backend/success?x=1",
            )

        mock_post.assert_called_once_with("http://backend/success?x=1&driver=CSV", timeout=10)

    def test_run_staging_failure_calls_callback_then_fails_the_task(self) -> None:
        with (
            patch(
                "src.services.executors.local_executor.ingest_data_from_file_into_postgis",
                side_effect=RuntimeError("boom"),
            ),
            patch("src.services.executors.local_executor.requests.post") as mock_post,
            pytest.raises(TaskRunFailedError, match="boom"),
        ):
            run_staging(
                run_id="run-ko",
                staging_table_name="stg",
                source="/tmp/f",
                source_type="FILE",
                failure_callback_url="http://backend/failure?x=1",
            )

        mock_post.assert_called_once_with("http://backend/failure?x=1&reason=", timeout=10)


class TestScheduling:
    @pytest.mark.parametrize(
        ("cron", "moment", "expected"),
        [
            ("* * * * *", datetime(2026, 3, 4, 5, 6), True),
            ("0 * * * *", datetime(2026, 3, 4, 5, 0), True),
            ("0 * * * *", datetime(2026, 3, 4, 5, 6), False),
            ("0 4 * * *", datetime(2026, 3, 4, 4, 0), True),
            ("0 4 * * *", datetime(2026, 3, 4, 5, 0), False),
            # 2026-03-02 is a Monday
            ("0 4 * * 1", datetime(2026, 3, 2, 4, 0), True),
            ("0 4 * * 1", datetime(2026, 3, 3, 4, 0), False),
            ("0 4 1 * *", datetime(2026, 3, 1, 4, 0), True),
            ("0 4 1 1 *", datetime(2026, 3, 1, 4, 0), False),
        ],
    )
    def test_cron_matches(self, cron: str, moment: datetime, expected: bool) -> None:
        assert cron_matches(cron, moment) is expected

    def test_trigger_scheduled_run(self) -> None:
        link = IntegrityLink(
            id=uuid4(),
            integrity_owner="owner",
            integrity_organization="PSC",
            source_import_type=ImportType.URL,
            source_url="http://x/data.geojson",
            final_table_name="final",
            integrity_transformation={},
            schedule="0 * * * *",
        )
        logical_date = datetime(2026, 3, 4, 5, 0, tzinfo=timezone.utc)

        with patch.object(celery_app, "send_task") as mock_send:
            trigger_scheduled_run(link, logical_date, MagicMock())

        run_id = f"{link.id}_20260304T050000"
        kwargs = mock_send.call_args.kwargs["kwargs"]
        assert mock_send.call_args.kwargs["task_id"] == f"process_dag:{run_id}"
        assert kwargs["run_id"] == run_id
        assert kwargs["source"]["source_type"] == "URL"
        assert kwargs["join_target"] is None
        assert f"dag_run_id={run_id}" in kwargs["success_callback_url"]
        assert "/internal/ingestion/process/dag_failure" in kwargs["failure_callback_url"]
