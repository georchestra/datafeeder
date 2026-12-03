import copy
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
import requests
from geonetwork.exceptions import GnDetail, GnException
from lxml import etree

from src.models.data_import import ImportType
from src.models.integrity_link import IntegrityLink
from src.models.integrity_link_rule import RuleValue
from src.services.metadata_schema_19115_3 import NS_19115_3
from src.services.metadata_service import MetadataService
from tests.services.metadata_service_internals.samples import (
    SAMPLE_19115_3_EMPTY_TRANSFER_OPTIONS,
    SAMPLE_19115_3_NO_REVISION,
    SAMPLE_19115_3_WITH_ONLINE_RESOURCES,
    SAMPLE_19139_NO_REVISION,
)
from tests.services.metadata_service_internals.test_update_revision_date_19115 import (
    CITATION_REVISION_XPATH_191153,
)

ONLINE_RESOURCE_XPATH = (
    "mdb:distributionInfo/mrd:MD_Distribution/mrd:transferOptions"
    "/mrd:MD_DigitalTransferOptions/mrd:onLine/cit:CI_OnlineResource"
)

LAYER_URLS: dict[str, Any] = {
    "layer_qualified_name": "psc:proj_3948",
    "ogcfeatures": "http://localhost:8080/geoserver/ogc/features/v1/collections/psc:proj_3948?f=json",
    "wfs": {"base": "http://localhost:8080/geoserver/psc/wfs"},
    "wms": {"base": "http://localhost:8080/geoserver/psc/wms"},
}


def _resource_by_protocol(root: Any) -> dict[str, Any]:
    resources = root.xpath(ONLINE_RESOURCE_XPATH, namespaces=NS_19115_3)
    result: dict[str, Any] = {}
    for resource in resources:
        protocol = resource.xpath("cit:protocol/gco:CharacterString/text()", namespaces=NS_19115_3)
        result[protocol[0]] = resource
    return result


SEARCH_FOR_TEMPLATE_RESPONSE: dict[str, Any] = {
    "hits": {
        "hits": [
            {
                "_id": "ec39075b-f252-45f2-9760-cf067944555e",
                "_source": {
                    "groupOwner": "19",
                },
            },
            {
                "_id": "4a147cdd-b7f7-43e9-a6f6-750293287c84",
                "_source": {
                    "groupOwner": "6",
                },
            },
            {
                "_id": "5c46a628-e187-4569-ba8b-834c2817d6e2",
                "_source": {
                    "groupOwner": "6",
                },
            },
        ]
    }
}

LIST_USERS_JOHN_IS_REVIEWER: list[dict[str, Any]] = [
    {
        "id": 25335328,
        "username": "John",
        "profile": "Reviewer",
    }
]

LIST_USERS_JOHN_IS_ADMIN: list[dict[str, Any]] = [
    {
        "id": 25335328,
        "username": "John",
        "profile": "Administrator",
    }
]

LIST_GROUPS_ZUG: list[dict[str, Any]] = [
    {
        "name": "Zug",
        "id": 5,
    }
]

LIST_GROUPS_FRIBOURG: list[dict[str, Any]] = [
    {
        "name": "Fribourg",
        "id": 3,
    }
]

USER_DETAIL_GROUPS_19_55: list[dict[str, Any]] = [
    {
        "id": {"profile": "Administrator", "groupId": 19},
    },
    {
        "id": {"profile": "Administrator", "groupId": 55},
    },
]


class TestMetadataService:
    @pytest.fixture
    def sample_integrity_link(self) -> IntegrityLink:
        """Create sample IntegrityLink for testing."""
        return IntegrityLink(
            id=uuid4(),
            integrity_title="Test Dataset",
            integrity_owner="testuser",
            integrity_organization="Test Org",
            final_table_name="test_table",
            staging_table_name="staging_test_table",
            created_at=datetime.now(timezone.utc),
            last_retrieval_timestamp=datetime.now(timezone.utc),
            source_import_type=ImportType.URL,
        )

    @patch("src.services.metadata_service.GnApi")
    def test_metadata_service_initialization(self, mock_gn_api: MagicMock) -> None:
        """Test MetadataService initialization."""
        service = MetadataService(
            gn_api_url="http://test.example.com/geonetwork/srv/api",
            datadir_path="/home/aabt/Sites/Datafeeder/docker/datadir",
            credentials=None,
            verify_tls=False,
        )

        assert service.template_path.endswith("metadata_template-19115-3.xml")
        assert service.xslt_path.endswith("metadata_transform-19115-3.xsl")
        mock_gn_api.assert_called_once()

    @patch("src.services.metadata_service.etree.parse")
    @patch("src.services.metadata_service.GnApi")
    def test_generate_metadata(
        self, _mock_gn_api: MagicMock, mock_parse: MagicMock, sample_integrity_link: IntegrityLink
    ) -> None:
        """Test metadata XML generation."""
        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path="/test/datadir",
        )

        # Mock XML parsing
        mock_xml_doc = MagicMock()
        mock_xslt_doc = MagicMock()
        mock_transform = MagicMock()
        mock_transform.return_value = etree.fromstring("<root>test</root>")

        mock_parse.side_effect = [mock_xml_doc, mock_xslt_doc]

        with patch("src.services.metadata_service.etree.XSLT", return_value=mock_transform):
            metadata_xml = service.generate_metadata(sample_integrity_link)

            assert metadata_xml is not None
            assert isinstance(metadata_xml, str)

    @patch("src.services.metadata_service.GnApi")
    def test_publish_metadata_success(self, mock_gn_api: MagicMock) -> None:
        """Test successful metadata publication uses OVERWRITE and private by default."""
        expected_uuid = "123e4567-e89b-12d3-a456-426614174000"

        # Mock Response object with json() method
        mock_response = MagicMock()
        mock_response.json.return_value = {"uuid": expected_uuid}

        mock_api_instance = MagicMock()
        mock_api_instance.upload_metadata.return_value = mock_response
        mock_gn_api.return_value = mock_api_instance

        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path="/test/datadir",
        )

        result_uuid = service.publish_metadata("<mock_metadata/>", group_id="42")

        assert result_uuid == expected_uuid
        mock_api_instance.upload_metadata.assert_called_once_with(
            metadata="<mock_metadata/>",
            groupid="42",
            uuidprocessing="OVERWRITE",
            publish=False,
        )

    @patch("src.services.metadata_service.GnApi")
    def test_publish_metadata_handles_geonetwork_error(self, mock_gn_api: MagicMock) -> None:
        """Test error handling when GeoNetwork is unavailable."""
        mock_api_instance = MagicMock()
        mock_api_instance.upload_metadata.side_effect = Exception("Connection refused")
        mock_gn_api.return_value = mock_api_instance

        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path="/test/datadir",
        )

        with pytest.raises(Exception, match="Connection refused"):
            service.publish_metadata("<mock_metadata/>", group_id="42")

    @patch("src.services.metadata_service.etree.parse")
    @patch("src.services.metadata_service.GnApi")
    def test_create_and_publish_metadata_integration(
        self, mock_gn_api: MagicMock, mock_parse: MagicMock, sample_integrity_link: IntegrityLink
    ) -> None:
        """Test full workflow: generate + publish."""
        expected_uuid = "metadata-uuid-123"

        # Mock Response object with json() method
        mock_response = MagicMock()
        mock_response.json.return_value = {"uuid": expected_uuid}

        mock_api_instance = MagicMock()
        mock_api_instance.upload_metadata.return_value = mock_response
        mock_gn_api.return_value = mock_api_instance

        # Mock XML parsing
        mock_xml_doc = MagicMock()
        mock_xslt_doc = MagicMock()
        mock_transform = MagicMock()
        mock_transform.return_value = etree.fromstring("<root>test</root>")

        mock_parse.side_effect = [mock_xml_doc, mock_xslt_doc]

        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path="/test/datadir",
        )

        with (
            patch("src.services.metadata_service.etree.XSLT", return_value=mock_transform),
            patch.object(service, "resolve_user_id", return_value=(7, "Administrator")),
            patch.object(service, "resolve_group_id", return_value=[42]),
            patch.object(service, "choose_group_and_template", return_value=(42, None)),
        ):
            result_uuid = service.create_and_publish_metadata(sample_integrity_link)

            assert result_uuid == expected_uuid
            assert mock_api_instance.upload_metadata.call_args.kwargs["groupid"] == "42"

    @patch("src.services.metadata_service.GnApi")
    def test_create_and_publish_metadata_raises_without_group(
        self, mock_gn_api: MagicMock, sample_integrity_link: IntegrityLink
    ) -> None:
        """No resolvable GeoNetwork group: nothing is uploaded."""
        mock_api_instance = MagicMock()
        mock_gn_api.return_value = mock_api_instance

        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path="/test/datadir",
        )

        with (
            patch.object(service, "resolve_user_id", return_value=(None, None)),
            patch.object(service, "resolve_group_id", return_value=[]),
            pytest.raises(ValueError, match="No GeoNetwork group resolved"),
        ):
            service.create_and_publish_metadata(sample_integrity_link)

        mock_api_instance.upload_metadata.assert_not_called()

    @patch("src.services.metadata_service.GnApi")
    def test_set_record_ownership_success(self, mock_gn_api: MagicMock) -> None:
        """Test successful ownership assignment."""
        mock_session = MagicMock()
        mock_api_instance = MagicMock()
        mock_api_instance.session = mock_session
        mock_api_instance.api_url = "http://test/api"
        mock_gn_api.return_value = mock_api_instance

        # Mock users response
        users_response = MagicMock()
        users_response.json.return_value = [
            {"id": 1, "username": "admin", "profile": "Reviewer"},
            {"id": 42, "username": "testuser", "profile": "Reviewer"},
        ]

        # Mock groups response
        groups_response = MagicMock()
        groups_response.json.return_value = [
            {"id": 10, "name": "sample"},
            {"id": 20, "name": "Test Org"},
        ]

        # Mock ownership response
        ownership_response = MagicMock()

        mock_session.get.side_effect = [users_response, groups_response]
        mock_session.put.return_value = ownership_response

        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path="/test/datadir",
        )

        metadata_uuid = uuid4()
        integrity_link = IntegrityLink(
            id=metadata_uuid,
            integrity_owner="testuser",
            integrity_organization="test org",
            source_import_type=ImportType.URL,
        )
        service.set_record_ownership(integrity_link)

        # Verify the PUT call with correct IDs
        mock_session.put.assert_called_once_with(
            f"http://test/api/records/{metadata_uuid}/ownership",
            params={"groupIdentifier": 20, "userIdentifier": 42},
        )

    @patch("src.services.metadata_service.GnApi")
    def test_set_record_ownership_user_not_found(self, mock_gn_api: MagicMock) -> None:
        """Test ownership skipped when user not found."""
        mock_session = MagicMock()
        mock_api_instance = MagicMock()
        mock_api_instance.session = mock_session
        mock_api_instance.api_url = "http://test/api"
        mock_gn_api.return_value = mock_api_instance

        users_response = MagicMock()
        users_response.json.return_value = [{"id": 1, "username": "admin", "profile": "Reviewer"}]

        groups_response = MagicMock()
        groups_response.json.return_value = [{"id": 10, "name": "Test Org"}]

        mock_session.get.side_effect = [users_response, groups_response]

        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path="/test/datadir",
        )

        # Should not raise, just warn and skip
        integrity_link = IntegrityLink(
            id=uuid4(),
            integrity_owner="unknown_user",
            integrity_organization="Test Org",
            source_import_type=ImportType.URL,
        )
        service.set_record_ownership(integrity_link)

        # PUT should never be called
        mock_session.put.assert_not_called()

    @patch("src.services.metadata_service.GnApi")
    def test_set_record_ownership_group_not_found(self, mock_gn_api: MagicMock) -> None:
        """Test ownership skipped when group not found."""
        mock_session = MagicMock()
        mock_api_instance = MagicMock()
        mock_api_instance.session = mock_session
        mock_api_instance.api_url = "http://test/api"
        mock_gn_api.return_value = mock_api_instance

        users_response = MagicMock()
        users_response.json.return_value = [
            {"id": 42, "username": "testuser", "profile": "Reviewer"}
        ]

        groups_response = MagicMock()
        groups_response.json.return_value = [{"id": 10, "name": "Other Org"}]

        mock_session.get.side_effect = [users_response, groups_response]

        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path="/test/datadir",
        )

        integrity_link = IntegrityLink(
            id=uuid4(),
            integrity_owner="testuser",
            integrity_organization="Missing Org",
            source_import_type=ImportType.URL,
        )
        service.set_record_ownership(integrity_link)

        mock_session.put.assert_not_called()

    @patch("src.services.metadata_service.GnApi")
    def test_set_record_ownership_user_groups_mode(self, mock_gn_api: MagicMock) -> None:
        """Test gn_sync_mode="ROLE" uses user's first non-system group."""
        mock_session = MagicMock()
        mock_api_instance = MagicMock()
        mock_api_instance.session = mock_session
        mock_api_instance.api_url = "http://test/api"
        mock_gn_api.return_value = mock_api_instance

        # Mock users response
        users_response = MagicMock()
        users_response.json.return_value = [
            {"id": 42, "username": "testuser", "profile": "Reviewer"}
        ]

        # Mock user groups response (GN 4.x format)
        user_groups_response = MagicMock()
        user_groups_response.json.return_value = [
            {"id": {"groupId": 1, "userId": 42}, "profile": "RegisteredUser"},
            {"id": {"groupId": 15, "userId": 42}, "profile": "Editor"},
            {"id": {"groupId": 20, "userId": 42}, "profile": "Editor"},
        ]

        ownership_response = MagicMock()

        mock_session.get.side_effect = [users_response, user_groups_response]
        mock_session.put.return_value = ownership_response

        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path="/test/datadir",
            gn_sync_mode="ROLE",
        )

        # organization param is ignored in user-groups mode
        metadata_uuid = uuid4()
        integrity_link = IntegrityLink(
            id=metadata_uuid,
            integrity_owner="testuser",
            integrity_organization="Ignored Org",
            source_import_type=ImportType.URL,
        )
        service.set_record_ownership(integrity_link)

        mock_session.put.assert_called_once_with(
            f"http://test/api/records/{metadata_uuid}/ownership",
            params={"groupIdentifier": 15, "userIdentifier": 42},
        )

    @patch("src.services.metadata_service.GnApi")
    def test_set_record_ownership_user_groups_fallback(self, mock_gn_api: MagicMock) -> None:
        """Test gn_sync_mode="ROLE" falls back to default group when user has only system groups."""
        mock_session = MagicMock()
        mock_api_instance = MagicMock()
        mock_api_instance.session = mock_session
        mock_api_instance.api_url = "http://test/api"
        mock_gn_api.return_value = mock_api_instance

        # Mock users response
        users_response = MagicMock()
        users_response.json.return_value = [
            {"id": 42, "username": "testuser", "profile": "Reviewer"}
        ]

        # Mock user groups: only system groups (id <= 2)
        user_groups_response = MagicMock()
        user_groups_response.json.return_value = [
            {"id": {"groupId": 0, "userId": 42}, "profile": "RegisteredUser"},
            {"id": {"groupId": 2, "userId": 42}, "profile": "RegisteredUser"},
        ]

        # Mock fallback: GET /api/groups returns the default group
        groups_response = MagicMock()
        groups_response.json.return_value = [
            {"id": 10, "name": "sample"},
            {"id": 20, "name": "Other Org"},
        ]

        ownership_response = MagicMock()

        mock_session.get.side_effect = [users_response, user_groups_response, groups_response]
        mock_session.put.return_value = ownership_response

        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path="/test/datadir",
            gn_sync_mode="ROLE",
            metadata_default_group_name="sample",
        )

        metadata_uuid = uuid4()
        integrity_link = IntegrityLink(
            id=metadata_uuid,
            integrity_owner="testuser",
            integrity_organization="Ignored Org",
            source_import_type=ImportType.URL,
        )
        service.set_record_ownership(integrity_link)

        # Should fall back to "sample" group (id=10)
        mock_session.put.assert_called_once_with(
            f"http://test/api/records/{metadata_uuid}/ownership",
            params={"groupIdentifier": 10, "userIdentifier": 42},
        )

    @patch("src.services.metadata_service.GnApi")
    def test_toggle_publish_metadata_record_publish(self, mock_gn_api: MagicMock) -> None:
        """Test successful publication of a metadata record."""
        mock_api_instance = MagicMock()
        mock_gn_api.return_value = mock_api_instance

        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path="/test/datadir",
        )

        service.toggle_publish_metadata_record("test-uuid-123", publish=True)

        mock_api_instance.put_publish_record.assert_called_once_with("test-uuid-123")
        mock_api_instance.put_unpublish_record.assert_not_called()

    @patch("src.services.metadata_service.GnApi")
    def test_toggle_publish_metadata_record_unpublish(self, mock_gn_api: MagicMock) -> None:
        """Test successful unpublication of a metadata record."""
        mock_api_instance = MagicMock()
        mock_gn_api.return_value = mock_api_instance

        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path="/test/datadir",
        )

        service.toggle_publish_metadata_record("test-uuid-456", publish=False)

        mock_api_instance.put_unpublish_record.assert_called_once_with("test-uuid-456")
        mock_api_instance.put_publish_record.assert_not_called()

    @patch("src.services.metadata_service.GnApi")
    def test_toggle_publish_metadata_record_publish_error(self, mock_gn_api: MagicMock) -> None:
        """Test that errors from put_publish_record are propagated."""
        mock_api_instance = MagicMock()
        mock_api_instance.put_publish_record.side_effect = Exception("GeoNetwork unavailable")
        mock_gn_api.return_value = mock_api_instance

        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path="/test/datadir",
        )

        with pytest.raises(Exception, match="GeoNetwork unavailable"):
            service.toggle_publish_metadata_record("test-uuid-789", publish=True)

    @patch("src.services.metadata_service.GnApi")
    def test_toggle_publish_metadata_record_unpublish_error(self, mock_gn_api: MagicMock) -> None:
        """Test that errors from put_unpublish_record are propagated."""
        mock_api_instance = MagicMock()
        mock_api_instance.put_unpublish_record.side_effect = Exception("Connection refused")
        mock_gn_api.return_value = mock_api_instance

        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path="/test/datadir",
        )

        with pytest.raises(Exception, match="Connection refused"):
            service.toggle_publish_metadata_record("test-uuid-000", publish=False)

    @patch("src.services.metadata_service.GnApi")
    def test_sync_record_sharing_read_privilege(self, mock_gn_api: MagicMock) -> None:
        """READ rule → view=True, editing=False, download=True."""
        mock_session = MagicMock()
        mock_api_instance = MagicMock()
        mock_api_instance.session = mock_session
        mock_api_instance.api_url = "http://test/api"
        mock_gn_api.return_value = mock_api_instance

        groups_response = MagicMock()
        groups_response.json.return_value = [{"id": 20, "name": "TestOrg"}]
        mock_session.get.return_value = groups_response

        service = MetadataService(gn_api_url="http://test/api", datadir_path="/test/datadir")

        service.sync_record_sharing("some-uuid", [("TestOrg", RuleValue.READ)])

        mock_api_instance.put_sharing_record.assert_called_once_with(
            "some-uuid",
            {
                "clear": True,
                "privileges": [
                    {
                        "group": 20,
                        "operations": {
                            "view": True,
                            "download": True,
                            "editing": False,
                            "notify": False,
                            "dynamic": False,
                            "featured": False,
                        },
                    }
                ],
            },
        )

    @patch("src.services.metadata_service.GnApi")
    def test_sync_record_sharing_write_privilege(self, mock_gn_api: MagicMock) -> None:
        """WRITE rule → view=True, editing=True, download=True."""
        mock_session = MagicMock()
        mock_api_instance = MagicMock()
        mock_api_instance.session = mock_session
        mock_api_instance.api_url = "http://test/api"
        mock_gn_api.return_value = mock_api_instance

        groups_response = MagicMock()
        groups_response.json.return_value = [{"id": 30, "name": "WriteOrg"}]
        mock_session.get.return_value = groups_response

        service = MetadataService(gn_api_url="http://test/api", datadir_path="/test/datadir")

        service.sync_record_sharing("some-uuid", [("WriteOrg", RuleValue.WRITE)])

        call_args = mock_api_instance.put_sharing_record.call_args
        ops = call_args[0][1]["privileges"][0]["operations"]
        assert ops["view"] is True
        assert ops["editing"] is True
        assert ops["download"] is True

    @patch("src.services.metadata_service.GnApi")
    def test_sync_record_sharing_always_sets_clear_true(self, mock_gn_api: MagicMock) -> None:
        """clear=True is always included even for empty privileges."""
        mock_api_instance = MagicMock()
        mock_gn_api.return_value = mock_api_instance

        service = MetadataService(gn_api_url="http://test/api", datadir_path="/test/datadir")

        service.sync_record_sharing("some-uuid", [])

        mock_api_instance.put_sharing_record.assert_called_once_with(
            "some-uuid", {"clear": True, "privileges": []}
        )

    @patch("src.services.metadata_service.GnApi")
    def test_sync_record_sharing_raises_on_unresolvable_group(self, mock_gn_api: MagicMock) -> None:
        """Org with no matching GN group raises ValueError."""
        mock_session = MagicMock()
        mock_api_instance = MagicMock()
        mock_api_instance.session = mock_session
        mock_api_instance.api_url = "http://test/api"
        mock_gn_api.return_value = mock_api_instance

        groups_response = MagicMock()
        groups_response.json.return_value = [{"id": 10, "name": "OtherOrg"}]
        mock_session.get.return_value = groups_response

        service = MetadataService(gn_api_url="http://test/api", datadir_path="/test/datadir")

        with pytest.raises(ValueError, match="No GN group found for org 'UnknownOrg'"):
            service.sync_record_sharing("some-uuid", [("UnknownOrg", RuleValue.READ)])

    @patch("src.services.metadata_service.GnApi")
    def test_sync_record_sharing_gn_error_is_raised(self, mock_gn_api: MagicMock) -> None:
        """GeoNetwork API errors are propagated to the caller."""
        mock_api_instance = MagicMock()
        mock_api_instance.put_sharing_record.side_effect = Exception("GN unavailable")
        mock_gn_api.return_value = mock_api_instance

        service = MetadataService(gn_api_url="http://test/api", datadir_path="/test/datadir")

        with pytest.raises(Exception, match="GN unavailable"):
            service.sync_record_sharing("some-uuid", [])

    @patch("src.services.metadata_service.GnApi")
    def test_set_record_ownership_user_groups_no_fallback(self, mock_gn_api: MagicMock) -> None:
        """Test gn_sync_mode="ROLE" with no groups and default group not found → PUT not called."""
        mock_session = MagicMock()
        mock_api_instance = MagicMock()
        mock_api_instance.session = mock_session
        mock_api_instance.api_url = "http://test/api"
        mock_gn_api.return_value = mock_api_instance

        # Mock users response
        users_response = MagicMock()
        users_response.json.return_value = [
            {"id": 42, "username": "testuser", "profile": "Reviewer"}
        ]

        # Mock user groups: empty
        user_groups_response = MagicMock()
        user_groups_response.json.return_value = []

        # Mock fallback: default group not found
        groups_response = MagicMock()
        groups_response.json.return_value = [{"id": 20, "name": "Other Org"}]

        mock_session.get.side_effect = [users_response, user_groups_response, groups_response]

        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path="/test/datadir",
            gn_sync_mode="ROLE",
            metadata_default_group_name="nonexistent",
        )

        integrity_link = IntegrityLink(
            id=uuid4(),
            integrity_owner="testuser",
            integrity_organization="Ignored Org",
            source_import_type=ImportType.URL,
        )
        service.set_record_ownership(integrity_link)

        mock_session.put.assert_not_called()


class TestUpdateRevisionDateEndToEnd:
    """Test the read_schema_from_gn().update_revision_date().upload_to_gn() chain, end-to-end."""

    @patch("src.services.metadata_service.GnApi")
    def test_fetch_update_save_19115_3(self, mock_gn_api: MagicMock) -> None:
        mock_api = MagicMock()
        mock_api.api_url = "http://test/api"
        mock_api.get_metadataxml.return_value = SAMPLE_19115_3_NO_REVISION

        mock_gn_api.return_value = mock_api

        service = MetadataService(gn_api_url="http://test/api", datadir_path="/test")
        service.read_schema_from_gn("uuid-123").update_revision_date(
            datetime(2025, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
        ).upload_to_gn()

        mock_api.get_metadataxml.assert_called_once_with("uuid-123")
        mock_api.upload_metadata.assert_called_once()

        # Verify the saved XML contains the citation-level data revision date as gco:DateTime
        saved_xml = mock_api.upload_metadata.call_args[0][0]
        root = etree.fromstring(saved_xml)
        dt_nodes = root.xpath(CITATION_REVISION_XPATH_191153, namespaces=NS_19115_3)
        assert dt_nodes[0].text == "2025-06-01T12:00:00Z"

    @patch("src.services.metadata_service.GnApi")
    def test_unsupported_schema_skips(self, mock_gn_api: MagicMock) -> None:
        mock_api = MagicMock()
        mock_api.api_url = "http://test/api"
        mock_api.get_metadataxml.return_value = b"<unknown/>"
        mock_api.session = MagicMock()
        mock_gn_api.return_value = mock_api

        service = MetadataService(gn_api_url="http://test/api", datadir_path="/test")
        service.read_schema_from_gn("uuid-999").update_revision_date(
            datetime.now(timezone.utc)
        ).upload_to_gn()

        mock_api.upload_metadata.assert_not_called()


class TestUpdateOnlineResourcesFromLayerUrlsEndToEnd:
    """Test the read_schema_from_gn().add_online_resources_from_layer_urls_19115_3().upload_to_gn() chain."""

    @patch("src.services.metadata_service.GnApi")
    def test_fetch_update_save_19115_3(self, mock_gn_api: MagicMock) -> None:
        mock_api = MagicMock()
        mock_api.api_url = "http://test/api"
        mock_api.get_metadataxml.return_value = SAMPLE_19115_3_EMPTY_TRANSFER_OPTIONS
        mock_gn_api.return_value = mock_api

        service = MetadataService(gn_api_url="http://test/api", datadir_path="/test")
        service.read_schema_from_gn("uuid-123").add_online_resources_from_layer_urls_19115_3(
            LAYER_URLS
        ).upload_to_gn()

        mock_api.get_metadataxml.assert_called_once_with("uuid-123")
        mock_api.upload_metadata.assert_called_once()

        saved_xml = mock_api.upload_metadata.call_args[0][0]
        root = etree.fromstring(saved_xml)
        by_protocol = _resource_by_protocol(root)
        assert set(by_protocol) == {"OGC API Features", "OGC:WMS", "OGC:WFS"}
        assert (
            by_protocol["OGC API Features"].xpath(
                "cit:linkage/gco:CharacterString/text()", namespaces=NS_19115_3
            )[0]
            == LAYER_URLS["ogcfeatures"]
        )
        assert (
            by_protocol["OGC:WMS"].xpath(
                "cit:linkage/gco:CharacterString/text()", namespaces=NS_19115_3
            )[0]
            == LAYER_URLS["wms"]["base"]
        )
        assert (
            by_protocol["OGC:WFS"].xpath(
                "cit:linkage/gco:CharacterString/text()", namespaces=NS_19115_3
            )[0]
            == LAYER_URLS["wfs"]["base"]
        )

    @patch("src.services.metadata_service.GnApi")
    def test_does_not_touch_existing_resources(self, mock_gn_api: MagicMock) -> None:
        mock_api = MagicMock()
        mock_api.api_url = "http://test/api"
        mock_api.get_metadataxml.return_value = SAMPLE_19115_3_WITH_ONLINE_RESOURCES
        mock_gn_api.return_value = mock_api

        service = MetadataService(gn_api_url="http://test/api", datadir_path="/test")
        service.read_schema_from_gn("uuid-123").add_online_resources_from_layer_urls_19115_3(
            LAYER_URLS
        ).upload_to_gn()

        mock_api.upload_metadata.assert_not_called()

    @patch("src.services.metadata_service.GnApi")
    def test_unsupported_schema_skips(self, mock_gn_api: MagicMock) -> None:
        mock_api = MagicMock()
        mock_api.api_url = "http://test/api"
        mock_api.get_metadataxml.return_value = b"<unknown/>"
        mock_gn_api.return_value = mock_api

        service = MetadataService(gn_api_url="http://test/api", datadir_path="/test")
        service.read_schema_from_gn("uuid-999").add_online_resources_from_layer_urls_19115_3(
            LAYER_URLS
        ).upload_to_gn()

        mock_api.upload_metadata.assert_not_called()

    @patch("src.services.metadata_service.GnApi")
    def test_19139_schema_skips(self, mock_gn_api: MagicMock) -> None:
        mock_api = MagicMock()
        mock_api.api_url = "http://test/api"
        mock_api.get_metadataxml.return_value = SAMPLE_19139_NO_REVISION
        mock_gn_api.return_value = mock_api

        service = MetadataService(gn_api_url="http://test/api", datadir_path="/test")
        service.read_schema_from_gn("uuid-999").add_online_resources_from_layer_urls_19115_3(
            LAYER_URLS
        ).upload_to_gn()

        mock_api.upload_metadata.assert_not_called()


class TestGenerateMetadataCreationDate:
    """Verify creation date is set correctly and no revision date is present."""

    @patch("src.services.metadata_service.GnApi")
    def test_creation_date_in_generated_metadata(self, _mock_gn_api: MagicMock) -> None:
        datadir = Path(__file__).resolve().parents[4] / "docker" / "datadir"

        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path=str(datadir),
        )

        link = IntegrityLink(
            id=uuid4(),
            integrity_title="Test",
            integrity_owner="user",
            integrity_organization="Org",
            staging_table_name="stg",
            created_at=datetime(2025, 3, 20, 10, 30, 0, tzinfo=timezone.utc),
            last_retrieval_timestamp=datetime(2025, 3, 20, 11, 0, 0, tzinfo=timezone.utc),
            source_import_type=ImportType.URL,
        )

        xml_str = service.generate_metadata(link)
        root = etree.fromstring(xml_str.encode())

        # mdb:dateInfo creation should have the real date
        creation_nodes = root.xpath(
            "mdb:dateInfo/cit:CI_Date[cit:dateType/cit:CI_DateTypeCode"
            "/@codeListValue='creation']/cit:date/gco:DateTime",
            namespaces=NS_19115_3,
        )
        assert len(creation_nodes) == 1
        assert creation_nodes[0].text == "2025-03-20T10:30:00Z"

        # No revision mdb:dateInfo should exist
        revision_nodes = root.xpath(
            "mdb:dateInfo/cit:CI_Date[cit:dateType/cit:CI_DateTypeCode/@codeListValue='revision']",
            namespaces=NS_19115_3,
        )
        assert len(revision_nodes) == 0


class TestGenerateMetadataOrganizationName:
    """Verify organization long name propagates to organizationName in contacts."""

    @pytest.fixture
    def datadir(self) -> Path:
        return Path(__file__).resolve().parents[4] / "docker" / "datadir"

    @pytest.fixture
    def link(self) -> IntegrityLink:
        return IntegrityLink(
            id=uuid4(),
            integrity_title="Test",
            integrity_owner="user",
            integrity_organization="shortorg",
            staging_table_name="stg",
            created_at=datetime.now(timezone.utc),
            last_retrieval_timestamp=datetime.now(timezone.utc),
            source_import_type=ImportType.URL,
        )

    def _online_resource_names_in_xml(self, xml_str: str) -> list[str]:
        root = etree.fromstring(xml_str.encode())
        nodes = root.xpath(
            "//cit:CI_Individual/cit:contactInfo/cit:CI_Contact"
            "/cit:onlineResource/cit:CI_OnlineResource/cit:name/gco:CharacterString",
            namespaces=NS_19115_3,
        )
        return [n.text for n in nodes if n.text]

    @patch("src.services.metadata_service.GnApi")
    def test_long_name_used_when_provided(
        self, _mock_gn_api: MagicMock, datadir: Path, link: IntegrityLink
    ) -> None:
        service = MetadataService(gn_api_url="http://test/api", datadir_path=str(datadir))
        xml_str = service.generate_metadata(link, organization_name="Long Org Name SA")
        org_names = self._online_resource_names_in_xml(xml_str)
        assert len(org_names) > 0
        assert all(name == "Long Org Name SA" for name in org_names)

    @patch("src.services.metadata_service.GnApi")
    def test_short_name_fallback_when_no_long_name(
        self, _mock_gn_api: MagicMock, datadir: Path, link: IntegrityLink
    ) -> None:
        service = MetadataService(gn_api_url="http://test/api", datadir_path=str(datadir))
        xml_str = service.generate_metadata(link)
        org_names = self._online_resource_names_in_xml(xml_str)
        assert len(org_names) > 0
        assert all(name == "shortorg" for name in org_names)


class TestGenerateMetadataContacts:
    """Template contacts must be preserved; user contact is appended after the last one."""

    @patch("src.services.metadata_service.GnApi")
    def test_user_contact_appended_preserves_template_contacts(
        self, _mock_gn_api: MagicMock
    ) -> None:
        datadir = Path(__file__).resolve().parents[4] / "docker" / "datadir"
        service = MetadataService(gn_api_url="http://test/api", datadir_path=str(datadir))
        link = IntegrityLink(
            id=uuid4(),
            integrity_title="Dataset",
            integrity_owner="ingester",
            integrity_organization="MyOrg",
            staging_table_name="stg",
            created_at=datetime.now(timezone.utc),
            last_retrieval_timestamp=datetime.now(timezone.utc),
            source_import_type=ImportType.URL,
        )

        xml_str = service.generate_metadata(link, user_email="ingester@example.com")
        root = etree.fromstring(xml_str.encode())

        ns = NS_19115_3
        # Template has one empty mdb:contact; after transform there must be two
        contacts = root.xpath("mdb:contact", namespaces=ns)
        assert len(contacts) == 2, "Template contact must be preserved and user contact appended"

        # Template has one empty mri:pointOfContact; after transform there must be two
        poc = root.xpath(
            "mdb:identificationInfo/mri:MD_DataIdentification/mri:pointOfContact",
            namespaces=ns,
        )
        assert len(poc) == 2, "Template pointOfContact must be preserved and user contact appended"

        # The appended contact must carry the user's email
        emails = root.xpath(
            "mdb:contact/cit:CI_Responsibility/cit:party/cit:CI_Individual"
            "/cit:contactInfo/cit:CI_Contact/cit:address/cit:CI_Address"
            "/cit:electronicMailAddress/gco:CharacterString",
            namespaces=ns,
        )
        assert any(e.text == "ingester@example.com" for e in emails)


class TestGenerateMetadataKeywords:
    """Template keywords must be preserved unchanged; no dataset-title keyword injected."""

    @patch("src.services.metadata_service.GnApi")
    def test_template_keywords_preserved_unchanged(self, _mock_gn_api: MagicMock) -> None:
        datadir = Path(__file__).resolve().parents[4] / "docker" / "datadir"
        service = MetadataService(gn_api_url="http://test/api", datadir_path=str(datadir))
        link = IntegrityLink(
            id=uuid4(),
            integrity_title="My Dataset",
            integrity_owner="user",
            integrity_organization="Org",
            staging_table_name="stg",
            created_at=datetime.now(timezone.utc),
            last_retrieval_timestamp=datetime.now(timezone.utc),
            source_import_type=ImportType.URL,
        )

        xml_str = service.generate_metadata(link)
        root = etree.fromstring(xml_str.encode())

        all_keywords = root.xpath(
            "//mri:MD_DataIdentification/mri:descriptiveKeywords"
            "/mri:MD_Keywords/mri:keyword/gco:CharacterString",
            namespaces=NS_19115_3,
        )
        texts = [k.text for k in all_keywords]
        assert "Template" in texts, "Template keyword must not be removed"
        assert "My Dataset" not in texts, "Dataset title must not be injected as a keyword"


class TestGenerateWithTemplateFromUserGroups:
    """Test _get_template_uuid() with mocked GeoNetwork calls."""

    def mock_gn_search_to_return_19_6(
        self, mock_gn_api: MagicMock, rework_response: Callable[[dict[Any, Any]], dict[Any, Any]]
    ) -> tuple[MetadataService, MagicMock]:
        mock_api = MagicMock()
        mock_api.search.return_value = rework_response(copy.deepcopy(SEARCH_FOR_TEMPLATE_RESPONSE))
        mock_api.session = MagicMock()
        mock_gn_api.return_value = mock_api
        datadir = Path(__file__).resolve().parents[4] / "docker" / "datadir"
        return MetadataService(gn_api_url="http://test/api", datadir_path=str(datadir)), mock_api

    @patch("src.services.metadata_service.GnApi")
    def test_template_uuid_retrieved_from_groups(self, mock_gn_api: MagicMock) -> None:
        service, mock_api = self.mock_gn_search_to_return_19_6(mock_gn_api, lambda data: data)

        uuids = service.get_templates_uuid([3, 6, 19])

        assert uuids == {
            "19": ["ec39075b-f252-45f2-9760-cf067944555e"],
            "6": [
                "4a147cdd-b7f7-43e9-a6f6-750293287c84",
                "5c46a628-e187-4569-ba8b-834c2817d6e2",
            ],
        }
        assert (
            mock_api.search.call_args[0][0]["query"]["bool"]["must"][0]["query_string"]["query"]
            == '(isTemplate:"y") AND (groupOwner:"3" OR groupOwner:"6" OR groupOwner:"19") AND (documentStandard:"iso19115-3.2018")'
        )

        uuids = service.get_templates_uuid([7, 11])

        assert (
            mock_api.search.call_args[0][0]["query"]["bool"]["must"][0]["query_string"]["query"]
            == '(isTemplate:"y") AND (groupOwner:"7" OR groupOwner:"11") AND (documentStandard:"iso19115-3.2018")'
        )

        uuids = service.get_templates_uuid([22])

        assert (
            mock_api.search.call_args[0][0]["query"]["bool"]["must"][0]["query_string"]["query"]
            == '(isTemplate:"y") AND (groupOwner:"22") AND (documentStandard:"iso19115-3.2018")'
        )

    @patch("src.services.metadata_service.GnApi")
    def test_choose_group_and_template(self, mock_gn_api: MagicMock) -> None:
        def identity(data: Any) -> Any:
            return data

        service = self.mock_gn_search_to_return_19_6(mock_gn_api, identity)[0]

        group, template = service.choose_group_and_template([3, 6, 19])

        assert group == 6
        assert template == "4a147cdd-b7f7-43e9-a6f6-750293287c84"

    @patch("src.services.metadata_service.GnApi")
    def test_choose_group_and_template_2(self, mock_gn_api: MagicMock) -> None:
        def remove_last_two_hits(data: Any) -> Any:
            data["hits"]["hits"] = data["hits"]["hits"][:-2]
            return data

        service = self.mock_gn_search_to_return_19_6(mock_gn_api, remove_last_two_hits)[0]

        group, template = service.choose_group_and_template([3, 19])

        assert group == 19
        assert template == "ec39075b-f252-45f2-9760-cf067944555e"

    @patch("src.services.metadata_service.GnApi")
    def test_choose_group_and_template_3(self, mock_gn_api: MagicMock) -> None:
        def empty_hits(data: Any) -> Any:
            data["hits"]["hits"] = []
            return data

        service = self.mock_gn_search_to_return_19_6(mock_gn_api, empty_hits)[0]

        group, template = service.choose_group_and_template([3])

        assert group == 3
        assert template is None

        group, template = service.choose_group_and_template([11, 3])

        assert group == 3
        assert template is None

    @patch("src.services.metadata_service.GnApi")
    def test_generate_with_template_from_gn(self, mock_gn_api: MagicMock) -> None:
        def identity(data: Any) -> Any:
            return data

        service, mock_api = self.mock_gn_search_to_return_19_6(mock_gn_api, identity)

        def side_effect_func(value: str):
            mock = MagicMock()
            mock.json.return_value = (
                LIST_USERS_JOHN_IS_REVIEWER if value.endswith("users") else USER_DETAIL_GROUPS_19_55
            )
            return mock

        mock_api.session.get = MagicMock(side_effect=side_effect_func)

        with open("tests/services/gn_resp/template_bytes.xml", "rb") as data_file:
            mock_api.get_metadataxml.return_value = data_file.read()

        link = IntegrityLink(
            id=uuid4(),
            integrity_title="My Dataset",
            integrity_owner="John",
            integrity_organization="Org",
            staging_table_name="stg",
            created_at=datetime.now(timezone.utc),
            last_retrieval_timestamp=datetime.now(timezone.utc),
            source_import_type=ImportType.URL,
        )

        service.org_based_sync = False
        xml_str = service.generate_metadata(link)

        root = etree.fromstring(xml_str.encode())
        locale = root.xpath("//lan:PT_Locale", namespaces=NS_19115_3)
        assert locale[0].attrib["id"] == "DE"

    @patch("src.services.metadata_service.GnApi")
    def test_generate_with_default_template_1(self, mock_gn_api: MagicMock) -> None:
        def identity(data: Any) -> Any:
            return data

        service = self.mock_gn_search_to_return_19_6(mock_gn_api, identity)[0]

        link = IntegrityLink(
            id=uuid4(),
            integrity_title="My Dataset",
            integrity_owner="unknown",
            integrity_organization="Org",
            staging_table_name="stg",
            created_at=datetime.now(timezone.utc),
            last_retrieval_timestamp=datetime.now(timezone.utc),
            source_import_type=ImportType.URL,
        )

        service.org_based_sync = False
        xml_str = service.generate_metadata(link)

        root = etree.fromstring(xml_str.encode())
        locale = root.xpath("//lan:PT_Locale", namespaces=NS_19115_3)
        assert locale[0].attrib["id"] == "FR"

    @patch("src.services.metadata_service.GnApi")
    def test_generate_with_default_template_2(self, mock_gn_api: MagicMock) -> None:
        def empty_hits(data: Any) -> Any:
            data["hits"]["hits"] = []
            return data

        service, mock_api = self.mock_gn_search_to_return_19_6(mock_gn_api, empty_hits)

        def side_effect_func(value: str):
            mock = MagicMock()
            mock.json.return_value = (
                LIST_USERS_JOHN_IS_REVIEWER if value.endswith("users") else USER_DETAIL_GROUPS_19_55
            )
            return mock

        mock_api.session.get = MagicMock(side_effect=side_effect_func)

        with open("tests/services/gn_resp/template_bytes.xml", "rb") as data_file:
            mock_api.get_metadataxml.return_value = data_file.read()

        link = IntegrityLink(
            id=uuid4(),
            integrity_title="My Dataset",
            integrity_owner="John",
            integrity_organization="Org",
            staging_table_name="stg",
            created_at=datetime.now(timezone.utc),
            last_retrieval_timestamp=datetime.now(timezone.utc),
            source_import_type=ImportType.URL,
        )

        service.org_based_sync = False
        xml_str = service.generate_metadata(link)

        root = etree.fromstring(xml_str.encode())
        locale = root.xpath("//lan:PT_Locale", namespaces=NS_19115_3)
        assert locale[0].attrib["id"] == "FR"


class TestResolveGroupFromLink:
    @patch("src.services.metadata_service.GnApi")
    def test_resolve_group_org_based_sync(self, mock_gn_api: MagicMock) -> None:
        mock_api = MagicMock()

        def side_effect_func(value: str):
            mock = MagicMock()
            mock.json.return_value = (
                LIST_USERS_JOHN_IS_REVIEWER if value.endswith("users") else LIST_GROUPS_ZUG
            )
            return mock

        mock_api.session.get = MagicMock(side_effect=side_effect_func)
        mock_api.search.return_value = {"hits": {"hits": []}}
        mock_gn_api.return_value = mock_api
        datadir = Path(__file__).resolve().parents[4] / "docker" / "datadir"
        service = MetadataService(gn_api_url="http://test/api", datadir_path=str(datadir))

        link = IntegrityLink(
            integrity_owner="John",
            integrity_organization="Zug",
            source_import_type=ImportType.URL,
        )
        user_id, profile = service.resolve_user_id(link)
        group_id = service.resolve_group_id(link, user_id, profile)

        assert group_id == [5]

    @patch("src.services.metadata_service.GnApi")
    def test_resolve_group_user_based_sync(self, mock_gn_api: MagicMock) -> None:
        mock_api = MagicMock()

        def side_effect_func(value: str):
            mock = MagicMock()
            mock.json.return_value = (
                LIST_USERS_JOHN_IS_REVIEWER if value.endswith("users") else USER_DETAIL_GROUPS_19_55
            )
            return mock

        mock_api.session.get = MagicMock(side_effect=side_effect_func)
        mock_api.search = MagicMock()
        mock_api.search.return_value = {"hits": {"hits": []}}
        mock_gn_api.return_value = mock_api
        datadir = Path(__file__).resolve().parents[4] / "docker" / "datadir"
        service = MetadataService(gn_api_url="http://test/api", datadir_path=str(datadir))

        service.org_based_sync = False
        link = IntegrityLink(
            integrity_owner="John",
            integrity_organization="Zug",
            source_import_type=ImportType.URL,
        )
        user_id, profile = service.resolve_user_id(link)
        group_id = service.resolve_group_id(link, user_id, profile)

        assert profile == "Reviewer"
        assert group_id == [19, 55]

    @patch("src.services.metadata_service.GnApi")
    def test_resolve_group_user_based_sync_with_admin(self, mock_gn_api: MagicMock) -> None:
        mock_api = MagicMock()

        def side_effect_func(value: str):
            mock = MagicMock()
            mock.json.return_value = (
                LIST_USERS_JOHN_IS_ADMIN if value.endswith("users") else LIST_GROUPS_FRIBOURG
            )
            return mock

        mock_api.session.get = MagicMock(side_effect=side_effect_func)
        mock_api.search = MagicMock()
        mock_api.search.return_value = {"hits": {"hits": []}}
        mock_gn_api.return_value = mock_api
        datadir = Path(__file__).resolve().parents[4] / "docker" / "datadir"
        service = MetadataService(
            gn_api_url="http://test/api",
            datadir_path=str(datadir),
            metadata_admin_default_group_name="Fribourg",
        )

        service.org_based_sync = False
        link = IntegrityLink(
            integrity_owner="John",
            integrity_organization="Zug",
            source_import_type=ImportType.URL,
        )
        user_id, profile = service.resolve_user_id(link)
        group_id = service.resolve_group_id(link, user_id, profile)

        assert profile == "Administrator"
        assert group_id == [3]


class TestUploadToGn:
    """upload_to_gn() overwrites an existing record within its current group owner."""

    @staticmethod
    def _service(mock_gn_api: MagicMock) -> tuple[MetadataService, MagicMock]:
        mock_api = mock_gn_api.return_value
        mock_api.api_url = "http://gn/srv/api"
        mock_api.session.get.return_value.json.return_value = {"groupOwner": "7"}
        return MetadataService(gn_api_url="http://gn/srv/api", datadir_path="/datadir"), mock_api

    @patch("src.services.metadata_service.GnApi")
    def test_uploads_to_record_group_owner(self, mock_gn_api: MagicMock) -> None:
        service, mock_api = self._service(mock_gn_api)

        service.read_schema_from_xml(
            SAMPLE_19115_3_NO_REVISION, "uuid-1"
        ).force_updated().upload_to_gn()

        mock_api.session.get.assert_called_once_with("http://gn/srv/api/records/uuid-1/sharing")
        assert mock_api.upload_metadata.call_args.kwargs["groupid"] == "7"
        assert mock_api.upload_metadata.call_args.kwargs["uuidprocessing"] == "OVERWRITE"

    @patch("src.services.metadata_service.GnApi")
    def test_refuses_upload_without_record_uuid(self, mock_gn_api: MagicMock) -> None:
        service, mock_api = self._service(mock_gn_api)

        with pytest.raises(ValueError):
            service.read_schema_from_xml(SAMPLE_19115_3_NO_REVISION).force_updated().upload_to_gn()
        mock_api.upload_metadata.assert_not_called()

    @patch("src.services.metadata_service.GnApi")
    def test_does_not_create_missing_record(self, mock_gn_api: MagicMock) -> None:
        service, mock_api = self._service(mock_gn_api)
        mock_api.session.get.return_value.raise_for_status.side_effect = requests.HTTPError("404")

        with pytest.raises(requests.HTTPError):
            service.read_schema_from_xml(
                SAMPLE_19115_3_NO_REVISION, "uuid-1"
            ).force_updated().upload_to_gn()
        mock_api.upload_metadata.assert_not_called()

    @patch("src.services.metadata_service.GnApi")
    def test_upload_error_carries_geonetwork_answer(self, mock_gn_api: MagicMock) -> None:
        service, mock_api = self._service(mock_gn_api)
        response = MagicMock(text="Group with id 7 not found")
        mock_api.upload_metadata.side_effect = GnException(
            404, GnDetail("HTTP error"), MagicMock(), response
        )

        with pytest.raises(RuntimeError, match="Group with id 7 not found"):
            service.read_schema_from_xml(
                SAMPLE_19115_3_NO_REVISION, "uuid-1"
            ).force_updated().upload_to_gn()


class TestRecordExists:
    @pytest.mark.parametrize(("status_code", "expected"), [(200, True), (404, False)])
    @patch("src.services.metadata_service.GnApi")
    def test_record_exists(self, mock_gn_api: MagicMock, status_code: int, expected: bool) -> None:
        mock_gn_api.return_value.api_url = "http://gn/srv/api"
        mock_gn_api.return_value.session.get.return_value.status_code = status_code
        service = MetadataService(gn_api_url="http://gn/srv/api", datadir_path="/datadir")

        assert service.record_exists("uuid-1") is expected
        mock_gn_api.return_value.session.get.assert_called_once_with(
            "http://gn/srv/api/records/uuid-1"
        )

    @patch("src.services.metadata_service.GnApi")
    def test_record_exists_raises_on_other_errors(self, mock_gn_api: MagicMock) -> None:
        response = mock_gn_api.return_value.session.get.return_value
        response.status_code = 500
        response.raise_for_status.side_effect = RuntimeError("500")
        service = MetadataService(gn_api_url="http://gn/srv/api", datadir_path="/datadir")

        with pytest.raises(RuntimeError):
            service.record_exists("uuid-1")


class TestSetReferenceDatasetFlag:
    @patch("src.services.metadata_service.GnApi")
    def test_sets_flag_true(self, mock_gn_api: MagicMock) -> None:
        session = mock_gn_api.return_value.session
        mock_gn_api.return_value.api_url = "http://gn/srv/api"
        session.get.return_value.json.return_value = [
            {"id": 1, "name": "other"},
            {"id": 7, "name": "geonetwork-ui:IS_REFERENCE_DATASET"},
        ]
        service = MetadataService(gn_api_url="http://gn/srv/api", datadir_path="/datadir")

        service.set_reference_dataset_flag("uuid-1", True)

        session.get.assert_called_once_with("http://gn/srv/api/tags")
        session.put.assert_called_once_with(
            "http://gn/srv/api/records/uuid-1/tags", params={"id": 7}
        )
        session.delete.assert_not_called()

    @patch("src.services.metadata_service.GnApi")
    def test_sets_flag_false(self, mock_gn_api: MagicMock) -> None:
        session = mock_gn_api.return_value.session
        mock_gn_api.return_value.api_url = "http://gn/srv/api"
        session.get.return_value.json.return_value = [
            {"id": 1, "name": "other"},
            {"id": 7, "name": "geonetwork-ui:IS_REFERENCE_DATASET"},
        ]
        service = MetadataService(gn_api_url="http://gn/srv/api", datadir_path="/datadir")

        service.set_reference_dataset_flag("uuid-1", False)

        session.get.assert_called_once_with("http://gn/srv/api/tags")
        session.put.assert_not_called()
        session.delete.assert_called_once_with(
            "http://gn/srv/api/records/uuid-1/tags", params={"id": 7}
        )

    @patch("src.services.metadata_service.GnApi")
    def test_raises_when_category_missing(self, mock_gn_api: MagicMock) -> None:
        session = mock_gn_api.return_value.session
        mock_gn_api.return_value.api_url = "http://gn/srv/api"
        session.get.return_value.json.return_value = [{"id": 1, "name": "other"}]
        service = MetadataService(gn_api_url="http://gn/srv/api", datadir_path="/datadir")

        with pytest.raises(
            ValueError, match="GeoNetwork category 'geonetwork-ui:IS_REFERENCE_DATASET' not found"
        ):
            service.set_reference_dataset_flag("uuid-1", True)
        session.put.assert_not_called()
