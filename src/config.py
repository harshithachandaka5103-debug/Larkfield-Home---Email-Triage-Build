"""Runtime configuration, all values from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


def _env_path(name: str, default: Path) -> Path:
    raw = os.getenv(name)
    return Path(raw).expanduser() if raw else default


@dataclass(frozen=True)
class Config:
    port: int
    data_dir: Path
    catalog_path: Path
    database_path: Path
    llm_enabled: bool
    proxy_url: str
    token: str
    model: str
    input_price_per_1m: float
    output_price_per_1m: float
    llm_timeout_s: float
    damage_extension: bool

    @classmethod
    def load(cls) -> "Config":
        token = os.getenv("CADRA_TOKEN", "").strip()
        llm_enabled = _env_bool("LLM_ENABLED", bool(token))
        return cls(
            port=int(os.getenv("PORT", "8000")),
            data_dir=_env_path("DATA_DIR", BASE_DIR / "assessment_data"),
            catalog_path=_env_path("CATALOG_PATH", BASE_DIR / "var" / "catalog.json"),
            database_path=_env_path("DATABASE_PATH", BASE_DIR / "var" / "app.db"),
            llm_enabled=llm_enabled,
            proxy_url=os.getenv("CADRA_PROXY_URL", "https://proxy.cadra.info/v1").rstrip("/"),
            token=token,
            model=os.getenv("CADRA_MODEL", "cadra"),
            input_price_per_1m=_env_float("LLM_INPUT_PRICE_PER_1M", 0.60),
            output_price_per_1m=_env_float("LLM_OUTPUT_PRICE_PER_1M", 2.40),
            llm_timeout_s=_env_float("LLM_TIMEOUT_S", 30.0),
            damage_extension=_env_bool("ENABLE_DAMAGE_EXTENSION", True),
        )
