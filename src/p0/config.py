"""Runtime configuration for p0 Ground Segment (safe dry-run by default)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    base_url: str = "https://space-race.durableintel.com"
    api_token: str = ""
    db_path: Path = Path("data/p0_ground.sqlite3")
    dry_run: bool = True
    # DSN free-tier quotas per 8-tick window (v18.3 SKILL.md)
    compact_free_per_8t: int = 6
    full_free_per_8t: int = 2
    # Action safety limits
    max_actions_per_batch: int = 64
    max_launches_per_tick: int = 4
    http_timeout_s: float = 20.0
    ws_backoff_min_s: float = 0.5
    ws_backoff_max_s: float = 5.0

    @classmethod
    def from_env(cls, *, dry_run: bool | None = None, db_path: str | Path | None = None) -> "Config":
        env_dry = os.environ.get("P0_DRY_RUN", "true").strip().lower() not in {"0", "false", "no"}
        resolved_dry = env_dry if dry_run is None else dry_run
        resolved_db = Path(db_path) if db_path is not None else Path(os.environ.get("P0_DB_PATH", "data/p0_ground.sqlite3"))
        return cls(
            base_url=os.environ.get("SPACERACE_BASE_URL", "https://space-race.durableintel.com").rstrip("/"),
            api_token=os.environ.get("SPACERACE_API_TOKEN", "").strip(),
            db_path=resolved_db,
            dry_run=resolved_dry,
        )

    @property
    def ws_base_url(self) -> str:
        if self.base_url.startswith("https://"):
            return "wss://" + self.base_url[len("https://") :]
        if self.base_url.startswith("http://"):
            return "ws://" + self.base_url[len("http://") :]
        return self.base_url
