from pydantic import BaseModel, Field


class DependencyReview(BaseModel):
    package: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    previous_version: str | None = Field(
        default=None, pattern=r"^[0-9][0-9a-zA-Z.!+_-]*$"
    )
    current_version: str | None = Field(
        default=None, pattern=r"^[0-9][0-9a-zA-Z.!+_-]*$"
    )
    importing_paths: list[str] = Field(default_factory=list)
    affected_paths: list[str] = Field(default_factory=list)
