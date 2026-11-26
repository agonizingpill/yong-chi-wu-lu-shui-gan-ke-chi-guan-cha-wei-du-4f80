from datetime import datetime

from sqlalchemy import (Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String, UniqueConstraint,
                        func)
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class Wave(Base):
    __tablename__ = "waves"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(18), unique=True)
    title: Mapped[str] = mapped_column(String(80))
    form_id: Mapped[int] = mapped_column(ForeignKey("forms.id"))
    state: Mapped[str] = mapped_column(String(16))
    next_wave_id: Mapped[int | None] = mapped_column(ForeignKey("waves.id"), unique=True)
    # 收卷前把班组固定到拟合或留验；未设置时整轮按原有方式合并拟合。
    split_planned: Mapped[bool] = mapped_column(Boolean, default=False)


class Cohort(Base):
    __tablename__ = "cohorts"
    __table_args__ = (
        UniqueConstraint("wave_id", "code", name="unique_observation_cohort"),
        CheckConstraint("planned BETWEEN 8 AND 200", name="observation_cohort_plan"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    wave_id: Mapped[int] = mapped_column(ForeignKey("waves.id"), index=True)
    code: Mapped[str] = mapped_column(String(16))
    label: Mapped[str] = mapped_column(String(60))
    planned: Mapped[int] = mapped_column(Integer)
    # 整堂课一起进拟合或一起留验，不在一堂课内部拆卷。
    split: Mapped[str | None] = mapped_column(String(10))


class WaveSeal(Base):
    """一次封存只认封存瞬间已经收下的答卷；用递增主键上界固定快照。"""

    __tablename__ = "wave_seals"
    __table_args__ = (
        UniqueConstraint("wave_id", "side", name="one_seal_per_holdout_side"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    wave_id: Mapped[int] = mapped_column(ForeignKey("waves.id"), index=True)
    side: Mapped[str] = mapped_column(String(10))
    max_survey_id: Mapped[int] = mapped_column(Integer)
    survey_count: Mapped[int] = mapped_column(Integer)
    sealed_by: Mapped[str] = mapped_column(String(32))
    sealed_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
