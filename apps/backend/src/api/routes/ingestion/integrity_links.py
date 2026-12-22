from collections import Counter
from collections.abc import Sequence
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import Column, MetaData, String, Table, and_, case, exists, func, or_
from sqlalchemy import select as sa_select
from sqlmodel import Session, col

from src.api.deps import (
    ConsoleServiceDep,
    DatafeederSessionDep,
    DataSessionDep,
    GeorchestraContextDep,
    GroupIdsDep,
)
from src.api.routes.groups_common import GroupItem
from src.core.config import get_data_schema, get_staging_schema
from src.core.logging import get_logger
from src.core.security import (
    build_access_expr,
    visibility_condition,
)
from src.models.data_import import (
    ImportType,
    IntegrityLinkListItem,
    IntegrityLinkListResponse,
    IntegrityLinkSortField,
    JoinableColumn,
    JoinableTable,
    LastRunStatus,
    PublicAccess,
    SortOrder,
)
from src.models.integrity_link import IntegrityLink
from src.models.integrity_link_rule import IntegrityLinkRule
from src.models.recurrence import RecurrenceFilter, RecurrencePreset
from src.services.join_target import JOIN_UNAVAILABLE, get_join_target, joinable_condition

router = APIRouter(prefix="/ingestion/integrity-links", tags=["Ingestion"])
logger = get_logger()

BATCH_SIZE = 100  # Fixed batch size for lazy loading

_info_tables = Table(
    "tables",
    MetaData(schema="information_schema"),
    Column("table_schema", String),
    Column("table_name", String),
)

_info_columns = Table(
    "columns",
    MetaData(schema="information_schema"),
    Column("table_schema", String),
    Column("table_name", String),
    Column("column_name", String),
)


def _check_staging_existence(links: Sequence[Any], data_session: Session) -> set[str]:
    staging_candidates = {lnk.staging_table_name for lnk in links if lnk.staging_table_name}
    if not staging_candidates:
        return set()
    return set(
        data_session.execute(  # type: ignore[reportDeprecated]
            sa_select(_info_tables.c.table_name).where(
                _info_tables.c.table_schema == get_staging_schema(),
                _info_tables.c.table_name.in_(staging_candidates),
            )
        )
        .scalars()
        .all()
    )


def _check_final_existence(links: Sequence[Any], data_session: Session) -> set[tuple[str, str]]:
    # Group final candidates by their target schema (org-specific or shared "data").
    # A single query per distinct schema avoids cross-schema false positives.
    final_candidates_by_schema: dict[str, set[str]] = {}
    for lnk in links:
        if lnk.final_table_name:
            schema = get_data_schema(lnk.integrity_organization)
            final_candidates_by_schema.setdefault(schema, set()).add(lnk.final_table_name)

    existing: set[tuple[str, str]] = set()
    for schema, table_names in final_candidates_by_schema.items():
        found = (
            data_session.execute(  # type: ignore[reportDeprecated]
                sa_select(_info_tables.c.table_name).where(
                    _info_tables.c.table_schema == schema,
                    _info_tables.c.table_name.in_(table_names),
                )
            )
            .scalars()
            .all()
        )
        existing.update((schema, name) for name in found)
    return existing


def _final_table_exists(lnk: Any, existing_final: set[tuple[str, str]]) -> bool:
    if not lnk.final_table_name:
        return False
    return (get_data_schema(lnk.integrity_organization), lnk.final_table_name) in existing_final


def _is_listed(lnk: Any, staging_tables: set[str], existing_final: set[tuple[str, str]]) -> bool:
    """Links without a datafeeder table (empty/prefilled/direct access) are always listed; others
    need a staging or final table."""
    return (
        lnk.source_import_type in (ImportType.EMPTY, ImportType.PREFILLED, ImportType.DIRECT_ACCESS)
        or bool(lnk.staging_table_name and lnk.staging_table_name in staging_tables)
        or _final_table_exists(lnk, existing_final)
    )


def _count_listed(query: Any, session: Session, data_session: Session) -> int:
    """Count the links matching `query` that the listing keeps, across all pages.

    Selects only the columns `_is_listed` reads, in one query, so the count is taken
    from a single snapshot of the matching links.
    """
    links = session.execute(  # type: ignore[reportDeprecated]
        query.with_only_columns(
            col(IntegrityLink.source_import_type),
            col(IntegrityLink.staging_table_name),
            col(IntegrityLink.final_table_name),
            col(IntegrityLink.integrity_organization),
        )
    ).all()
    staging_tables = _check_staging_existence(links, data_session)
    existing_final = _check_final_existence(links, data_session)
    return sum(1 for lnk in links if _is_listed(lnk, staging_tables, existing_final))


# Any IntegrityLinkRule row counts, unlike build_access_expr's caller-scoped subquery.
_rule_exists = exists(
    sa_select(col(IntegrityLinkRule.id)).where(
        col(IntegrityLinkRule.integrity_link_id) == IntegrityLink.id
    )
)
_gn = col(IntegrityLink.gn_is_published)
_gs = col(IntegrityLink.gs_is_published)
_public_access_expr = case(
    (and_(_gn, _gs), PublicAccess.OPEN.value),
    (or_(_gn, _gs, _rule_exists), PublicAccess.RESTRICTED.value),
    else_=PublicAccess.UNCONFIGURED.value,
)


def _order_by(sort_by: IntegrityLinkSortField, sort_order: SortOrder) -> list[Any]:
    """ORDER BY clauses; the id tie-breaker keeps offset pagination stable."""
    if sort_by == IntegrityLinkSortField.TITLE:
        key = func.lower(col(IntegrityLink.integrity_title))
    else:
        key = col(IntegrityLink.created_at)
    key = key.asc() if sort_order == SortOrder.ASC else key.desc()
    tie_breaker = col(IntegrityLink.id)
    tie_breaker = tie_breaker.asc() if sort_order == SortOrder.ASC else tie_breaker.desc()
    return [key.nulls_last(), tie_breaker]


@router.get(
    "/",
    response_model=IntegrityLinkListResponse,
    summary="List integrity links",
    description="List integrity links with role-based filtering. "
    "Normal users see only their own links, administrators see all links. "
    "Supports filtering by title search, organization, owner, public access level, "
    "recurrence preset, reference dataset flag and last run status "
    "(AND across filters, OR within a filter's multiple values), "
    "sorted by title or creation date.",
)
def list_integrity_links(
    session: DatafeederSessionDep,
    data_session: DataSessionDep,
    geo_ctx: GeorchestraContextDep,
    group_ids: GroupIdsDep,
    console_service: ConsoleServiceDep,
    offset: int = Query(0, ge=0, description="Number of items to skip (for lazy loading)"),
    search: str | None = Query(None, description="Filter by integrity title (case-insensitive)"),
    organization: Annotated[
        list[str] | None, Query(description="Filter by organization (exact match, OR'd together)")
    ] = None,
    owner: Annotated[
        list[str] | None, Query(description="Filter by owner username (exact match, OR'd together)")
    ] = None,
    access: Annotated[
        list[PublicAccess] | None, Query(description="Filter by public access level")
    ] = None,
    recurrence: Annotated[
        list[RecurrenceFilter] | None,
        Query(description="Filter by recurrence preset, NONE for datasets without a schedule"),
    ] = None,
    reference: Annotated[
        list[bool] | None, Query(description="Filter by reference dataset flag")
    ] = None,
    last_run_status: Annotated[
        list[LastRunStatus] | None,
        Query(
            description="Filter by outcome of the last finished ingestion run; "
            "success also matches links never ingested"
        ),
    ] = None,
    sort_by: Annotated[
        IntegrityLinkSortField, Query(description="Column to sort by")
    ] = IntegrityLinkSortField.CREATED_AT,
    sort_order: Annotated[SortOrder, Query(description="Sort direction")] = SortOrder.DESC,
) -> IntegrityLinkListResponse:
    """
    List integrity links with role-based access control.

    - Administrators see all integrity links
    - Owners see their own integrity links
    - Users see datasets where their organization has a METADATA permission rule

    Args:
        session: Database session (injected)
        data_session: Data engine session for table existence checks (injected)
        geo_ctx: geOrchestra security context with username and roles
        offset: Number of items to skip for pagination (lazy loading)
        search: Case-insensitive substring match on integrity_title
        organization: Organizations to include (OR'd together)
        owner: Owner usernames to include (OR'd together)
        access: Public access levels to include (OR'd together)
        recurrence: Recurrence presets to include (OR'd together)
        reference: Reference dataset flags to include (OR'd together)
        last_run_status: Outcomes of the last finished ingestion run to include (OR'd together);
            SUCCESS also includes links never ingested (no status)
        sort_by: Column to sort by (title is case-insensitive)
        sort_order: Sort direction

    Returns:
        IntegrityLinkListResponse with items, has_more flag, current offset and, on the first page,
        total count
    """
    is_admin = geo_ctx.is_administrator()

    access_expr = build_access_expr(geo_ctx.username, group_ids, is_admin)
    query = sa_select(
        IntegrityLink,
        access_expr.label("access_level"),
        _public_access_expr.label("public_access"),
    )

    if not is_admin:
        # Non-admins see: own datasets + datasets with METADATA rules matching any
        # of the user's group identifiers (org UUID in ORG mode, role UUIDs in ROLE mode).
        query = query.where(visibility_condition(geo_ctx.username, group_ids))

    # Apply search filter if provided
    if search:
        query = query.where(IntegrityLink.integrity_title.ilike(f"%{search}%"))  # type: ignore[union-attr]
    if organization:
        query = query.where(IntegrityLink.integrity_organization.in_(organization))  # type: ignore[union-attr]
    if owner:
        query = query.where(IntegrityLink.integrity_owner.in_(owner))  # type: ignore[union-attr]
    if access:
        query = query.where(_public_access_expr.in_([level.value for level in access]))
    if recurrence:
        schedule = col(IntegrityLink.schedule)
        crons = [r.cron for r in recurrence if r != "NONE"]
        conditions = [schedule.in_(crons)] if crons else []
        if "NONE" in recurrence:
            conditions.append(schedule.is_(None))
        query = query.where(or_(*conditions))
    if reference:
        query = query.where(col(IntegrityLink.is_reference_dataset).in_(reference))
    if last_run_status:
        status = col(IntegrityLink.last_run_status)
        status_conditions = [status.in_(last_run_status)]
        # A link never ingested (e.g. direct access) has no status: it counts as successful.
        if LastRunStatus.SUCCESS in last_run_status:
            status_conditions.append(status.is_(None))
        query = query.where(or_(*status_conditions))

    base_query = query.order_by(*_order_by(sort_by, sort_order))

    # Fetch in chunks until BATCH_SIZE+1 filtered items accumulated or DB exhausted.
    # Needed because table-existence filtering happens post-query (cross-DB information_schema
    # check), so a simple limit(BATCH_SIZE+1) can produce a false has_more=False.
    # Each item carries its raw DB row index so next_offset is exact, not estimated.
    #
    # Performance note: each chunk issues queries per distinct schema. If most integrity_links
    # have orphaned tables (staging/final dropped), many chunks may be scanned before accumulating
    # BATCH_SIZE items. On large instances this can become expensive. A future improvement would
    # be to increase the chunk size beyond BATCH_SIZE+1 or hard-cap the total rows scanned.
    accumulated: list[tuple[Any, bool, int]] = []
    fetch_offset = offset
    last_chunk_len = 0

    while len(accumulated) < BATCH_SIZE + 1:
        rows = session.execute(  # type: ignore[reportDeprecated]
            base_query.offset(fetch_offset).limit(BATCH_SIZE + 1)
        ).all()
        last_chunk_len = len(rows)
        if not rows:
            break

        # Check table existence against data_engine's DB (correct DB in all modes).
        # Using data_session ensures information_schema reflects datadb, not georchestra.
        # Raw Table objects require execute(); exec() only accepts SQLModel SelectOfScalar.
        links = [row[0] for row in rows]
        staging_tables = _check_staging_existence(links, data_session)
        existing_final = _check_final_existence(links, data_session)

        for i, row in enumerate(rows):
            link = row[0]
            if _is_listed(link, staging_tables, existing_final):
                accumulated.append(
                    (row, _final_table_exists(link, existing_final), fetch_offset + i)
                )

        if last_chunk_len < BATCH_SIZE + 1:
            break  # DB exhausted
        fetch_offset += last_chunk_len

    # Total rows scanned = completed chunks + final (possibly partial) chunk.
    # Warn when significantly more rows were scanned than returned — a sign that many
    # integrity_links have orphaned staging/final tables and cleanup may be needed.
    rows_scanned = fetch_offset - offset + last_chunk_len
    if rows_scanned > BATCH_SIZE * 3:
        logger.warning(
            f"Integrity-link list scanned {rows_scanned} DB rows to fill one page "
            f"(user='{geo_ctx.username}', offset={offset}). "
            "Many links may have orphaned staging/final tables — consider cleanup."
        )

    has_more = len(accumulated) > BATCH_SIZE
    items_rows = accumulated[:BATCH_SIZE]
    next_offset = accumulated[BATCH_SIZE][2] if has_more else fetch_offset + last_chunk_len

    # Only the first page carries the total: later pages would recount the same links.
    total = _count_listed(query, session, data_session) if offset == 0 else None

    logger.info(
        f"Listed {len(items_rows)} integrity links for user '{geo_ctx.username}' "
        f"(admin={is_admin}, offset={offset}, has_more={has_more}, search={search!r})"
    )

    items: list[IntegrityLinkListItem] = []
    for (link, access_level, public_access), has_final, _ in items_rows:
        item = IntegrityLinkListItem.model_validate(link)
        item.access_level = access_level
        item.has_final_table = bool(has_final)
        item.preset_id = RecurrencePreset.from_cron(link.schedule) if link.schedule else None
        item.public_access = PublicAccess(public_access)
        items.append(item)

    usernames = list({item.integrity_owner for item in items})
    organizations = list({item.integrity_organization for item in items})
    display_names = console_service.fetch_users_by_usernames(usernames)
    organization_names = console_service.fetch_organizations_by_short_names(organizations)
    for item in items:
        item.owner_display_name = display_names.get(item.integrity_owner)
        item.organization_display_name = organization_names.get(item.integrity_organization)

    return IntegrityLinkListResponse(
        items=items,
        has_more=has_more,
        offset=offset,
        next_offset=next_offset,
        total=total,
    )


@router.get(
    "/organizations",
    response_model=list[GroupItem],
    summary="List distinct organizations across accessible integrity links",
    description="Distinct integrity_organization values across integrity links the caller "
    "can see, paired with their console long name for display in a filter dropdown.",
)
def list_integrity_link_organizations(
    session: DatafeederSessionDep,
    geo_ctx: GeorchestraContextDep,
    group_ids: GroupIdsDep,
    console_service: ConsoleServiceDep,
) -> list[GroupItem]:
    """List distinct organizations, restricted to datasets the caller can see."""
    query = sa_select(col(IntegrityLink.integrity_organization)).distinct()
    if not geo_ctx.is_administrator():
        query = query.where(visibility_condition(geo_ctx.username, group_ids))

    short_names = session.execute(query).scalars().all()  # type: ignore[reportDeprecated]
    if not short_names:
        return []

    long_names = console_service.fetch_organizations_by_short_names(list(short_names))
    return [
        GroupItem(id=short_name, label=long_names.get(short_name) or short_name)
        for short_name in sorted(short_names)
    ]


@router.get(
    "/owners",
    response_model=list[GroupItem],
    summary="List distinct owners across accessible integrity links",
    description="Distinct integrity_owner values across integrity links the caller can see, "
    "paired with their console display name for display in a filter dropdown, "
    "ordered by number of integrity links shown in the listing (descending).",
)
def list_integrity_link_owners(
    session: DatafeederSessionDep,
    data_session: DataSessionDep,
    geo_ctx: GeorchestraContextDep,
    group_ids: GroupIdsDep,
    console_service: ConsoleServiceDep,
) -> list[GroupItem]:
    """List distinct owners, restricted to datasets the caller can see.

    Owners are counted only on the links the listing shows (see `_is_listed`), so an owner whose
    links are all hidden (e.g. abandoned imports whose staging table is gone) is not offered.
    """
    query = sa_select(
        col(IntegrityLink.integrity_owner),
        col(IntegrityLink.source_import_type),
        col(IntegrityLink.staging_table_name),
        col(IntegrityLink.final_table_name),
        col(IntegrityLink.integrity_organization),
    )
    if not geo_ctx.is_administrator():
        query = query.where(visibility_condition(geo_ctx.username, group_ids))

    links = session.execute(query).all()  # type: ignore[reportDeprecated]
    staging_tables = _check_staging_existence(links, data_session)
    existing_final = _check_final_existence(links, data_session)
    counts = Counter(
        lnk.integrity_owner for lnk in links if _is_listed(lnk, staging_tables, existing_final)
    )
    if not counts:
        return []

    display_names = console_service.fetch_users_by_usernames(list(counts))
    items = [
        GroupItem(id=username, label=display_names.get(username) or username) for username in counts
    ]
    return sorted(items, key=lambda item: (-counts[item.id], item.label.casefold()))


@router.get(
    "/access-levels",
    response_model=list[PublicAccess],
    summary="List distinct public access levels across accessible integrity links",
    description="Public access levels carried by at least one integrity link the caller can see, "
    "for display in a filter dropdown.",
)
def list_integrity_link_access_levels(
    session: DatafeederSessionDep,
    geo_ctx: GeorchestraContextDep,
    group_ids: GroupIdsDep,
) -> list[PublicAccess]:
    query = sa_select(_public_access_expr).distinct()
    if not geo_ctx.is_administrator():
        query = query.where(visibility_condition(geo_ctx.username, group_ids))

    values = set(session.execute(query).scalars().all())  # type: ignore[reportDeprecated]
    return [level for level in PublicAccess if level.value in values]


@router.get(
    "/recurrences",
    response_model=list[RecurrenceFilter],
    summary="List distinct recurrences across accessible integrity links",
    description="Recurrence presets carried by at least one integrity link the caller can see, "
    "plus NONE if some have no schedule, for display in a filter dropdown. "
    "Schedules matching no preset are omitted.",
)
def list_integrity_link_recurrences(
    session: DatafeederSessionDep,
    geo_ctx: GeorchestraContextDep,
    group_ids: GroupIdsDep,
) -> list[RecurrenceFilter]:
    query = sa_select(col(IntegrityLink.schedule)).distinct()
    if not geo_ctx.is_administrator():
        query = query.where(visibility_condition(geo_ctx.username, group_ids))

    schedules = set(session.execute(query).scalars().all())  # type: ignore[reportDeprecated]
    values: list[RecurrenceFilter] = [p for p in RecurrencePreset if p.cron in schedules]
    if None in schedules:
        values.append("NONE")
    return values


@router.get(
    "/joinable-tables",
    response_model=list[JoinableTable],
    summary="List tables available for join",
    description="List the final tables of reference datasets, whoever the caller.",
)
def list_joinable_tables(
    session: DatafeederSessionDep,
    data_session: DataSessionDep,
) -> list[JoinableTable]:
    """List tables available as join targets (see joinable_condition)."""
    query = sa_select(
        col(IntegrityLink.id),
        col(IntegrityLink.integrity_title),
        col(IntegrityLink.integrity_organization),
        col(IntegrityLink.final_table_name),
    ).where(joinable_condition())
    links = session.execute(query).all()  # type: ignore[reportDeprecated]

    existing_final = _check_final_existence(links, data_session)

    joinable: list[JoinableTable] = []
    for lnk in links:
        schema = get_data_schema(lnk.integrity_organization)
        if (schema, lnk.final_table_name) in existing_final:
            joinable.append(
                JoinableTable(
                    id=lnk.id,
                    integrity_title=lnk.integrity_title,
                    table_schema=schema,
                    table_name=lnk.final_table_name,
                )
            )
    return joinable


@router.get(
    "/{integrity_link_id}/joinable-columns",
    response_model=list[JoinableColumn],
    summary="List the columns of a joinable table",
)
def get_joinable_columns(
    integrity_link_id: UUID,
    session: DatafeederSessionDep,
    data_session: DataSessionDep,
) -> list[JoinableColumn]:
    """List the columns of a joinable table, whoever the caller."""
    target = get_join_target(integrity_link_id, session)
    if target is None:
        raise HTTPException(status_code=404, detail=JOIN_UNAVAILABLE)

    column_names = (
        data_session.execute(  # type: ignore[reportDeprecated]
            sa_select(_info_columns.c.column_name).where(
                _info_columns.c.table_schema == target.table_schema,
                _info_columns.c.table_name == target.table_name,
            )
        )
        .scalars()
        .all()
    )

    return [JoinableColumn(column_name=name) for name in column_names]
