"""Tests for the saved transformation in the staging metadata endpoints."""

from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from data_manipulation import JoinedColumn, PreviewResult
from fastapi import HTTPException

from src.api.routes.ingestion.staging import (
    edit_staging_metadata,
    get_staging_metadata,
    get_staging_preview,
)
from src.models.data_import import (
    ColumnConfig,
    ImportType,
    JoinConfig,
    StagingMetadata,
    StagingMetadataResponse,
)

JOIN = JoinConfig(
    integrity_link_id=uuid4(),
    source_column="insee",
    target_column="code_insee",
    columns=[JoinedColumn(original_name="nom"), JoinedColumn(original_name="population")],
)


def _mock_link(integrity_transformation: dict[str, Any] | None) -> MagicMock:
    link = MagicMock()
    link.integrity_title = "My dataset"
    link.source_file_name = None
    link.source_file_type = None
    link.source_import_type = ImportType.FILE
    link.source_url = None
    link.source_layer = None
    link.final_table_name = None
    link.staging_table_name = "staging_table"
    link.integrity_transformation = integrity_transformation
    return link


def _get_metadata(integrity_transformation: dict[str, Any] | None) -> StagingMetadataResponse:
    link = _mock_link(integrity_transformation)
    data_session = MagicMock()
    data_session.scalar.return_value = 0

    with (
        patch(
            "src.api.routes.ingestion.staging.load_authorized_integrity_link",
            return_value=(link, MagicMock()),
        ),
        patch("src.api.routes.ingestion.staging.get_staging_schema", return_value="staging"),
        patch("src.api.routes.ingestion.staging.select"),
        patch("src.api.routes.ingestion.staging.Table"),
        patch("src.api.routes.ingestion.staging._resolve_columns", return_value=[]),
        patch("src.api.routes.ingestion.staging._detect_original_projection", return_value=None),
    ):
        return get_staging_metadata(
            data_session=data_session,
            datafeeder_session=MagicMock(),
            geo_ctx=MagicMock(),
            integrity_link_id=str(uuid4()),
            group_ids=[],
        )


class TestGetStagingMetadataForceProjection:
    def test_saved_force_projection_is_returned_without_saved_columns(self) -> None:
        saved_projection = {"type": "EPSG:2154", "x_column": "x", "y_column": "y"}

        result = _get_metadata({"columns": None, "force_projection": saved_projection})

        assert result.force_projection is not None
        assert result.force_projection.model_dump() == saved_projection

    def test_no_force_projection_when_no_transformation_saved(self) -> None:
        result = _get_metadata(None)

        assert result.force_projection is None

    def test_malformed_transformation_falls_back_to_no_force_projection(self) -> None:
        malformed: dict[str, Any] = {
            "columns": [{"new_name": "missing original_name"}],
            "force_projection": {},
        }

        result = _get_metadata(malformed)

        assert result.force_projection is None


class TestGetStagingMetadataJoin:
    def test_saved_join_is_returned(self) -> None:
        result = _get_metadata({"columns": None, "join": JOIN.model_dump(mode="json")})

        assert result.join == JOIN

    def test_no_join_when_none_saved(self) -> None:
        result = _get_metadata({"columns": None})

        assert result.join is None


def _edit_metadata(config: StagingMetadata, link: MagicMock) -> None:
    with (
        patch(
            "src.api.routes.ingestion.staging.load_authorized_integrity_link",
            return_value=(link, MagicMock()),
        ),
        patch("src.api.routes.ingestion.staging.get_staging_metadata"),
    ):
        edit_staging_metadata(
            data_session=MagicMock(),
            datafeeder_session=MagicMock(),
            geo_ctx=MagicMock(),
            integrity_link_id=str(uuid4()),
            group_ids=[],
            config=config,
        )


class TestEditStagingMetadataJoin:
    def test_join_is_persisted(self) -> None:
        link = _mock_link(None)
        config = StagingMetadata(
            columns=[ColumnConfig(original_name="insee")], title="t", file_type=None, join=JOIN
        )

        _edit_metadata(config, link)

        assert link.integrity_transformation["join"] == JOIN.model_dump(mode="json")

    def test_saving_without_join_clears_previous_join(self) -> None:
        link = _mock_link({"columns": None, "join": JOIN.model_dump(mode="json")})
        config = StagingMetadata(
            columns=[ColumnConfig(original_name="insee")], title="t", file_type=None
        )

        _edit_metadata(config, link)

        assert link.integrity_transformation["join"] is None

    def test_joined_dataset_is_not_resolved_on_save(self) -> None:
        # Only its id is saved: preview and process check it can still be joined.
        link = _mock_link(None)
        config = StagingMetadata(
            columns=[ColumnConfig(original_name="insee")], title="t", file_type=None, join=JOIN
        )

        with patch("src.api.routes.ingestion.staging.resolve_join_target") as resolve:
            _edit_metadata(config, link)

        resolve.assert_not_called()

    @pytest.mark.parametrize(
        "joined",
        [
            JoinedColumn(original_name="nom", new_name="insee"),
            JoinedColumn(original_name="nom", new_name="population"),
            JoinedColumn(original_name="nom", new_name="ogc_fid"),
            JoinedColumn(original_name="nom", new_name="geom"),
            JoinedColumn(original_name="nom", new_name="  "),
        ],
    )
    def test_invalid_joined_column_name_is_rejected(self, joined: JoinedColumn) -> None:
        link = _mock_link(None)
        join = JOIN.model_copy(
            update={"columns": [joined, JoinedColumn(original_name="population")]}
        )
        config = StagingMetadata(
            columns=[ColumnConfig(original_name="insee")], title="t", file_type=None, join=join
        )

        with pytest.raises(HTTPException) as exc:
            _edit_metadata(config, link)

        assert exc.value.status_code == 422
        assert link.integrity_transformation is None

    def test_joined_column_may_take_the_name_of_an_excluded_one(self) -> None:
        link = _mock_link(None)
        join = JOIN.model_copy(
            update={"columns": [JoinedColumn(original_name="nom", new_name="statut")]}
        )
        config = StagingMetadata(
            columns=[
                ColumnConfig(original_name="insee"),
                ColumnConfig(original_name="statut", excluded=True),
            ],
            title="t",
            file_type=None,
            join=join,
        )

        _edit_metadata(config, link)

        assert link.integrity_transformation["join"] == join.model_dump(mode="json")

    def test_joined_geom_may_replace_a_kept_staging_geom(self) -> None:
        link = _mock_link(None)
        join = JOIN.model_copy(update={"columns": [JoinedColumn(original_name="geom")]})
        config = StagingMetadata(
            columns=[ColumnConfig(original_name="insee"), ColumnConfig(original_name="geom")],
            title="t",
            file_type=None,
            join=join,
        )

        _edit_metadata(config, link)

        # The staging geom keeps its flag: it is restored once the joined geom is removed.
        assert link.integrity_transformation["columns"][1] == ColumnConfig(
            original_name="geom"
        ).model_dump(mode="json")

    def test_join_with_itself_is_rejected(self) -> None:
        link = _mock_link(None)
        link.id = JOIN.integrity_link_id
        config = StagingMetadata(
            columns=[ColumnConfig(original_name="insee")], title="t", file_type=None, join=JOIN
        )

        with pytest.raises(HTTPException) as exc:
            _edit_metadata(config, link)

        assert exc.value.status_code == 422
        assert link.integrity_transformation is None


GEOJSON = {
    "type": "FeatureCollection",
    "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [1, 2]}, "properties": {}}
    ],
}


def _preview(
    integrity_transformation: dict[str, Any], include_excluded: bool = False
) -> tuple[Any, MagicMock]:
    """Run get_staging_preview; return the response and the read_transformed_preview mock."""
    read = MagicMock(
        return_value=PreviewResult(
            rows=[{"geom": "POINT(1 2)"}], geojson=GEOJSON, is_geographic=True
        )
    )
    with (
        patch(
            "src.api.routes.ingestion.staging.load_authorized_integrity_link",
            return_value=(_mock_link(integrity_transformation), MagicMock()),
        ),
        patch("src.api.routes.ingestion.staging.resolve_join_target"),
        patch("src.api.routes.ingestion.staging.read_transformed_preview", read),
    ):
        response = get_staging_preview(
            data_session=MagicMock(),
            datafeeder_session=MagicMock(),
            geo_ctx=MagicMock(),
            integrity_link_id=str(uuid4()),
            group_ids=[],
            limit=10,
            raw=False,
            include_excluded=include_excluded,
        )
    return response, read


def _excluded_geom(join_columns: list[str | JoinedColumn]) -> dict[str, Any]:
    columns = [
        JoinedColumn(original_name=col) if isinstance(col, str) else col for col in join_columns
    ]
    join = JOIN.model_copy(update={"columns": columns})
    return {
        "columns": [
            {"original_name": "insee"},
            {"original_name": "geom", "excluded": True},
        ],
        "join": join.model_dump(mode="json"),
    }


class TestStagingPreviewJoinedGeom:
    def test_excluded_staging_geom_hides_the_map(self) -> None:
        response, _ = _preview(_excluded_geom(["nom"]))

        assert response.is_geographic is False
        assert response.geojson is None

    def test_joined_geom_replacing_excluded_staging_geom_is_mapped(self) -> None:
        response, _ = _preview(_excluded_geom(["nom", "geom"]))

        assert response.is_geographic is True
        assert response.geojson is not None

    def test_joined_geom_replacing_kept_staging_geom_is_mapped(self) -> None:
        transformation = _excluded_geom(["nom", "geom"])
        transformation["columns"][1] = {"original_name": "geom"}
        response, _ = _preview(transformation)

        assert response.is_geographic is True
        assert response.geojson is not None

    def test_include_excluded_keeps_staging_geom_excluded_when_geom_is_joined(self) -> None:
        _, read = _preview(_excluded_geom(["nom", "geom"]), include_excluded=True)

        config = read.call_args.args[2]
        excluded = {col.original_name: col.excluded for col in config.columns}
        assert excluded == {"insee": False, "geom": True}

    def test_include_excluded_includes_staging_geom_without_joined_geom(self) -> None:
        _, read = _preview(_excluded_geom(["nom"]), include_excluded=True)

        config = read.call_args.args[2]
        assert all(not col.excluded for col in config.columns)

    def test_include_excluded_keeps_staging_column_excluded_when_it_is_joined(self) -> None:
        transformation = _excluded_geom(["statut"])
        transformation["columns"].append({"original_name": "statut", "excluded": True})
        _, read = _preview(transformation, include_excluded=True)

        config = read.call_args.args[2]
        excluded = {col.original_name: col.excluded for col in config.columns}
        assert excluded == {"insee": False, "geom": False, "statut": True}

    def test_include_excluded_includes_renamed_staging_column_not_clashing(self) -> None:
        transformation = _excluded_geom(["statut"])
        transformation["columns"].append(
            {"original_name": "statut", "new_name": "statut_old", "excluded": True}
        )
        _, read = _preview(transformation, include_excluded=True)

        config = read.call_args.args[2]
        assert all(not col.excluded for col in config.columns)

    def test_include_excluded_includes_staging_column_freed_by_renamed_joined_one(self) -> None:
        transformation = _excluded_geom(
            [JoinedColumn(original_name="statut", new_name="statut_ref")]
        )
        transformation["columns"].append({"original_name": "statut", "excluded": True})
        _, read = _preview(transformation, include_excluded=True)

        config = read.call_args.args[2]
        assert all(not col.excluded for col in config.columns)
