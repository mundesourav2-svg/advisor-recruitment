"""Settings, read once from the environment (or a git-ignored .env file)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

IST = ZoneInfo("Asia/Kolkata")
WEEKDAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]


def now() -> datetime:
    """Current India time. Tests replace this."""
    return datetime.now(IST)


def _list(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


@dataclass
class Config:
    mode: str = "simulated"
    api_key: str = field(default="", repr=False)  # never printed
    base_url: str = "https://api.voice.hunar.ai/external/v1"
    live_numbers: list[str] = field(default_factory=list)
    from_phone_number: str = ""
    public_base_url: str = ""
    app_password: str = field(default="", repr=False)
    window_start: str = "10:00"
    window_end: str = "19:00"
    call_days: list[str] = field(default_factory=lambda: WEEKDAYS[:6])
    company: str = "Demo Life Insurance"
    default_language: str = "HINDI"
    max_concurrent: int = 5
    max_attempts: int = 3
    retry_minutes: float = 180
    db_path: str = "recruitment.db"
    # Screening policy (the insurer's own rules, not legal advice)
    min_age: int = 18
    min_education: str = "10th pass"
    min_notice_hours: int = 4       # do not offer a visit sooner than this
    slots_per_call: int = 4         # how many visit options one call offers
    result_wait_minutes: int = 10   # how long to wait for a result after a call ends

    @property
    def live(self) -> bool:
        return self.mode == "live"

    def number_allowed(self, phone: str) -> bool:
        """In live mode only numbers the operator listed may be dialled."""
        return not self.live or "*" in self.live_numbers or phone in self.live_numbers

    def problems(self) -> list[str]:
        out = []
        if self.mode not in ("simulated", "live"):
            out.append("HUNAR_MODE must be 'simulated' or 'live'.")
        if self.live and not self.api_key:
            out.append("HUNAR_MODE=live needs HUNAR_API_KEY.")
        if self.public_base_url and not self.public_base_url.startswith("https://"):
            out.append("PUBLIC_BASE_URL must start with https://.")
        if self.live and self.public_base_url and not self.app_password:
            out.append("A public live app needs APP_PASSWORD, or anyone with the link could place calls.")
        return out


def load() -> Config:
    load_dotenv()
    e = os.environ.get
    mode = e("HUNAR_MODE", "simulated").strip().lower()
    # Each mode gets its own database file, so made-up candidates and agents never reach live mode.
    db = Path(e("DB_PATH", "recruitment.db"))
    return Config(
        mode=mode,
        api_key=e("HUNAR_API_KEY", "").strip(),
        base_url=e("HUNAR_BASE_URL", Config.base_url).rstrip("/"),
        live_numbers=_list(e("LIVE_NUMBERS", "")),
        from_phone_number=e("FROM_PHONE_NUMBER", "").strip(),
        public_base_url=e("PUBLIC_BASE_URL", "").strip().rstrip("/"),
        app_password=e("APP_PASSWORD", ""),
        window_start=e("CALL_WINDOW_START", "10:00"),
        window_end=e("CALL_WINDOW_END", "19:00"),
        call_days=[d.upper() for d in _list(e("CALL_DAYS", "MON,TUE,WED,THU,FRI,SAT"))],
        company=e("COMPANY_NAME", "Demo Life Insurance"),
        default_language=e("DEFAULT_LANGUAGE", "HINDI").upper(),
        max_concurrent=int(e("MAX_CONCURRENT_CALLS", "5")),
        max_attempts=int(e("MAX_ATTEMPTS", "3")),
        retry_minutes=float(e("RETRY_MINUTES", "180")),
        db_path=str(db.with_name(f"{db.stem}_{mode}{db.suffix}")),
    )
