"""Schema kiểm tra JSON do AI trả về."""
import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

TF = Literal["5m", "15m", "1H", "4H", "1D"]
_TF_MAP = {"5m": "5m", "15m": "15m", "1h": "1H", "4h": "4H", "1d": "1D"}


def _num(v):
    if isinstance(v, str):
        m = re.search(r"-?\d+(?:\.\d+)?", v.replace(",", ""))
        if not m:
            raise ValueError("không phải số")
        return float(m.group())
    return v


class SettingsIn(BaseModel):
    capital: float = Field(gt=0, le=1e9)
    margin: float = Field(gt=0, le=1e9)
    max_leverage: int = Field(ge=1, le=125)
    sizing_mode: Literal["fixed", "risk"] = "risk"
    max_risk_pct: float = Field(default=2.0, gt=0, le=20)
    reset: bool = False


class Factor(BaseModel):
    name: str
    note: str = ""
    direction: Literal["up", "down"]
    weight: Literal["strong", "medium", "weak"] = "medium"

    @field_validator("direction", "weight", mode="before")
    @classmethod
    def _lower(cls, v):
        v = str(v).strip().lower()
        return {"bullish": "up", "tăng": "up", "bearish": "down", "giảm": "down"}.get(v, v)


class MacroOut(BaseModel):
    score: int
    bias: Literal["bullish", "bearish", "neutral"]
    summary: str
    factors: list[Factor] = []

    @field_validator("score", mode="before")
    @classmethod
    def _score(cls, v):
        return max(0, min(100, round(float(_num(v)))))

    @field_validator("bias", mode="before")
    @classmethod
    def _bias(cls, v):
        return str(v).strip().lower()


class StrategyIn(BaseModel):
    name: str
    timeframe: TF
    side: Literal["long", "short"]
    entry_type: Literal["limit", "market"] = "limit"
    entry_low: float
    entry_high: float
    take_profit_1: float
    take_profit_2: float
    stop_loss: float
    leverage: int = 5
    confidence: int = 50
    risk_pct: float | None = None
    valid_hours: float | None = None
    reasons: list[str] = []

    @field_validator("timeframe", mode="before")
    @classmethod
    def _tf(cls, v):
        return _TF_MAP.get(str(v).strip().lower(), v)

    @field_validator("side", "entry_type", mode="before")
    @classmethod
    def _side(cls, v):
        return str(v).strip().lower()

    @field_validator("entry_low", "entry_high", "take_profit_1", "take_profit_2", "stop_loss", "valid_hours", "risk_pct", mode="before")
    @classmethod
    def _f(cls, v):
        return _num(v)

    @field_validator("leverage", "confidence", mode="before")
    @classmethod
    def _i(cls, v):
        return round(float(_num(v)))
