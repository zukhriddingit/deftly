import math
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Timeouts:
    local: float = 8
    cloud: float = 15
    step_ack: float = 5
    confirm: float = 30

    @classmethod
    def from_env(cls):
        values = {}
        for field, default in vars(cls()).items():
            name = f"HANDIWORK_{field.upper()}_TIMEOUT_S"
            try:
                value = float(os.getenv(name, default))
                if not math.isfinite(value) or value <= 0:
                    raise ValueError
            except ValueError:
                raise ValueError(f"{name} must be a finite positive number") from None
            values[field] = value
        return cls(**values)
