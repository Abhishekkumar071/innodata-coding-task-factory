"""SQLite tables (docs/IMPLEMENTATION.md §4.3). The DB is an index over ``artifacts/``."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class RunRow(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # run_id
    repo: Mapped[str] = mapped_column(String(64), default="pallets/click")
    base_commit: Mapped[str] = mapped_column(String(40))
    target_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16))  # queued|running|completed|failed
    llm_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    model_used: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TaskRow(Base):
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # task_id
    run_id: Mapped[str | None] = mapped_column(ForeignKey("runs.id"), nullable=True, index=True)
    axis: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(Text, default="")
    difficulty: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(32))  # TaskStatus
    target_files_json: Mapped[str] = mapped_column(Text, default="[]")
    fail_to_pass_count: Mapped[int] = mapped_column(Integer, default=0)
    pass_to_pass_count: Mapped[int] = mapped_column(Integer, default=0)
    repair_attempts: Mapped[int] = mapped_column(Integer, default=0)
    package_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    reject_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class ValidationRow(Base):
    __tablename__ = "validations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    mode: Mapped[str] = mapped_column(String(16))  # ValidationMode
    mutant_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reward: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str | None] = mapped_column(String(8), nullable=True)
    accepted: Mapped[bool] = mapped_column(Boolean, default=False)
    passed_feature: Mapped[int] = mapped_column(Integer, default=0)
    total_feature: Mapped[int] = mapped_column(Integer, default=0)
    passed_regression: Mapped[int] = mapped_column(Integer, default=0)
    total_regression: Mapped[int] = mapped_column(Integer, default=0)
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0)
    log_path: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
