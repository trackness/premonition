from datetime import datetime

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class CalibrationEntry(Base):
    __tablename__ = "calibration_entry"

    gameweek_id: Mapped[int] = mapped_column(
        ForeignKey("gameweek.id"), primary_key=True
    )
    projected_points: Mapped[float]
    actual_points: Mapped[float]
    rmse: Mapped[float]
    regret: Mapped[float]
    recorded_at: Mapped[datetime]
