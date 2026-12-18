"""Tests for integrity_link API routes (single link endpoints)."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from src.api.routes.ingestion.integrity_link import (
    _sync_title_geoserver,  # type: ignore[reportPrivateUsage]
    delete_integrity_link_rule,
    delete_integrity_link_schedule,
    get_integrity_link,
    toggle_publish_gn_integrity_link,
    toggle_publish_gs_integrity_link,
    update_is_reference,
    update_metadata_gn,
    update_schedule,
    upsert_integrity_link_rule,
)
from src.core.security import EffectiveAccess
from src.models.data_import import ImportType, UpdateMetadataGnRequest
from src.models.integrity_link import IntegrityLink
from src.models.integrity_link_rule import (
    GROUP_OR_ROLE_EVERYONE,
    IntegrityLinkRule,
    RuleType,
    RuleValue,
    UpsertRuleRequest,
)
from src.models.recurrence import RecurrencePreset
from src.services.console_service import ConsoleServiceError
from src.services.georchestra import GeorchestraContext
from src.services.geoserver import ACL_ROLE_EVERYONE, GeoServerAclError
from src.services.metadata_service import MetadataService
from tests.services.metadata_service_internals.samples import (
    SAMPLE_19115_3_WITH_ONLINE_RESOURCES,
)


def _geo_ctx() -> GeorchestraContext:
    return GeorchestraContext(
        username="testuser",
        roles=set(),
        email="",
        firstname="",
        lastname="",
        organization="",
    )


def _gn_admin_ctx() -> GeorchestraContext:
    """Geonetwork Admin"""
    return GeorchestraContext(
        username="superuser1",
        roles={"GN_ADMIN", "IMPORT"},
        email="",
        firstname="",
        lastname="",
        organization="other_org",
    )


def _rule_type_filter(exec_call: Any) -> RuleType:
    """Rule type bound in the WHERE clause of the statement passed to session.exec."""
    statement = exec_call.args[0]
    return statement.compile().params["rule_type_1"]


class TestUpsertIntegrityLinkRule:
    """Test the upsert_integrity_link_rule endpoint."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def integrity_link_id(self) -> str:
        return str(uuid4())

    def test_create_new_rule(self, mock_session: MagicMock, integrity_link_id: str) -> None:
        # IntegrityLink exists
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
        )

        # First exec call: compute_effective_access → "OWNER"
        # Second exec call: look up existing rule → None (no rule exists)
        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        mock_session.exec.side_effect = [access_mock, no_rule_mock]

        body = UpsertRuleRequest(
            group_or_role="GROUP_1",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        upsert_integrity_link_rule(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            metadata_service=MagicMock(),
            geoserver_service=MagicMock(),
            body=body,
            console_service=MagicMock(),
        )

        mock_session.add.assert_called_once()
        mock_session.commit.assert_called_once()
        mock_session.refresh.assert_called_once()
        added_rule = mock_session.add.call_args[0][0]
        assert added_rule.integrity_link_id == UUID(integrity_link_id)
        assert added_rule.group_or_role == "GROUP_1"
        assert added_rule.rule_type == RuleType.DATA
        assert added_rule.rule_value == RuleValue.READ

    def test_update_existing_rule(self, mock_session: MagicMock, integrity_link_id: str) -> None:
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
        )

        existing_rule = IntegrityLinkRule(
            id=42,
            integrity_link_id=UUID(integrity_link_id),
            group_or_role="GROUP_1",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )
        # First exec call: compute_effective_access → "OWNER"
        # Second exec call: look up existing rule → existing_rule
        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        rule_mock = MagicMock()
        rule_mock.first.return_value = existing_rule
        mock_session.exec.side_effect = [access_mock, rule_mock]

        body = UpsertRuleRequest(
            group_or_role="GROUP_1",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.WRITE,
        )

        result = upsert_integrity_link_rule(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            metadata_service=MagicMock(),
            geoserver_service=MagicMock(),
            body=body,
            console_service=MagicMock(),
        )

        assert result.rule_value == RuleValue.WRITE
        mock_session.commit.assert_called_once()
        mock_session.refresh.assert_called_once_with(existing_rule)

    def test_integrity_link_not_found(self, mock_session: MagicMock) -> None:
        mock_session.get.return_value = None

        body = UpsertRuleRequest(
            group_or_role="GROUP_1",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        with pytest.raises(HTTPException) as exc_info:
            upsert_integrity_link_rule(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                integrity_link_id=str(uuid4()),
                group_ids=[],
                metadata_service=MagicMock(),
                geoserver_service=MagicMock(),
                body=body,
                console_service=MagicMock(),
            )

        assert exc_info.value.status_code == 404
        assert exc_info.value.detail == "IntegrityLink not found"

    def test_gs_sync_error_rolls_back_and_returns_500(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """If GeoServer sync fails, the DB transaction is rolled back and HTTP 500 is returned."""
        mock_console = MagicMock()
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            final_table_name="final_test",
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        data_rules_mock = MagicMock()
        # Non-EVERYONE rule triggers UUID resolution → Console call → ConsoleServiceError
        data_rules_mock.all.return_value = [
            IntegrityLinkRule(
                integrity_link_id=UUID(integrity_link_id),
                group_or_role="role-uuid-1",
                rule_type=RuleType.DATA,
                rule_value=RuleValue.READ,
            )
        ]
        mock_session.exec.side_effect = [access_mock, no_rule_mock, data_rules_mock]

        body = UpsertRuleRequest(
            group_or_role="role-uuid-1",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        mock_console.get_all_roles.side_effect = ConsoleServiceError("console unreachable")

        with pytest.raises(HTTPException) as exc_info:
            upsert_integrity_link_rule(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                metadata_service=MagicMock(),
                geoserver_service=MagicMock(),
                body=body,
                console_service=mock_console,
            )

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "i18nerror.sync.geoserver"
        mock_session.rollback.assert_called_once()
        mock_session.commit.assert_not_called()


class TestDeleteIntegrityLinkRule:
    """Test the delete_integrity_link_rule endpoint."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def integrity_link_id(self) -> str:
        return str(uuid4())

    def test_delete_existing_rule(self, mock_session: MagicMock, integrity_link_id: str) -> None:
        mock_session.get.side_effect = [
            IntegrityLink(
                id=UUID(integrity_link_id),
                integrity_owner="testuser",
                integrity_organization="testorg",
                source_import_type=ImportType.URL,
                staging_table_name="staging_test",
            ),  # first call: integrity_link
            IntegrityLinkRule(
                id=7,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role="GROUP_1",
                rule_type=RuleType.DATA,
                rule_value=RuleValue.READ,
            ),  # second call: rule
        ]
        mock_session.exec.return_value.first.return_value = "OWNER"

        response = delete_integrity_link_rule(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            metadata_service=MagicMock(),
            geoserver_service=MagicMock(),
            rule_id=7,
            console_service=MagicMock(),
        )

        assert response.status_code == 204
        mock_session.delete.assert_called_once()
        mock_session.commit.assert_called_once()

    def test_integrity_link_not_found(self, mock_session: MagicMock) -> None:
        mock_session.get.return_value = None

        with pytest.raises(HTTPException) as exc_info:
            delete_integrity_link_rule(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                integrity_link_id=str(uuid4()),
                group_ids=[],
                metadata_service=MagicMock(),
                geoserver_service=MagicMock(),
                rule_id=1,
                console_service=MagicMock(),
            )

        assert exc_info.value.status_code == 404
        assert exc_info.value.detail == "IntegrityLink not found"

    def test_rule_not_found(self, mock_session: MagicMock, integrity_link_id: str) -> None:
        mock_session.get.side_effect = [
            IntegrityLink(
                id=UUID(integrity_link_id),
                integrity_owner="testuser",
                integrity_organization="testorg",
                source_import_type=ImportType.URL,
                staging_table_name="staging_test",
            ),  # integrity_link exists
            None,  # rule not found
        ]
        mock_session.exec.return_value.first.return_value = "OWNER"

        with pytest.raises(HTTPException) as exc_info:
            delete_integrity_link_rule(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                metadata_service=MagicMock(),
                geoserver_service=MagicMock(),
                rule_id=999,
                console_service=MagicMock(),
            )

        assert exc_info.value.status_code == 404
        assert exc_info.value.detail == "Rule not found"

    def test_rule_belongs_to_different_integrity_link(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        other_link_id = uuid4()
        mock_session.get.side_effect = [
            IntegrityLink(
                id=UUID(integrity_link_id),
                integrity_owner="testuser",
                integrity_organization="testorg",
                source_import_type=ImportType.URL,
                staging_table_name="staging_test",
            ),  # integrity_link exists
            IntegrityLinkRule(
                id=7,
                integrity_link_id=other_link_id,  # belongs to a different link
                group_or_role="GROUP_1",
                rule_type=RuleType.DATA,
                rule_value=RuleValue.READ,
            ),
        ]
        mock_session.exec.return_value.first.return_value = "OWNER"

        with pytest.raises(HTTPException) as exc_info:
            delete_integrity_link_rule(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                metadata_service=MagicMock(),
                geoserver_service=MagicMock(),
                rule_id=7,
                console_service=MagicMock(),
            )

        assert exc_info.value.status_code == 404
        assert exc_info.value.detail == "Rule not found"

    def test_gs_sync_error_rolls_back_and_returns_500(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """If GeoServer sync fails during delete, the DB transaction is rolled back."""
        mock_console = MagicMock()
        link = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            final_table_name="final_test",
        )
        data_rule = IntegrityLinkRule(
            id=7,
            integrity_link_id=UUID(integrity_link_id),
            group_or_role="role-uuid-1",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )
        mock_session.get.side_effect = [link, data_rule]

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        data_rules_mock = MagicMock()
        # A remaining non-EVERYONE rule triggers UUID resolution → ConsoleServiceError
        data_rules_mock.all.return_value = [
            IntegrityLinkRule(
                integrity_link_id=UUID(integrity_link_id),
                group_or_role="role-uuid-2",
                rule_type=RuleType.DATA,
                rule_value=RuleValue.READ,
            )
        ]
        mock_session.exec.side_effect = [access_mock, data_rules_mock]

        mock_console.get_all_roles.side_effect = ConsoleServiceError("console unreachable")

        with pytest.raises(HTTPException) as exc_info:
            delete_integrity_link_rule(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                metadata_service=MagicMock(),
                geoserver_service=MagicMock(),
                rule_id=7,
                console_service=mock_console,
            )

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "i18nerror.sync.geoserver"
        mock_session.rollback.assert_called_once()
        mock_session.commit.assert_not_called()


class TestSyncAfterUpsertRule:
    """Test that GeoNetwork sharing is synced after rule mutations."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def integrity_link_id(self) -> str:
        return str(uuid4())

    def _mock_settings(self, gn_sync_mode: str = "ORG") -> MagicMock:
        mock_settings = MagicMock()
        mock_settings.GN_SYNC_MODE = gn_sync_mode
        return mock_settings

    def test_sync_called_when_metadata_id_set(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """sync_record_sharing is called after upsert when integrity_link has metadata_id.

        Uses mixed-case group_or_role vs lowercase GroupItem.id to verify case-insensitive lookup.
        """
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            metadata_id="meta-uuid",
            gn_is_published=True,
        )

        # Three exec calls: access check, rule lookup, rules for sync
        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        rules_mock = MagicMock()
        rules_mock.all.return_value = [
            IntegrityLinkRule(
                id=1,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role="Org-Uuid-1",  # mixed case — must still resolve
                rule_type=RuleType.METADATA,
                rule_value=RuleValue.READ,
            )
        ]
        mock_session.exec.side_effect = [access_mock, no_rule_mock, rules_mock]

        body = UpsertRuleRequest(
            group_or_role="Org-Uuid-1",
            rule_type=RuleType.METADATA,
            rule_value=RuleValue.READ,
        )

        mock_ms = MagicMock()

        with (
            patch(
                "src.api.routes.ingestion.integrity_link.get_settings",
                return_value=self._mock_settings("ORG"),
            ),
        ):
            mock_console = MagicMock()
            mock_console.get_all_organizations.return_value = [
                {"id": "org-uuid-1", "shortName": "C2C"}  # lowercase id
            ]

            upsert_integrity_link_rule(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                metadata_service=mock_ms,
                geoserver_service=MagicMock(),
                body=body,
                console_service=mock_console,
            )

        mock_ms.sync_record_sharing.assert_called_once_with("meta-uuid", [("C2C", RuleValue.READ)])
        mock_ms.toggle_publish_metadata_record.assert_called_once_with("meta-uuid", True)

    def test_sync_called_in_role_mode(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """sync_record_sharing resolves group_or_role against roles in ROLE mode."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            metadata_id="meta-uuid",
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        rules_mock = MagicMock()
        rules_mock.all.return_value = [
            IntegrityLinkRule(
                id=1,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role="role-uuid-1",
                rule_type=RuleType.METADATA,
                rule_value=RuleValue.WRITE,
            )
        ]
        mock_session.exec.side_effect = [access_mock, no_rule_mock, rules_mock]

        body = UpsertRuleRequest(
            group_or_role="role-uuid-1",
            rule_type=RuleType.METADATA,
            rule_value=RuleValue.WRITE,
        )

        mock_ms = MagicMock()

        with (
            patch(
                "src.api.routes.ingestion.integrity_link.get_settings",
                return_value=self._mock_settings("ROLE"),
            ),
        ):
            mock_console = MagicMock()
            mock_console.get_all_roles.return_value = [{"id": "role-uuid-1", "name": "ROLE_ADMIN"}]

            upsert_integrity_link_rule(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                metadata_service=mock_ms,
                geoserver_service=MagicMock(),
                body=body,
                console_service=mock_console,
            )

        mock_console.get_all_roles.assert_called_once()
        mock_ms.sync_record_sharing.assert_called_once_with(
            "meta-uuid", [("ROLE_ADMIN", RuleValue.WRITE)]
        )
        mock_ms.toggle_publish_metadata_record.assert_not_called()

    def test_sync_not_called_when_no_metadata_id(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """sync_record_sharing is not called when metadata_id is None."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            metadata_id=None,
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        mock_session.exec.side_effect = [access_mock, no_rule_mock]

        body = UpsertRuleRequest(
            group_or_role="org-uuid-1",
            rule_type=RuleType.METADATA,
            rule_value=RuleValue.READ,
        )

        mock_ms = MagicMock()

        upsert_integrity_link_rule(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            metadata_service=mock_ms,
            geoserver_service=MagicMock(),
            body=body,
            console_service=MagicMock(),
        )

        mock_ms.sync_record_sharing.assert_not_called()

    def test_sync_queries_only_metadata_rules(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """The rules synced to GeoNetwork are filtered on METADATA type in SQL."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            metadata_id="meta-uuid",
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        rules_mock = MagicMock()
        rules_mock.all.return_value = []  # the DATA rule is filtered out by the query
        mock_session.exec.side_effect = [access_mock, no_rule_mock, rules_mock]

        body = UpsertRuleRequest(
            group_or_role="org-uuid-1",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        mock_ms = MagicMock()

        with (
            patch(
                "src.api.routes.ingestion.integrity_link.get_settings",
                return_value=self._mock_settings("ORG"),
            ),
        ):
            mock_console = MagicMock()
            mock_console.get_all_organizations.return_value = []

            upsert_integrity_link_rule(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                metadata_service=mock_ms,
                geoserver_service=MagicMock(),
                body=body,
                console_service=mock_console,
            )

        assert _rule_type_filter(mock_session.exec.call_args_list[2]) == RuleType.METADATA
        mock_ms.sync_record_sharing.assert_called_once_with("meta-uuid", [])

    def test_raises_500_when_console_cannot_resolve_org(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """Unresolvable org ID causes HTTPException(500, i18nerror.sync.geonetwork)."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            metadata_id="meta-uuid",
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        rules_mock = MagicMock()
        rules_mock.all.return_value = [
            IntegrityLinkRule(
                id=1,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role="org-uuid-unknown",
                rule_type=RuleType.METADATA,
                rule_value=RuleValue.READ,
            )
        ]
        mock_session.exec.side_effect = [access_mock, no_rule_mock, rules_mock]

        body = UpsertRuleRequest(
            group_or_role="org-uuid-unknown",
            rule_type=RuleType.METADATA,
            rule_value=RuleValue.READ,
        )

        with (
            patch(
                "src.api.routes.ingestion.integrity_link.get_settings",
                return_value=self._mock_settings("ORG"),
            ),
        ):
            mock_console = MagicMock()
            # org-uuid-unknown is not in the returned list
            mock_console.get_all_organizations.return_value = [
                {"id": "org-uuid-1", "shortName": "C2C"}
            ]

            with pytest.raises(HTTPException) as exc_info:
                upsert_integrity_link_rule(
                    session=mock_session,
                    georchestra_context=_geo_ctx(),
                    integrity_link_id=integrity_link_id,
                    group_ids=[],
                    metadata_service=MagicMock(),
                    geoserver_service=MagicMock(),
                    body=body,
                    console_service=mock_console,
                )

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "i18nerror.sync.geonetwork"

    def test_raises_500_when_console_call_fails(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """Console API failure causes HTTPException(500, i18nerror.sync.geonetwork)."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            metadata_id="meta-uuid",
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        rules_mock = MagicMock()
        rules_mock.all.return_value = [
            IntegrityLinkRule(
                id=1,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role="org-uuid-1",
                rule_type=RuleType.METADATA,
                rule_value=RuleValue.READ,
            )
        ]
        mock_session.exec.side_effect = [access_mock, no_rule_mock, rules_mock]

        body = UpsertRuleRequest(
            group_or_role="org-uuid-1",
            rule_type=RuleType.METADATA,
            rule_value=RuleValue.READ,
        )

        with (
            patch(
                "src.api.routes.ingestion.integrity_link.get_settings",
                return_value=self._mock_settings("ORG"),
            ),
        ):
            mock_console = MagicMock()
            mock_console.get_all_organizations.side_effect = Exception("console error")

            with pytest.raises(HTTPException) as exc_info:
                upsert_integrity_link_rule(
                    session=mock_session,
                    georchestra_context=_geo_ctx(),
                    integrity_link_id=integrity_link_id,
                    group_ids=[],
                    metadata_service=MagicMock(),
                    geoserver_service=MagicMock(),
                    body=body,
                    console_service=mock_console,
                )

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "i18nerror.sync.geonetwork"

    def test_raises_500_when_geonetwork_sync_fails(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """GeoNetwork sync failure causes HTTPException(500, i18nerror.sync.geonetwork)."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            metadata_id="meta-uuid",
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        rules_mock = MagicMock()
        rules_mock.all.return_value = [
            IntegrityLinkRule(
                id=1,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role="org-uuid-1",
                rule_type=RuleType.METADATA,
                rule_value=RuleValue.READ,
            )
        ]
        mock_session.exec.side_effect = [access_mock, no_rule_mock, rules_mock]

        body = UpsertRuleRequest(
            group_or_role="org-uuid-1",
            rule_type=RuleType.METADATA,
            rule_value=RuleValue.READ,
        )

        mock_ms = MagicMock()
        mock_ms.sync_record_sharing.side_effect = Exception("GeoNetwork down")

        with (
            patch(
                "src.api.routes.ingestion.integrity_link.get_settings",
                return_value=self._mock_settings("ORG"),
            ),
        ):
            mock_console = MagicMock()
            mock_console.get_all_organizations.return_value = [
                {"id": "org-uuid-1", "shortName": "C2C"}
            ]

            with pytest.raises(HTTPException) as exc_info:
                upsert_integrity_link_rule(
                    session=mock_session,
                    georchestra_context=_geo_ctx(),
                    integrity_link_id=integrity_link_id,
                    group_ids=[],
                    metadata_service=mock_ms,
                    geoserver_service=MagicMock(),
                    body=body,
                    console_service=mock_console,
                )

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "i18nerror.sync.geonetwork"


class TestSyncAfterDeleteRule:
    """Test that GeoNetwork sharing is synced after rule deletion."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def integrity_link_id(self) -> str:
        return str(uuid4())

    def test_sync_called_after_delete(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """sync_record_sharing is called after rule deletion."""
        mock_session.get.side_effect = [
            IntegrityLink(
                id=UUID(integrity_link_id),
                integrity_owner="testuser",
                integrity_organization="testorg",
                source_import_type=ImportType.URL,
                staging_table_name="staging_test",
                metadata_id="meta-uuid",
            ),
            IntegrityLinkRule(
                id=7,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role="org-uuid-1",
                rule_type=RuleType.METADATA,
                rule_value=RuleValue.READ,
            ),
        ]

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        rules_mock = MagicMock()
        rules_mock.all.return_value = []  # All rules removed after delete
        mock_session.exec.side_effect = [access_mock, rules_mock]

        mock_settings = MagicMock()
        mock_settings.GN_SYNC_MODE = "ORG"

        mock_ms = MagicMock()

        with (
            patch(
                "src.api.routes.ingestion.integrity_link.get_settings",
                return_value=mock_settings,
            ),
        ):
            mock_console = MagicMock()
            mock_console.get_all_organizations.return_value = []

            delete_integrity_link_rule(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                metadata_service=mock_ms,
                geoserver_service=MagicMock(),
                rule_id=7,
                console_service=mock_console,
            )

        # Sync called with empty list — clears all privileges
        mock_ms.sync_record_sharing.assert_called_once_with("meta-uuid", [])

    def test_sync_not_called_when_no_metadata_id(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """sync_record_sharing is not called when metadata_id is None."""
        mock_session.get.side_effect = [
            IntegrityLink(
                id=UUID(integrity_link_id),
                integrity_owner="testuser",
                integrity_organization="testorg",
                source_import_type=ImportType.URL,
                staging_table_name="staging_test",
                metadata_id=None,
            ),
            IntegrityLinkRule(
                id=7,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role="org-uuid-1",
                rule_type=RuleType.METADATA,
                rule_value=RuleValue.READ,
            ),
        ]
        mock_session.exec.return_value.first.return_value = "OWNER"

        mock_ms = MagicMock()

        delete_integrity_link_rule(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            metadata_service=mock_ms,
            geoserver_service=MagicMock(),
            rule_id=7,
            console_service=MagicMock(),
        )

        mock_ms.sync_record_sharing.assert_not_called()


class TestSyncDataSharingAfterUpsert:
    """Test that GeoServer ACL is synced after rule mutations."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def integrity_link_id(self) -> str:
        return str(uuid4())

    def test_gs_sync_called_when_layer_exists(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """sync_layer_acl is called with resolved role names when final_table_name is set."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="MyOrg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            final_table_name="my_layer",
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        data_rules_mock = MagicMock()
        data_rules_mock.all.return_value = [
            IntegrityLinkRule(
                id=1,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role="role-uuid-1",
                rule_type=RuleType.DATA,
                rule_value=RuleValue.READ,
            )
        ]
        mock_session.exec.side_effect = [access_mock, no_rule_mock, data_rules_mock]

        body = UpsertRuleRequest(
            group_or_role="role-uuid-1",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        mock_console = MagicMock()
        mock_console.get_all_roles.return_value = [{"id": "role-uuid-1", "name": "GN_REVIEWER"}]

        mock_gs = MagicMock()

        upsert_integrity_link_rule(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            metadata_service=MagicMock(),
            geoserver_service=mock_gs,
            body=body,
            console_service=mock_console,
        )

        mock_gs.sync_layer_acl.assert_called_once_with(
            "myorg", "my_layer", [("ROLE_GN_REVIEWER", RuleValue.READ)]
        )

    def test_gs_sync_not_called_when_no_layer(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """sync_layer_acl is not called when final_table_name is None."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="MyOrg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            final_table_name=None,
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        mock_session.exec.side_effect = [access_mock, no_rule_mock]

        body = UpsertRuleRequest(
            group_or_role="ROLE_IMPORT",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        mock_gs = MagicMock()

        upsert_integrity_link_rule(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            metadata_service=MagicMock(),
            geoserver_service=mock_gs,
            body=body,
            console_service=MagicMock(),
        )

        mock_gs.sync_layer_acl.assert_not_called()

    def test_gs_sync_prefilled_targets_layer_from_data_id(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """For PREFILLED datasets, sync_layer_acl targets the 'workspace:layer' of data_id."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="MyOrg",
            source_import_type=ImportType.PREFILLED,
            staging_table_name="staging_test",
            final_table_name=None,
            data_id="OtherWs:Other_Layer",
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        data_rules_mock = MagicMock()
        data_rules_mock.all.return_value = [
            IntegrityLinkRule(
                id=1,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role=GROUP_OR_ROLE_EVERYONE,
                rule_type=RuleType.DATA,
                rule_value=RuleValue.READ,
            )
        ]
        mock_session.exec.side_effect = [access_mock, no_rule_mock, data_rules_mock]

        body = UpsertRuleRequest(
            group_or_role=GROUP_OR_ROLE_EVERYONE,
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        mock_gs = MagicMock()

        upsert_integrity_link_rule(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            metadata_service=MagicMock(),
            geoserver_service=mock_gs,
            body=body,
            console_service=MagicMock(),
        )

        mock_gs.sync_layer_acl.assert_called_once_with(
            "otherws", "other_layer", [(ACL_ROLE_EVERYONE, RuleValue.READ)]
        )

    def test_gs_sync_direct_access_targets_layer_from_data_id(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """For DIRECT_ACCESS datasets, sync_layer_acl targets the layer of data_id."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="MyOrg",
            source_import_type=ImportType.DIRECT_ACCESS,
            staging_table_name="staging_test",
            final_table_name=None,
            data_id="myorg:rivers",
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        data_rules_mock = MagicMock()
        data_rules_mock.all.return_value = [
            IntegrityLinkRule(
                id=1,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role=GROUP_OR_ROLE_EVERYONE,
                rule_type=RuleType.DATA,
                rule_value=RuleValue.READ,
            )
        ]
        mock_session.exec.side_effect = [access_mock, no_rule_mock, data_rules_mock]

        body = UpsertRuleRequest(
            group_or_role=GROUP_OR_ROLE_EVERYONE,
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        mock_gs = MagicMock()

        upsert_integrity_link_rule(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            metadata_service=MagicMock(),
            geoserver_service=mock_gs,
            body=body,
            console_service=MagicMock(),
        )

        mock_gs.sync_layer_acl.assert_called_once_with(
            "myorg", "rivers", [(ACL_ROLE_EVERYONE, RuleValue.READ)]
        )

    def test_gs_sync_prefilled_without_layer_skips_rules_and_console(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """A PREFILLED dataset with no usable data_id nor final_table_name returns early:
        rules are not loaded, Console is not called and sync_layer_acl is not called."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="MyOrg",
            source_import_type=ImportType.PREFILLED,
            staging_table_name="staging_test",
            final_table_name=None,
            data_id="no_colon_layer",
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        # No third exec result: loading the rules would raise StopIteration.
        mock_session.exec.side_effect = [access_mock, no_rule_mock]

        body = UpsertRuleRequest(
            group_or_role="role-uuid-1",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        mock_gs = MagicMock()

        mock_console = MagicMock()

        upsert_integrity_link_rule(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            metadata_service=MagicMock(),
            geoserver_service=mock_gs,
            body=body,
            console_service=mock_console,
        )

        assert mock_console.method_calls == []
        mock_gs.sync_layer_acl.assert_not_called()

    def test_gs_sync_queries_only_data_rules(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """The rules synced to GeoServer are filtered on DATA type in SQL."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="MyOrg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            final_table_name="my_layer",
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        data_rules_mock = MagicMock()
        data_rules_mock.all.return_value = [
            IntegrityLinkRule(
                id=1,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role="role-uuid-1",
                rule_type=RuleType.DATA,
                rule_value=RuleValue.READ,
            ),
        ]
        mock_session.exec.side_effect = [access_mock, no_rule_mock, data_rules_mock]

        body = UpsertRuleRequest(
            group_or_role="role-uuid-1",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        mock_console = MagicMock()
        mock_console.get_all_roles.return_value = [{"id": "role-uuid-1", "name": "GN_REVIEWER"}]

        mock_gs = MagicMock()

        upsert_integrity_link_rule(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            metadata_service=MagicMock(),
            geoserver_service=mock_gs,
            body=body,
            console_service=mock_console,
        )

        assert _rule_type_filter(mock_session.exec.call_args_list[2]) == RuleType.DATA
        mock_gs.sync_layer_acl.assert_called_once_with(
            "myorg", "my_layer", [("ROLE_GN_REVIEWER", RuleValue.READ)]
        )

    def test_gs_sync_raises_500_on_failure(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """sync_layer_acl failure causes HTTPException(500, i18nerror.sync.geoserver)."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="MyOrg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            final_table_name="my_layer",
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        data_rules_mock = MagicMock()
        data_rules_mock.all.return_value = []
        mock_session.exec.side_effect = [access_mock, no_rule_mock, data_rules_mock]

        body = UpsertRuleRequest(
            group_or_role="role-uuid-1",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        mock_console = MagicMock()
        mock_console.get_all_roles.return_value = []

        mock_gs = MagicMock()
        mock_gs.sync_layer_acl.side_effect = GeoServerAclError(500, "GeoServer down")

        with pytest.raises(HTTPException) as exc_info:
            upsert_integrity_link_rule(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                metadata_service=MagicMock(),
                geoserver_service=mock_gs,
                body=body,
                console_service=mock_console,
            )

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "i18nerror.sync.geoserver"

    def test_gs_sync_called_after_delete(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """sync_layer_acl is triggered after rule deletion with empty resolved list."""
        mock_session.get.side_effect = [
            IntegrityLink(
                id=UUID(integrity_link_id),
                integrity_owner="testuser",
                integrity_organization="MyOrg",
                source_import_type=ImportType.URL,
                staging_table_name="staging_test",
                final_table_name="my_layer",
            ),
            IntegrityLinkRule(
                id=7,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role="role-uuid-1",
                rule_type=RuleType.DATA,
                rule_value=RuleValue.READ,
            ),
        ]

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        data_rules_mock = MagicMock()
        data_rules_mock.all.return_value = []  # all rules removed after delete
        mock_session.exec.side_effect = [access_mock, data_rules_mock]

        mock_console = MagicMock()
        mock_console.get_all_roles.return_value = []

        mock_gs = MagicMock()

        delete_integrity_link_rule(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            metadata_service=MagicMock(),
            geoserver_service=mock_gs,
            rule_id=7,
            console_service=mock_console,
        )

        mock_gs.sync_layer_acl.assert_called_once_with("myorg", "my_layer", [])

    def test_gs_sync_passes_everyone_rule_without_console(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """EVERYONE rule (*) is passed directly to sync without Console resolution."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="MyOrg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            final_table_name="my_layer",
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        all_rules_mock = MagicMock()
        all_rules_mock.all.return_value = [
            IntegrityLinkRule(
                id=1,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role=GROUP_OR_ROLE_EVERYONE,
                rule_type=RuleType.DATA,
                rule_value=RuleValue.READ,
            )
        ]
        mock_session.exec.side_effect = [access_mock, no_rule_mock, all_rules_mock]

        body = UpsertRuleRequest(
            group_or_role="role-uuid-1",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        mock_console = MagicMock()
        mock_console.get_all_roles.return_value = []

        mock_gs = MagicMock()

        upsert_integrity_link_rule(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            metadata_service=MagicMock(),
            geoserver_service=mock_gs,
            body=body,
            console_service=mock_console,
        )

        mock_gs.sync_layer_acl.assert_called_once_with("myorg", "my_layer", [("*", RuleValue.READ)])

    def test_gs_sync_raises_500_when_console_fails(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """Console API failure causes HTTPException(500, i18nerror.sync.geoserver)."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="MyOrg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            final_table_name="my_layer",
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        data_rules_mock = MagicMock()
        data_rules_mock.all.return_value = [
            IntegrityLinkRule(
                id=1,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role="role-uuid-1",
                rule_type=RuleType.DATA,
                rule_value=RuleValue.READ,
            )
        ]
        mock_session.exec.side_effect = [access_mock, no_rule_mock, data_rules_mock]

        body = UpsertRuleRequest(
            group_or_role="role-uuid-1",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        mock_console = MagicMock()
        mock_console.get_all_roles.side_effect = ConsoleServiceError("Console unreachable")

        with pytest.raises(HTTPException) as exc_info:
            upsert_integrity_link_rule(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                metadata_service=MagicMock(),
                geoserver_service=MagicMock(),
                body=body,
                console_service=mock_console,
            )

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "i18nerror.sync.geoserver"

    def test_gs_sync_raises_422_when_role_not_found(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """Unresolvable role UUID rolls back and causes HTTPException(422)."""
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="MyOrg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            final_table_name="my_layer",
        )

        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        data_rules_mock = MagicMock()
        data_rules_mock.all.return_value = [
            IntegrityLinkRule(
                id=1,
                integrity_link_id=UUID(integrity_link_id),
                group_or_role="role-uuid-unknown",
                rule_type=RuleType.DATA,
                rule_value=RuleValue.READ,
            )
        ]
        mock_session.exec.side_effect = [access_mock, no_rule_mock, data_rules_mock]

        body = UpsertRuleRequest(
            group_or_role="role-uuid-unknown",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        mock_console = MagicMock()
        mock_console.get_all_roles.return_value = [{"id": "role-uuid-1", "name": "GN_REVIEWER"}]

        with pytest.raises(HTTPException) as exc_info:
            upsert_integrity_link_rule(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                metadata_service=MagicMock(),
                geoserver_service=MagicMock(),
                body=body,
                console_service=mock_console,
            )

        assert exc_info.value.status_code == 422
        mock_session.rollback.assert_called_once()
        mock_session.commit.assert_not_called()


class TestTogglePublishGnIntegrityLink:
    """Test the toggle_publish_gn_integrity_link endpoint."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        session = MagicMock()
        session.exec.return_value.first.return_value = "OWNER"
        return session

    @pytest.fixture
    def integrity_link_id(self) -> str:
        return str(uuid4())

    def test_publish_success(self, mock_session: MagicMock, integrity_link_id: str) -> None:
        integrity_link = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            metadata_id="some-metadata-uuid",
            gn_is_published=False,
            gs_is_published=False,
        )
        mock_session.get.return_value = integrity_link

        mock_ms = MagicMock()

        toggle_publish_gn_integrity_link(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            group_ids=[],
            integrity_link_id=integrity_link_id,
            metadata_service=mock_ms,
            publish=True,
        )

        mock_ms.toggle_publish_metadata_record.assert_called_once_with("some-metadata-uuid", True)
        assert integrity_link.gn_is_published is True
        mock_session.add.assert_called_once()
        mock_session.commit.assert_called_once()
        mock_session.refresh.assert_called_once()

    def test_unpublish_success(self, mock_session: MagicMock, integrity_link_id: str) -> None:
        integrity_link = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            metadata_id="some-metadata-uuid",
            gn_is_published=True,
            gs_is_published=False,
        )
        mock_session.get.return_value = integrity_link

        mock_ms = MagicMock()

        toggle_publish_gn_integrity_link(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            group_ids=[],
            integrity_link_id=integrity_link_id,
            metadata_service=mock_ms,
            publish=False,
        )

        mock_ms.toggle_publish_metadata_record.assert_called_once_with("some-metadata-uuid", False)
        assert integrity_link.gn_is_published is False
        mock_session.add.assert_called_once()
        mock_session.commit.assert_called_once()
        mock_session.refresh.assert_called_once()

    def test_integrity_link_not_found(self, mock_session: MagicMock) -> None:
        mock_session.get.return_value = None

        with pytest.raises(HTTPException) as exc_info:
            toggle_publish_gn_integrity_link(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                group_ids=[],
                integrity_link_id=str(uuid4()),
                metadata_service=MagicMock(),
                publish=True,
            )

        assert exc_info.value.status_code == 404
        assert exc_info.value.detail == "IntegrityLink not found"

    def test_no_metadata_id(self, mock_session: MagicMock, integrity_link_id: str) -> None:
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            metadata_id=None,
        )

        with pytest.raises(HTTPException) as exc_info:
            toggle_publish_gn_integrity_link(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                group_ids=[],
                integrity_link_id=integrity_link_id,
                metadata_service=MagicMock(),
                publish=True,
            )

        assert exc_info.value.status_code == 400
        assert (
            exc_info.value.detail == "IntegrityLink has no associated metadata to publish/unpublish"
        )

    def test_metadata_service_failure(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            metadata_id="some-metadata-uuid",
        )

        mock_ms = MagicMock()
        mock_ms.toggle_publish_metadata_record.side_effect = Exception("GeoNetwork error")

        with pytest.raises(HTTPException) as exc_info:
            toggle_publish_gn_integrity_link(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                group_ids=[],
                integrity_link_id=integrity_link_id,
                metadata_service=mock_ms,
                publish=True,
            )

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "i18nerror.publish.geonetwork"


class TestTogglePublishGsIntegrityLink:
    """Test the toggle_publish_gs_integrity_link endpoint."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def integrity_link_id(self) -> str:
        return str(uuid4())

    @pytest.fixture(autouse=True)
    def patch_load_authorized(self, mock_session: MagicMock) -> Iterator[None]:
        """Bypass load_authorized_integrity_link: return the mocked integrity link or 404."""

        def _load(integrity_link_id: str, *args: object, **kwargs: object):
            il = mock_session.get.return_value
            if il is None:
                raise HTTPException(status_code=404, detail="IntegrityLink not found")
            return il, EffectiveAccess.OWNER

        with patch(
            "src.api.routes.ingestion.integrity_link.load_authorized_integrity_link",
            side_effect=_load,
        ):
            yield

    def test_publish_success(self, mock_session: MagicMock, integrity_link_id: str) -> None:
        """Publish syncs ALL DataKern DATA rules (not just EVERYONE) so individual roles are kept."""
        integrity_link = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testorg",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            final_table_name="final_test",
            gs_is_published=False,
        )
        mock_session.get.return_value = integrity_link

        everyone_rule = IntegrityLinkRule(
            integrity_link_id=UUID(integrity_link_id),
            group_or_role=GROUP_OR_ROLE_EVERYONE,
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        mock_gs = MagicMock()
        mock_gs.sync_layer_acl = MagicMock()
        mock_gs.acl_layer_get = MagicMock(return_value=["*"])

        mock_console = MagicMock()
        mock_console.get_all_roles.return_value = []

        # First exec: _sync_data_sharing queries all DATA rules (sees newly added EVERYONE)
        # Second exec: response rules query after commit
        data_rules_mock = MagicMock()
        data_rules_mock.all.return_value = [everyone_rule]
        final_rules_mock = MagicMock()
        final_rules_mock.all.return_value = [everyone_rule]
        mock_session.exec.side_effect = [data_rules_mock, final_rules_mock]

        toggle_publish_gs_integrity_link(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            group_ids=[],
            geoserver_service=mock_gs,
            integrity_link_id=integrity_link_id,
            publish=True,
            console_service=mock_console,
        )

        mock_gs.sync_layer_acl.assert_called_once_with(
            "testorg", "final_test", [("*", RuleValue.READ)]
        )
        mock_gs.acl_layer_get.assert_called_once()
        mock_session.delete.assert_not_called()
        mock_session.add.assert_called()
        mock_session.commit.assert_called_once()
        mock_session.refresh.assert_called_once()
        assert integrity_link.gs_is_published is True

    def test_unpublish_success_no_other_roles(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """When only EVERYONE rule exists, unpublish removes it from DB and re-syncs GeoServer with no roles."""
        integrity_link = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            final_table_name="final_test",
            gs_is_published=True,
        )
        mock_session.get.return_value = integrity_link
        everyone_rule = IntegrityLinkRule(
            id=2,
            integrity_link_id=UUID(integrity_link_id),
            group_or_role=GROUP_OR_ROLE_EVERYONE,
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        mock_gs = MagicMock()
        mock_gs.sync_layer_acl = MagicMock()
        mock_gs.acl_layer_get = MagicMock(return_value=None)

        mock_console = MagicMock()
        mock_console.get_all_roles.return_value = []

        # exec 1: query EVERYONE READ rules (for DB deletion)
        # exec 2: _sync_data_sharing queries all rules → no remaining DATA rules
        # exec 3: final rules for response
        everyone_rules_mock = MagicMock()
        everyone_rules_mock.all.return_value = [everyone_rule]
        data_rules_mock = MagicMock()
        data_rules_mock.all.return_value = []
        final_rules_mock = MagicMock()
        final_rules_mock.all.return_value = []
        mock_session.exec.side_effect = [everyone_rules_mock, data_rules_mock, final_rules_mock]

        toggle_publish_gs_integrity_link(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            group_ids=[],
            geoserver_service=mock_gs,
            integrity_link_id=integrity_link_id,
            publish=False,
            console_service=mock_console,
        )

        mock_gs.acl_layer_remove_rule.assert_not_called()
        mock_gs.sync_layer_acl.assert_called_once_with("testorg", "final_test", [])
        mock_gs.acl_layer_get.assert_called_once()
        mock_session.delete.assert_called_once_with(everyone_rule)
        mock_session.commit.assert_called_once()
        mock_session.refresh.assert_called_once()
        assert integrity_link.gs_is_published is False

    def test_unpublish_success_with_other_roles(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """When role-specific rules exist alongside EVERYONE, unpublish re-syncs GeoServer with individual roles."""
        integrity_link = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            final_table_name="final_test",
            gs_is_published=True,
        )
        mock_session.get.return_value = integrity_link
        everyone_rule = IntegrityLinkRule(
            id=2,
            integrity_link_id=UUID(integrity_link_id),
            group_or_role=GROUP_OR_ROLE_EVERYONE,
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )
        group_rule = IntegrityLinkRule(
            id=3,
            integrity_link_id=UUID(integrity_link_id),
            group_or_role="group-uuid-1",
            rule_type=RuleType.DATA,
            rule_value=RuleValue.READ,
        )

        mock_gs = MagicMock()
        mock_gs.sync_layer_acl = MagicMock()
        mock_gs.acl_layer_get = MagicMock(return_value=["ROLE_GROUP_1"])

        mock_console = MagicMock()
        mock_console.get_all_roles.return_value = [{"id": "group-uuid-1", "name": "GROUP_1"}]

        # exec 1: query EVERYONE READ rules (for DB deletion)
        # exec 2: _sync_data_sharing queries all rules → only group_rule remains
        # exec 3: final rules for response
        everyone_rules_mock = MagicMock()
        everyone_rules_mock.all.return_value = [everyone_rule]
        data_rules_mock = MagicMock()
        data_rules_mock.all.return_value = [group_rule]
        final_rules_mock = MagicMock()
        final_rules_mock.all.return_value = [group_rule]
        mock_session.exec.side_effect = [everyone_rules_mock, data_rules_mock, final_rules_mock]

        toggle_publish_gs_integrity_link(
            session=mock_session,
            georchestra_context=_geo_ctx(),
            group_ids=[],
            geoserver_service=mock_gs,
            integrity_link_id=integrity_link_id,
            publish=False,
            console_service=mock_console,
        )

        mock_gs.acl_layer_remove_rule.assert_not_called()
        # GeoServer is re-synced with individual roles only (EVERYONE excluded)
        mock_gs.sync_layer_acl.assert_called_once_with(
            "testorg", "final_test", [("ROLE_GROUP_1", RuleValue.READ)]
        )
        mock_gs.acl_layer_get.assert_called_once()
        # Only the EVERYONE rule deleted from DB, group_rule preserved
        mock_session.delete.assert_called_once_with(everyone_rule)
        mock_session.commit.assert_called_once()
        mock_session.refresh.assert_called_once()
        assert integrity_link.gs_is_published is False

    def test_integrity_link_not_found(self, mock_session: MagicMock) -> None:
        mock_session.get.return_value = None

        with pytest.raises(HTTPException) as exc_info:
            toggle_publish_gs_integrity_link(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                group_ids=[],
                geoserver_service=MagicMock(),
                integrity_link_id=str(uuid4()),
                publish=True,
                console_service=MagicMock(),
            )

        assert exc_info.value.status_code == 404
        assert exc_info.value.detail == "IntegrityLink not found"

    def test_no_final_table_name(self, mock_session: MagicMock, integrity_link_id: str) -> None:
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            final_table_name=None,
        )

        with pytest.raises(HTTPException) as exc_info:
            toggle_publish_gs_integrity_link(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                group_ids=[],
                geoserver_service=MagicMock(),
                integrity_link_id=integrity_link_id,
                publish=True,
                console_service=MagicMock(),
            )

        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == "IntegrityLink has no associated layer to publish/unpublish"

    def test_geoserver_service_failure(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        mock_session.get.return_value = IntegrityLink(
            id=UUID(integrity_link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            final_table_name="final_test",
        )

        mock_gs = MagicMock()
        mock_gs.sync_layer_acl = MagicMock(side_effect=GeoServerAclError(500, "GeoServer error"))

        mock_console = MagicMock()
        mock_console.get_all_roles.return_value = []

        data_rules_mock = MagicMock()
        data_rules_mock.all.return_value = []
        mock_session.exec.side_effect = [data_rules_mock]

        with pytest.raises(HTTPException) as exc_info:
            toggle_publish_gs_integrity_link(
                session=mock_session,
                georchestra_context=_geo_ctx(),
                group_ids=[],
                geoserver_service=mock_gs,
                integrity_link_id=integrity_link_id,
                publish=True,
                console_service=mock_console,
            )

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "i18nerror.publish.geoserver"


class TestGetIntegrityLinkPresetId:
    """Test that get_integrity_link populates preset_id on the response."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    def _link(self, link_id: str, schedule: str | None) -> IntegrityLink:
        return IntegrityLink(
            id=UUID(link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            schedule=schedule,
            schedule_enabled=schedule is not None,
        )

    def test_known_preset_returns_preset_id(self, mock_session: MagicMock) -> None:
        link_id = str(uuid4())
        cron = RecurrencePreset.EVERY_DAY.cron
        mock_session.get.return_value = self._link(link_id, cron)
        mock_session.exec.return_value.first.return_value = "OWNER"

        result = get_integrity_link(
            session=mock_session,
            geo_ctx=_geo_ctx(),
            integrity_link_id=link_id,
            group_ids=[],
        )

        assert result.schedule == cron
        assert result.preset_id == "EVERY_DAY"

    def test_null_schedule_returns_preset_id_null(self, mock_session: MagicMock) -> None:
        link_id = str(uuid4())
        mock_session.get.return_value = self._link(link_id, None)
        mock_session.exec.return_value.first.return_value = "OWNER"

        result = get_integrity_link(
            session=mock_session,
            geo_ctx=_geo_ctx(),
            integrity_link_id=link_id,
            group_ids=[],
        )

        assert result.schedule is None
        assert result.preset_id is None

    def test_custom_cron_returns_preset_id_null(self, mock_session: MagicMock) -> None:
        link_id = str(uuid4())
        mock_session.get.return_value = self._link(link_id, "30 2 15 * *")
        mock_session.exec.return_value.first.return_value = "OWNER"

        result = get_integrity_link(
            session=mock_session,
            geo_ctx=_geo_ctx(),
            integrity_link_id=link_id,
            group_ids=[],
        )

        assert result.schedule == "30 2 15 * *"
        assert result.preset_id is None


class TestUpdateMetadataGn:
    """Tests for PUT /{integrity_link_id}/metadata-gn."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def integrity_link_id(self) -> str:
        return str(uuid4())

    def _link(self, link_id: str) -> IntegrityLink:
        return IntegrityLink(
            id=UUID(link_id),
            metadata_id="metadata-uuid",
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            integrity_title="Old Title",
        )

    def _body(
        self, title: str = "New Title", serialized_xml: str = "<xml>metadata</xml>"
    ) -> UpdateMetadataGnRequest:
        return UpdateMetadataGnRequest(
            serialized_xml=serialized_xml,
            title=title,
        )

    def _mock_metadata_service(self) -> MagicMock:
        """A MagicMock MetadataService whose schema chain mimics returning ``self``.

        ``update_online_resources_when_title_changed`` returns the same schema
        mock, as the real schema classes do, so the route's chained call works.
        """
        mock_ms = MagicMock()
        mock_schema = mock_ms.read_schema_from_xml.return_value
        mock_schema.update_online_resources_when_title_changed.return_value = mock_schema
        return mock_ms

    def test_uploads_xml_and_commits_title(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """Happy path: XML uploaded to GN and integrity_title committed."""
        link = self._link(integrity_link_id)
        mock_session.get.return_value = link
        mock_session.exec.return_value.first.return_value = "OWNER"

        mock_ms = self._mock_metadata_service()
        mock_schema = mock_ms.read_schema_from_xml.return_value
        mock_schema.force_updated.return_value = mock_schema

        update_metadata_gn(
            session=mock_session,
            geo_ctx=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            metadata_service=mock_ms,
            geoserver_service=MagicMock(),
            body=self._body("New Title"),
        )

        mock_ms.read_schema_from_xml.assert_called_once_with(
            b"<xml>metadata</xml>", "metadata-uuid"
        )
        mock_schema.update_online_resources_when_title_changed.assert_called_once_with("New Title")
        mock_schema.upload_to_gn.assert_called_once()
        mock_ms.set_reference_dataset_flag.assert_not_called()
        # integrity_title updated before commit
        link = mock_session.add.call_args[0][0]
        assert link.integrity_title == "New Title"
        mock_session.commit.assert_called_once()
        mock_session.refresh.assert_called_once()

    def test_returns_integrity_link_response(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """Endpoint returns an IntegrityLinkResponse built from the refreshed link."""
        link = self._link(integrity_link_id)
        mock_session.get.return_value = link
        mock_session.exec.return_value.first.return_value = "OWNER"

        result = update_metadata_gn(
            session=mock_session,
            geo_ctx=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            metadata_service=self._mock_metadata_service(),
            geoserver_service=MagicMock(),
            body=self._body("New Title"),
        )

        assert result.id == UUID(integrity_link_id)
        assert result.integrity_title == "New Title"

    def test_raises_502_when_geonetwork_upload_fails(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """GeoNetwork upload failure → HTTP 502 with i18nerror.save.geonetwork."""
        mock_session.get.return_value = self._link(integrity_link_id)
        mock_session.exec.return_value.first.return_value = "OWNER"

        with patch("src.services.metadata_service.GnApi") as mock_gn_api:
            mock_api = MagicMock()
            mock_api.upload_metadata.side_effect = Exception("GN down")
            mock_gn_api.return_value = mock_api
            service = MetadataService(gn_api_url="http://test/api", datadir_path="/test")

            with pytest.raises(HTTPException) as exc_info:
                update_metadata_gn(
                    session=mock_session,
                    geo_ctx=_geo_ctx(),
                    integrity_link_id=integrity_link_id,
                    group_ids=[],
                    metadata_service=service,
                    geoserver_service=MagicMock(),
                    body=self._body(
                        serialized_xml=SAMPLE_19115_3_WITH_ONLINE_RESOURCES.decode("utf-8")
                    ),
                )

        assert exc_info.value.status_code == 502
        assert exc_info.value.detail == "i18nerror.save.geonetwork"
        mock_session.commit.assert_not_called()

    def test_does_not_commit_when_geonetwork_upload_fails(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """DB is not updated when GeoNetwork upload fails."""
        link = self._link(integrity_link_id)
        mock_session.get.return_value = link
        mock_session.exec.return_value.first.return_value = "OWNER"

        mock_ms = self._mock_metadata_service()
        mock_schema = mock_ms.read_schema_from_xml.return_value
        mock_schema.force_updated.return_value = mock_schema
        mock_schema.upload_to_gn.side_effect = Exception("GN down")

        with pytest.raises(HTTPException) as exc_info:
            update_metadata_gn(
                session=mock_session,
                geo_ctx=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                metadata_service=mock_ms,
                geoserver_service=MagicMock(),
                body=self._body(
                    "New Title",
                    serialized_xml=SAMPLE_19115_3_WITH_ONLINE_RESOURCES.decode("utf-8"),
                ),
            )

        assert exc_info.value.status_code == 502
        # the failure must come from the upload itself, and stop the flow there
        mock_schema.upload_to_gn.assert_called_once()
        mock_ms.set_reference_dataset_flag.assert_not_called()
        mock_session.commit.assert_not_called()
        # the same object returned by session.get must not have been mutated
        assert link.integrity_title == "Old Title"

    def test_geoserver_sync_failure_is_non_blocking(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """GeoServer title sync failure is logged but does not block the commit."""
        mock_session.get.return_value = self._link(integrity_link_id)
        mock_session.exec.return_value.first.return_value = "OWNER"

        with patch(
            "src.api.routes.ingestion.integrity_link._sync_title_geoserver",
            side_effect=Exception("GeoServer down"),
        ):
            update_metadata_gn(
                session=mock_session,
                geo_ctx=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                metadata_service=self._mock_metadata_service(),
                geoserver_service=MagicMock(),
                body=self._body("New Title"),
            )

        # DB commit still happens despite GeoServer failure
        mock_session.commit.assert_called_once()
        link = mock_session.add.call_args[0][0]
        assert link.integrity_title == "New Title"

    def test_raises_404_when_integrity_link_not_found(self, mock_session: MagicMock) -> None:
        """Unknown integrity_link_id → HTTP 404."""
        mock_session.get.return_value = None

        with pytest.raises(HTTPException) as exc_info:
            update_metadata_gn(
                session=mock_session,
                geo_ctx=_geo_ctx(),
                integrity_link_id=str(uuid4()),
                group_ids=[],
                metadata_service=MagicMock(),
                geoserver_service=MagicMock(),
                body=self._body(),
            )

        assert exc_info.value.status_code == 404


class TestSyncTitleGeoserver:
    """Tests for _sync_title_geoserver."""

    def _link(self, final_table_name: str | None = "my_table") -> IntegrityLink:
        return IntegrityLink(
            id=uuid4(),
            integrity_owner="testuser",
            integrity_organization="TestOrg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            final_table_name=final_table_name,
        )

    def test_skips_when_final_table_name_is_none(self) -> None:
        """No GeoServer call when the layer has not been published yet."""
        mock_gs = MagicMock()

        _sync_title_geoserver("Any Title", self._link(final_table_name=None), mock_gs)

        mock_gs.update_layer_title.assert_not_called()

    def test_calls_update_layer_title_with_lowercased_org(self) -> None:
        """Workspace is the lowercased integrity_organization; datastore follows {workspace}_ds convention."""
        mock_gs = MagicMock()

        _sync_title_geoserver("New Title", self._link(), mock_gs)

        mock_gs.update_layer_title.assert_called_once_with(
            "testorg", "testorg_ds", "my_table", "New Title"
        )

    def test_propagates_geoserver_acl_error(self) -> None:
        """GeoServerAclError bubbles up so the endpoint can handle it as non-blocking."""
        mock_gs = MagicMock()
        mock_gs.update_layer_title.side_effect = GeoServerAclError(500, "err")

        with pytest.raises(GeoServerAclError):
            _sync_title_geoserver("New Title", self._link(), mock_gs)

    def test_direct_access_targets_data_id_layer_in_source_schema_datastore(self) -> None:
        """A direct access layer is read through the datastore of its source database schema."""
        link = self._link(final_table_name=None)
        link.source_import_type = ImportType.DIRECT_ACCESS
        link.source_url = "db://patrimoine/geo/rivers"
        link.data_id = "testorg:rivers"
        mock_gs = MagicMock()

        _sync_title_geoserver("New Title", link, mock_gs)

        mock_gs.update_layer_title.assert_called_once_with(
            "testorg", "patrimoine_geo", "rivers", "New Title"
        )

    def test_skips_prefilled_layer_not_managed_by_datafeeder(self) -> None:
        link = self._link(final_table_name=None)
        link.source_import_type = ImportType.PREFILLED
        link.data_id = "otherws:other_layer"
        mock_gs = MagicMock()

        _sync_title_geoserver("New Title", link, mock_gs)

        mock_gs.update_layer_title.assert_not_called()


class TestUpdateSchedule:
    """Test the update_schedule PATCH /{integrity_link_id}/schedule endpoint."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def integrity_link_id(self) -> str:
        return str(uuid4())

    @pytest.fixture(autouse=True)
    def patch_load_authorized(self, mock_session: MagicMock) -> Iterator[None]:
        def _load(integrity_link_id: str, *args: object, **kwargs: object):
            il = mock_session.get.return_value
            if il is None:
                raise HTTPException(status_code=404, detail="IntegrityLink not found")
            return il, EffectiveAccess.OWNER

        with patch(
            "src.api.routes.ingestion.integrity_link.load_authorized_integrity_link",
            side_effect=_load,
        ):
            yield

    def _link(self, link_id: str) -> IntegrityLink:
        return IntegrityLink(
            id=UUID(link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
        )

    def test_set_preset_enables_schedule(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        integrity_link = self._link(integrity_link_id)
        mock_session.get.return_value = integrity_link

        result = update_schedule(
            session=mock_session,
            geo_ctx=_geo_ctx(),
            integrity_link_id=integrity_link_id,
            group_ids=[],
            preset=RecurrencePreset.EVERY_DAY,
        )

        assert integrity_link.schedule == RecurrencePreset.EVERY_DAY.cron
        assert integrity_link.schedule_enabled is True
        mock_session.commit.assert_called_once()
        mock_session.refresh.assert_called_once_with(integrity_link)
        assert result.schedule == RecurrencePreset.EVERY_DAY.cron
        assert result.preset_id == "EVERY_DAY"

    def test_clear_preset_disables_schedule(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        integrity_link = self._link(integrity_link_id)
        integrity_link.schedule = RecurrencePreset.EVERY_DAY.cron
        integrity_link.schedule_enabled = True
        mock_session.get.return_value = integrity_link

        with patch("src.services.schedule_service.remove_ingestion_dag") as mock_remove_dag:
            result = update_schedule(
                session=mock_session,
                geo_ctx=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                preset=None,
            )

        assert integrity_link.schedule is None
        assert integrity_link.schedule_enabled is False
        mock_session.commit.assert_called_once()
        assert result.schedule is None
        assert result.preset_id is None
        # Clearing an existing schedule removes the stale ingestion DAG
        mock_remove_dag.assert_called_once_with(integrity_link_id)

    def test_set_preset_does_not_remove_dag(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        integrity_link = self._link(integrity_link_id)
        mock_session.get.return_value = integrity_link

        with patch("src.services.schedule_service.remove_ingestion_dag") as mock_remove_dag:
            update_schedule(
                session=mock_session,
                geo_ctx=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                preset=RecurrencePreset.EVERY_DAY,
            )

        mock_remove_dag.assert_not_called()

    def test_clear_preset_without_schedule_does_not_remove_dag(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        integrity_link = self._link(integrity_link_id)
        mock_session.get.return_value = integrity_link

        with patch("src.services.schedule_service.remove_ingestion_dag") as mock_remove_dag:
            update_schedule(
                session=mock_session,
                geo_ctx=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                preset=None,
            )

        mock_remove_dag.assert_not_called()

    def test_not_found_raises_404(self, mock_session: MagicMock, integrity_link_id: str) -> None:
        mock_session.get.return_value = None

        with pytest.raises(HTTPException) as exc_info:
            update_schedule(
                session=mock_session,
                geo_ctx=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
                preset=RecurrencePreset.EVERY_WEEK,
            )

        assert exc_info.value.status_code == 404


class TestDeleteSchedule:
    """Test the DELETE /{integrity_link_id}/schedule endpoint."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def integrity_link_id(self) -> str:
        return str(uuid4())

    @pytest.fixture(autouse=True)
    def patch_load_authorized(self, mock_session: MagicMock) -> Iterator[None]:
        def _load(integrity_link_id: str, *args: object, **kwargs: object):
            return mock_session.get.return_value, EffectiveAccess.OWNER

        with patch(
            "src.api.routes.ingestion.integrity_link.load_authorized_integrity_link",
            side_effect=_load,
        ):
            yield

    def _link(self, link_id: str, schedule: str | None) -> IntegrityLink:
        link = IntegrityLink(
            id=UUID(link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
        )
        link.schedule = schedule
        link.schedule_enabled = schedule is not None
        return link

    def test_clears_schedule_and_removes_dag(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        integrity_link = self._link(integrity_link_id, schedule="0 0 * * *")
        mock_session.get.return_value = integrity_link

        with patch("src.services.schedule_service.remove_ingestion_dag") as mock_remove_dag:
            response = delete_integrity_link_schedule(
                session=mock_session,
                geo_ctx=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
            )

        assert response.status_code == 204
        assert integrity_link.schedule is None
        assert integrity_link.schedule_enabled is False
        mock_session.commit.assert_called_once()
        mock_remove_dag.assert_called_once_with(integrity_link_id)

    def test_no_schedule_is_a_noop(self, mock_session: MagicMock, integrity_link_id: str) -> None:
        integrity_link = self._link(integrity_link_id, schedule=None)
        mock_session.get.return_value = integrity_link

        with patch("src.services.schedule_service.remove_ingestion_dag") as mock_remove_dag:
            response = delete_integrity_link_schedule(
                session=mock_session,
                geo_ctx=_geo_ctx(),
                integrity_link_id=integrity_link_id,
                group_ids=[],
            )

        assert response.status_code == 204
        mock_session.commit.assert_not_called()
        mock_remove_dag.assert_not_called()


class TestUpdateIsReference:
    """Test the PATCH /{integrity_link_id}/is-reference endpoint."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def integrity_link_id(self) -> str:
        return str(uuid4())

    @pytest.fixture(autouse=True)
    def patch_load_authorized(self, mock_session: MagicMock) -> Iterator[None]:
        def _load(integrity_link_id: str, *args: object, **kwargs: object):
            il = mock_session.get.return_value
            if il is None:
                raise HTTPException(status_code=404, detail="IntegrityLink not found")
            return il, EffectiveAccess.ADMIN

        with patch(
            "src.api.routes.ingestion.integrity_link.load_authorized_integrity_link",
            side_effect=_load,
        ):
            yield

    def _link(self, link_id: str) -> IntegrityLink:
        link = IntegrityLink(
            id=UUID(link_id),
            integrity_owner="testuser",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            metadata_id="metadata-uuid",
        )
        return link

    def test_new_link_is_not_a_reference_dataset(self, integrity_link_id: str) -> None:
        assert self._link(integrity_link_id).is_reference_dataset is False

    def test_set_flag(self, mock_session: MagicMock, integrity_link_id: str) -> None:
        mock_ms = MagicMock()
        integrity_link = self._link(integrity_link_id)
        mock_session.get.return_value = integrity_link

        result = update_is_reference(
            session=mock_session,
            geo_ctx=_gn_admin_ctx(),
            integrity_link_id=integrity_link_id,
            metadata_service=mock_ms,
            is_reference=True,
        )

        assert integrity_link.is_reference_dataset is True
        mock_ms.set_reference_dataset_flag.assert_called_once_with("metadata-uuid", True)
        mock_session.commit.assert_called_once()
        mock_session.refresh.assert_called_once_with(integrity_link)
        assert result.is_reference_dataset is True
        assert result.access_level == EffectiveAccess.ADMIN.value

    def test_clear_flag(self, mock_session: MagicMock, integrity_link_id: str) -> None:
        mock_ms = MagicMock()
        integrity_link = self._link(integrity_link_id)
        integrity_link.is_reference_dataset = True
        mock_session.get.return_value = integrity_link

        result = update_is_reference(
            session=mock_session,
            geo_ctx=_gn_admin_ctx(),
            integrity_link_id=integrity_link_id,
            metadata_service=mock_ms,
            is_reference=False,
        )

        assert integrity_link.is_reference_dataset is False
        mock_ms.set_reference_dataset_flag.assert_called_once_with("metadata-uuid", False)
        mock_session.commit.assert_called_once()
        assert result.is_reference_dataset is False

    def test_set_flag_on_dataset_without_data_raises_400(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        mock_ms = MagicMock()
        integrity_link = self._link(integrity_link_id)
        integrity_link.source_import_type = ImportType.EMPTY
        mock_session.get.return_value = integrity_link

        with pytest.raises(HTTPException) as exc_info:
            update_is_reference(
                session=mock_session,
                geo_ctx=_gn_admin_ctx(),
                integrity_link_id=integrity_link_id,
                metadata_service=mock_ms,
                is_reference=True,
            )

        assert exc_info.value.status_code == 400
        assert integrity_link.is_reference_dataset is False
        mock_ms.set_reference_dataset_flag.assert_not_called()
        mock_session.commit.assert_not_called()

    def test_clear_flag_on_dataset_without_data(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        mock_ms = MagicMock()
        integrity_link = self._link(integrity_link_id)
        integrity_link.source_import_type = ImportType.EMPTY
        integrity_link.is_reference_dataset = True
        mock_session.get.return_value = integrity_link

        result = update_is_reference(
            session=mock_session,
            geo_ctx=_gn_admin_ctx(),
            integrity_link_id=integrity_link_id,
            metadata_service=mock_ms,
            is_reference=False,
        )

        assert result.is_reference_dataset is False
        mock_ms.set_reference_dataset_flag.assert_called_once_with("metadata-uuid", False)

    def test_not_found_raises_404(self, mock_session: MagicMock, integrity_link_id: str) -> None:
        mock_ms = MagicMock()
        mock_session.get.return_value = None

        with pytest.raises(HTTPException) as exc_info:
            update_is_reference(
                session=mock_session,
                geo_ctx=_gn_admin_ctx(),
                integrity_link_id=integrity_link_id,
                metadata_service=mock_ms,
                is_reference=True,
            )

        assert exc_info.value.status_code == 404
        mock_ms.set_reference_dataset_flag.assert_not_called()
        mock_session.commit.assert_not_called()

    def test_does_not_commit_when_geonetwork_category_fails(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """DB is not committed when GeoNetwork category modification fails."""
        mock_ms = MagicMock()
        mock_ms.set_reference_dataset_flag.side_effect = Exception("category not found in GN")
        mock_session.get.return_value = self._link(integrity_link_id)

        with pytest.raises(HTTPException) as exc_info:
            update_is_reference(
                session=mock_session,
                geo_ctx=_gn_admin_ctx(),
                integrity_link_id=integrity_link_id,
                metadata_service=mock_ms,
                is_reference=True,
            )

        assert exc_info.value.status_code == 502
        assert exc_info.value.detail == "i18nerror.save.geonetwork"
        mock_ms.set_reference_dataset_flag.assert_called_once_with("metadata-uuid", True)
        mock_session.commit.assert_not_called()

    def test_only_stores_flag_when_no_metadata_record_yet(
        self, mock_session: MagicMock, integrity_link_id: str
    ) -> None:
        """Without GeoNetwork record, the flag is only committed."""
        mock_ms = MagicMock()
        integrity_link = self._link(integrity_link_id)
        integrity_link.metadata_id = None
        mock_session.get.return_value = integrity_link

        result = update_is_reference(
            session=mock_session,
            geo_ctx=_gn_admin_ctx(),
            integrity_link_id=integrity_link_id,
            metadata_service=mock_ms,
            is_reference=True,
        )

        mock_ms.set_reference_dataset_flag.assert_not_called()
        mock_session.commit.assert_called_once()
        assert result.is_reference_dataset is True
