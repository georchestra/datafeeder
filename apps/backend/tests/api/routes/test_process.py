"""Tests for the ingestion process route helpers."""

from datetime import datetime, timezone
from unittest.mock import ANY, AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from data_manipulation.database import TableExtent
from data_manipulation.models import IntegrityTransformation

from src.api.routes.ingestion.process import (
    _has_xy_projection,  # pyright: ignore[reportPrivateUsage]
    _is_geom_excluded,  # pyright: ignore[reportPrivateUsage]
    _normalize_title,  # pyright: ignore[reportPrivateUsage]
    dag_failure_callback,
    dag_success_callback,
)
from src.models.data_import import ImportType, LastRunStatus
from src.models.integrity_link import IntegrityLink


def _t(payload: dict[str, object]) -> IntegrityTransformation:
    return IntegrityTransformation.model_validate(payload)


class TestIsGeomExcluded:
    """Unit tests for _is_geom_excluded helper."""

    def test_returns_false_when_transformation_is_none(self) -> None:
        assert _is_geom_excluded(None) is False

    def test_returns_false_when_transformation_is_empty(self) -> None:
        assert _is_geom_excluded(_t({})) is False

    def test_returns_false_when_columns_is_none(self) -> None:
        assert _is_geom_excluded(_t({"columns": None})) is False

    def test_returns_false_when_columns_is_empty(self) -> None:
        assert _is_geom_excluded(_t({"columns": []})) is False

    def test_returns_false_when_geom_not_excluded(self) -> None:
        transformation = _t(
            {
                "columns": [
                    {"original_name": "geom", "original_type": "text", "excluded": False},
                    {"original_name": "name", "original_type": "text", "excluded": False},
                ]
            }
        )
        assert _is_geom_excluded(transformation) is False

    def test_returns_true_when_geom_excluded(self) -> None:
        transformation = _t(
            {
                "columns": [
                    {"original_name": "geom", "original_type": "text", "excluded": True},
                    {"original_name": "name", "original_type": "text", "excluded": False},
                ]
            }
        )
        assert _is_geom_excluded(transformation) is True

    def test_returns_false_when_only_other_columns_excluded(self) -> None:
        transformation = _t(
            {
                "columns": [
                    {"original_name": "geom", "original_type": "text", "excluded": False},
                    {"original_name": "secret", "original_type": "text", "excluded": True},
                ]
            }
        )
        assert _is_geom_excluded(transformation) is False

    def test_returns_false_when_no_geom_column_in_config(self) -> None:
        transformation = _t(
            {
                "columns": [
                    {"original_name": "name", "original_type": "text", "excluded": False},
                    {"original_name": "value", "original_type": "text", "excluded": True},
                ]
            }
        )
        assert _is_geom_excluded(transformation) is False


class TestHasXyProjection:
    """Unit tests for _has_xy_projection helper."""

    def test_returns_false_when_transformation_is_none(self) -> None:
        assert _has_xy_projection(None) is False

    def test_returns_false_when_no_force_projection(self) -> None:
        assert _has_xy_projection(_t({})) is False

    def test_returns_true_when_x_and_y_columns_set(self) -> None:
        transformation = _t(
            {"force_projection": {"type": "EPSG:3857", "x_column": "X", "y_column": "Y"}}
        )
        assert _has_xy_projection(transformation) is True

    def test_returns_false_when_only_x_column_set(self) -> None:
        transformation = _t(
            {"force_projection": {"type": "EPSG:3857", "x_column": "X", "y_column": None}}
        )
        assert _has_xy_projection(transformation) is False

    def test_returns_false_when_only_y_column_set(self) -> None:
        transformation = _t(
            {"force_projection": {"type": "EPSG:3857", "x_column": None, "y_column": "Y"}}
        )
        assert _has_xy_projection(transformation) is False

    def test_returns_false_when_force_projection_is_empty(self) -> None:
        transformation = _t({"force_projection": {"type": "EPSG:3857"}})
        assert _has_xy_projection(transformation) is False


class TestNormalizeTitle:
    """Unit tests for _normalize_title helper."""

    def test_none_returns_fallback(self) -> None:
        assert _normalize_title(None) == "No title"

    def test_empty_string_returns_fallback(self) -> None:
        assert _normalize_title("") == "No title"

    def test_whitespace_only_returns_fallback(self) -> None:
        assert _normalize_title("   ") == "No title"

    def test_custom_fallback(self) -> None:
        assert _normalize_title(None, fallback="Untitled") == "Untitled"

    def test_normal_title_unchanged(self) -> None:
        assert _normalize_title("My Dataset") == "My Dataset"

    def test_strips_surrounding_whitespace(self) -> None:
        assert _normalize_title("  My Dataset  ") == "My Dataset"


def _make_integrity_link_with_metadata() -> IntegrityLink:
    link = IntegrityLink(
        id=uuid4(),
        integrity_owner="testuser",
        integrity_organization="testorg",
        source_import_type=ImportType.URL,
        staging_table_name="staging_test",
    )
    link.metadata_id = str(link.id)
    return link


def _make_mock_session(link: IntegrityLink) -> MagicMock:
    session = MagicMock()
    session.get.return_value = link
    session.commit = MagicMock()
    session.refresh = MagicMock()
    return session


def _make_mock_geoserver() -> AsyncMock:
    geoserver = AsyncMock()
    geoserver.workspace_exists.return_value = True
    geoserver.datastore_exists.return_value = True
    geoserver.create_layer = AsyncMock()
    geoserver.build_layer_urls_for_metadata = MagicMock()
    geoserver.get_datastore_schema = MagicMock(return_value=None)
    return geoserver


class TestDagSuccessCallbackRevisionDate:
    """Tests for the revision date update logic in dag_success_callback."""

    @patch("src.api.routes.ingestion.process.read_table_extent", return_value=TableExtent())
    @patch("src.api.routes.ingestion.process.create_schema")
    def test_calls_update_revision_date_when_metadata_id_set(
        self,
        mock_create_schema: MagicMock,
        _mock_read_table_extent: MagicMock,
    ) -> None:
        """When metadata_id is set, update_revision_date() must be called."""
        link = _make_integrity_link_with_metadata()
        mock_metadata_service = MagicMock()
        mock_schema = mock_metadata_service.read_schema_from_gn.return_value
        mock_schema.update_revision_date.return_value = mock_schema
        mock_schema.add_online_resources_from_layer_urls_19115_3.return_value = mock_schema

        geoserver = _make_mock_geoserver()
        geoserver.build_layer_urls_for_metadata.return_value = ["test_handle"]
        dag_success_callback(
            datafeeder_session=_make_mock_session(link),
            geoserver_service=geoserver,
            metadata_service=mock_metadata_service,
            integrity_link_id=str(link.id),
            final_table_name="final_test",
            target_schema="target_schema",
        )

        mock_metadata_service.read_schema_from_gn.assert_called_once_with(str(link.id))
        mock_schema.update_revision_date.assert_called_once()
        call_args = mock_schema.update_revision_date.call_args
        assert isinstance(call_args[0][0], datetime)
        mock_schema.add_online_resources_from_layer_urls_19115_3.assert_called_once_with(
            ["test_handle"]
        )
        mock_schema.upload_to_gn.assert_called_once()

    @patch("src.api.routes.ingestion.process.read_table_extent", return_value=TableExtent())
    @patch("src.api.routes.ingestion.process.create_schema")
    def test_skips_update_when_metadata_id_is_none(
        self,
        mock_create_schema: MagicMock,
        _mock_read_table_extent: MagicMock,
    ) -> None:
        """When metadata_id is None, update_revision_date() must not be called."""
        link = IntegrityLink(
            id=uuid4(),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
        )
        mock_metadata_service = MagicMock()

        dag_success_callback(
            datafeeder_session=_make_mock_session(link),
            geoserver_service=_make_mock_geoserver(),
            metadata_service=mock_metadata_service,
            integrity_link_id=str(link.id),
            final_table_name="final_test",
            target_schema="target_schema",
        )

        mock_metadata_service.read_schema_from_gn.assert_not_called()

    @patch("src.api.routes.ingestion.process.read_table_extent", return_value=TableExtent())
    @patch("src.api.routes.ingestion.process.create_schema")
    def test_soft_failure_does_not_raise(
        self,
        mock_create_schema: MagicMock,
        _mock_read_table_extent: MagicMock,
    ) -> None:
        """When GeoNetwork is unreachable, the callback must not propagate the error."""
        link = _make_integrity_link_with_metadata()
        mock_metadata_service = MagicMock()
        mock_metadata_service.read_schema_from_gn.side_effect = RuntimeError(
            "GeoNetwork unavailable"
        )

        # Should not raise
        dag_success_callback(
            datafeeder_session=_make_mock_session(link),
            geoserver_service=_make_mock_geoserver(),
            metadata_service=mock_metadata_service,
            integrity_link_id=str(link.id),
            final_table_name="final_test",
            target_schema="target_schema",
        )

    @pytest.mark.parametrize("ingested", [False, True])
    @patch("src.api.routes.ingestion.process.read_table_extent", return_value=TableExtent())
    @patch("src.api.routes.ingestion.process.create_schema")
    def test_keeps_the_layer_name_of_the_previous_source(
        self,
        _mock_create_schema: MagicMock,
        _mock_read_table_extent: MagicMock,
        ingested: bool,
    ) -> None:
        """A dataset switched from a direct access or prefilled source replaces its layer."""
        link = _make_integrity_link_with_metadata()
        link.data_id = "testorg:old_layer"
        link.last_retrieval_timestamp = datetime.now(timezone.utc) if ingested else None
        geoserver = _make_mock_geoserver()
        geoserver.delete_workspace_layer = MagicMock()

        dag_success_callback(
            datafeeder_session=_make_mock_session(link),
            geoserver_service=geoserver,
            metadata_service=MagicMock(),
            integrity_link_id=str(link.id),
            final_table_name="final_test",
            target_schema="target_schema",
        )

        assert geoserver.delete_workspace_layer.called is not ingested
        assert geoserver.create_layer.call_args.kwargs["layer_name"] == "old_layer"
        assert geoserver.build_layer_urls_for_metadata.call_args.kwargs["table_name"] == "old_layer"


class TestCallbacksTargetSchema:
    """Scheduled runs call back without target_schema: it is derived from the dataset org."""

    @pytest.mark.parametrize(("use_org_schema", "expected"), [(True, "testorg"), (False, "data")])
    @patch("src.api.routes.ingestion.process.read_table_extent", return_value=TableExtent())
    @patch("src.api.routes.ingestion.process.create_schema")
    def test_success_callback_derives_schema(
        self,
        mock_create_schema: MagicMock,
        _mock_read_table_extent: MagicMock,
        use_org_schema: bool,
        expected: str,
    ) -> None:
        link = _make_integrity_link_with_metadata()
        geoserver = _make_mock_geoserver()

        with patch("src.core.config.get_settings") as mock_settings:
            mock_settings.return_value.USE_ORG_SCHEMA = use_org_schema
            dag_success_callback(
                datafeeder_session=_make_mock_session(link),
                geoserver_service=geoserver,
                metadata_service=MagicMock(),
                integrity_link_id=str(link.id),
                final_table_name="final_test",
                target_schema=None,
            )

        mock_create_schema.assert_called_once_with(ANY, expected)
        assert geoserver.create_workspace.call_args.kwargs["pg_schema"] == expected

    @patch("src.api.routes.ingestion.process.Table")
    def test_failure_callback_drops_table_in_org_schema(self, mock_table_cls: MagicMock) -> None:
        link = _make_integrity_link_with_metadata()

        with (
            patch("src.core.config.get_settings") as mock_settings,
            patch("src.api.routes.ingestion.process.MetaData") as mock_metadata_cls,
        ):
            mock_settings.return_value.USE_ORG_SCHEMA = True
            dag_failure_callback(
                data_session=MagicMock(),
                datafeeder_session=_make_mock_session(link),
                integrity_link_id=str(link.id),
                dag_id="process_dag",
                dag_run_id="run-1",
                final_table_name="final_test",
                target_schema=None,
                reason=None,
            )

        mock_metadata_cls.assert_called_once_with(schema="testorg")
        mock_table_cls.return_value.drop.assert_called_once()

    @patch("src.api.routes.ingestion.process.Table")
    def test_failure_callback_keeps_table_of_ingested_dataset(
        self, mock_table_cls: MagicMock
    ) -> None:
        link = _make_integrity_link_with_metadata()
        link.last_retrieval_timestamp = datetime.now(timezone.utc)

        dag_failure_callback(
            data_session=MagicMock(),
            datafeeder_session=_make_mock_session(link),
            integrity_link_id=str(link.id),
            dag_id="process_dag",
            dag_run_id="run-1",
            final_table_name="final_test",
            target_schema="data",
            reason=None,
        )

        mock_table_cls.return_value.drop.assert_not_called()


class TestCallbacksRecordLastRunStatus:
    """Both callbacks record the outcome of the run, for the dashboard."""

    @patch("src.api.routes.ingestion.process.read_table_extent", return_value=TableExtent())
    @patch("src.api.routes.ingestion.process.create_schema")
    def test_success_callback_records_success(
        self, _mock_create_schema: MagicMock, _mock_read_table_extent: MagicMock
    ) -> None:
        link = _make_integrity_link_with_metadata()
        link.last_run_status = LastRunStatus.FAILED
        session = _make_mock_session(link)

        dag_success_callback(
            datafeeder_session=session,
            geoserver_service=_make_mock_geoserver(),
            metadata_service=MagicMock(),
            integrity_link_id=str(link.id),
            final_table_name="final_test",
            target_schema="target_schema",
        )

        assert link.last_run_status == LastRunStatus.SUCCESS
        session.commit.assert_called()

    @patch("src.api.routes.ingestion.process.Table")
    def test_failure_callback_records_failure(self, _mock_table_cls: MagicMock) -> None:
        link = _make_integrity_link_with_metadata()
        link.last_run_status = LastRunStatus.SUCCESS
        session = _make_mock_session(link)

        dag_failure_callback(
            data_session=MagicMock(),
            datafeeder_session=session,
            integrity_link_id=str(link.id),
            dag_id="process_dag",
            dag_run_id="run-1",
            final_table_name="final_test",
            target_schema="target_schema",
            reason=None,
        )

        assert link.last_run_status == LastRunStatus.FAILED
        session.commit.assert_called()
