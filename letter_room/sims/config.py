import os
from dataclasses import dataclass

SERVICES = ("stockroom", "workshop", "sleigh")


def _range_ms(raw: str) -> tuple[float, float]:
    lo, _, hi = raw.partition("-")
    return float(lo) / 1000, float(hi or lo) / 1000


@dataclass(frozen=True)
class SimConfig:
    service: str
    database_url: str
    hang_s: float = 45.0  # timeout / lost response: longer than any client timeout
    slow_s: float = 4.0  # slow: shorter than any client timeout
    retry_after_s: int = 1  # Retry-After sent with the rate_limit fault
    base_latency_s: tuple[float, float] = (0.0, 0.0)
    bookings_per_minute: int = 6

    @classmethod
    def from_env(cls, service: str | None = None) -> "SimConfig":
        service = service or os.environ["SERVICE"]
        if service not in SERVICES:
            raise ValueError(f"SERVICE must be one of {SERVICES}, got {service!r}")
        e = os.environ.get
        return cls(
            service=service,
            database_url=e(
                "DATABASE_URL", "postgresql://letterroom:letterroom@localhost:5432/letterroom"
            ),
            hang_s=float(e("SIM_HANG_S", "45")),
            slow_s=float(e("SIM_SLOW_S", "4")),
            retry_after_s=int(e("SIM_RETRY_AFTER_S", "1")),
            base_latency_s=_range_ms(e("SIM_BASE_LATENCY_MS", "0")),
            bookings_per_minute=int(e("SLEIGH_BOOKINGS_PER_MINUTE", "6")),
        )
