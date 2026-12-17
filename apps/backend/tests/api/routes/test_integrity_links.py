"""Tests for integrity_links API routes."""

import itertools
import re
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from data_manipulation.models import JoinTarget
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from src.api.routes.groups_common import GroupItem
from src.api.routes.ingestion.integrity_links import (
    BATCH_SIZE,
    get_joinable_columns,
    list_integrity_link_access_levels,
    list_integrity_link_organizations,
    list_integrity_link_owners,
    list_integrity_link_recurrences,
    list_integrity_links,
    list_joinable_tables,
)
from src.models.data_import import (
    ImportType,
    IntegrityLinkListResponse,
    IntegrityLinkSortField,
    LastRunStatus,
    PublicAccess,
    SortOrder,
)
from src.models.integrity_link import IntegrityLink
from src.models.recurrence import RecurrencePreset
from src.services.georchestra import GeorchestraContext


@pytest.fixture
def mock_console_service() -> MagicMock:
    """ConsoleService double; returns empty display names by default."""
    console_service = MagicMock()
    console_service.fetch_users_by_usernames.return_value = {}
    console_service.fetch_organizations_by_short_names.return_value = {}
    return console_service


def _mock_list_rows(mock_session: MagicMock, rows: list[Any]) -> None:
    """Return `rows` to the page queries, and their links to the total's column-only query."""

    def execute(query: Any) -> MagicMock:
        result = MagicMock()
        is_total_query = query.selected_columns[0].name == "source_import_type"
        result.all.return_value = [row[0] for row in rows] if is_total_query else rows
        return result

    mock_session.execute.side_effect = execute


class TestListIntegrityLinks:
    """Test the list_integrity_links endpoint."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        """Create a mock datafeeder database session."""
        return MagicMock()

    @pytest.fixture
    def mock_data_session(self) -> MagicMock:
        """Create a mock data engine session for table existence checks."""
        return MagicMock()

    @pytest.fixture
    def sample_integrity_links(self) -> list[IntegrityLink]:
        """Create sample integrity links for testing."""
        links: list[IntegrityLink] = []
        for i in range(5):
            # Create IntegrityLink without validation (direct instantiation)
            link = IntegrityLink(
                id=uuid4(),
                integrity_title=f"Test Link {i}",
                integrity_owner=f"user{i % 2}",  # Alternating users
                integrity_organization="testorg",
                source_import_type=ImportType.URL,
                source_url=f"http://example.com/{i}",
                staging_table_name=f"staging_test_{i}",
                final_table_name=f"final_test_{i}" if i % 2 == 0 else None,
                created_at=datetime.now(timezone.utc),
                schedule_enabled=False,
            )
            links.append(link)
        return links

    def _create_geo_ctx(
        self, username: str, roles: set[str] | None = None, organization: str = ""
    ) -> GeorchestraContext:
        """Create a GeorchestraContext for testing."""
        return GeorchestraContext(
            username=username,
            roles=roles or set(),
            email="",
            firstname="",
            lastname="",
            organization=organization,
        )

    def _setup_session(self, mock_session: MagicMock, links: list[IntegrityLink]) -> None:
        """Set up datafeeder session mock to return list rows via .all()."""
        _mock_list_rows(mock_session, [(link, "OWNER", "unconfigured") for link in links])

    def _setup_data_session(
        self,
        mock_data_session: MagicMock,
        staging_names: list[str],
        final_names: list[str] = [],
    ) -> None:
        """Set up data_session mock to return table names for staging then final queries."""
        mock_staging = MagicMock()
        mock_staging.scalars.return_value.all.return_value = staging_names
        mock_final = MagicMock()
        mock_final.scalars.return_value.all.return_value = final_names
        # Table existence is checked once for the page, then again for the total.
        mock_data_session.execute.side_effect = itertools.cycle([mock_staging, mock_final])

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_normal_user_sees_only_own_links(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        sample_integrity_links: list[IntegrityLink],
        mock_console_service: MagicMock,
    ) -> None:
        """Test that normal users only see their own integrity links."""

        # Filter links for user0
        user0_links = [link for link in sample_integrity_links if link.integrity_owner == "user0"]
        self._setup_session(mock_session, user0_links)
        staging = [lnk.staging_table_name for lnk in user0_links if lnk.staging_table_name]
        final = [lnk.final_table_name for lnk in user0_links if lnk.final_table_name]
        self._setup_data_session(mock_data_session, staging, final)

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT", "USER"})

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert len(response.items) == len(user0_links)
        for item in response.items:
            assert item.integrity_owner == "user0"

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_admin_sees_all_links(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        sample_integrity_links: list[IntegrityLink],
        mock_console_service: MagicMock,
    ) -> None:
        """Test that administrators see all integrity links."""

        self._setup_session(mock_session, sample_integrity_links)
        staging = [
            lnk.staging_table_name for lnk in sample_integrity_links if lnk.staging_table_name
        ]
        final = [lnk.final_table_name for lnk in sample_integrity_links if lnk.final_table_name]
        self._setup_data_session(mock_data_session, staging, final)

        geo_ctx = self._create_geo_ctx("admin", {"IMPORT", "ADMINISTRATOR", "USER"})

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert len(response.items) == len(sample_integrity_links)

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_pagination_has_more_true(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """Test that has_more is True when there are more items."""

        # Create more than BATCH_SIZE links, all with staging tables
        links = [
            IntegrityLink(
                id=uuid4(),
                integrity_title=f"Test Link {i}",
                integrity_owner="user0",
                integrity_organization="testorg",
                source_import_type=ImportType.URL,
                staging_table_name=f"staging_test_{i}",
                created_at=datetime.now(timezone.utc),
                schedule_enabled=False,
            )
            for i in range(BATCH_SIZE + 1)
        ]

        self._setup_session(mock_session, links)
        staging = [lnk.staging_table_name for lnk in links if lnk.staging_table_name]
        self._setup_data_session(mock_data_session, staging, [])

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert response.has_more is True
        assert len(response.items) == BATCH_SIZE  # Only BATCH_SIZE items returned

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_total_excludes_links_dropped_for_missing_tables(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        sample_integrity_links: list[IntegrityLink],
        mock_console_service: MagicMock,
    ) -> None:
        """Links dropped post-query (no staging/final table) are not counted in total."""
        self._setup_session(mock_session, sample_integrity_links)
        # Only 2 of the 5 links have an existing staging table, none has a final table.
        staging = ["staging_test_0", "staging_test_1"]
        self._setup_data_session(mock_data_session, staging, [])

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._create_geo_ctx("user0", {"IMPORT"}),
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert len(response.items) == 2
        assert response.total == 2

        # The total reads only the columns the listing checks, not whole links.
        total_query = mock_session.execute.call_args_list[-1][0][0]
        assert [c.name for c in total_query.selected_columns] == [
            "source_import_type",
            "staging_table_name",
            "final_table_name",
            "integrity_organization",
        ]

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_total_only_on_first_page(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        sample_integrity_links: list[IntegrityLink],
        mock_console_service: MagicMock,
    ) -> None:
        """Later pages carry no total and don't run its query."""
        self._setup_session(mock_session, sample_integrity_links)
        self._setup_data_session(mock_data_session, ["staging_test_0"], [])

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._create_geo_ctx("user0", {"IMPORT"}),
            group_ids=[],
            offset=BATCH_SIZE,
            console_service=mock_console_service,
        )

        assert response.total is None
        assert mock_session.execute.call_count == 1

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_pagination_has_more_false(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """Test that has_more is False when there are no more items."""

        # Create fewer than BATCH_SIZE links
        links = [
            IntegrityLink(
                id=uuid4(),
                integrity_title=f"Test Link {i}",
                integrity_owner="user0",
                integrity_organization="testorg",
                source_import_type=ImportType.URL,
                staging_table_name=f"staging_test_{i}",
                created_at=datetime.now(timezone.utc),
                schedule_enabled=False,
            )
            for i in range(10)
        ]

        self._setup_session(mock_session, links)
        staging = [lnk.staging_table_name for lnk in links if lnk.staging_table_name]
        self._setup_data_session(mock_data_session, staging, [])

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert response.has_more is False
        assert len(response.items) == 10

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_offset_parameter(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """Test that offset parameter is included in response."""

        self._setup_session(mock_session, [])
        self._setup_data_session(mock_data_session, [], [])

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=200,
            console_service=mock_console_service,
        )

        assert response.offset == 200

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_sensitive_fields_excluded(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """Test that sensitive fields are excluded from response."""

        # Create link with sensitive data
        link = IntegrityLink(
            id=uuid4(),
            integrity_title="Test Link",
            integrity_owner="user0",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            source_username="secret_user",
            source_password_encrypted="encrypted_password",
            staging_table_name="staging_test",
            staging_retrieve_time=None,
            integrity_transformation={"key": "value"},
            created_at=datetime.now(timezone.utc),
            schedule_enabled=False,
        )

        self._setup_session(mock_session, [link])
        self._setup_data_session(mock_data_session, ["staging_test"], [])

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert len(response.items) == 1
        item = response.items[0]

        # Check that sensitive fields are not present in the response model
        item_dict = item.model_dump()
        assert "source_username" not in item_dict
        assert "source_password_encrypted" not in item_dict
        assert "integrity_transformation" not in item_dict
        assert "staging_retrieve_time" not in item_dict

        # Check that non-sensitive fields are present
        assert "id" in item_dict
        assert "integrity_title" in item_dict
        assert "integrity_owner" in item_dict

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_empty_result(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """Test handling of empty results."""

        self._setup_session(mock_session, [])
        self._setup_data_session(mock_data_session, [], [])

        geo_ctx = self._create_geo_ctx("newuser", {"IMPORT"})

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert len(response.items) == 0
        assert response.has_more is False
        assert response.offset == 0

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_search_parameter_filters_by_title(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """Test that the search parameter filters results by integrity_title."""

        matching_link = IntegrityLink(
            id=uuid4(),
            integrity_title="My Dataset Import",
            integrity_owner="user0",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            created_at=datetime.now(timezone.utc),
            schedule_enabled=False,
        )

        self._setup_session(mock_session, [matching_link])
        self._setup_data_session(mock_data_session, ["staging_test"], [])

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            search="Dataset",
            console_service=mock_console_service,
        )

        assert len(response.items) == 1
        assert response.items[0].integrity_title == "My Dataset Import"

        # Verify the query passed to session.execute contains an ilike filter
        # The first call is the main integrity_links query; subsequent calls may be subqueries
        executed_query = mock_session.execute.call_args_list[0][0][0]
        query_str = str(executed_query)
        assert "ilike" in query_str.lower() or "LIKE" in query_str

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_search_with_pagination(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """Test that search works correctly with pagination."""

        # Simulate BATCH_SIZE + 1 results (has_more = True)
        links = [
            IntegrityLink(
                id=uuid4(),
                integrity_title=f"Matching Link {i}",
                integrity_owner="user0",
                integrity_organization="testorg",
                source_import_type=ImportType.URL,
                staging_table_name=f"staging_test_{i}",
                created_at=datetime.now(timezone.utc),
                schedule_enabled=False,
            )
            for i in range(BATCH_SIZE + 1)
        ]

        self._setup_session(mock_session, links)
        staging = [lnk.staging_table_name for lnk in links if lnk.staging_table_name]
        self._setup_data_session(mock_data_session, staging, [])

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=50,
            search="Matching",
            console_service=mock_console_service,
        )

        assert response.has_more is True
        assert len(response.items) == BATCH_SIZE
        assert response.offset == 50

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_search_empty_string_ignored(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """Test that an empty search string does not add a filter."""

        links = [
            IntegrityLink(
                id=uuid4(),
                integrity_title="Any Link",
                integrity_owner="user0",
                integrity_organization="testorg",
                source_import_type=ImportType.URL,
                staging_table_name="staging_test",
                created_at=datetime.now(timezone.utc),
                schedule_enabled=False,
            )
        ]

        self._setup_session(mock_session, links)
        self._setup_data_session(mock_data_session, ["staging_test"], [])

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})

        # Empty string should be treated as no filter
        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            search="",
            console_service=mock_console_service,
        )

        assert len(response.items) == 1

        # Verify no ilike filter was added
        executed_query = mock_session.execute.call_args[0][0]
        query_str = str(executed_query)
        assert "ilike" not in query_str.lower() and "LIKE" not in query_str

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_response_model_structure(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        sample_integrity_links: list[IntegrityLink],
        mock_console_service: MagicMock,
    ) -> None:
        """Test that response model has correct structure."""

        # sample_integrity_links[0]: staging_table_name="staging_test_0", final_table_name="final_test_0"
        link = sample_integrity_links[0]
        self._setup_session(mock_session, [link])
        self._setup_data_session(
            mock_data_session,
            [link.staging_table_name] if link.staging_table_name else [],
            [link.final_table_name] if link.final_table_name else [],
        )

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        # Check response structure
        assert hasattr(response, "items")
        assert hasattr(response, "has_more")
        assert hasattr(response, "offset")

        # Check item structure
        item = response.items[0]
        assert hasattr(item, "id")
        assert hasattr(item, "integrity_title")
        assert hasattr(item, "integrity_owner")
        assert hasattr(item, "integrity_organization")
        assert hasattr(item, "source_import_type")
        assert hasattr(item, "source_file_name")
        assert hasattr(item, "source_file_type")
        assert hasattr(item, "source_url")
        assert hasattr(item, "staging_table_name")
        assert hasattr(item, "final_table_name")
        assert hasattr(item, "metadata_id")
        assert hasattr(item, "data_id")
        assert hasattr(item, "created_at")
        assert hasattr(item, "last_retrieval_timestamp")
        assert hasattr(item, "last_run_status")
        assert hasattr(item, "schedule")
        assert hasattr(item, "schedule_enabled")
        assert hasattr(item, "access_level")
        assert hasattr(item, "has_final_table")
        assert item.has_final_table is True  # final_test_0 is in final_tables

    @pytest.mark.parametrize("last_run_status", [LastRunStatus.SUCCESS, LastRunStatus.FAILED, None])
    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_last_run_status_returned(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        sample_integrity_links: list[IntegrityLink],
        mock_console_service: MagicMock,
        last_run_status: LastRunStatus | None,
    ) -> None:
        """The list item carries the link's last run status, None for a link never run."""
        link = sample_integrity_links[0]
        link.last_run_status = last_run_status
        self._setup_session(mock_session, [link])
        self._setup_data_session(
            mock_data_session, [], [link.final_table_name] if link.final_table_name else []
        )

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._create_geo_ctx("user0", {"IMPORT"}),
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert response.items[0].last_run_status == last_run_status

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_has_final_table_false_when_no_final_table(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """Test that has_final_table is False when the final table does not exist."""
        link = IntegrityLink(
            id=uuid4(),
            integrity_title="No Final Table",
            integrity_owner="user0",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            created_at=datetime.now(timezone.utc),
            schedule_enabled=False,
        )

        self._setup_session(mock_session, [link])
        self._setup_data_session(mock_data_session, ["staging_test"], [])

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert len(response.items) == 1
        assert response.items[0].has_final_table is False

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_link_excluded_when_staging_table_not_in_db(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """Links whose staging table no longer exists in the DB are filtered out."""
        link = IntegrityLink(
            id=uuid4(),
            integrity_title="Orphaned Link",
            integrity_owner="user0",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_dropped",
            created_at=datetime.now(timezone.utc),
            schedule_enabled=False,
        )

        self._setup_session(mock_session, [link])
        # DB returns nothing for the candidate — table has been dropped.
        self._setup_data_session(mock_data_session, [], [])

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert len(response.items) == 0

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_link_included_via_final_table_only(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """A link whose staging table is absent from DB is still included when its final table exists."""
        link = IntegrityLink(
            id=uuid4(),
            integrity_title="Final Fallback",
            integrity_owner="user0",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_not_in_db",
            final_table_name="final_only_table",
            created_at=datetime.now(timezone.utc),
            schedule_enabled=False,
        )

        self._setup_session(mock_session, [link])
        # staging query returns nothing; final query returns the table
        self._setup_data_session(mock_data_session, [], ["final_only_table"])

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert len(response.items) == 1
        assert response.items[0].has_final_table is True

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_link_with_both_tables_only_staging_exists(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """A link with both table names is included but has_final_table=False when only staging exists."""
        link = IntegrityLink(
            id=uuid4(),
            integrity_title="Partial Tables",
            integrity_owner="user0",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_exists",
            final_table_name="final_missing",
            created_at=datetime.now(timezone.utc),
            schedule_enabled=False,
        )

        self._setup_session(mock_session, [link])
        # staging exists, final does not
        self._setup_data_session(mock_data_session, ["staging_exists"], [])

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert len(response.items) == 1
        assert response.items[0].has_final_table is False

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_no_db_query_when_no_links(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """data_session.execute is never called when the page of links is empty."""
        self._setup_session(mock_session, [])

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})

        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert len(response.items) == 0
        # No links → no candidates → neither staging nor final query is fired
        mock_data_session.execute.assert_not_called()

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_only_candidate_names_passed_to_db_query(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """Only the table names from the fetched links are passed to the IN clause."""
        link = IntegrityLink(
            id=uuid4(),
            integrity_title="Scoped Query",
            integrity_owner="user0",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="my_staging_table",
            final_table_name="my_final_table",
            created_at=datetime.now(timezone.utc),
            schedule_enabled=False,
        )

        self._setup_session(mock_session, [link])
        self._setup_data_session(mock_data_session, ["my_staging_table"], ["my_final_table"])

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        # Staging and final checks, run once for the page and once for the total.
        assert mock_data_session.execute.call_count == 4

        staging_query = mock_data_session.execute.call_args_list[0][0][0]
        final_query = mock_data_session.execute.call_args_list[1][0][0]

        # Use literal_binds to render actual IN values into the SQL string
        staging_sql = str(staging_query.compile(compile_kwargs={"literal_binds": True}))
        final_sql = str(final_query.compile(compile_kwargs={"literal_binds": True}))

        assert "my_staging_table" in staging_sql
        assert "my_final_table" in final_sql

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_owner_display_name_populated_from_console(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """owner_display_name is set from ConsoleService when the API returns a match."""
        link = IntegrityLink(
            id=uuid4(),
            integrity_title="Labelled Link",
            integrity_owner="jdoe",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_labelled",
            created_at=datetime.now(timezone.utc),
            schedule_enabled=False,
        )
        self._setup_session(mock_session, [link])
        self._setup_data_session(mock_data_session, ["staging_labelled"], [])
        mock_console_service.fetch_users_by_usernames.return_value = {"jdoe": "Jane Doe"}

        geo_ctx = self._create_geo_ctx("jdoe", {"IMPORT"})
        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert response.items[0].owner_display_name == "Jane Doe"

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_owner_display_name_none_when_console_fails(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """owner_display_name stays None when ConsoleService returns {} (graceful degradation)."""
        link = IntegrityLink(
            id=uuid4(),
            integrity_title="Fallback Link",
            integrity_owner="jdoe",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_fallback",
            created_at=datetime.now(timezone.utc),
            schedule_enabled=False,
        )
        self._setup_session(mock_session, [link])
        self._setup_data_session(mock_data_session, ["staging_fallback"], [])
        mock_console_service.fetch_users_by_usernames.return_value = {}

        geo_ctx = self._create_geo_ctx("jdoe", {"IMPORT"})
        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert response.items[0].owner_display_name is None

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_organization_display_name_populated_from_console(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """organization_display_name is the console long name of the owning organization."""
        link = IntegrityLink(
            id=uuid4(),
            integrity_title="Org Link",
            integrity_owner="jdoe",
            integrity_organization="testorg",
            source_import_type=ImportType.URL,
            staging_table_name="staging_org",
            created_at=datetime.now(timezone.utc),
            schedule_enabled=False,
        )
        self._setup_session(mock_session, [link])
        self._setup_data_session(mock_data_session, ["staging_org"], [])
        mock_console_service.fetch_organizations_by_short_names.return_value = {
            "testorg": "Test Organization"
        }

        geo_ctx = self._create_geo_ctx("jdoe", {"IMPORT"})
        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert response.items[0].organization_display_name == "Test Organization"

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_next_offset_present_no_more(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """next_offset equals total DB rows scanned when has_more is False."""
        links = [
            IntegrityLink(
                id=uuid4(),
                integrity_title=f"Link {i}",
                integrity_owner="user0",
                integrity_organization="testorg",
                source_import_type=ImportType.URL,
                staging_table_name=f"staging_{i}",
                created_at=datetime.now(timezone.utc),
                schedule_enabled=False,
            )
            for i in range(5)
        ]
        self._setup_session(mock_session, links)
        self._setup_data_session(mock_data_session, [f"staging_{i}" for i in range(5)], [])

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})
        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert response.has_more is False
        assert response.next_offset == 5

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_next_offset_present_has_more(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """next_offset points to the first skipped item's raw DB index when has_more is True."""
        links = [
            IntegrityLink(
                id=uuid4(),
                integrity_title=f"Link {i}",
                integrity_owner="user0",
                integrity_organization="testorg",
                source_import_type=ImportType.URL,
                staging_table_name=f"staging_{i}",
                created_at=datetime.now(timezone.utc),
                schedule_enabled=False,
            )
            for i in range(BATCH_SIZE + 1)
        ]
        self._setup_session(mock_session, links)
        self._setup_data_session(
            mock_data_session, [f"staging_{i}" for i in range(BATCH_SIZE + 1)], []
        )

        geo_ctx = self._create_geo_ctx("user0", {"IMPORT"})
        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert response.has_more is True
        # The (BATCH_SIZE+1)-th filtered item lives at raw DB index BATCH_SIZE (0-based).
        assert response.next_offset == BATCH_SIZE


class TestListIntegrityLinksVisibility:
    """Test dataset list visibility based on permissions (task 3.3)."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        """Create a mock database session."""
        return MagicMock()

    @pytest.fixture
    def mock_data_session(self) -> MagicMock:
        """Create a mock data engine session."""
        return MagicMock()

    def _make_link(self, owner: str = "other_user", org: str = "other_org") -> IntegrityLink:
        """Create a sample IntegrityLink."""
        return IntegrityLink(
            id=uuid4(),
            integrity_title="Test Link",
            integrity_owner=owner,
            integrity_organization=org,
            source_import_type=ImportType.URL,
            staging_table_name="staging_test",
            created_at=datetime.now(timezone.utc),
            schedule_enabled=False,
        )

    def _geo_ctx(
        self,
        username: str = "user1",
        organization: str = "org_a",
        is_admin: bool = False,
    ) -> GeorchestraContext:
        roles = {"ADMINISTRATOR"} if is_admin else {"IMPORT"}
        return GeorchestraContext(
            username=username,
            roles=roles,
            email="",
            firstname="",
            lastname="",
            organization=organization,
        )

    def _setup_data_session(
        self, mock_data_session: MagicMock, staging_names: list[str], final_names: list[str] = []
    ) -> None:
        """Set up data_session mock to return table names for staging then final queries."""
        mock_staging = MagicMock()
        mock_staging.scalars.return_value.all.return_value = staging_names
        mock_final = MagicMock()
        mock_final.scalars.return_value.all.return_value = final_names
        # Table existence is checked once for the page, then again for the total.
        mock_data_session.execute.side_effect = itertools.cycle([mock_staging, mock_final])

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_owner_sees_own_datasets_with_owner_access_level(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """Owner sees own datasets and gets OWNER access level."""

        link = self._make_link(owner="user1")
        _mock_list_rows(mock_session, [(link, "OWNER", "unconfigured")])
        staging = [link.staging_table_name] if link.staging_table_name else []
        self._setup_data_session(mock_data_session, staging)

        ctx = self._geo_ctx(username="user1")
        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=ctx,
            group_ids=["org-uuid"],
            offset=0,
            console_service=mock_console_service,
        )

        assert len(response.items) == 1
        assert response.items[0].access_level == "OWNER"

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_admin_sees_all_with_admin_access_level(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """Admin sees all datasets and gets ADMIN access level."""

        links = [self._make_link(owner="someone"), self._make_link(owner="another")]
        _mock_list_rows(mock_session, [(link, "ADMIN", "unconfigured") for link in links])
        self._setup_data_session(mock_data_session, ["staging_test"])

        ctx = self._geo_ctx(is_admin=True)
        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert len(response.items) == 2
        for item in response.items:
            assert item.access_level == "ADMIN"

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_group_with_metadata_read_gets_read_access_level(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """User whose group has METADATA READ sees dataset with READ access level."""

        link = self._make_link(owner="other")
        group_id = "test-group-uuid"

        _mock_list_rows(mock_session, [(link, "READ", "unconfigured")])
        staging = [link.staging_table_name] if link.staging_table_name else []
        self._setup_data_session(mock_data_session, staging)

        ctx = self._geo_ctx(username="user1", organization="org_a")
        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=ctx,
            group_ids=[group_id],
            offset=0,
            console_service=mock_console_service,
        )

        assert len(response.items) == 1
        assert response.items[0].access_level == "READ"

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_group_with_metadata_write_gets_write_access_level(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """User whose group has METADATA WRITE sees dataset with WRITE access level."""

        link = self._make_link(owner="other")
        group_id = "test-group-uuid"

        _mock_list_rows(mock_session, [(link, "WRITE", "unconfigured")])
        staging = [link.staging_table_name] if link.staging_table_name else []
        self._setup_data_session(mock_data_session, staging)

        ctx = self._geo_ctx(username="user1", organization="org_a")
        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=ctx,
            group_ids=[group_id],
            offset=0,
            console_service=mock_console_service,
        )

        assert len(response.items) == 1
        assert response.items[0].access_level == "WRITE"

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_no_permission_user_sees_empty_list(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """User with no ownership and no group rules sees empty list."""

        mock_exec_result = MagicMock()
        mock_exec_result.all.return_value = []
        mock_session.execute.return_value = mock_exec_result
        self._setup_data_session(mock_data_session, [])

        ctx = self._geo_ctx(username="nobody", organization="no_org")
        response = list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert len(response.items) == 0

    @patch("src.api.routes.ingestion.integrity_links.logger")
    def test_query_includes_or_condition_for_non_admin(
        self,
        mock_logger: MagicMock,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """Non-admin query should include OR condition for ownership + org rules."""

        mock_exec_result = MagicMock()
        mock_exec_result.all.return_value = []
        mock_session.execute.return_value = mock_exec_result
        self._setup_data_session(mock_data_session, [])

        ctx = self._geo_ctx(username="user1", organization="org_a")
        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=ctx,
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        # Verify the query was executed and contains both conditions
        # The first call is the main integrity_links query; subsequent calls may be subqueries
        executed_query = mock_session.execute.call_args_list[0][0][0]
        query_str = str(executed_query)
        # Should have OR condition (owner = username OR EXISTS subquery)
        assert "OR" in query_str.upper() or "or" in query_str.lower()


class TestListIntegrityLinkOrganizations:
    """Test the list_integrity_link_organizations endpoint."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    def _geo_ctx(self, username: str, roles: set[str] | None = None) -> GeorchestraContext:
        return GeorchestraContext(
            username=username,
            roles=roles or set(),
            email="",
            firstname="",
            lastname="",
            organization="",
        )

    def test_returns_distinct_organizations_with_console_long_name(
        self, mock_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        mock_session.execute.return_value.scalars.return_value.all.return_value = ["c2c", "geo"]
        mock_console_service.fetch_organizations_by_short_names.return_value = {"c2c": "Camptocamp"}

        response = list_integrity_link_organizations(
            session=mock_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            console_service=mock_console_service,
        )

        assert response == [
            GroupItem(id="c2c", label="Camptocamp"),
            GroupItem(id="geo", label="geo"),
        ]
        mock_console_service.fetch_organizations_by_short_names.assert_called_once_with(
            ["c2c", "geo"]
        )

    def test_falls_back_to_short_name_when_console_lookup_fails(
        self, mock_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        mock_session.execute.return_value.scalars.return_value.all.return_value = ["c2c"]
        mock_console_service.fetch_organizations_by_short_names.return_value = {}

        response = list_integrity_link_organizations(
            session=mock_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            console_service=mock_console_service,
        )

        assert response == [GroupItem(id="c2c", label="c2c")]

    def test_empty_when_no_accessible_links(
        self, mock_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        mock_session.execute.return_value.scalars.return_value.all.return_value = []

        response = list_integrity_link_organizations(
            session=mock_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            console_service=mock_console_service,
        )

        assert response == []
        mock_console_service.fetch_organizations_by_short_names.assert_not_called()

    def test_query_restricted_to_owner_or_rule_for_non_admin(
        self, mock_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        mock_session.execute.return_value.scalars.return_value.all.return_value = []

        list_integrity_link_organizations(
            session=mock_session,
            geo_ctx=self._geo_ctx("user1"),
            group_ids=[],
            console_service=mock_console_service,
        )

        executed_query = mock_session.execute.call_args_list[0][0][0]
        assert "user1" in str(executed_query.compile(compile_kwargs={"literal_binds": True}))

    def test_admin_query_is_not_restricted_to_owner(
        self, mock_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        mock_session.execute.return_value.scalars.return_value.all.return_value = []

        list_integrity_link_organizations(
            session=mock_session,
            geo_ctx=self._geo_ctx("admin", {"ADMINISTRATOR"}),
            group_ids=[],
            console_service=mock_console_service,
        )

        executed_query = mock_session.execute.call_args_list[0][0][0]
        query_str = str(executed_query.compile(compile_kwargs={"literal_binds": True}))
        assert "integrity_owner =" not in query_str


class TestListIntegrityLinkOwners:
    """Test the list_integrity_link_owners endpoint."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def mock_data_session(self) -> MagicMock:
        """Data session reporting no existing table unless a test says otherwise."""
        data_session = MagicMock()
        data_session.execute.return_value.scalars.return_value.all.return_value = []
        return data_session

    def _geo_ctx(self, username: str, roles: set[str] | None = None) -> GeorchestraContext:
        return GeorchestraContext(
            username=username,
            roles=roles or set(),
            email="",
            firstname="",
            lastname="",
            organization="",
        )

    @staticmethod
    def _link(
        owner: str,
        import_type: ImportType = ImportType.EMPTY,
        staging: str | None = None,
        final: str | None = None,
    ) -> MagicMock:
        """A row as selected by the owners query."""
        row = MagicMock()
        row.integrity_owner = owner
        row.source_import_type = import_type
        row.staging_table_name = staging
        row.final_table_name = final
        row.integrity_organization = "testorg"
        return row

    def _list(
        self,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
        geo_ctx: GeorchestraContext,
    ) -> list[GroupItem]:
        return list_integrity_link_owners(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=geo_ctx,
            group_ids=[],
            console_service=mock_console_service,
        )

    def test_orders_by_count_desc_then_display_name(
        self,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        mock_session.execute.return_value.all.return_value = [
            self._link("asmith"),
            self._link("jdoe"),
            self._link("jdoe"),
            self._link("jdoe"),
            self._link("bob"),
            self._link("zed"),
        ]
        mock_console_service.fetch_users_by_usernames.return_value = {
            "jdoe": "John Doe",
            "zed": "Alice Zed",
        }

        response = self._list(
            mock_session, mock_data_session, mock_console_service, self._geo_ctx("user0")
        )

        assert response == [
            GroupItem(id="jdoe", label="John Doe"),
            GroupItem(id="zed", label="Alice Zed"),
            GroupItem(id="asmith", label="asmith"),
            GroupItem(id="bob", label="bob"),
        ]

    def test_counts_only_links_shown_in_listing(
        self,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        """Links the listing hides (no staging nor final table) are not counted."""
        mock_session.execute.return_value.all.return_value = [
            # jdoe: 3 links, only one is listed (its staging table exists).
            self._link("jdoe", ImportType.URL, staging="stg_ok"),
            self._link("jdoe", ImportType.URL, staging="stg_gone"),
            self._link("jdoe", ImportType.FILE, staging="stg_gone_too"),
            # asmith: 2 listed links (no datafeeder table needed).
            self._link("asmith", ImportType.EMPTY),
            self._link("asmith", ImportType.DIRECT_ACCESS),
            # ghost: only hidden links, must not be offered.
            self._link("ghost", ImportType.URL, staging="stg_gone", final="final_gone"),
        ]
        existing = MagicMock()
        existing.scalars.return_value.all.return_value = ["stg_ok"]
        missing = MagicMock()
        missing.scalars.return_value.all.return_value = []
        mock_data_session.execute.side_effect = [existing, missing]

        response = self._list(
            mock_session, mock_data_session, mock_console_service, self._geo_ctx("user0")
        )

        assert response == [
            GroupItem(id="asmith", label="asmith"),
            GroupItem(id="jdoe", label="jdoe"),
        ]
        mock_console_service.fetch_users_by_usernames.assert_called_once()
        assert set(mock_console_service.fetch_users_by_usernames.call_args[0][0]) == {
            "asmith",
            "jdoe",
        }

    def test_query_selects_owner_and_listing_columns(
        self,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        mock_session.execute.return_value.all.return_value = []

        self._list(
            mock_session,
            mock_data_session,
            mock_console_service,
            self._geo_ctx("admin", {"ADMINISTRATOR"}),
        )

        executed_query = mock_session.execute.call_args_list[0][0][0]
        assert [c.name for c in executed_query.selected_columns] == [
            "integrity_owner",
            "source_import_type",
            "staging_table_name",
            "final_table_name",
            "integrity_organization",
        ]

    def test_empty_when_no_accessible_links(
        self,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        mock_session.execute.return_value.all.return_value = []

        response = self._list(
            mock_session, mock_data_session, mock_console_service, self._geo_ctx("user0")
        )

        assert response == []
        mock_console_service.fetch_users_by_usernames.assert_not_called()

    def test_query_restricted_to_owner_or_rule_for_non_admin(
        self,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        mock_session.execute.return_value.all.return_value = []

        self._list(mock_session, mock_data_session, mock_console_service, self._geo_ctx("user1"))

        executed_query = mock_session.execute.call_args_list[0][0][0]
        assert "user1" in str(executed_query.compile(compile_kwargs={"literal_binds": True}))

    def test_admin_query_is_not_restricted_to_owner(
        self,
        mock_session: MagicMock,
        mock_data_session: MagicMock,
        mock_console_service: MagicMock,
    ) -> None:
        mock_session.execute.return_value.all.return_value = []

        self._list(
            mock_session,
            mock_data_session,
            mock_console_service,
            self._geo_ctx("admin", {"ADMINISTRATOR"}),
        )

        executed_query = mock_session.execute.call_args_list[0][0][0]
        query_str = str(executed_query.compile(compile_kwargs={"literal_binds": True}))
        assert "integrity_owner =" not in query_str


def _filter_geo_ctx(username: str, roles: set[str] | None = None) -> GeorchestraContext:
    return GeorchestraContext(
        username=username,
        roles=roles or set(),
        email="",
        firstname="",
        lastname="",
        organization="",
    )


class TestListIntegrityLinkAccessLevels:
    """Test the list_integrity_link_access_levels endpoint."""

    def test_returns_present_levels_in_enum_order(self) -> None:
        session = MagicMock()
        session.execute.return_value.scalars.return_value.all.return_value = [
            "open",
            "unconfigured",
        ]

        response = list_integrity_link_access_levels(
            session=session, geo_ctx=_filter_geo_ctx("user0"), group_ids=[]
        )

        assert response == [PublicAccess.UNCONFIGURED, PublicAccess.OPEN]

    def test_empty_when_no_accessible_links(self) -> None:
        session = MagicMock()
        session.execute.return_value.scalars.return_value.all.return_value = []

        response = list_integrity_link_access_levels(
            session=session, geo_ctx=_filter_geo_ctx("user0"), group_ids=[]
        )

        assert response == []

    def test_query_restricted_for_non_admin(self) -> None:
        session = MagicMock()
        session.execute.return_value.scalars.return_value.all.return_value = []

        list_integrity_link_access_levels(
            session=session, geo_ctx=_filter_geo_ctx("user1"), group_ids=[]
        )

        executed_query = session.execute.call_args_list[0][0][0]
        assert "user1" in str(executed_query.compile(compile_kwargs={"literal_binds": True}))

    def test_admin_query_is_not_restricted(self) -> None:
        session = MagicMock()
        session.execute.return_value.scalars.return_value.all.return_value = []

        list_integrity_link_access_levels(
            session=session, geo_ctx=_filter_geo_ctx("admin", {"ADMINISTRATOR"}), group_ids=[]
        )

        executed_query = session.execute.call_args_list[0][0][0]
        assert executed_query.whereclause is None


class TestListIntegrityLinkRecurrences:
    """Test the list_integrity_link_recurrences endpoint."""

    def test_maps_schedules_to_filters_in_enum_order(self) -> None:
        session = MagicMock()
        session.execute.return_value.scalars.return_value.all.return_value = [
            RecurrencePreset.EVERY_WEEK.cron,
            None,
            RecurrencePreset.EVERY_HOUR.cron,
        ]

        response = list_integrity_link_recurrences(
            session=session, geo_ctx=_filter_geo_ctx("user0"), group_ids=[]
        )

        assert response == [
            RecurrencePreset.EVERY_HOUR,
            RecurrencePreset.EVERY_WEEK,
            "NONE",
        ]

    def test_ignores_schedules_matching_no_preset(self) -> None:
        session = MagicMock()
        session.execute.return_value.scalars.return_value.all.return_value = ["*/5 * * * *"]

        response = list_integrity_link_recurrences(
            session=session, geo_ctx=_filter_geo_ctx("user0"), group_ids=[]
        )

        assert response == []

    def test_query_restricted_for_non_admin(self) -> None:
        session = MagicMock()
        session.execute.return_value.scalars.return_value.all.return_value = []

        list_integrity_link_recurrences(
            session=session, geo_ctx=_filter_geo_ctx("user1"), group_ids=[]
        )

        executed_query = session.execute.call_args_list[0][0][0]
        assert "user1" in str(executed_query.compile(compile_kwargs={"literal_binds": True}))

    def test_admin_query_is_not_restricted(self) -> None:
        session = MagicMock()
        session.execute.return_value.scalars.return_value.all.return_value = []

        list_integrity_link_recurrences(
            session=session, geo_ctx=_filter_geo_ctx("admin", {"ADMINISTRATOR"}), group_ids=[]
        )

        executed_query = session.execute.call_args_list[0][0][0]
        assert executed_query.whereclause is None


class TestPublicAccessComputation:
    """Test the public_access field computed by list_integrity_links."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def mock_data_session(self) -> MagicMock:
        return MagicMock()

    def _geo_ctx(self, username: str) -> GeorchestraContext:
        return GeorchestraContext(
            username=username,
            roles=set(),
            email="",
            firstname="",
            lastname="",
            organization="",
        )

    def _link(self, **overrides: Any) -> IntegrityLink:
        defaults: dict[str, Any] = dict(
            id=uuid4(),
            integrity_title="Test",
            integrity_owner="user0",
            integrity_organization="testorg",
            source_import_type=ImportType.EMPTY,
            created_at=datetime.now(timezone.utc),
            schedule_enabled=False,
        )
        defaults.update(overrides)
        return IntegrityLink(**defaults)

    def _list(
        self, mock_session: MagicMock, mock_data_session: MagicMock, rows: list[Any]
    ) -> IntegrityLinkListResponse:
        _mock_list_rows(mock_session, rows)
        return list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            console_service=MagicMock(),
            offset=0,
        )

    def test_row_values_propagate_to_item(
        self, mock_session: MagicMock, mock_data_session: MagicMock
    ) -> None:
        link = self._link()
        response = self._list(mock_session, mock_data_session, [(link, "OWNER", "restricted")])

        assert response.items[0].access_level == "OWNER"
        assert response.items[0].public_access == PublicAccess.RESTRICTED

    def test_public_access_computed_in_sql(
        self, mock_session: MagicMock, mock_data_session: MagicMock
    ) -> None:
        self._list(mock_session, mock_data_session, [])

        executed_query = mock_session.execute.call_args_list[0][0][0]
        query_str = str(executed_query.compile(compile_kwargs={"literal_binds": True}))
        assert "AS public_access" in query_str
        for level in PublicAccess:
            assert f"'{level.value}'" in query_str


class TestListIntegrityLinksAccessRecurrenceFilters:
    """Test the access and recurrence query params on list_integrity_links."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def mock_data_session(self) -> MagicMock:
        return MagicMock()

    def _geo_ctx(self, username: str) -> GeorchestraContext:
        return GeorchestraContext(
            username=username,
            roles=set(),
            email="",
            firstname="",
            lastname="",
            organization="",
        )

    def _empty_result(self, mock_session: MagicMock) -> None:
        mock_main = MagicMock()
        mock_main.all.return_value = []
        mock_session.execute.return_value = mock_main

    def _compiled_first_query(self, mock_session: MagicMock) -> str:
        executed_query = mock_session.execute.call_args_list[0][0][0]
        return str(executed_query.compile(compile_kwargs={"literal_binds": True}))

    def _where_clause(self, mock_session: MagicMock) -> str:
        # public_access is also a selected column, so asserting on the top-level WHERE
        # clause alone (not the full query) is required to actually test the filter.
        executed_query = mock_session.execute.call_args_list[0][0][0]
        return str(executed_query.whereclause.compile(compile_kwargs={"literal_binds": True}))

    def test_recurrence_filter_added_to_query(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            recurrence=[RecurrencePreset.EVERY_DAY],
            console_service=mock_console_service,
        )

        query_str = self._compiled_first_query(mock_session)
        assert "schedule IN" in query_str
        assert RecurrencePreset.EVERY_DAY.cron in query_str

    def test_access_filter_added_to_query(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            access=[PublicAccess.OPEN],
            console_service=mock_console_service,
        )

        where_clause = self._where_clause(mock_session)
        assert "gn_is_published" in where_clause
        assert "gs_is_published" in where_clause

    def test_no_filter_params_omits_filter_clauses(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        where_clause = self._where_clause(mock_session)
        assert "schedule IN" not in where_clause
        assert "gn_is_published" not in where_clause

    def test_recurrence_none_filters_on_null_schedule(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            recurrence=["NONE"],
            console_service=mock_console_service,
        )

        where_clause = self._where_clause(mock_session)
        assert "schedule IS NULL" in where_clause

    def test_recurrence_none_ors_with_presets(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            recurrence=[RecurrencePreset.EVERY_DAY, "NONE"],
            console_service=mock_console_service,
        )

        where_clause = self._where_clause(mock_session)
        assert "schedule IS NULL" in where_clause
        assert RecurrencePreset.EVERY_DAY.cron in where_clause
        assert " OR " in where_clause

    def test_recurrence_filter_with_multiple_values_ors_them(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            recurrence=[RecurrencePreset.EVERY_DAY, RecurrencePreset.EVERY_WEEK],
            console_service=mock_console_service,
        )

        query_str = self._compiled_first_query(mock_session)
        assert RecurrencePreset.EVERY_DAY.cron in query_str
        assert RecurrencePreset.EVERY_WEEK.cron in query_str

    def test_access_filter_with_multiple_values_ors_them(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            access=[PublicAccess.OPEN, PublicAccess.UNCONFIGURED],
            console_service=mock_console_service,
        )

        where_clause = self._where_clause(mock_session)
        assert " OR " in where_clause
        assert "gn_is_published" in where_clause

    def test_access_and_recurrence_filters_combine_with_and(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            access=[PublicAccess.OPEN],
            recurrence=[RecurrencePreset.EVERY_DAY],
            console_service=mock_console_service,
        )

        where_clause = self._where_clause(mock_session)
        assert "gn_is_published" in where_clause
        assert "schedule IN" in where_clause
        assert " AND " in where_clause

    def test_reference_filter_added_to_query(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            reference=[True],
            console_service=mock_console_service,
        )

        assert "is_reference_dataset IN (true)" in self._where_clause(mock_session)

    def test_no_reference_param_omits_reference_clause(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert "is_reference_dataset" not in self._where_clause(mock_session)

    def test_last_run_status_filter_added_to_query(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            last_run_status=[LastRunStatus.FAILED],
            console_service=mock_console_service,
        )

        assert "last_run_status IN ('failed')" in self._where_clause(mock_session)
        assert "last_run_status IS NULL" not in self._where_clause(mock_session)

    def test_success_status_filter_includes_never_ingested_links(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        """Links without a status (never ingested, e.g. direct access) are filtered as success."""
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            last_run_status=[LastRunStatus.SUCCESS],
            console_service=mock_console_service,
        )

        where = self._where_clause(mock_session)
        assert "last_run_status IN ('success')" in where
        assert "last_run_status IS NULL" in where

    def test_no_last_run_status_param_omits_status_clause(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        assert "last_run_status" not in self._where_clause(mock_session)


class TestListIntegrityLinksOrganizationOwnerFilters:
    """Test the organization and owner query params on list_integrity_links."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def mock_data_session(self) -> MagicMock:
        return MagicMock()

    def _geo_ctx(self, username: str) -> GeorchestraContext:
        return GeorchestraContext(
            username=username,
            roles=set(),
            email="",
            firstname="",
            lastname="",
            organization="",
        )

    def _empty_result(self, mock_session: MagicMock) -> None:
        mock_main = MagicMock()
        mock_main.all.return_value = []
        mock_session.execute.return_value = mock_main

    def _where_clause(self, mock_session: MagicMock) -> str:
        executed_query = mock_session.execute.call_args_list[0][0][0]
        return str(executed_query.whereclause.compile(compile_kwargs={"literal_binds": True}))

    def test_organization_filter_added_to_query(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            organization=["c2c"],
            console_service=mock_console_service,
        )

        where_clause = self._where_clause(mock_session)
        assert "integrity_organization IN" in where_clause
        assert "c2c" in where_clause

    def test_owner_filter_added_to_query(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            owner=["jdoe"],
            console_service=mock_console_service,
        )

        where_clause = self._where_clause(mock_session)
        assert "integrity_owner IN" in where_clause
        assert "jdoe" in where_clause

    def test_no_filter_params_omits_organization_owner_clauses(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            console_service=mock_console_service,
        )

        where_clause = self._where_clause(mock_session)
        assert "integrity_organization IN" not in where_clause
        assert "integrity_owner IN" not in where_clause

    def test_organization_filter_with_multiple_values_ors_them(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            organization=["c2c", "geo"],
            console_service=mock_console_service,
        )

        where_clause = self._where_clause(mock_session)
        assert "c2c" in where_clause
        assert "geo" in where_clause

    def test_organization_and_owner_filters_combine_with_and(
        self, mock_session: MagicMock, mock_data_session: MagicMock, mock_console_service: MagicMock
    ) -> None:
        self._empty_result(mock_session)

        list_integrity_links(
            session=mock_session,
            data_session=mock_data_session,
            geo_ctx=self._geo_ctx("user0"),
            group_ids=[],
            offset=0,
            organization=["c2c"],
            owner=["jdoe"],
            console_service=mock_console_service,
        )

        where_clause = self._where_clause(mock_session)
        assert "integrity_organization IN" in where_clause
        assert "integrity_owner IN" in where_clause
        assert " AND " in where_clause


def _joinable_link(title: str, final_table_name: str) -> IntegrityLink:
    return IntegrityLink(
        id=uuid4(),
        integrity_title=title,
        integrity_owner="user0",
        integrity_organization="testorg",
        source_import_type=ImportType.URL,
        final_table_name=final_table_name,
        is_reference_dataset=True,
        created_at=datetime.now(timezone.utc),
        schedule_enabled=False,
    )


class TestListJoinableTables:
    """Test the list_joinable_tables endpoint."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def mock_data_session(self) -> MagicMock:
        return MagicMock()

    @patch("src.api.routes.ingestion.integrity_links.get_data_schema", return_value="testorg")
    def test_lists_link_with_existing_final_table(
        self, _: MagicMock, mock_session: MagicMock, mock_data_session: MagicMock
    ) -> None:
        link = _joinable_link("Roads", "roads_final")
        mock_session.execute.return_value.all.return_value = [link]
        mock_data_session.execute.return_value.scalars.return_value.all.return_value = [
            "roads_final"
        ]

        response = list_joinable_tables(
            session=mock_session,
            data_session=mock_data_session,
        )

        assert len(response) == 1
        assert response[0].id == link.id
        assert response[0].integrity_title == "Roads"
        assert response[0].table_schema == "testorg"
        assert response[0].table_name == "roads_final"

    def test_excludes_link_whose_final_table_does_not_exist(
        self, mock_session: MagicMock, mock_data_session: MagicMock
    ) -> None:
        link = _joinable_link("Ghost", "ghost_final")
        mock_session.execute.return_value.all.return_value = [link]
        mock_data_session.execute.return_value.scalars.return_value.all.return_value = []

        response = list_joinable_tables(
            session=mock_session,
            data_session=mock_data_session,
        )

        assert response == []

    def test_query_restricted_to_joinable_datasets(
        self, mock_session: MagicMock, mock_data_session: MagicMock
    ) -> None:
        mock_session.execute.return_value.all.return_value = []

        list_joinable_tables(
            session=mock_session,
            data_session=mock_data_session,
        )

        where = mock_session.execute.call_args_list[0][0][0].whereclause
        where_sql = str(where.compile(compile_kwargs={"literal_binds": True}))
        assert "is_reference_dataset" in where_sql
        assert "final_table_name IS NOT NULL" in where_sql
        assert "integrity_owner" not in where_sql


class TestGetJoinableColumns:
    """Test the get_joinable_columns endpoint."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def mock_data_session(self) -> MagicMock:
        return MagicMock()

    @patch(
        "src.api.routes.ingestion.integrity_links.get_join_target",
        return_value=JoinTarget(table_schema="testorg", table_name="roads_final"),
    )
    def test_any_user_gets_columns_of_final_table(
        self, _: MagicMock, mock_session: MagicMock, mock_data_session: MagicMock
    ) -> None:
        mock_data_session.execute.return_value.scalars.return_value.all.return_value = [
            "id",
            "name",
        ]

        response = get_joinable_columns(
            integrity_link_id=uuid4(),
            session=mock_session,
            data_session=mock_data_session,
        )

        assert [c.column_name for c in response] == ["id", "name"]

    @patch("src.api.routes.ingestion.integrity_links.get_join_target", return_value=None)
    def test_404_when_link_not_joinable(
        self, _: MagicMock, mock_session: MagicMock, mock_data_session: MagicMock
    ) -> None:
        with pytest.raises(HTTPException) as exc_info:
            get_joinable_columns(
                integrity_link_id=uuid4(),
                session=mock_session,
                data_session=mock_data_session,
            )

        assert exc_info.value.status_code == 404
        mock_data_session.execute.assert_not_called()


class TestListIntegrityLinksSort:
    """Test the sort_by and sort_order query params on list_integrity_links."""

    def _order_by_clause(self, **sort: Any) -> str:
        mock_session = MagicMock()
        mock_session.execute.return_value.all.return_value = []
        list_integrity_links(
            session=mock_session,
            data_session=MagicMock(),
            geo_ctx=_filter_geo_ctx("user0"),
            group_ids=[],
            console_service=MagicMock(),
            offset=0,
            **sort,
        )
        executed_query = mock_session.execute.call_args_list[0][0][0]
        query_str = str(executed_query.compile(dialect=postgresql.dialect()))
        clause = query_str.split("ORDER BY", 1)[1].split("LIMIT", 1)[0].strip()
        return re.sub(r"\b\w+\.(?=integrity_link\.)", "", clause)

    def test_defaults_to_most_recent_first(self) -> None:
        assert self._order_by_clause() == (
            "integrity_link.created_at DESC NULLS LAST, integrity_link.id DESC"
        )

    def test_sorts_by_creation_date_ascending(self) -> None:
        clause = self._order_by_clause(
            sort_by=IntegrityLinkSortField.CREATED_AT, sort_order=SortOrder.ASC
        )
        assert clause == "integrity_link.created_at ASC NULLS LAST, integrity_link.id ASC"

    @pytest.mark.parametrize("order", ["ASC", "DESC"])
    def test_sorts_by_title_case_insensitively(self, order: str) -> None:
        clause = self._order_by_clause(
            sort_by=IntegrityLinkSortField.TITLE, sort_order=SortOrder(order.lower())
        )
        assert clause == (
            f"lower(integrity_link.integrity_title) {order} NULLS LAST, integrity_link.id {order}"
        )
