"""LLM-powered metadata generation routes."""

from typing import Any

from ai.metadata_generator_models import (
    GeneratedMetadata,
    LlmMetadataDataSource,
    LlmMetadataMode,
)
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from src.api.deps import DatafeederSessionDep, GeorchestraContextDep, GroupIdsDep
from src.core.config import get_settings
from src.core.logging import get_logger
from src.core.security import AccessLevel, load_authorized_integrity_link
from src.services.ai_service import get_metadata_suggestions

logger = get_logger()

router = APIRouter(prefix="/llm", tags=["LLM"])


class GenerateMetadataRequest(BaseModel):
    """Request body for AI metadata generation."""

    mode: LlmMetadataMode = LlmMetadataMode.REGENERATE
    data_source: LlmMetadataDataSource = LlmMetadataDataSource.STAGING
    current_values: dict[str, Any] | None = None
    extra_context: str | None = None
    # Send statistics of the whole table instead of a few sample rows
    field_stats: bool = False


@router.post("/generate_metadata/{intlink_id}", response_model=GeneratedMetadata)
def generate_metadata_for_integrity_link(
    intlink_id: str,
    body: GenerateMetadataRequest,
    session: DatafeederSessionDep,
    geo_ctx: GeorchestraContextDep,
    group_ids: GroupIdsDep,
) -> GeneratedMetadata:
    """Generate AI-powered metadata suggestions for an integrity link.

    Args:
        intlink_id: Integrity link ID (UUID string)
        session: Database session dependency
        geo_ctx: geOrchestra security context
        group_ids: User's group IDs

    Returns:
        GeneratedMetadata with suggested title, abstract, keywords, topic categories,
        attribute descriptions, and temporal extent.

    Raises:
        HTTPException: 403 if user lacks access, 404 if integrity link not found,
                      400 if AI is disabled or staging table not available,
                      500 on internal errors
    """
    settings = get_settings()

    integrity_link, _ = load_authorized_integrity_link(
        intlink_id, AccessLevel.METADATA_WRITE, geo_ctx, session, group_ids
    )

    try:
        result = get_metadata_suggestions(
            integrity_link,
            settings,
            data_source=body.data_source,
            mode=body.mode,
            current_values=body.current_values,
            extra_context=body.extra_context,
            field_stats=body.field_stats,
        )
        return result

    except ValueError as e:
        # Validation errors (AI disabled, no staging table, etc.)
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to generate AI metadata for {intlink_id}",
        )
