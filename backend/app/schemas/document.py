from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class GenerateRequest(BaseModel):
    job_id: int
    resume_id: int | None = Field(default=None, description="Defaults to your primary resume")
    acknowledge_data_use: bool = Field(
        default=False,
        description="Required on the Gemini free tier: Google may use submitted content to improve its products",
    )


Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


class AnswersRequest(GenerateRequest):
    questions: list[Question] = Field(min_length=1, max_length=10)


class DocumentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    resume_id: int
    job_id: int
    doc_type: str
    version: int
    model_name: str | None
    created_at: datetime


class DocumentResponse(DocumentSummary):
    content: str
    data: dict | None


class DocumentListResponse(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[DocumentSummary]


class LLMStatus(BaseModel):
    backend: str
    model: str
    tier: str
    configured: bool
    requires_data_use_acknowledgement: bool
    structured_output: bool