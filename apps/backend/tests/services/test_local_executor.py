from unittest.mock import MagicMock, patch

import pytest
from data_manipulation.ingestion import JSON_NOT_TABULAR, IngestionError

from src.core.task_executor import ProcessSource, TaskStatus
from src.services.executors.local_executor import LocalTaskExecutor


class _ImmediateExecutor:
    """Test double for ThreadPoolExecutor: runs submitted work synchronously."""

    def submit(self, fn, *args, **kwargs):  # type: ignore[no-untyped-def]
        fn(*args, **kwargs)


def _sync_executor() -> LocalTaskExecutor:
    executor = LocalTaskExecutor()
    executor._pool = _ImmediateExecutor()  # type: ignore[assignment]
    return executor


class TestLocalTaskExecutorStaging:
    def test_trigger_staging_task_file_success(self) -> None:
        executor = _sync_executor()

        with (
            patch(
                "src.services.executors.local_executor.ingest_data_from_file_into_postgis",
                return_value="CSV",
            ) as mock_ingest,
            patch("src.services.executors.local_executor.requests.post") as mock_post,
        ):
            result = executor.trigger_staging_task(
                run_id="run-1",
                staging_table_name="stg_table",
                source="/tmp/data.csv",
                source_type="FILE",
                success_callback_url="https://ok.example.com?id=1",
                failure_callback_url="https://ko.example.com",
            )

            assert result.task_id == "staging_dag"
            assert result.run_id == "run-1"
            assert result.status == TaskStatus.SUCCESS

            args, kwargs = mock_ingest.call_args
            assert args[0] == "/tmp/data.csv"
            assert args[1] == "stg_table"
            assert kwargs["schema"] == "staging"

            # The driver that read the file goes with the callback
            mock_post.assert_called_once_with("https://ok.example.com?id=1&driver=CSV", timeout=10)

            status = executor.get_task_status("staging_dag", "run-1")
            assert status.status == TaskStatus.SUCCESS
            assert executor.get_task_logs("staging_dag", "run-1") == ""

    def test_trigger_staging_task_url_decrypts_credentials_via_datafeeder_engine(self) -> None:
        executor = _sync_executor()

        with (
            patch(
                "src.services.executors.local_executor.ingest_data_from_url_into_postgis"
            ) as mock_ingest,
            patch(
                "src.services.executors.local_executor.decrypt_basic_auth",
                return_value=("user", "pwd"),
            ) as mock_decrypt,
            patch(
                "src.services.executors.local_executor.datafeeder_engine"
            ) as mock_datafeeder_engine,
            patch("src.services.executors.local_executor.requests.post"),
        ):
            executor.trigger_staging_task(
                run_id="run-2",
                staging_table_name="stg_table",
                source="https://example.com/data.csv",
                source_type="URL",
                encrypted_credentials="enc-creds",
            )

            mock_datafeeder_engine.connect.assert_called_once()
            assert mock_decrypt.call_args.args[1] == "enc-creds"

            _, kwargs = mock_ingest.call_args
            assert kwargs["auth"] == ("user", "pwd")

    def test_trigger_staging_task_failure_calls_failure_callback_with_empty_reason(self) -> None:
        executor = _sync_executor()

        with (
            patch(
                "src.services.executors.local_executor.ingest_data_from_file_into_postgis",
                side_effect=RuntimeError("boom"),
            ),
            patch("src.services.executors.local_executor.requests.post") as mock_post,
        ):
            executor.trigger_staging_task(
                run_id="run-3",
                staging_table_name="stg_table",
                source="/tmp/missing.csv",
                source_type="FILE",
                success_callback_url="https://ok.example.com",
                failure_callback_url="https://ko.example.com",
            )

            mock_post.assert_called_once_with("https://ko.example.com&reason=", timeout=10)

            status = executor.get_task_status("staging_dag", "run-3")
            assert status.status == TaskStatus.FAILED
            assert "boom" in executor.get_task_logs("staging_dag", "run-3")

    def test_trigger_staging_task_failure_notes_the_code_of_an_ingestion_error(self) -> None:
        executor = _sync_executor()

        with (
            patch(
                "src.services.executors.local_executor.ingest_data_from_file_into_postgis",
                side_effect=IngestionError(JSON_NOT_TABULAR, "data.json is JSON but not tabular"),
            ),
            patch("src.services.executors.local_executor.requests.post"),
        ):
            executor.trigger_staging_task(
                run_id="run-5",
                staging_table_name="stg_table",
                source="/tmp/data.json",
                source_type="FILE",
            )

        assert executor.get_task_note("staging_dag", "run-5") == JSON_NOT_TABULAR

    def test_trigger_staging_task_unsupported_source_type_fails(self) -> None:
        executor = _sync_executor()

        with patch("src.services.executors.local_executor.requests.post") as mock_post:
            executor.trigger_staging_task(
                run_id="run-4",
                staging_table_name="stg_table",
                source="whatever",
                source_type="UNKNOWN",
                failure_callback_url="https://ko.example.com",
            )

            assert executor.get_task_status("staging_dag", "run-4").status == TaskStatus.FAILED
            mock_post.assert_called_once_with("https://ko.example.com&reason=", timeout=10)

    def test_get_task_status_unknown_run_raises(self) -> None:
        executor = _sync_executor()
        with pytest.raises(ValueError):
            executor.get_task_status("staging_dag", "unknown")

    def test_get_task_note_unknown_run(self) -> None:
        executor = _sync_executor()
        assert executor.get_task_note("staging_dag", "whatever") is None


class TestLocalTaskExecutorDatabaseSource:
    def test_trigger_staging_task_database_success(self) -> None:
        executor = _sync_executor()

        with (
            patch(
                "src.services.executors.local_executor.get_copy_source_database",
                return_value=MagicMock(),
            ),
            patch(
                "src.services.executors.local_executor.get_source_engine"
            ) as mock_get_source_engine,
            patch(
                "src.services.executors.local_executor.ingest_data_from_database_into_postgis"
            ) as mock_ingest,
            patch("src.services.executors.local_executor.requests.post") as mock_post,
        ):
            executor.trigger_staging_task(
                run_id="run-db-1",
                staging_table_name="stg_table",
                source="db://mydb/public/mytable",
                source_type="DATABASE",
                success_callback_url="https://ok.example.com",
            )

            _, kwargs = mock_ingest.call_args
            assert kwargs["source_schema"] == "public"
            assert kwargs["source_table"] == "mytable"
            assert kwargs["target_table"] == "stg_table"
            assert kwargs["source_engine"] is mock_get_source_engine.return_value
            mock_get_source_engine.assert_called_once_with("mydb")

            assert executor.get_task_status("staging_dag", "run-db-1").status == TaskStatus.SUCCESS
            mock_post.assert_called_once_with("https://ok.example.com", timeout=10)

    def test_trigger_staging_task_database_invalid_source_format_fails(self) -> None:
        executor = _sync_executor()

        with patch("src.services.executors.local_executor.requests.post") as mock_post:
            executor.trigger_staging_task(
                run_id="run-db-2",
                staging_table_name="stg_table",
                source="not-a-db-uri",
                source_type="DATABASE",
                failure_callback_url="https://ko.example.com",
            )

            status = executor.get_task_status("staging_dag", "run-db-2")
            assert status.status == TaskStatus.FAILED
            assert "Invalid database source URL format" in executor.get_task_logs(
                "staging_dag", "run-db-2"
            )
            mock_post.assert_called_once_with("https://ko.example.com&reason=", timeout=10)

    def test_trigger_staging_task_database_unknown_key_fails(self) -> None:
        executor = _sync_executor()

        with (
            patch(
                "src.services.executors.local_executor.get_copy_source_database",
                return_value=None,
            ),
            patch("src.services.executors.local_executor.requests.post") as mock_post,
        ):
            executor.trigger_staging_task(
                run_id="run-db-3",
                staging_table_name="stg_table",
                source="db://mydb/public/mytable",
                source_type="DATABASE",
                failure_callback_url="https://ko.example.com",
            )

            status = executor.get_task_status("staging_dag", "run-db-3")
            assert status.status == TaskStatus.FAILED
            assert "Unknown or unconfigured source database key" in executor.get_task_logs(
                "staging_dag", "run-db-3"
            )
            mock_post.assert_called_once_with("https://ko.example.com&reason=", timeout=10)


class TestLocalTaskExecutorProcess:
    def test_trigger_process_task_success(self) -> None:
        executor = _sync_executor()

        with (
            patch("src.services.executors.local_executor.create_schema") as mock_create_schema,
            patch(
                "src.services.executors.local_executor.transform_staging_to_final",
                return_value=2,
            ) as mock_transform,
            patch("src.services.executors.local_executor.Table") as mock_table_cls,
            patch("src.services.executors.local_executor.data_engine"),
            patch("src.services.executors.local_executor.requests.post") as mock_post,
        ):
            executor.trigger_process_task(
                run_id="run-p1",
                staging_table_name="stg_table",
                final_table_name="final_table",
                integrity_transformation={},
                success_callback_url="https://ok.example.com",
                failure_callback_url="https://ko.example.com",
                target_schema="data",
            )

            mock_create_schema.assert_called_once()
            # Transformation runs entirely in PostGIS (CREATE TABLE AS) — same
            # canonical builder used by apps/elt/dags/task_groups/transformation.py.
            assert mock_transform.call_args.kwargs["staging_table"] == "stg_table"
            assert mock_transform.call_args.kwargs["final_table"] == "final_table"
            assert mock_transform.call_args.kwargs["final_schema"] == "data"
            assert mock_transform.call_args.kwargs["create_id"] is True

            # staging table dropped after a successful transform
            mock_table_cls.assert_called_once()
            mock_table_cls.return_value.drop.assert_called_once()

            mock_post.assert_called_once_with("https://ok.example.com", timeout=10)
            assert executor.get_task_status("process_dag", "run-p1").status == TaskStatus.SUCCESS

    def test_trigger_process_task_no_rows_fails(self) -> None:
        executor = _sync_executor()

        with (
            patch("src.services.executors.local_executor.create_schema"),
            patch(
                "src.services.executors.local_executor.transform_staging_to_final",
                return_value=0,
            ),
            patch("src.services.executors.local_executor.Table") as mock_table_cls,
            patch("src.services.executors.local_executor.data_engine"),
            patch("src.services.executors.local_executor.requests.post") as mock_post,
        ):
            executor.trigger_process_task(
                run_id="run-p2",
                staging_table_name="stg_table",
                final_table_name="final_table",
                failure_callback_url="https://ko.example.com",
            )

            # No rows written to the final table means the staging table must
            # not be dropped either — nothing was successfully transformed.
            mock_table_cls.return_value.drop.assert_not_called()
            mock_post.assert_called_once_with("https://ko.example.com&reason=", timeout=10)
            status = executor.get_task_status("process_dag", "run-p2")
            assert status.status == TaskStatus.FAILED
            assert "No data to write after transformation." in executor.get_task_logs(
                "process_dag", "run-p2"
            )

    def test_trigger_process_task_missing_staging_table_name_fails(self) -> None:
        executor = _sync_executor()

        with patch("src.services.executors.local_executor.requests.post") as mock_post:
            executor.trigger_process_task(
                run_id="run-p3",
                staging_table_name=None,
                final_table_name="final_table",
                failure_callback_url="https://ko.example.com",
            )

            mock_post.assert_called_once_with("https://ko.example.com&reason=", timeout=10)
            assert executor.get_task_status("process_dag", "run-p3").status == TaskStatus.FAILED

    def test_trigger_process_task_reingests_from_source_without_staging_table(self) -> None:
        executor = _sync_executor()

        with (
            patch.object(executor, "_ingest") as mock_ingest,
            patch("src.services.executors.local_executor.create_schema"),
            patch(
                "src.services.executors.local_executor.transform_staging_to_final",
                return_value=3,
            ) as mock_transform,
            patch("src.services.executors.local_executor.Table") as mock_table_cls,
            patch("src.services.executors.local_executor.data_engine"),
            patch("src.services.executors.local_executor.requests.post") as mock_post,
        ):
            executor.trigger_process_task(
                run_id="run-p4",
                final_table_name="final_table",
                success_callback_url="https://ok.example.com",
                source=ProcessSource(
                    source="https://example.com/wfs",
                    source_type="API",
                    source_layer="ns:layer",
                    source_protocol="wfs",
                    encrypted_credentials="secret",
                ),
            )

            source_type, source, staging_table, credentials, layer, protocol = (
                mock_ingest.call_args.args
            )
            assert (source_type, source) == ("API", "https://example.com/wfs")
            assert staging_table.startswith("temp_")
            assert (credentials, layer, protocol) == ("secret", "ns:layer", "wfs")
            # The temporary staging table feeds the transform, then is dropped
            assert mock_transform.call_args.kwargs["staging_table"] == staging_table
            mock_table_cls.return_value.drop.assert_called_once()
            mock_post.assert_called_once_with("https://ok.example.com", timeout=10)
            assert executor.get_task_status("process_dag", "run-p4").status == TaskStatus.SUCCESS
