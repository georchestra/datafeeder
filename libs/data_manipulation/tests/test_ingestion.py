"""Tests for ogr2ogr-based ingestion.

``ogr2ogr``/GDAL is not installed in the unit-test environment, so every test
mocks ``subprocess.run`` (and the network helpers) and asserts on the command
that *would* be executed.  ``ogrinfo`` is stubbed out by the ``layers`` fixture,
``gdalmanage`` by the ``driver`` fixture.  Only the jq program runs for real, where
``jq`` is installed.
Full integration runs in the Docker image.
"""

import json
import logging
import shutil
import struct
import subprocess
import zipfile
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from data_manipulation.ingestion import (
    _JQ_TABULAR_TO_GEOJSON,  # type: ignore[reportPrivateUsage]
    JSON_NOT_TABULAR,
    JSON_NOT_UTF8,
    IngestionError,
    _build_pg_connection_string,  # type: ignore[reportPrivateUsage]
    _detect_shapefile_encoding,  # type: ignore[reportPrivateUsage]
    _identify_driver,  # type: ignore[reportPrivateUsage]
    _list_layers,  # type: ignore[reportPrivateUsage]
    _looks_like_json,  # type: ignore[reportPrivateUsage]
    _normalize_oapif_url,  # type: ignore[reportPrivateUsage]
    _resolve_zip_source,  # type: ignore[reportPrivateUsage]
    _select_layer,  # type: ignore[reportPrivateUsage]
    ingest_data_from_database_into_postgis,
    ingest_data_from_ftp_into_postgis,
    ingest_data_from_ogc_service_into_postgis,
    ingest_data_from_url_into_postgis,
    ingest_file_with_ogr2ogr,
)


@pytest.fixture(autouse=True)
def layers() -> Iterator[MagicMock]:
    """Stand in for ogrinfo: a single-layer source unless a test says otherwise."""
    with patch("data_manipulation.ingestion._list_layers", return_value={"layer": True}) as mock:
        yield mock


@pytest.fixture
def utf8() -> Iterator[MagicMock]:
    """Stand in for the encoding check of a JSON source that is not on disk."""
    with patch("data_manipulation.ingestion._require_utf8") as mock:
        yield mock


@pytest.fixture(autouse=True)
def drop_staging_fid() -> Iterator[MagicMock]:
    """No database: the primary key dropped after ogr2ogr is only recorded."""
    with patch("data_manipulation.ingestion._drop_staging_fid") as mock:
        yield mock


@pytest.fixture(autouse=True)
def driver() -> Iterator[MagicMock]:
    """Stand in for gdalmanage, on a source no driver recognizes and that is not JSON;
    TestIdentifyDriver calls the imported original."""
    with (
        patch("data_manipulation.ingestion._identify_driver", return_value=None) as mock,
        patch("data_manipulation.ingestion._looks_like_json", return_value=False),
    ):
        yield mock


@pytest.fixture
def engine() -> Engine:
    # Engine creation does not open a connection; safe to use a fake URL.
    return create_engine("postgresql://user:secret@dbhost:5432/datadb")


@pytest.fixture
def source_engine() -> Engine:
    return create_engine("postgresql://srcuser:srcpass@srchost:5433/srcdb")


def _completed(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["ogr2ogr"], returncode=0, stdout=stdout, stderr="")


class TestPgConnectionString:
    def test_contains_all_parts(self, engine: Engine) -> None:
        conn = _build_pg_connection_string(engine)
        assert conn.startswith("PG:")
        assert "host='dbhost'" in conn
        assert "port='5432'" in conn
        assert "dbname='datadb'" in conn
        assert "user='user'" in conn
        assert "password='secret'" in conn

    def test_password_with_space_is_quoted(self) -> None:
        """libpq splits on whitespace, so an unquoted value would be truncated."""
        conn = _build_pg_connection_string(
            create_engine("postgresql+psycopg2://user:pa%20ss@dbhost:5432/datadb")
        )
        assert "password='pa ss'" in conn

    def test_special_characters_are_escaped(self) -> None:
        conn = _build_pg_connection_string(
            create_engine("postgresql+psycopg2://user:qu%27o%5Cte@dbhost:5432/datadb")
        )
        assert "password='qu\\'o\\\\te'" in conn

    def test_missing_components_are_omitted(self) -> None:
        """A missing component must be dropped, not sent as the string "None"."""
        conn = _build_pg_connection_string(create_engine("postgresql+psycopg2:///datadb"))
        assert "None" not in conn
        assert "host=" not in conn
        assert "dbname='datadb'" in conn


class TestNormalizeOapifUrl:
    def test_strips_collections_suffix(self) -> None:
        assert _normalize_oapif_url("https://x/ogcapi/collections/buildings") == "https://x/ogcapi"

    def test_strips_trailing_collections(self) -> None:
        assert _normalize_oapif_url("https://x/ogcapi/collections") == "https://x/ogcapi"

    def test_leaves_plain_root_untouched(self) -> None:
        assert _normalize_oapif_url("https://x/ogcapi") == "https://x/ogcapi"


class TestNoCredentialLogging:
    """The ogr2ogr argv embeds PG passwords and GDAL_HTTP_USERPWD: never log it."""

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_file_ingest_does_not_log_password(
        self, mock_run: MagicMock, engine: Engine, caplog: pytest.LogCaptureFixture
    ) -> None:
        mock_run.return_value = _completed()
        with caplog.at_level(logging.DEBUG, logger="data_manipulation.ingestion"):
            ingest_file_with_ogr2ogr("/tmp/data.geojson", "places", engine, schema="staging")
        assert "secret" not in caplog.text

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_db_ingest_does_not_log_passwords(
        self,
        mock_run: MagicMock,
        engine: Engine,
        source_engine: Engine,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        mock_run.return_value = _completed()
        with caplog.at_level(logging.DEBUG, logger="data_manipulation.ingestion"):
            ingest_data_from_database_into_postgis(
                "public", "src", source_engine, "dst", engine, "staging"
            )
        assert "secret" not in caplog.text
        assert "srcpass" not in caplog.text

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_ogc_ingest_does_not_log_auth(
        self, mock_run: MagicMock, engine: Engine, caplog: pytest.LogCaptureFixture
    ) -> None:
        mock_run.return_value = _completed()
        with caplog.at_level(logging.DEBUG, logger="data_manipulation.ingestion"):
            ingest_data_from_ogc_service_into_postgis(
                "wfs",
                "https://example.org/wfs",
                "ns:buildings",
                "places",
                engine,
                schema="staging",
                auth=("wfsuser", "wfspass"),
            )
        assert "secret" not in caplog.text
        assert "wfspass" not in caplog.text


def _make_zip(path: Path, members: list[str]) -> str:
    """Write a ZIP containing *members* (empty files) and return its path."""
    with zipfile.ZipFile(path, "w") as archive:
        for member in members:
            archive.writestr(member, b"")
    return str(path)


_SHAPEFILE_MEMBERS = ["pts.shp", "pts.shx", "pts.dbf", "pts.prj", "pts.cpg"]


class TestResolveZipSource:
    """GDAL cannot open a .zip by plain path; it needs the /vsizip/ prefix.

    Verified against GDAL 3.12: ogr.Open("x.zip") raises "not recognized as
    being in a supported file format", while /vsizip/x.zip succeeds.
    """

    def test_plain_file_is_untouched(self, tmp_path: Path) -> None:
        plain = tmp_path / "data.gpkg"
        plain.write_bytes(b"not a zip")
        assert _resolve_zip_source(str(plain)) == str(plain)

    def test_shapefile_at_archive_root_gets_vsizip_prefix(self, tmp_path: Path) -> None:
        archive = _make_zip(tmp_path / "places.zip", _SHAPEFILE_MEMBERS)
        assert _resolve_zip_source(archive) == f"/vsizip/{archive}"

    def test_shapefile_in_subdirectory_includes_that_subdirectory(self, tmp_path: Path) -> None:
        # /vsizip/<zip> alone fails here — the subdirectory must be in the path.
        archive = _make_zip(tmp_path / "nested.zip", [f"data/{m}" for m in _SHAPEFILE_MEMBERS])
        assert _resolve_zip_source(archive) == f"/vsizip/{archive}/data"

    def test_sidecars_do_not_count_as_separate_datasets(self, tmp_path: Path) -> None:
        # .shx/.dbf/.prj/.cpg belong to the single pts dataset.
        archive = _make_zip(tmp_path / "one.zip", _SHAPEFILE_MEMBERS)
        assert _resolve_zip_source(archive).startswith("/vsizip/")

    def test_single_non_shapefile_dataset_is_accepted(self, tmp_path: Path) -> None:
        archive = _make_zip(tmp_path / "gpkg.zip", ["export.gpkg"])
        assert _resolve_zip_source(archive) == f"/vsizip/{archive}"

    def test_macos_metadata_is_ignored(self, tmp_path: Path) -> None:
        # Zipping from the Finder adds an __MACOSX/._<name> entry per member;
        # ogrinfo /vsizip/... still reports the single pts layer.
        archive = _make_zip(
            tmp_path / "finder.zip",
            _SHAPEFILE_MEMBERS + [f"__MACOSX/._{m}" for m in _SHAPEFILE_MEMBERS],
        )
        assert _resolve_zip_source(archive) == f"/vsizip/{archive}"

    def test_appledouble_files_outside_macosx_are_ignored(self, tmp_path: Path) -> None:
        # Some tools drop the ._ files next to the originals rather than under
        # __MACOSX, which would otherwise look like a second dataset.
        archive = _make_zip(tmp_path / "dotunderscore.zip", _SHAPEFILE_MEMBERS + ["._pts.shp"])
        assert _resolve_zip_source(archive) == f"/vsizip/{archive}"

    def test_multiple_datasets_raise_instead_of_losing_data(self, tmp_path: Path) -> None:
        # ogr2ogr -nln writes every layer into the same table, so with
        # -overwrite each layer would silently replace the previous one.
        archive = _make_zip(
            tmp_path / "multi.zip", _SHAPEFILE_MEMBERS + ["second.shp", "second.dbf"]
        )
        with pytest.raises(Exception, match="multiple datasets"):
            _resolve_zip_source(archive)

    def test_multiple_datasets_error_names_them(self, tmp_path: Path) -> None:
        archive = _make_zip(
            tmp_path / "multi.zip", _SHAPEFILE_MEMBERS + ["second.shp", "second.dbf"]
        )
        with pytest.raises(Exception) as excinfo:
            _resolve_zip_source(archive)
        # The user has to know which layer to extract.
        assert "pts" in str(excinfo.value) and "second" in str(excinfo.value)

    def test_empty_archive_raises(self, tmp_path: Path) -> None:
        archive = _make_zip(tmp_path / "empty.zip", [])
        with pytest.raises(Exception, match="No geospatial dataset"):
            _resolve_zip_source(archive)

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_ogr2ogr_receives_the_vsizip_path(
        self, mock_run: MagicMock, engine: Engine, tmp_path: Path
    ) -> None:
        archive = _make_zip(tmp_path / "places.zip", _SHAPEFILE_MEMBERS)
        mock_run.return_value = _completed()

        ingest_file_with_ogr2ogr(archive, "places", engine, schema="staging")

        assert f"/vsizip/{archive}" in mock_run.call_args[0][0]


def _ogrinfo(layers: dict[str, bool]) -> subprocess.CompletedProcess[str]:
    """ogrinfo -json output listing *layers* (name -> has a geometry)."""
    stdout = json.dumps(
        {
            "driverShortName": "GPKG",
            "layers": [
                {"name": name, "geometryFields": [{"name": "geom"}] if spatial else []}
                for name, spatial in layers.items()
            ],
        }
    )
    return subprocess.CompletedProcess(args=["ogrinfo"], returncode=0, stdout=stdout, stderr="")


class TestListLayers:
    @patch("data_manipulation.ingestion.subprocess.run")
    def test_tells_spatial_layers_apart(self, mock_run: MagicMock) -> None:
        mock_run.return_value = _ogrinfo({"mairies": True, "layer_styles": False})
        assert _list_layers("/tmp/qgis.gpkg") == {"mairies": True, "layer_styles": False}

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_skips_counts_and_extents(self, mock_run: MagicMock) -> None:
        # Either can require a full scan of a multi-GB source.
        mock_run.return_value = _ogrinfo({"a": True})
        _list_layers("/tmp/data.geojson")
        cmd = mock_run.call_args[0][0]
        assert cmd[0] == "ogrinfo"
        assert "-json" in cmd and "-ro" in cmd
        assert "-nocount" in cmd and "-noextent" in cmd
        assert cmd[-1] == "/tmp/data.geojson"

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_unreadable_source_fails_with_stderr(self, mock_run: MagicMock) -> None:
        # Skipping the check would let ogr2ogr silently keep only the last layer.
        mock_run.return_value = subprocess.CompletedProcess(
            args=["ogrinfo"], returncode=1, stdout="", stderr="unable to open\n"
        )
        with pytest.raises(Exception, match="missing.gpkg: unable to open"):
            _list_layers("/tmp/missing.gpkg")

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_unparsable_output_fails(self, mock_run: MagicMock) -> None:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["ogrinfo"], returncode=0, stdout="not json", stderr=""
        )
        with pytest.raises(Exception, match="Could not read the layers of data.gpkg"):
            _list_layers("/tmp/data.gpkg")

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_missing_binary_raises_clean_error(self, mock_run: MagicMock) -> None:
        mock_run.side_effect = FileNotFoundError()
        with pytest.raises(Exception, match="ogrinfo"):
            _list_layers("/tmp/data.gpkg")


class TestSelectLayer:
    def test_single_layer_is_selected(self, layers: MagicMock) -> None:
        layers.return_value = {"mairies": True}
        assert _select_layer("/tmp/one.gpkg") == "mairies"

    def test_multiple_layers_raise_instead_of_losing_data(self, layers: MagicMock) -> None:
        # ogr2ogr -nln -overwrite would keep only the last layer.
        layers.return_value = {"zones_calmes": True, "troncons": True}
        with pytest.raises(Exception, match="multiple layers") as excinfo:
            _select_layer("/tmp/multi.gpkg")
        assert "zones_calmes" in str(excinfo.value) and "troncons" in str(excinfo.value)

    def test_qgis_layer_styles_table_is_ignored(self, layers: MagicMock) -> None:
        # Added by QGIS when saving the style in the GeoPackage: no geometry.
        layers.return_value = {"mairies": True, "layer_styles": False}
        assert _select_layer("/tmp/qgis.gpkg") == "mairies"

    def test_single_attribute_table_is_selected(self, layers: MagicMock) -> None:
        layers.return_value = {"communes": False}
        assert _select_layer("/tmp/table.gpkg") == "communes"

    def test_several_attribute_tables_raise(self, layers: MagicMock) -> None:
        layers.return_value = {"communes": False, "layer_styles": False}
        with pytest.raises(Exception, match="multiple layers"):
            _select_layer("/tmp/tables.gpkg")

    def test_empty_source_raises(self, layers: MagicMock) -> None:
        layers.return_value = {}
        with pytest.raises(Exception, match="no layer"):
            _select_layer("/tmp/empty.gpkg")

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_ogr2ogr_imports_only_the_selected_layer(
        self, mock_run: MagicMock, layers: MagicMock, engine: Engine
    ) -> None:
        # Without it, ogr2ogr would also copy layer_styles over the data.
        mock_run.return_value = _completed()
        layers.return_value = {"mairies": True, "layer_styles": False}
        ingest_file_with_ogr2ogr("/tmp/qgis.gpkg", "mairies", engine, schema="staging")
        cmd = mock_run.call_args[0][0]
        assert cmd[cmd.index("/tmp/qgis.gpkg") + 1] == "mairies"

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_no_source_layer_for_other_formats(self, mock_run: MagicMock, engine: Engine) -> None:
        mock_run.return_value = _completed()
        ingest_file_with_ogr2ogr("/tmp/data.geojson", "data", engine, schema="staging")
        cmd = mock_run.call_args[0][0]
        assert cmd[cmd.index("/tmp/data.geojson") + 1] == "-nln"

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_ogr2ogr_is_not_run_when_layers_cannot_be_listed(
        self, mock_run: MagicMock, layers: MagicMock, engine: Engine
    ) -> None:
        layers.side_effect = Exception("Could not read the layers of broken.gpkg")
        with pytest.raises(Exception, match="Could not read the layers"):
            ingest_file_with_ogr2ogr("/tmp/broken.gpkg", "broken", engine, schema="staging")
        mock_run.assert_not_called()

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_ogr2ogr_is_not_run_for_a_multi_layer_source(
        self, mock_run: MagicMock, layers: MagicMock, engine: Engine
    ) -> None:
        layers.return_value = {"a": True, "b": True}
        with pytest.raises(Exception, match="multiple layers"):
            ingest_file_with_ogr2ogr("/tmp/multi.gpkg", "multi", engine, schema="staging")
        mock_run.assert_not_called()

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_zip_content_is_checked(
        self, mock_run: MagicMock, layers: MagicMock, engine: Engine, tmp_path: Path
    ) -> None:
        # Checked on the /vsizip/ path, so a multi-layer GeoPackage in a ZIP is caught.
        archive = _make_zip(tmp_path / "multi.zip", ["multi.gpkg"])
        layers.return_value = {"a": True, "b": True}
        with pytest.raises(Exception, match="multiple layers"):
            ingest_file_with_ogr2ogr(archive, "multi", engine, schema="staging")
        layers.assert_called_once_with(f"/vsizip/{archive}")

    @pytest.mark.parametrize("path", ["/tmp/big.geojson", "/tmp/data.csv", "/tmp/places.shp"])
    @patch("data_manipulation.ingestion.subprocess.run")
    def test_only_geopackages_are_checked(
        self, mock_run: MagicMock, layers: MagicMock, engine: Engine, path: str
    ) -> None:
        # Opening a large GeoJSON means reading all of it: skip formats with one layer.
        mock_run.return_value = _completed()
        ingest_file_with_ogr2ogr(path, "data", engine, schema="staging")
        layers.assert_not_called()
        mock_run.assert_called_once()

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_geopackage_extension_is_case_insensitive(
        self, mock_run: MagicMock, layers: MagicMock, engine: Engine
    ) -> None:
        layers.return_value = {"a": True, "b": True}
        with pytest.raises(Exception, match="multiple layers"):
            ingest_file_with_ogr2ogr("/tmp/MULTI.GPKG", "multi", engine, schema="staging")

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_zipped_shapefile_is_not_checked(
        self, mock_run: MagicMock, layers: MagicMock, engine: Engine, tmp_path: Path
    ) -> None:
        mock_run.return_value = _completed()
        archive = _make_zip(tmp_path / "places.zip", _SHAPEFILE_MEMBERS)
        ingest_file_with_ogr2ogr(archive, "places", engine, schema="staging")
        layers.assert_not_called()

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_check_can_be_disabled(
        self, mock_run: MagicMock, layers: MagicMock, engine: Engine
    ) -> None:
        mock_run.return_value = _completed()
        layers.return_value = {"a": True, "b": True}
        ingest_file_with_ogr2ogr(
            "/tmp/multi.gpkg", "multi", engine, schema="staging", reject_multi_layer_gpkg=False
        )
        layers.assert_not_called()
        mock_run.assert_called_once()

    @patch("data_manipulation.ingestion.ingest_file_with_ogr2ogr")
    @patch("data_manipulation.ingestion.urlretrieve")
    def test_ftp_forwards_the_flag(
        self, _retrieve: MagicMock, mock_ingest: MagicMock, engine: Engine
    ) -> None:
        ingest_data_from_ftp_into_postgis(
            "ftp://ftp.example.org/multi.gpkg", "multi", engine, reject_multi_layer_gpkg=False
        )
        assert mock_ingest.call_args[0][4] is False


def _identity_url(url: str) -> str:
    """Stand in for resolve_url (which would hit the network) in tests."""
    return url


class _FakeResponse:
    """Minimal stand-in for a streamed ``requests`` response.

    ``content`` raises so a test fails loudly if the download ever buffers the
    whole body in memory again instead of streaming it to disk.
    """

    def __init__(self, chunks: list[bytes], headers: dict[str, str] | None = None) -> None:
        self._chunks = chunks
        self.headers = headers or {}
        self.iter_content_calls: list[int | None] = []

    @property
    def content(self) -> bytes:
        raise AssertionError("response.content read: the download must be streamed")

    def raise_for_status(self) -> None:
        pass

    def iter_content(self, chunk_size: int | None = None) -> Iterator[bytes]:
        self.iter_content_calls.append(chunk_size)
        yield from self._chunks

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class TestUrlDownloadIsStreamed:
    @patch("data_manipulation.ingestion.ingest_file_with_ogr2ogr")
    @patch("data_manipulation.ingestion.resolve_url", side_effect=_identity_url)
    @patch("data_manipulation.ingestion.requests.get")
    def test_streams_body_to_disk_without_buffering(
        self,
        mock_get: MagicMock,
        _resolve: MagicMock,
        mock_ingest: MagicMock,
        engine: Engine,
    ) -> None:
        response = _FakeResponse([b"abc", b"def"])
        mock_get.return_value = response

        written: dict[str, bytes] = {}

        def _capture(path: str, *args: object, **kwargs: object) -> None:
            written["data"] = Path(path).read_bytes()

        mock_ingest.side_effect = _capture

        ingest_data_from_url_into_postgis(
            "https://example.org/data.geojson", "places", engine, schema="staging"
        )

        # stream=True is what keeps requests from materialising the whole body.
        assert mock_get.call_args.kwargs["stream"] is True
        assert response.iter_content_calls, "body was not streamed via iter_content"
        # Chunks are reassembled verbatim on disk.
        assert written["data"] == b"abcdef"

    @patch("data_manipulation.ingestion.ingest_file_with_ogr2ogr")
    @patch("data_manipulation.ingestion.resolve_url", side_effect=_identity_url)
    @patch("data_manipulation.ingestion.requests.get")
    def test_content_disposition_still_names_the_file(
        self,
        mock_get: MagicMock,
        _resolve: MagicMock,
        mock_ingest: MagicMock,
        engine: Engine,
    ) -> None:
        # Headers must remain readable before the body is consumed.
        mock_get.return_value = _FakeResponse(
            [b"x"], headers={"Content-Disposition": 'attachment; filename="report.geojson"'}
        )

        ingest_data_from_url_into_postgis(
            "https://example.org/download?id=7", "places", engine, schema="staging"
        )

        assert Path(mock_ingest.call_args[0][0]).name == "report.geojson"


class TestIngestFileWithOgr2ogr:
    @pytest.mark.usefixtures("utf8")
    @patch("data_manipulation.ingestion._looks_like_json", return_value=True)
    @patch("data_manipulation.ingestion.subprocess.run")
    def test_tabular_json_goes_through_jq(
        self, mock_run: MagicMock, _json: MagicMock, engine: Engine
    ) -> None:
        mock_run.return_value = _completed()
        # Returned so the backend reports JSON, whatever it guessed.
        assert ingest_file_with_ogr2ogr("/tmp/data.json", "places", engine) == "jq"
        jq, ogr2ogr = (c.args[0] for c in mock_run.call_args_list)
        assert jq[0] == "jq" and jq[-1] == "/tmp/data.json"
        # ogr2ogr reads jq's output, written to a temporary file, without a geometry column.
        assert ogr2ogr[4] == mock_run.call_args_list[0].kwargs["stdout"].name
        assert ogr2ogr[-2:] == ["-nlt", "NONE"]

    @pytest.mark.usefixtures("utf8")
    @patch("data_manipulation.ingestion._looks_like_json", return_value=True)
    @patch("data_manipulation.ingestion.subprocess.run")
    def test_json_that_is_not_tabular_is_rejected(
        self, mock_run: MagicMock, _json: MagicMock, engine: Engine
    ) -> None:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["jq"], returncode=5, stdout="", stderr="jq: error: not an array of objects"
        )
        with pytest.raises(IngestionError, match="data.json is JSON but not tabular") as error:
            ingest_file_with_ogr2ogr("/tmp/data.json", "places", engine)
        assert error.value.code == JSON_NOT_TABULAR
        mock_run.assert_called_once()

    @pytest.mark.usefixtures("utf8")
    @patch("data_manipulation.ingestion._looks_like_json", return_value=True)
    @patch("data_manipulation.ingestion.subprocess.run")
    def test_jq_running_too_long_is_reported(
        self, mock_run: MagicMock, _json: MagicMock, engine: Engine
    ) -> None:
        mock_run.side_effect = subprocess.TimeoutExpired(cmd=["jq"], timeout=300)
        with pytest.raises(Exception, match="not tabular: jq timed out after 300 seconds"):
            ingest_file_with_ogr2ogr("/tmp/data.json", "places", engine)

    @pytest.mark.skipif(shutil.which("jq") is None, reason="jq is not installed")
    @pytest.mark.parametrize(
        ("document", "features"),
        [
            ('[{"a": 1, "b": {"c": 2}}, {"a": 3}]', [{"a": 1, "b": {"c": 2}}, {"a": 3}]),
            ("[]", None),
            ('{"a": 1}', None),
            ('[{"a": 1}, 2]', None),
            # No column to create: GDAL drops an empty key.
            ('[{}, {"": 1}]', None),
        ],
    )
    def test_jq_program_wraps_only_an_array_of_objects_with_keys(
        self, tmp_path: Path, document: str, features: list[dict[str, object]] | None
    ) -> None:
        source = tmp_path / "data.json"
        source.write_text(document)
        result = subprocess.run(
            ["jq", "-c", _JQ_TABULAR_TO_GEOJSON, str(source)], capture_output=True, text=True
        )
        if features is None:
            assert result.returncode != 0
            assert "not an array of objects with at least one key" in result.stderr
        else:
            assert json.loads(result.stdout) == {
                "type": "FeatureCollection",
                "features": [
                    {"type": "Feature", "properties": properties, "geometry": None}
                    for properties in features
                ],
            }

    @patch("data_manipulation.ingestion._looks_like_json", return_value=True)
    @patch("data_manipulation.ingestion.subprocess.run")
    def test_json_that_is_not_utf8_is_rejected_before_jq(
        self, mock_run: MagicMock, _json: MagicMock, tmp_path: Path, engine: Engine
    ) -> None:
        source = tmp_path / "data.json"
        source.write_bytes('[{"nom": "Genève"}]'.encode("latin-1"))
        with pytest.raises(IngestionError, match="data.json is not encoded in UTF-8") as error:
            ingest_file_with_ogr2ogr(str(source), "places", engine)
        assert error.value.code == JSON_NOT_UTF8
        mock_run.assert_not_called()

    @pytest.mark.parametrize("identified", ["JSONFG", None])
    @patch("data_manipulation.ingestion.subprocess.run")
    def test_returns_the_identified_driver(
        self, mock_run: MagicMock, driver: MagicMock, engine: Engine, identified: str | None
    ) -> None:
        # The backend's guess from the extension (here .json) is replaced by this one.
        driver.return_value = identified
        mock_run.return_value = _completed()

        assert (
            ingest_file_with_ogr2ogr("/tmp/data.json", "places", engine, schema="staging")
            == identified
        )

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_builds_expected_command(
        self, mock_run: MagicMock, drop_staging_fid: MagicMock, engine: Engine
    ) -> None:
        mock_run.return_value = _completed()
        ingest_file_with_ogr2ogr("/tmp/data.geojson", "places", engine, schema="staging")
        drop_staging_fid.assert_called_once_with(engine, "staging", "places")

        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        assert cmd[0] == "ogr2ogr"
        assert "-f" in cmd and "PostgreSQL" in cmd
        assert "/tmp/data.geojson" in cmd
        assert "staging.places" in cmd
        assert "-overwrite" in cmd
        assert "GEOMETRY_NAME=geom" in cmd
        # Created under a name no source uses, then dropped: the staging table needs none
        assert "FID=_ogr_fid" in cmd
        assert "SCHEMA=staging" in cmd
        # NOT NULL constraints from the source layer (e.g. WFS gml_id) must not
        # be propagated, otherwise COPY fails when the value is absent.
        assert "-forceNullable" in cmd
        # Single geometries must be promoted to Multi* so a later feature that
        # happens to be a Multi* type doesn't clash with the inferred column type.
        assert "-nlt" in cmd
        assert "PROMOTE_TO_MULTI" in cmd

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_missing_binary_raises_clean_error(self, mock_run: MagicMock, engine: Engine) -> None:
        mock_run.side_effect = FileNotFoundError()
        with pytest.raises(Exception, match="ogr2ogr"):
            ingest_file_with_ogr2ogr("/tmp/data.geojson", "places", engine)

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_ogr_failure_surfaces_stderr(self, mock_run: MagicMock, engine: Engine) -> None:
        mock_run.side_effect = subprocess.CalledProcessError(
            returncode=1, cmd=["ogr2ogr"], stderr="bad data"
        )
        with pytest.raises(Exception, match="bad data"):
            ingest_file_with_ogr2ogr("/tmp/data.geojson", "places", engine)


class TestIdentifyDriver:
    @pytest.mark.parametrize(
        ("stdout", "expected"),
        [("/tmp/a.shp: ESRI Shapefile\n", "ESRI Shapefile"), ("", None)],
        ids=["driver-name-with-space", "unrecognized"],
    )
    @patch("data_manipulation.ingestion.subprocess.run")
    def test_returns_the_driver_name(
        self, mock_run: MagicMock, stdout: str, expected: str | None
    ) -> None:
        mock_run.return_value = _completed(stdout)
        assert _identify_driver("/tmp/data.json") == expected
        assert mock_run.call_args[0][0] == ["gdalmanage", "identify", "/tmp/data.json"]


@pytest.mark.parametrize(
    ("content", "expected"),
    [(b'\xef\xbb\xbf \n{"results": []}', True), (b"a,b\n1,2\n", False)],
    ids=["object-after-bom", "csv"],
)
def test_looks_like_json(tmp_path: Path, content: bytes, expected: bool) -> None:
    source = tmp_path / "data"
    source.write_bytes(content)
    assert _looks_like_json(str(source)) is expected


class TestIngestFromDatabase:
    @patch("data_manipulation.ingestion.subprocess.run")
    def test_streams_pg_to_pg(
        self, mock_run: MagicMock, engine: Engine, source_engine: Engine
    ) -> None:
        mock_run.return_value = _completed()
        ingest_data_from_database_into_postgis(
            source_schema="public",
            source_table="src",
            source_engine=source_engine,
            target_table="dest",
            target_engine=engine,
            target_schema="staging",
        )
        cmd = mock_run.call_args[0][0]
        # both PG connection strings present
        assert any(c.startswith("PG:") and "srchost" in c for c in cmd)
        assert any(c.startswith("PG:") and "dbhost" in c for c in cmd)
        assert "public.src" in cmd
        assert "staging.dest" in cmd
        assert "-nlt" in cmd
        assert "PROMOTE_TO_MULTI" in cmd


class TestIngestFromOgcService:
    @patch("data_manipulation.ingestion.subprocess.run")
    def test_wfs_prefix(self, mock_run: MagicMock, engine: Engine) -> None:
        mock_run.return_value = _completed()
        ingest_data_from_ogc_service_into_postgis(
            service_url="https://example.org/wfs",
            layer_name="ns:buildings",
            protocol="wfs",
            table_name="places",
            engine=engine,
            schema="staging",
        )
        cmd = mock_run.call_args[0][0]
        assert "WFS:https://example.org/wfs" in cmd
        assert "ns:buildings" in cmd
        # WFS layers frequently declare gml_id NOT NULL while the GeoJSON output
        # leaves it empty; the constraint must be dropped on the staging table.
        assert "-forceNullable" in cmd
        # A WFS serves whatever srsName was negotiated — commonly a projected CRS
        # such as EPSG:2154. Since -a_srs relabels without reprojecting, forcing
        # 4326 here would tag metric coordinates as degrees and silently move the
        # data. Keep the SRS advertised by the service.
        assert "-a_srs" not in cmd

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_oapif_prefix_and_normalized_url(self, mock_run: MagicMock, engine: Engine) -> None:
        mock_run.return_value = _completed()
        ingest_data_from_ogc_service_into_postgis(
            service_url="https://example.org/ogcapi/collections/buildings",
            layer_name="buildings",
            protocol="ogcFeatures",
            table_name="places",
            engine=engine,
        )
        cmd = mock_run.call_args[0][0]
        assert "OAPIF:https://example.org/ogcapi" in cmd

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_oapif_assigns_wgs84(self, mock_run: MagicMock, engine: Engine) -> None:
        # OAPIF serves GeoJSON, which RFC 7946 pins to WGS84 lon/lat, and GDAL may
        # leave the geometry at SRID 0 — assigning 4326 is both safe and needed.
        mock_run.return_value = _completed()
        ingest_data_from_ogc_service_into_postgis(
            service_url="https://example.org/ogcapi",
            layer_name="buildings",
            protocol="ogcFeatures",
            table_name="places",
            engine=engine,
        )
        cmd = mock_run.call_args[0][0]
        assert "-a_srs" in cmd
        assert "EPSG:4326" in cmd

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_auth_passed_via_gdal_config(self, mock_run: MagicMock, engine: Engine) -> None:
        mock_run.return_value = _completed()
        ingest_data_from_ogc_service_into_postgis(
            service_url="https://example.org/wfs",
            layer_name="ns:buildings",
            protocol="wfs",
            table_name="places",
            engine=engine,
            auth=("alice", "s3cret"),
        )
        cmd = mock_run.call_args[0][0]
        assert "--config" in cmd
        assert "GDAL_HTTP_USERPWD" in cmd
        assert "alice:s3cret" in cmd

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_no_auth_means_no_userpwd(self, mock_run: MagicMock, engine: Engine) -> None:
        mock_run.return_value = _completed()
        ingest_data_from_ogc_service_into_postgis(
            service_url="https://example.org/wfs",
            layer_name="ns:buildings",
            protocol="wfs",
            table_name="places",
            engine=engine,
        )
        cmd = mock_run.call_args[0][0]
        assert "GDAL_HTTP_USERPWD" not in cmd


class TestIngestFromFtp:
    @patch("data_manipulation.ingestion.ingest_file_with_ogr2ogr")
    @patch("data_manipulation.ingestion.urlretrieve")
    def test_builds_credentialed_url(
        self, mock_retrieve: MagicMock, mock_ingest: MagicMock, engine: Engine
    ) -> None:
        ingest_data_from_ftp_into_postgis(
            "ftp://ftp.example.org/data/file.gpkg",
            "places",
            engine,
            auth=("bob", "pw@ss"),
        )
        # urlretrieve gets a credentialed URL (password URL-encoded)
        called_url = mock_retrieve.call_args[0][0]
        assert called_url.startswith("ftp://bob:")
        assert "pw%40ss" in called_url
        mock_ingest.assert_called_once()


def _dbf(records: list[bytes], *, field: bytes = b"nom", width: int = 20) -> bytes:
    """Build a minimal .dbf holding one text field, for encoding-detection tests."""
    header_length = 32 + 32 + 1
    header = struct.pack("<B3BIHH20x", 3, 125, 1, 1, len(records), header_length, width + 1)
    header += field.ljust(11, b"\x00") + b"C" + b"\x00" * 4 + bytes([width]) + b"\x00" * 14
    header += b"\x0d"
    body = b"".join(b" " + r.ljust(width)[:width] for r in records) + b"\x1a"
    return header + body


_LATIN1_RECORDS = ["Café".encode("cp1252"), "Forêt".encode("cp1252")]


class TestShapefileEncodingDetection:
    """GDAL honours .cpg natively and assumes UTF-8 otherwise.

    Only the no-.cpg, non-UTF-8 case needs SHAPE_ENCODING: without it ogr2ogr
    aborts with "Non UTF-8 content found" and writes nothing.
    """

    def _shapefile(self, tmp_path: Path, *, cpg: str | None, dbf: bytes) -> str:
        (tmp_path / "z.shp").write_bytes(b"\x00")
        (tmp_path / "z.dbf").write_bytes(dbf)
        if cpg is not None:
            (tmp_path / "z.cpg").write_text(cpg)
        return str(tmp_path / "z.shp")

    def test_cpg_present_defers_to_gdal(self, tmp_path: Path) -> None:
        path = self._shapefile(tmp_path, cpg="ISO-8859-1", dbf=_dbf(_LATIN1_RECORDS))
        assert _detect_shapefile_encoding(path) is None

    def test_missing_cpg_with_latin_text_detects_cp1252(self, tmp_path: Path) -> None:
        path = self._shapefile(tmp_path, cpg=None, dbf=_dbf(_LATIN1_RECORDS))
        assert _detect_shapefile_encoding(path) == "CP1252"

    def test_ascii_content_defers_to_gdal(self, tmp_path: Path) -> None:
        # ASCII is valid UTF-8; overriding would be pointless.
        path = self._shapefile(tmp_path, cpg=None, dbf=_dbf([b"Paris", b"Lyon"]))
        assert _detect_shapefile_encoding(path) is None

    def test_non_shapefile_is_ignored(self, tmp_path: Path) -> None:
        plain = tmp_path / "data.geojson"
        plain.write_text('{"type":"FeatureCollection","features":[]}')
        assert _detect_shapefile_encoding(str(plain)) is None

    def test_zipped_shapefile_without_cpg_is_detected(self, tmp_path: Path) -> None:
        archive = tmp_path / "z.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("z.shp", b"\x00")
            zf.writestr("z.dbf", _dbf(_LATIN1_RECORDS))
        assert _detect_shapefile_encoding(str(archive)) == "CP1252"

    def test_zipped_shapefile_with_cpg_defers_to_gdal(self, tmp_path: Path) -> None:
        archive = tmp_path / "z.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("z.shp", b"\x00")
            zf.writestr("z.dbf", _dbf(_LATIN1_RECORDS))
            zf.writestr("z.cpg", "ISO-8859-1")
        assert _detect_shapefile_encoding(str(archive)) is None

    def test_zipped_shapefile_with_cst_uses_it(self, tmp_path: Path) -> None:
        # GDAL ignores .cst (written by GeoServer exports), so its value must be passed on.
        archive = tmp_path / "z.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("z.shp", b"\x00")
            zf.writestr("z.dbf", _dbf(_LATIN1_RECORDS))
            zf.writestr("z.cst", "ISO-8859-1")
        assert _detect_shapefile_encoding(str(archive)) == "iso8859-1"

    def test_cst_codepage_number_is_normalized(self, tmp_path: Path) -> None:
        archive = tmp_path / "z.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("z.shp", b"\x00")
            zf.writestr("z.dbf", _dbf(_LATIN1_RECORDS))
            zf.writestr("z.cst", "1252")
        assert _detect_shapefile_encoding(str(archive)) == "cp1252"

    @pytest.mark.parametrize("cst", [b"", b"FOO-123", b"\xef\xbb\xbf"])
    def test_invalid_cst_falls_back_to_detection(self, tmp_path: Path, cst: bytes) -> None:
        # An empty or unknown SHAPE_ENCODING makes GDAL skip recoding altogether.
        archive = tmp_path / "z.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("z.shp", b"\x00")
            zf.writestr("z.dbf", _dbf(_LATIN1_RECORDS))
            zf.writestr("z.cst", cst)
        assert _detect_shapefile_encoding(str(archive)) == "CP1252"

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_shape_encoding_is_passed_to_ogr2ogr(
        self, mock_run: MagicMock, engine: Engine, tmp_path: Path
    ) -> None:
        mock_run.return_value = _completed()
        path = self._shapefile(tmp_path, cpg=None, dbf=_dbf(_LATIN1_RECORDS))

        ingest_file_with_ogr2ogr(path, "places", engine, schema="staging")

        cmd = mock_run.call_args[0][0]
        assert "SHAPE_ENCODING" in cmd
        assert "CP1252" in cmd

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_no_shape_encoding_when_cpg_present(
        self, mock_run: MagicMock, engine: Engine, tmp_path: Path
    ) -> None:
        mock_run.return_value = _completed()
        path = self._shapefile(tmp_path, cpg="UTF-8", dbf=_dbf(_LATIN1_RECORDS))

        ingest_file_with_ogr2ogr(path, "places", engine, schema="staging")

        assert "SHAPE_ENCODING" not in mock_run.call_args[0][0]


class TestOgrErrorDetection:
    """ogr2ogr exits 0 even when it aborts a layer, so stderr must be inspected."""

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_error_in_stderr_raises_despite_exit_zero(
        self, mock_run: MagicMock, engine: Engine
    ) -> None:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["ogr2ogr"],
            returncode=0,
            stdout="",
            stderr="ERROR 1: Non UTF-8 content found when writing feature -1\n",
        )
        with pytest.raises(Exception, match="Non UTF-8 content"):
            ingest_file_with_ogr2ogr("/tmp/data.geojson", "places", engine)

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_warnings_do_not_raise(self, mock_run: MagicMock, engine: Engine) -> None:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["ogr2ogr"], returncode=0, stdout="", stderr="Warning 6: Normalized/laundered\n"
        )
        ingest_file_with_ogr2ogr("/tmp/data.geojson", "places", engine)

    @patch("data_manipulation.ingestion.subprocess.run")
    def test_error_word_in_a_path_does_not_raise(self, mock_run: MagicMock, engine: Engine) -> None:
        # Anchored regex: only real "ERROR <n>:" lines count.
        mock_run.return_value = subprocess.CompletedProcess(
            args=["ogr2ogr"], returncode=0, stdout="", stderr="reading /data/error_log/x.shp\n"
        )
        ingest_file_with_ogr2ogr("/tmp/data.geojson", "places", engine)
