"""Configuration, project paths and logging.

Every path is resolved against DRONET_HOME (env var), which defaults to the
folder that contains the `dronet` package, never against the current directory.
"""

from __future__ import annotations

import logging
import os
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

HOME = Path(os.environ.get("DRONET_HOME") or Path(__file__).resolve().parent.parent).resolve()


def path(rel: str | Path) -> Path:
    """Resolve a project-relative path against DRONET_HOME."""
    p = Path(rel)
    return p if p.is_absolute() else HOME / p


OUTPUT_DIR = path("output")
OUTPUT_PHOTOS = OUTPUT_DIR / "photos"
THUMBS_DIR = OUTPUT_PHOTOS / "thumbs"
LOGS_DIR = path("logs")
DB_PATH = OUTPUT_DIR / "dronet.sqlite3"
REPORT_PATH = OUTPUT_DIR / "report.md"
PLAN_PATH = OUTPUT_DIR / "plan.md"


class Area(BaseModel):
    lat_min: float
    lat_max: float
    lon_min: float
    lon_max: float


class Config(BaseModel):
    llm_base_url: str = "http://localhost:11434/v1"
    text_model: str = "qwen3.5:9b"
    vision_model: str = "qwen3.5:9b"
    think: bool = False
    temperature: float = 0.3
    llm_timeout_s: float = 180
    language: str = "pl"
    photos_dir: str = "data/photos"
    kb_dir: str = "data/kb"
    num_drones: int = Field(3, ge=1)
    photo_interval_min_s: float = 10
    photo_interval_max_s: float = 20
    telemetry_interval_s: float = 1
    drone_speed_mps: float = 12
    sim_incident_sites: int = Field(4, ge=0)   # hidden incident sites in the simulated area
    sim_detect_radius_m: float = 400          # a drone this close to a site flies over and photographs it
    sim_revisit_s: float = 300                # the same drone photographs the same site again after this long
    sim_seed: int = 7                         # same sites after a restart
    area: Area
    base_lat: float
    base_lon: float
    merge_radius_m: float = 50
    min_confidence: float = 0.6
    mock_llm: bool = False
    open_dashboard_on_session: bool = True
    bridge_url: str = "http://127.0.0.1:8000"
    dashboard_url: str = "http://127.0.0.1:5173"
    bridge_dir: str = "../bridge"
    dashboard_dir: str = "../dashboard"
    autostart_services: bool = True
    publish_interval_s: float = 2.0
    operator_actions: bool = True              # apply waypoints / areas set on the dashboard map
    operator_poll_s: float = 1.0
    alert_min_severity: int = 4
    alert_on_people: bool = True
    desktop_notifications: bool = False
    chat_images: Literal["inline", "markdown", "both"] = "inline"


def load_config(file: str | Path | None = None) -> Config:
    file = path(file or os.environ.get("DRONET_CONFIG", "config.toml"))
    with open(file, "rb") as f:
        data = tomllib.load(f)
    if os.environ.get("DRONET_MOCK_LLM"):
        data["mock_llm"] = os.environ["DRONET_MOCK_LLM"].lower() in ("1", "true", "yes")
    return Config(**data)


def ensure_dirs() -> None:
    for d in (OUTPUT_DIR, OUTPUT_PHOTOS, THUMBS_DIR, LOGS_DIR):
        d.mkdir(parents=True, exist_ok=True)


def setup_logging(level: int = logging.INFO) -> None:
    """Log to logs/dronet.log only. stdout belongs to the ACP protocol."""
    ensure_dirs()
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    handler = logging.FileHandler(LOGS_DIR / "dronet.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    root.addHandler(handler)
    root.setLevel(level)
    for noisy in ("httpx", "httpx2", "httpcore", "httpcore2", "openai", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def write_atomic(target: Path, text: str) -> None:
    """Write via a temporary file + rename, so readers never see a half-written file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
