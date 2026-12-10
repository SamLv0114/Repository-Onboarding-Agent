from typing import Literal

from pydantic import BaseModel, Field

from app.models.dependencies import DependencyReview

RepositoryStatus = Literal[
    "ready",
    "not_onboarded",
    "queued",
    "cloning",
    "onboarding",
    "refreshing",
    "failed",
]


class OnboardingProgress(BaseModel):
    done: int = Field(default=0, ge=0)
    total: int = Field(default=0, ge=0)


class RefreshSummary(BaseModel):
    base_commit: str
    valid_claims: int
    stale_claims: int
    unknown_claims: int
    rebuilt_files: int
    dependency_changes: list[DependencyReview] = Field(default_factory=list)
    dependency_review_claims: int = 0


class RepositorySummary(BaseModel):
    repository_id: str
    name: str
    url: str | None = None
    snapshot_id: str
    source_available: bool
    memory_available: bool
    status: RepositoryStatus
    progress: OnboardingProgress | None = None
    error: str | None = None
    can_refresh: bool = False
    last_refresh: RefreshSummary | None = None


class AddRepositoryRequest(BaseModel):
    url: str = Field(min_length=1, max_length=300)
