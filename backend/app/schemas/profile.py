from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.constants import TARGET_ROLES

ExperienceLevel = Literal["fresher", "junior", "mid", "senior"]


class Education(BaseModel):
    degree: str = Field(min_length=2, max_length=150)
    institution: str = Field(min_length=2, max_length=200)
    field_of_study: str | None = Field(default=None, max_length=150)
    start_year: int = Field(ge=1950, le=2100)
    end_year: int | None = Field(default=None, ge=1950, le=2100)

    @model_validator(mode="after")
    def check_years(self):
        if self.end_year is not None and self.end_year < self.start_year:
            raise ValueError("end_year cannot be before start_year")
        return self


class Experience(BaseModel):
    title: str = Field(min_length=2, max_length=150)
    company: str = Field(min_length=2, max_length=200)
    start_date: date
    end_date: date | None = None
    description: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def check_dates(self):
        if self.end_date is not None and self.end_date < self.start_date:
            raise ValueError("end_date cannot be before start_date")
        return self


def _clean_unique(values: list[str], lower: bool = False) -> list[str]:
    seen, result = set(), []
    for value in values:
        value = " ".join(value.split())
        value = value.lower() if lower else value
        if value and value.lower() not in seen:
            seen.add(value.lower())
            result.append(value)
    return result


class ProfileFields(BaseModel):
    """Validation shared by create and update."""

    phone: str | None = Field(default=None, max_length=30)
    location: str | None = Field(default=None, max_length=150)
    headline: str | None = Field(default=None, max_length=200)
    summary: str | None = Field(default=None, max_length=3000)
    experience_years: float | None = Field(default=None, ge=0, le=50)
    experience_level: ExperienceLevel | None = None
    preferred_roles: list[str] | None = Field(default=None, min_length=1, max_length=10)
    preferred_locations: list[str] | None = Field(default=None, max_length=10)
    skills: list[str] | None = Field(default=None, max_length=50)
    education: list[Education] | None = Field(default=None, max_length=10)
    experience: list[Experience] | None = Field(default=None, max_length=20)

    @field_validator("preferred_roles")
    @classmethod
    def check_roles(cls, roles):
        if roles is None:
            return roles
        allowed = {r.lower(): r for r in TARGET_ROLES}
        cleaned = _clean_unique(roles)
        unknown = [r for r in cleaned if r.lower() not in allowed]
        if unknown:
            raise ValueError(f"unsupported roles; choose from {list(TARGET_ROLES)}")
        return [allowed[r.lower()] for r in cleaned]

    @field_validator("preferred_locations")
    @classmethod
    def check_locations(cls, locations):
        if locations is None:
            return locations
        cleaned = _clean_unique(locations)
        if any(len(x) < 2 or len(x) > 100 for x in cleaned):
            raise ValueError("each location must be 2-100 characters")
        return cleaned

    @field_validator("skills")
    @classmethod
    def check_skills(cls, skills):
        if skills is None:
            return skills
        cleaned = _clean_unique(skills, lower=True)
        if any(len(x) > 50 for x in cleaned):
            raise ValueError("each skill must be at most 50 characters")
        return cleaned


class ProfileCreate(ProfileFields):
    experience_level: ExperienceLevel
    preferred_roles: list[str] = Field(min_length=1, max_length=10)
    preferred_locations: list[str] = Field(default_factory=list, max_length=10)
    skills: list[str] = Field(default_factory=list, max_length=50)
    education: list[Education] = Field(default_factory=list, max_length=10)
    experience: list[Experience] = Field(default_factory=list, max_length=20)


class ProfileUpdate(ProfileFields):
    """All fields optional: only the fields you send are changed."""


class ProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    phone: str | None
    location: str | None
    headline: str | None
    summary: str | None
    experience_years: float | None
    experience_level: str | None
    preferred_roles: list[str]
    preferred_locations: list[str]
    skills: list[str]
    education: list[Education]
    experience: list[Experience]

    @field_validator(
        "preferred_roles", "preferred_locations", "education", "experience",
        mode="before",
    )
    @classmethod
    def none_to_empty(cls, value):
        return value or []

    @field_validator("skills", mode="before")
    @classmethod
    def skill_names(cls, value):
        return sorted(getattr(s, "name", s) for s in value)