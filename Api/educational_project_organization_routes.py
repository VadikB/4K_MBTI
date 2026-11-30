"""Service endpoint for test-only registration of Telegram project organizations."""

from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from Api import educational_project_organizations as registry
from Api.config import settings
from Api.database import get_connection
from Api.integration_assessment_configuration_routes import _require_integration_token

router = APIRouter(prefix="/integration/v1", tags=["telegram-projects"])


class ProjectOrganizationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_ref: str = Field(pattern=r"^project:[1-9][0-9]{0,18}$")
    project_code: str = Field(pattern=r"^PRJ-[0-9A-F]{12}$")


class ProjectOrganizationResponse(BaseModel):
    project_ref: str
    organization_ref: str
    status: Literal["created", "existing"]


@router.post("/educational-project-organizations", response_model=ProjectOrganizationResponse)
def register_project(
    payload: ProjectOrganizationRequest, authorization: str | None = Header(default=None)
):
    _require_integration_token(authorization)
    if not registry.registration_enabled(settings):
        raise HTTPException(503, detail="PROJECT_ORGANIZATION_REGISTRATION_DISABLED")
    try:
        with get_connection() as connection:
            organization_id, status = registry.register(
                connection, project_ref=payload.project_ref, project_code=payload.project_code
            )
            connection.commit()
    except ValueError as exc:
        if str(exc) != "PROJECT_ORGANIZATION_CONFLICT":
            raise
        raise HTTPException(409, detail="PROJECT_ORGANIZATION_CONFLICT") from exc
    return {
        "project_ref": payload.project_ref,
        "organization_ref": f"organization:{organization_id}",
        "status": status,
    }
