"""Integration tests: verify each protected endpoint enforces permissions.

Each test class covers one protected endpoint, testing:
- 403 when the user has no matching access (no rules, not owner, not admin)
- Success (200/204) when the user is authorized (owner in these tests)
- Correct AccessLevel enforcement via WRITE/READ group user tests:
  - METADATA_WRITE endpoints: WRITE group → pass, READ group → 403
  - OWNER_ONLY endpoints: WRITE group → 403
"""

from unittest.mock import ANY, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from src.api.routes.airflow import get_dag_run_by_intlink, get_dag_run_logs, get_dag_run_status
from src.api.routes.ingestion.integrity_link import (
    delete_integrity_link,
    delete_integrity_link_rule,
    get_integrity_link,
    list_integrity_link_rules,
    toggle_publish_gn_integrity_link,
    update_is_reference,
    upsert_integrity_link_rule,
)
from src.api.routes.ingestion.process import process_staging_data
from src.api.routes.ingestion.staging import (
    edit_staging_metadata,
    get_staging_metadata,
    get_staging_preview,
)
from src.core.security import AccessLevel, EffectiveAccess
from src.models.data_import import ImportType, ProcessRequest
from src.models.integrity_link import IntegrityLink
from src.models.integrity_link_rule import RuleType, RuleValue, UpsertRuleRequest
from src.services.georchestra import GeorchestraContext

INTLINK_ID = str(uuid4())
INTLINK_UUID = UUID(INTLINK_ID)

# A non-None org UUID to exercise group-access code paths in tests.
ORG_UUID = "test-org-uuid-1234"
GROUP_IDS: list[str] = [ORG_UUID]


def _link(owner: str = "owner1") -> IntegrityLink:
    """Return a minimal IntegrityLink stub."""
    return IntegrityLink(
        id=INTLINK_UUID,
        integrity_owner=owner,
        integrity_organization="org_a",
        source_import_type=ImportType.URL,
        staging_table_name="staging_test",
    )


def _ctx(username: str = "stranger", organization: str = "other_org") -> GeorchestraContext:
    """Unauthorized context (no rules, not owner, not admin)."""
    return GeorchestraContext(
        username=username,
        roles={"IMPORT"},
        email="",
        firstname="",
        lastname="",
        organization=organization,
    )


def _owner_ctx() -> GeorchestraContext:
    """Authorized context — dataset owner."""
    return GeorchestraContext(
        username="owner1",
        roles={"IMPORT"},
        email="",
        firstname="",
        lastname="",
        organization="org_a",
    )


def _write_ctx() -> GeorchestraContext:
    """User whose organization has a METADATA WRITE rule (not owner, not admin)."""
    return GeorchestraContext(
        username="writer1",
        roles={"IMPORT"},
        email="",
        firstname="",
        lastname="",
        organization="org_a",
    )


def _read_ctx() -> GeorchestraContext:
    """User whose organization has a METADATA READ rule (not owner, not admin)."""
    return GeorchestraContext(
        username="reader1",
        roles={"IMPORT"},
        email="",
        firstname="",
        lastname="",
        organization="org_a",
    )


def _admin_ctx() -> GeorchestraContext:
    """Admin context (not owner)."""
    return GeorchestraContext(
        username="admin1",
        roles={"ADMINISTRATOR", "IMPORT"},
        email="",
        firstname="",
        lastname="",
        organization="other_org",
    )


def _gn_admin_ctx() -> GeorchestraContext:
    """GN Admin context (not owner)."""
    return GeorchestraContext(
        username="gn_admin1",
        roles={"GN_ADMIN", "IMPORT"},
        email="",
        firstname="",
        lastname="",
        organization="other_org",
    )


def _mock_session(link: IntegrityLink | None = None, access_result: str | None = None) -> MagicMock:
    """Session that returns *link* on `session.get(...)` and *access_result* from exec().first()."""
    session = MagicMock()
    session.get.return_value = link
    mock_exec = MagicMock()
    mock_exec.first.return_value = access_result
    mock_exec.all.return_value = []
    session.exec.return_value = mock_exec
    return session


def _mock_session_with_rule(link: IntegrityLink, rule_value: RuleValue) -> MagicMock:
    """Session that returns *link* and the corresponding access level from exec().first()."""
    access = (
        EffectiveAccess.WRITE.value if rule_value == RuleValue.WRITE else EffectiveAccess.READ.value
    )
    session = MagicMock()
    session.get.return_value = link
    mock_exec = MagicMock()
    mock_exec.first.return_value = access
    mock_exec.all.return_value = []
    session.exec.return_value = mock_exec
    return session


# ────────────────────────────────────────────────────────
# GET /ingestion/integrity-link/{id}  (METADATA_WRITE)
# ────────────────────────────────────────────────────────


class TestGetIntegrityLinkPermission:
    def test_returns_403_for_unauthorized_user(self) -> None:
        session = _mock_session(_link())

        with pytest.raises(HTTPException) as exc_info:
            get_integrity_link(session, _ctx(), INTLINK_ID, [])

        assert exc_info.value.status_code == 403

    def test_returns_403_for_read_group_user(self) -> None:
        """READ group access is insufficient for METADATA_WRITE endpoint."""

        session = _mock_session_with_rule(_link(), RuleValue.READ)

        with pytest.raises(HTTPException) as exc_info:
            get_integrity_link(session, _read_ctx(), INTLINK_ID, GROUP_IDS)

        assert exc_info.value.status_code == 403

    def test_returns_entity_for_owner(self) -> None:
        session = _mock_session(_link(), access_result="OWNER")

        result = get_integrity_link(session, _owner_ctx(), INTLINK_ID, [])

        assert result is not None

    def test_returns_entity_for_write_group_user(self) -> None:
        """WRITE group access is sufficient for METADATA_WRITE endpoint."""

        session = _mock_session_with_rule(_link(), RuleValue.WRITE)

        result = get_integrity_link(session, _write_ctx(), INTLINK_ID, GROUP_IDS)

        assert result is not None

    def test_returns_entity_for_admin(self) -> None:
        """Admin bypasses all permission checks."""

        session = _mock_session(_link(), access_result="ADMIN")

        result = get_integrity_link(session, _admin_ctx(), INTLINK_ID, [])

        assert result is not None


# ────────────────────────────────────────────────────────
# GET /ingestion/integrity-link/{id}/rules  (OWNER_ONLY)
# ────────────────────────────────────────────────────────


class TestListIntegrityLinkRulesPermission:
    def test_returns_403_for_unauthorized_user(self) -> None:
        session = _mock_session(_link())

        with pytest.raises(HTTPException) as exc_info:
            list_integrity_link_rules(session, _ctx(), INTLINK_ID, [])

        assert exc_info.value.status_code == 403

    def test_returns_403_for_write_group_user(self) -> None:
        """WRITE group access is insufficient for OWNER_ONLY endpoint."""

        session = _mock_session_with_rule(_link(), RuleValue.WRITE)

        with pytest.raises(HTTPException) as exc_info:
            list_integrity_link_rules(session, _write_ctx(), INTLINK_ID, GROUP_IDS)

        assert exc_info.value.status_code == 403

    def test_returns_rules_for_owner(self) -> None:
        session = _mock_session(_link(), access_result="OWNER")

        result = list_integrity_link_rules(session, _owner_ctx(), INTLINK_ID, [])

        assert isinstance(result, list)


# ────────────────────────────────────────────────────────
# DELETE /ingestion/integrity-link/{id}/rules/{rule_id}  (OWNER_ONLY)
# ────────────────────────────────────────────────────────


class TestDeleteIntegrityLinkRulePermission:
    def test_returns_403_for_unauthorized_user(self) -> None:
        session = _mock_session(_link())

        with pytest.raises(HTTPException) as exc_info:
            delete_integrity_link_rule(
                session, _ctx(), INTLINK_ID, [], MagicMock(), MagicMock(), MagicMock(), rule_id=1
            )

        assert exc_info.value.status_code == 403

    def test_returns_403_for_write_group_user(self) -> None:
        """WRITE group access is insufficient for OWNER_ONLY endpoint."""

        session = _mock_session_with_rule(_link(), RuleValue.WRITE)

        with pytest.raises(HTTPException) as exc_info:
            delete_integrity_link_rule(
                session,
                _write_ctx(),
                INTLINK_ID,
                GROUP_IDS,
                MagicMock(),
                MagicMock(),
                MagicMock(),
                rule_id=1,
            )

        assert exc_info.value.status_code == 403


# ────────────────────────────────────────────────────────
# POST /ingestion/process/  (OWNER_ONLY)
# ────────────────────────────────────────────────────────


class TestProcessPermission:
    @pytest.mark.asyncio
    async def test_returns_403_for_unauthorized_user(self) -> None:
        session = _mock_session(_link())
        body = ProcessRequest(integrity_link_id=INTLINK_ID, title="Test")

        with pytest.raises(HTTPException) as exc_info:
            process_staging_data(
                body,
                session,
                _ctx(),
                [],
                MagicMock(),
                MagicMock(),
                MagicMock(),
            )

        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_returns_403_for_write_group_user(self) -> None:
        """WRITE group access is insufficient for OWNER_ONLY endpoint."""

        session = _mock_session_with_rule(_link(), RuleValue.WRITE)
        body = ProcessRequest(integrity_link_id=INTLINK_ID, title="Test")

        with pytest.raises(HTTPException) as exc_info:
            process_staging_data(
                body,
                session,
                _write_ctx(),
                GROUP_IDS,
                MagicMock(),
                MagicMock(),
                MagicMock(),
            )

        assert exc_info.value.status_code == 403


# ────────────────────────────────────────────────────────
# GET /airflow/dags/{dag_id}/runs/{intlink_id}  (METADATA_READ)
# ────────────────────────────────────────────────────────

DAG_RUN_ID = f"{INTLINK_ID}_run_20260305"  # UUID has no underscores; split("_")[0] == INTLINK_ID


class TestAirflowDagRunByIntlinkPermission:
    def test_returns_403_for_unauthorized_user(self) -> None:
        session = _mock_session(_link())

        with pytest.raises(HTTPException) as exc_info:
            get_dag_run_by_intlink("process_dag", INTLINK_ID, session, _ctx(), [])

        assert exc_info.value.status_code == 403

    @patch("src.api.routes.airflow.get_dag_run_api")
    def test_returns_result_for_read_group_user(self, mock_api: MagicMock) -> None:
        """READ group access is sufficient for METADATA_READ endpoint."""

        session = _mock_session_with_rule(_link(), RuleValue.READ)
        mock_api.return_value.get_dag_runs.return_value = MagicMock()

        result = get_dag_run_by_intlink("process_dag", INTLINK_ID, session, _read_ctx(), GROUP_IDS)

        assert result is not None

    @patch("src.api.routes.airflow.get_dag_run_api")
    def test_returns_result_for_write_group_user(self, mock_api: MagicMock) -> None:
        """WRITE group access is sufficient for METADATA_READ endpoint."""

        session = _mock_session_with_rule(_link(), RuleValue.WRITE)
        mock_api.return_value.get_dag_runs.return_value = MagicMock()

        result = get_dag_run_by_intlink("process_dag", INTLINK_ID, session, _write_ctx(), GROUP_IDS)

        assert result is not None

    @patch("src.api.routes.airflow.get_dag_run_api")
    def test_returns_result_for_owner(self, mock_api: MagicMock) -> None:
        session = _mock_session(_link(), access_result="OWNER")
        mock_runs = MagicMock()
        mock_api.return_value.get_dag_runs.return_value = mock_runs

        result = get_dag_run_by_intlink("process_dag", INTLINK_ID, session, _owner_ctx(), [])

        assert result is mock_runs
        mock_api.return_value.get_dag_runs.assert_called_once_with(
            "process_dag",
            run_id_prefix_pattern=f"{INTLINK_ID}_",
            order_by=["-start_date"],
            limit=20,
        )

    @patch("src.api.routes.airflow.get_dag_run_api")
    def test_returns_result_for_admin(self, mock_api: MagicMock) -> None:
        """Admin bypasses all permission checks."""

        session = _mock_session(_link(), access_result="ADMIN")
        mock_api.return_value.get_dag_runs.return_value = MagicMock()

        result = get_dag_run_by_intlink("process_dag", INTLINK_ID, session, _admin_ctx(), [])

        assert result is not None

    @patch("src.api.routes.airflow.load_authorized_integrity_link")
    def test_requires_metadata_read_level(self, mock_load: MagicMock) -> None:
        """Verify the endpoint enforces AccessLevel.METADATA_READ (not OWNER_ONLY)."""

        mock_load.side_effect = HTTPException(status_code=403)

        with pytest.raises(HTTPException):
            get_dag_run_by_intlink("process_dag", INTLINK_ID, MagicMock(), _ctx(), [])

        mock_load.assert_called_once_with(INTLINK_ID, AccessLevel.METADATA_READ, ANY, ANY, ANY)


# ────────────────────────────────────────────────────────
# GET /airflow/dags/{dag_id}/runs/{dag_run_id}/status  (METADATA_READ)
# ────────────────────────────────────────────────────────


class TestAirflowDagRunStatusPermission:
    @patch("src.api.routes.airflow.get_task_executor")
    def test_returns_result_for_read_group_user(self, mock_executor: MagicMock) -> None:
        mock_executor.return_value.get_task_status.return_value.status = MagicMock()

        result = get_dag_run_status("process_dag", DAG_RUN_ID)

        assert result is not None

    @patch("src.api.routes.airflow.get_task_executor")
    def test_returns_result_for_owner(self, mock_executor: MagicMock) -> None:
        mock_status = MagicMock()
        mock_executor.return_value.get_task_status.return_value.status = mock_status

        result = get_dag_run_status("process_dag", DAG_RUN_ID)

        assert result is mock_status

    @patch("src.api.routes.airflow.get_task_executor")
    def test_returns_result_for_admin(self, mock_executor: MagicMock) -> None:
        mock_executor.return_value.get_task_status.return_value.status = MagicMock()

        result = get_dag_run_status("process_dag", DAG_RUN_ID)

        assert result is not None


# ────────────────────────────────────────────────────────
# GET /airflow/dags/{dag_id}/runs/{dag_run_id}/logs  (METADATA_READ)
# ────────────────────────────────────────────────────────


class TestAirflowDagRunLogsPermission:
    def test_returns_403_for_unauthorized_user(self) -> None:
        session = _mock_session(_link())

        with pytest.raises(HTTPException) as exc_info:
            get_dag_run_logs("process_dag", DAG_RUN_ID, session, _ctx(), [])

        assert exc_info.value.status_code == 403

    @patch("src.api.routes.airflow.get_task_executor")
    def test_returns_result_for_read_group_user(self, mock_executor: MagicMock) -> None:
        session = _mock_session_with_rule(_link(), RuleValue.READ)
        mock_executor.return_value.get_task_logs.return_value = "some log output"

        result = get_dag_run_logs("process_dag", DAG_RUN_ID, session, _read_ctx(), GROUP_IDS)

        assert result == "some log output"

    @patch("src.api.routes.airflow.get_task_executor")
    def test_returns_result_for_owner(self, mock_executor: MagicMock) -> None:
        session = _mock_session(_link(), access_result="OWNER")
        mock_executor.return_value.get_task_logs.return_value = "some log output"

        result = get_dag_run_logs("process_dag", DAG_RUN_ID, session, _owner_ctx(), [])

        assert result == "some log output"

    @patch("src.api.routes.airflow.get_task_executor")
    def test_returns_result_for_admin(self, mock_executor: MagicMock) -> None:
        session = _mock_session(_link(), access_result="ADMIN")
        mock_executor.return_value.get_task_logs.return_value = "some log output"

        result = get_dag_run_logs("process_dag", DAG_RUN_ID, session, _admin_ctx(), [])

        assert result == "some log output"

    @patch("src.api.routes.airflow.load_authorized_integrity_link")
    def test_extracts_intlink_id_from_dag_run_id(self, mock_load: MagicMock) -> None:
        """Verify intlink_id is extracted as the UUID prefix before the first underscore."""

        mock_load.side_effect = HTTPException(status_code=403)

        with pytest.raises(HTTPException):
            get_dag_run_logs("process_dag", DAG_RUN_ID, MagicMock(), _ctx(), [])

        mock_load.assert_called_once_with(INTLINK_ID, AccessLevel.METADATA_READ, ANY, ANY, ANY)


# ────────────────────────────────────────────────────────
# PUT /ingestion/integrity-link/{id}/rules  (OWNER_ONLY)
# ────────────────────────────────────────────────────────


class TestUpsertIntegrityLinkRulePermission:
    def _body(self) -> UpsertRuleRequest:
        return UpsertRuleRequest(
            group_or_role="org_test",
            rule_type=RuleType.METADATA,
            rule_value=RuleValue.WRITE,
        )

    def test_returns_403_for_unauthorized_user(self) -> None:
        session = _mock_session(_link())

        with pytest.raises(HTTPException) as exc_info:
            upsert_integrity_link_rule(
                session, _ctx(), INTLINK_ID, [], MagicMock(), MagicMock(), MagicMock(), self._body()
            )

        assert exc_info.value.status_code == 403

    def test_returns_403_for_write_group_user(self) -> None:
        """WRITE group access is insufficient for OWNER_ONLY endpoint."""

        session = _mock_session_with_rule(_link(), RuleValue.WRITE)

        with pytest.raises(HTTPException) as exc_info:
            upsert_integrity_link_rule(
                session,
                _write_ctx(),
                INTLINK_ID,
                GROUP_IDS,
                MagicMock(),
                MagicMock(),
                MagicMock(),
                self._body(),
            )

        assert exc_info.value.status_code == 403

    def test_succeeds_for_owner(self) -> None:
        session = _mock_session(_link())
        access_mock = MagicMock()
        access_mock.first.return_value = "OWNER"
        no_rule_mock = MagicMock()
        no_rule_mock.first.return_value = None
        session.exec.side_effect = [access_mock, no_rule_mock]

        result = upsert_integrity_link_rule(
            session,
            _owner_ctx(),
            INTLINK_ID,
            [],
            MagicMock(),
            MagicMock(),
            MagicMock(),
            self._body(),
        )

        assert result is not None


# ────────────────────────────────────────────────────────
# GET /ingestion/staging/{id}/metadata  (METADATA_WRITE)
# ────────────────────────────────────────────────────────


class TestGetStagingMetadataPermission:
    def test_returns_403_for_unauthorized_user(self) -> None:
        datafeeder_session = _mock_session(_link())

        with pytest.raises(HTTPException) as exc_info:
            get_staging_metadata(MagicMock(), datafeeder_session, _ctx(), INTLINK_ID, [])

        assert exc_info.value.status_code == 403

    def test_returns_403_for_read_group_user(self) -> None:
        """READ group access is insufficient for METADATA_WRITE endpoint."""

        datafeeder_session = _mock_session_with_rule(_link(), RuleValue.READ)

        with pytest.raises(HTTPException) as exc_info:
            get_staging_metadata(
                MagicMock(), datafeeder_session, _read_ctx(), INTLINK_ID, GROUP_IDS
            )

        assert exc_info.value.status_code == 403

    @patch("src.api.routes.ingestion.staging.load_authorized_integrity_link")
    def test_requires_metadata_write_level(self, mock_load: MagicMock) -> None:
        """Verify endpoint passes AccessLevel.METADATA_WRITE (not OWNER_ONLY)."""

        mock_load.side_effect = HTTPException(status_code=403)

        with pytest.raises(HTTPException):
            get_staging_metadata(MagicMock(), MagicMock(), _ctx(), INTLINK_ID, [])

        mock_load.assert_called_once_with(INTLINK_ID, AccessLevel.METADATA_WRITE, ANY, ANY, ANY)


# ────────────────────────────────────────────────────────
# PUT /ingestion/staging/{id}/metadata  (METADATA_WRITE)
# ────────────────────────────────────────────────────────


class TestPutStagingMetadataPermission:
    def test_returns_403_for_unauthorized_user(self) -> None:
        datafeeder_session = _mock_session(_link())

        with pytest.raises(HTTPException) as exc_info:
            edit_staging_metadata(
                MagicMock(), datafeeder_session, _ctx(), INTLINK_ID, [], MagicMock()
            )

        assert exc_info.value.status_code == 403

    def test_returns_403_for_read_group_user(self) -> None:
        """READ group access is insufficient for METADATA_WRITE endpoint."""

        datafeeder_session = _mock_session_with_rule(_link(), RuleValue.READ)

        with pytest.raises(HTTPException) as exc_info:
            edit_staging_metadata(
                MagicMock(), datafeeder_session, _read_ctx(), INTLINK_ID, GROUP_IDS, MagicMock()
            )

        assert exc_info.value.status_code == 403

    @patch("src.api.routes.ingestion.staging.load_authorized_integrity_link")
    def test_requires_metadata_write_level(self, mock_load: MagicMock) -> None:
        """Verify endpoint passes AccessLevel.METADATA_WRITE (not OWNER_ONLY)."""

        mock_load.side_effect = HTTPException(status_code=403)

        with pytest.raises(HTTPException):
            edit_staging_metadata(MagicMock(), MagicMock(), _ctx(), INTLINK_ID, [], MagicMock())

        mock_load.assert_called_once_with(INTLINK_ID, AccessLevel.METADATA_WRITE, ANY, ANY, ANY)


# ────────────────────────────────────────────────────────
# GET /ingestion/staging/{id}/preview  (METADATA_WRITE)
# ────────────────────────────────────────────────────────


class TestGetStagingPreviewPermission:
    def test_returns_403_for_unauthorized_user(self) -> None:
        datafeeder_session = _mock_session(_link())

        with pytest.raises(HTTPException) as exc_info:
            get_staging_preview(MagicMock(), datafeeder_session, _ctx(), INTLINK_ID, [])

        assert exc_info.value.status_code == 403

    def test_returns_403_for_read_group_user(self) -> None:
        """READ group access is insufficient for METADATA_WRITE endpoint."""

        datafeeder_session = _mock_session_with_rule(_link(), RuleValue.READ)

        with pytest.raises(HTTPException) as exc_info:
            get_staging_preview(MagicMock(), datafeeder_session, _read_ctx(), INTLINK_ID, GROUP_IDS)

        assert exc_info.value.status_code == 403

    @patch("src.api.routes.ingestion.staging.load_authorized_integrity_link")
    def test_requires_metadata_write_level(self, mock_load: MagicMock) -> None:
        """Verify endpoint passes AccessLevel.METADATA_WRITE (not OWNER_ONLY)."""

        mock_load.side_effect = HTTPException(status_code=403)

        with pytest.raises(HTTPException):
            get_staging_preview(MagicMock(), MagicMock(), _ctx(), INTLINK_ID, [])

        mock_load.assert_called_once_with(INTLINK_ID, AccessLevel.METADATA_WRITE, ANY, ANY, ANY)


# ────────────────────────────────────────────────────────
# DELETE /ingestion/integrity-link/{id}  (OWNER_ONLY)
# ────────────────────────────────────────────────────────


class TestDeleteIntegrityLinkPermission:
    def test_returns_403_for_unauthorized_user(self) -> None:
        session = _mock_session(_link())

        with pytest.raises(HTTPException) as exc_info:
            delete_integrity_link(session, _ctx(), INTLINK_ID, [], MagicMock(), MagicMock())

        assert exc_info.value.status_code == 403

    def test_returns_403_for_non_owner(self) -> None:
        """A writer (group rule) cannot delete — OWNER_ONLY endpoint."""
        session = _mock_session_with_rule(_link(), RuleValue.WRITE)

        with pytest.raises(HTTPException) as exc_info:
            delete_integrity_link(
                session, _write_ctx(), INTLINK_ID, GROUP_IDS, MagicMock(), MagicMock()
            )

        assert exc_info.value.status_code == 403

    @patch("src.api.routes.ingestion.integrity_link.DatasetDeletionService")
    def test_returns_204_for_owner(
        self,
        mock_deletion_svc_cls: MagicMock,
    ) -> None:
        """Owner can delete their own dataset."""
        session = _mock_session(_link(), access_result="OWNER")
        mock_deletion_svc = MagicMock()
        mock_deletion_svc_cls.return_value = mock_deletion_svc

        response = delete_integrity_link(
            session, _owner_ctx(), INTLINK_ID, [], MagicMock(), MagicMock()
        )

        assert response.status_code == 204
        mock_deletion_svc.delete_dataset.assert_called_once()

    @patch("src.api.routes.ingestion.integrity_link.DatasetDeletionService")
    def test_returns_204_for_admin(
        self,
        mock_deletion_svc_cls: MagicMock,
    ) -> None:
        """Admin can delete any dataset."""
        session = _mock_session(_link(), access_result="ADMIN")
        mock_deletion_svc = MagicMock()
        mock_deletion_svc_cls.return_value = mock_deletion_svc

        response = delete_integrity_link(
            session, _admin_ctx(), INTLINK_ID, [], MagicMock(), MagicMock()
        )

        assert response.status_code == 204
        mock_deletion_svc.delete_dataset.assert_called_once()

    def test_returns_404_for_unknown_id(self) -> None:
        """Unknown integrity_link_id returns 404."""
        session = _mock_session(None)  # no link found

        with pytest.raises(HTTPException) as exc_info:
            delete_integrity_link(session, _owner_ctx(), str(uuid4()), [], MagicMock(), MagicMock())

        assert exc_info.value.status_code == 404

    @patch("src.api.routes.ingestion.integrity_link.DatasetDeletionService")
    def test_returns_500_on_dag_deletion_failure(
        self,
        mock_deletion_svc_cls: MagicMock,
    ) -> None:
        """DAG deletion failure returns HTTP 500."""
        session = _mock_session(_link(), access_result="OWNER")
        mock_deletion_svc = MagicMock()
        mock_deletion_svc.delete_dataset.side_effect = Exception("Airflow error")
        mock_deletion_svc_cls.return_value = mock_deletion_svc

        with pytest.raises(HTTPException) as exc_info:
            delete_integrity_link(session, _owner_ctx(), INTLINK_ID, [], MagicMock(), MagicMock())

        assert exc_info.value.status_code == 500

    @patch("src.api.routes.ingestion.integrity_link.load_authorized_integrity_link")
    def test_requires_owner_only_access_level(self, mock_load: MagicMock) -> None:
        """Verify endpoint passes AccessLevel.OWNER_ONLY."""
        mock_load.side_effect = HTTPException(status_code=403)

        with pytest.raises(HTTPException):
            delete_integrity_link(MagicMock(), _ctx(), INTLINK_ID, [], MagicMock(), MagicMock())

        mock_load.assert_called_once_with(INTLINK_ID, AccessLevel.OWNER_ONLY, ANY, ANY, ANY)


# ────────────────────────────────────────────────────────
# PATCH /ingestion/integrity-link/{id}/is-reference  (GN-ADMIN only)
# ────────────────────────────────────────────────────────


class TestUpdateIsReferencePermission:
    def test_returns_403_for_unauthorized_user(self) -> None:
        session = _mock_session(_link())

        with pytest.raises(HTTPException) as exc_info:
            update_is_reference(session, _ctx(), INTLINK_ID, MagicMock(), is_reference=True)

        assert exc_info.value.status_code == 403
        session.commit.assert_not_called()

    def test_returns_403_for_write_group_user(self) -> None:
        session = _mock_session_with_rule(_link(), RuleValue.WRITE)

        with pytest.raises(HTTPException) as exc_info:
            update_is_reference(session, _write_ctx(), INTLINK_ID, MagicMock(), is_reference=True)

        assert exc_info.value.status_code == 403
        session.commit.assert_not_called()

    def test_returns_403_for_owner(self) -> None:
        session = _mock_session(_link(), access_result="OWNER")

        with pytest.raises(HTTPException) as exc_info:
            update_is_reference(session, _write_ctx(), INTLINK_ID, MagicMock(), is_reference=True)

        assert exc_info.value.status_code == 403
        session.commit.assert_not_called()

    def test_succeeds_for_gn_admin(self) -> None:
        session = _mock_session(_link(), access_result="OWNER")

        response = update_is_reference(
            session, _gn_admin_ctx(), INTLINK_ID, MagicMock(), is_reference=True
        )

        assert response.is_reference_dataset is True

    def test_succeeds_for_admin(self) -> None:
        session = _mock_session(_link(), access_result="OWNER")

        response = update_is_reference(
            session, _admin_ctx(), INTLINK_ID, MagicMock(), is_reference=True
        )

        assert response.is_reference_dataset is True

    def test_returns_403_for_unknown_id_and_not_gn_admin(self) -> None:
        session = _mock_session(None)  # no link found

        with pytest.raises(HTTPException) as exc_info:
            update_is_reference(session, _owner_ctx(), str(uuid4()), MagicMock(), is_reference=True)

        assert exc_info.value.status_code == 403

    def test_returns_404_for_unknown_id(self) -> None:
        session = _mock_session(None, access_result="WRITE")  # no link found

        with pytest.raises(HTTPException) as exc_info:
            update_is_reference(
                session, _gn_admin_ctx(), str(uuid4()), MagicMock(), is_reference=True
            )

        assert exc_info.value.status_code == 404


# ────────────────────────────────────────────────────────
# PUT /ingestion/integrity-link/{id}/publish-gn  (OWNER_ONLY)
# ────────────────────────────────────────────────────────


def _link_with_metadata() -> IntegrityLink:
    link = _link()
    link.metadata_id = "metadata-uuid"
    return link


class TestTogglePublishGnPermission:
    def test_returns_403_for_unauthorized_user(self) -> None:
        session = _mock_session(_link_with_metadata())
        metadata_service = MagicMock()

        with pytest.raises(HTTPException) as exc_info:
            toggle_publish_gn_integrity_link(
                session, _ctx(), [], metadata_service, INTLINK_ID, publish=True
            )

        assert exc_info.value.status_code == 403
        metadata_service.toggle_publish_metadata_record.assert_not_called()
        session.commit.assert_not_called()

    def test_returns_403_for_write_group_user(self) -> None:
        """WRITE group access is insufficient for OWNER_ONLY endpoint."""
        session = _mock_session_with_rule(_link_with_metadata(), RuleValue.WRITE)
        metadata_service = MagicMock()

        with pytest.raises(HTTPException) as exc_info:
            toggle_publish_gn_integrity_link(
                session, _write_ctx(), GROUP_IDS, metadata_service, INTLINK_ID, publish=True
            )

        assert exc_info.value.status_code == 403
        metadata_service.toggle_publish_metadata_record.assert_not_called()

    def test_succeeds_for_owner(self) -> None:
        session = _mock_session(_link_with_metadata(), access_result="OWNER")
        metadata_service = MagicMock()

        response = toggle_publish_gn_integrity_link(
            session, _owner_ctx(), [], metadata_service, INTLINK_ID, publish=True
        )

        assert response.gn_is_published is True
        metadata_service.toggle_publish_metadata_record.assert_called_once_with(
            "metadata-uuid", True
        )

    def test_succeeds_for_admin(self) -> None:
        session = _mock_session(_link_with_metadata(), access_result="ADMIN")
        metadata_service = MagicMock()

        response = toggle_publish_gn_integrity_link(
            session, _admin_ctx(), [], metadata_service, INTLINK_ID, publish=False
        )

        assert response.gn_is_published is False
        metadata_service.toggle_publish_metadata_record.assert_called_once_with(
            "metadata-uuid", False
        )

    def test_returns_404_for_unknown_id(self) -> None:
        session = _mock_session(None)

        with pytest.raises(HTTPException) as exc_info:
            toggle_publish_gn_integrity_link(
                session, _owner_ctx(), [], MagicMock(), str(uuid4()), publish=True
            )

        assert exc_info.value.status_code == 404

    @patch("src.api.routes.ingestion.integrity_link.load_authorized_integrity_link")
    def test_requires_owner_only_access_level(self, mock_load: MagicMock) -> None:
        """Verify endpoint passes AccessLevel.OWNER_ONLY."""
        mock_load.side_effect = HTTPException(status_code=403)

        with pytest.raises(HTTPException):
            toggle_publish_gn_integrity_link(
                MagicMock(), _ctx(), [], MagicMock(), INTLINK_ID, publish=True
            )

        mock_load.assert_called_once_with(INTLINK_ID, AccessLevel.OWNER_ONLY, ANY, ANY, ANY)
