from sqlalchemy import JSON, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin


class WorkflowRun(TimestampMixin, Base):
    """One execution of the multi-agent workflow. `state` is the checkpoint:
    it is saved after every step, so a run can continue after a server restart."""

    __tablename__ = "workflow_runs"
    __table_args__ = (Index("ix_workflow_runs_user_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    resume_id: Mapped[int | None] = mapped_column(ForeignKey("resumes.id", ondelete="SET NULL"))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(20), index=True)
    current_step: Mapped[str | None] = mapped_column(String(50))
    state: Mapped[dict] = mapped_column(JSON)