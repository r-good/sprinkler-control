"""
SQLAlchemy ORM models.
No business logic here — this layer only describes the schema.
"""
from datetime import datetime, timezone
from sqlalchemy import (
    Boolean, DateTime, ForeignKey, Integer, Text, UniqueConstraint
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)  # store as naive UTC


class Base(DeclarativeBase):
    pass


class Zone(Base):
    __tablename__ = "zones"

    id:             Mapped[int]      = mapped_column(Integer, primary_key=True)
    name:           Mapped[str]      = mapped_column(Text, nullable=False)
    pin:            Mapped[int]      = mapped_column(Integer, nullable=False, unique=True)
    enabled:        Mapped[bool]     = mapped_column(Boolean, default=True, nullable=False)
    max_duration_s: Mapped[int]      = mapped_column(Integer, default=1800, nullable=False)
    created_at:     Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)

    schedules: Mapped[list["Schedule"]] = relationship(back_populates="zone", cascade="all, delete-orphan")
    run_logs:  Mapped[list["RunLog"]]   = relationship(back_populates="zone", cascade="all, delete-orphan")

    def __repr__(self) -> str:
        return f"<Zone id={self.id} name={self.name!r} pin={self.pin}>"


class Schedule(Base):
    __tablename__ = "schedules"

    id:         Mapped[int]      = mapped_column(Integer, primary_key=True)
    zone_id:    Mapped[int]      = mapped_column(Integer, ForeignKey("zones.id"), nullable=False)
    name:       Mapped[str]      = mapped_column(Text, nullable=False)
    cron_expr:  Mapped[str]      = mapped_column(Text, nullable=False)
    duration_s: Mapped[int]      = mapped_column(Integer, nullable=False)
    enabled:    Mapped[bool]     = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow, onupdate=_utcnow)

    zone:     Mapped["Zone"]          = relationship(back_populates="schedules")
    run_logs: Mapped[list["RunLog"]]  = relationship(back_populates="schedule")

    def __repr__(self) -> str:
        return f"<Schedule id={self.id} zone_id={self.zone_id} cron={self.cron_expr!r}>"


class RunLog(Base):
    __tablename__ = "run_logs"

    id:               Mapped[int]            = mapped_column(Integer, primary_key=True)
    zone_id:          Mapped[int]            = mapped_column(Integer, ForeignKey("zones.id"), nullable=False)
    schedule_id:      Mapped[int | None]     = mapped_column(Integer, ForeignKey("schedules.id"), nullable=True)
    triggered_by:     Mapped[str]            = mapped_column(Text, nullable=False)   # "manual" | "schedule"
    started_at:       Mapped[datetime]       = mapped_column(DateTime, nullable=False)
    ended_at:         Mapped[datetime | None]= mapped_column(DateTime, nullable=True)
    actual_duration_s:Mapped[int | None]     = mapped_column(Integer, nullable=True)
    status:           Mapped[str]            = mapped_column(Text, nullable=False)   # running|completed|interrupted|error

    zone:     Mapped["Zone"]             = relationship(back_populates="run_logs")
    schedule: Mapped["Schedule | None"]  = relationship(back_populates="run_logs")

    def __repr__(self) -> str:
        return f"<RunLog id={self.id} zone_id={self.zone_id} status={self.status!r}>"
