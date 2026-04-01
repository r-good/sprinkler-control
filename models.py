"""
SQLAlchemy ORM models.
No business logic here — this layer only describes the schema.
"""
from datetime import datetime, timezone
from sqlalchemy import (
    Boolean, DateTime, ForeignKey, Integer, Text
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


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

    program_zones: Mapped[list["ProgramZone"]] = relationship(back_populates="zone")
    run_logs:      Mapped[list["RunLog"]]      = relationship(back_populates="zone", cascade="all, delete-orphan")

    def __repr__(self) -> str:
        return f"<Zone id={self.id} name={self.name!r} pin={self.pin}>"


class Program(Base):
    """A named irrigation program: one cron trigger, ordered list of zones."""
    __tablename__ = "programs"

    id:         Mapped[int]      = mapped_column(Integer, primary_key=True)
    name:       Mapped[str]      = mapped_column(Text, nullable=False)
    cron_expr:  Mapped[str]      = mapped_column(Text, nullable=False)
    enabled:    Mapped[bool]     = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow, onupdate=_utcnow)

    zones:    Mapped[list["ProgramZone"]] = relationship(
        back_populates="program",
        cascade="all, delete-orphan",
        order_by="ProgramZone.position",
    )
    run_logs: Mapped[list["RunLog"]] = relationship(back_populates="program")

    @property
    def total_duration_s(self) -> int:
        return sum(pz.duration_s for pz in self.zones)

    def __repr__(self) -> str:
        return f"<Program id={self.id} name={self.name!r} cron={self.cron_expr!r}>"


class ProgramZone(Base):
    """One zone step within a Program. position is 0-based run order."""
    __tablename__ = "program_zones"

    id:         Mapped[int] = mapped_column(Integer, primary_key=True)
    program_id: Mapped[int] = mapped_column(Integer, ForeignKey("programs.id"), nullable=False)
    zone_id:    Mapped[int] = mapped_column(Integer, ForeignKey("zones.id"),    nullable=False)
    duration_s: Mapped[int] = mapped_column(Integer, nullable=False)
    position:   Mapped[int] = mapped_column(Integer, nullable=False)

    program: Mapped["Program"] = relationship(back_populates="zones")
    zone:    Mapped["Zone"]    = relationship(back_populates="program_zones")

    def __repr__(self) -> str:
        return f"<ProgramZone program={self.program_id} pos={self.position} zone={self.zone_id}>"


class RunLog(Base):
    __tablename__ = "run_logs"

    id:                Mapped[int]             = mapped_column(Integer, primary_key=True)
    zone_id:           Mapped[int]             = mapped_column(Integer, ForeignKey("zones.id"), nullable=False)
    program_id:        Mapped[int | None]      = mapped_column(Integer, ForeignKey("programs.id"), nullable=True)
    triggered_by:      Mapped[str]             = mapped_column(Text, nullable=False)   # "manual" | "program"
    started_at:        Mapped[datetime]        = mapped_column(DateTime, nullable=False)
    ended_at:          Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    actual_duration_s: Mapped[int | None]      = mapped_column(Integer, nullable=True)
    status:            Mapped[str]             = mapped_column(Text, nullable=False)   # running|completed|interrupted|error

    zone:    Mapped["Zone"]            = relationship(back_populates="run_logs")
    program: Mapped["Program | None"]  = relationship(back_populates="run_logs")

    def __repr__(self) -> str:
        return f"<RunLog id={self.id} zone_id={self.zone_id} status={self.status!r}>"
