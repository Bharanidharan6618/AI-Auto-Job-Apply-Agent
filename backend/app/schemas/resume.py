from datetime import datetime

from pydantic import BaseModel, ConfigDict


class EducationEntry(BaseModel):
    degree_line: str
    institution_line: str | None = None
    years: list[int] = []


class ExperienceEntry(BaseModel):
    date_range: str
    start: str
    end: str
    lines: list[str] = []


class ParsedResume(BaseModel):
    """What the rule-based parser found. Missing items stay empty, never guessed."""

    parser_version: int = 1
    name: str | None = None
    email: str | None = None
    phone: str | None = None
    skills: list[str] = []
    education: list[EducationEntry] = []
    experience: list[ExperienceEntry] = []
    sections_found: list[str] = []
    warnings: list[str] = []


class ResumeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    original_filename: str
    size_bytes: int
    is_primary: bool
    created_at: datetime
    updated_at: datetime
    parsed_data: ParsedResume | None = None


class ResumeDetail(ResumeResponse):
    extracted_text: str | None = None