import enum
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    JSON,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, CreatedAtMixin, TimestampMixin


class DocumentType(str, enum.Enum):
    resume = "resume"
    cover_letter = "cover_letter"
    application_answers = "application_answers"


class ApplicationStatus(str, enum.Enum):
    draft = "draft"
    awaiting_approval = "awaiting_approval"
    approved = "approved"
    submitted = "submitted"
    failed = "failed"
    interview = "interview"
    offer = "offer"
    rejected = "rejected"
    withdrawn = "withdrawn"


class GeneratedDocument(TimestampMixin, Base):
    __tablename__ = "generated_documents"
    __table_args__ = (
        UniqueConstraint("resume_id", "job_id", "doc_type", "version"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    resume_id: Mapped[int] = mapped_column(
        ForeignKey("resumes.id", ondelete="CASCADE")
    )
    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), index=True
    )
    doc_type: Mapped[str] = mapped_column(String(30))  # values of DocumentType
    version: Mapped[int] = mapped_column(default=1)
    content: Mapped[str] = mapped_column(Text)
    data: Mapped[dict | None] = mapped_column(JSON)
    model_name: Mapped[str | None] = mapped_column(String(100))
    storage_path: Mapped[str | None] = mapped_column(String(500))


class Application(TimestampMixin, Base):
    __tablename__ = "applications"
    __table_args__ = (
        UniqueConstraint("user_id", "job_id"),
        CheckConstraint(
            "submitted_at IS NULL OR approved_at IS NOT NULL",
            name="approval_before_submit",
        ),
        Index("ix_applications_user_status", "user_id", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    resume_id: Mapped[int | None] = mapped_column(
        ForeignKey("resumes.id", ondelete="SET NULL")
    )
    tailored_resume_id: Mapped[int | None] = mapped_column(
        ForeignKey("generated_documents.id", ondelete="SET NULL")
    )
    cover_letter_id: Mapped[int | None] = mapped_column(
        ForeignKey("generated_documents.id", ondelete="SET NULL")
    )
    status: Mapped[ApplicationStatus] = mapped_column(
        Enum(ApplicationStatus), default=ApplicationStatus.draft
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime)  # first reply from the employer

    user: Mapped["User"] = relationship(back_populates="applications")
    job: Mapped["Job"] = relationship()
    answers: Mapped[list["ApplicationAnswer"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ApplicationAnswer.position",
    )
    logs: Mapped[list["ApplicationLog"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True
    )


class ApplicationAnswer(TimestampMixin, Base):
    __tablename__ = "application_answers"
    __table_args__ = (UniqueConstraint("application_id", "position"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE")
    )
    position: Mapped[int]
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str | None] = mapped_column(Text)


class ApplicationLog(CreatedAtMixin, Base):
    __tablename__ = "application_logs"
    __table_args__ = (
        Index("ix_application_logs_app_time", "application_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE")
    )
    event: Mapped[str] = mapped_column(String(50))
    message: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(10), default="system", server_default="system")