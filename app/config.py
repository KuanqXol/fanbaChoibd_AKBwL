from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SOURCE_DIR = Path.home() / "AKB48"
DEFAULT_MAX_FILE_BYTES = 1024 * 1024 * 1024  # 1 GiB
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_WATCH_INTERVAL_SECONDS = 25


def _default_data_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "LuyAKB"
    return Path.home() / ".luy_akb"


@dataclass(frozen=True)
class AppConfig:
    source_dir: Path
    data_dir: Path
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    watch_interval_seconds: int = DEFAULT_WATCH_INTERVAL_SECONDS
    config_file: Path | None = None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "luy_akb.db"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def posters_dir(self) -> Path:
        return self.cache_dir / "posters"

    @property
    def excel_previews_dir(self) -> Path:
        return self.cache_dir / "excel_previews"

    @property
    def covers_dir(self) -> Path:
        return self.data_dir / "covers"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    def ensure_data_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.posters_dir.mkdir(parents=True, exist_ok=True)
        self.excel_previews_dir.mkdir(parents=True, exist_ok=True)
        self.covers_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)


def load_config(
    source_dir: str | Path | None = None,
    data_dir: str | Path | None = None,
    max_file_bytes: int | None = None,
    watch_interval_seconds: int | None = None,
    config_path: str | Path | None = None,
) -> AppConfig:
    """Load configuration with precedence: explicit args > env vars > config.local.json > defaults."""
    cfg_file = Path(config_path) if config_path else (REPO_ROOT / "config.local.json")
    file_data: dict = {}
    used_cfg_file: Path | None = None
    if cfg_file.exists():
        try:
            file_data = json.loads(cfg_file.read_text(encoding="utf-8"))
            used_cfg_file = cfg_file
        except (OSError, json.JSONDecodeError):
            file_data = {}

    raw_source = (
        str(source_dir)
        if source_dir is not None
        else os.environ.get("LUY_AKB_SOURCE_DIR")
        or file_data.get("source_dir")
        or str(DEFAULT_SOURCE_DIR)
    )
    raw_data = (
        str(data_dir)
        if data_dir is not None
        else os.environ.get("LUY_AKB_DATA_DIR")
        or file_data.get("data_dir")
        or str(_default_data_dir())
    )

    if max_file_bytes is not None:
        resolved_max = int(max_file_bytes)
    elif os.environ.get("LUY_AKB_MAX_FILE_BYTES"):
        resolved_max = int(os.environ["LUY_AKB_MAX_FILE_BYTES"])
    elif file_data.get("max_file_bytes"):
        resolved_max = int(file_data["max_file_bytes"])
    else:
        resolved_max = DEFAULT_MAX_FILE_BYTES

    host = os.environ.get("LUY_AKB_HOST") or file_data.get("host") or DEFAULT_HOST
    port = int(os.environ.get("LUY_AKB_PORT") or file_data.get("port") or DEFAULT_PORT)

    if watch_interval_seconds is not None:
        resolved_watch = max(0, int(watch_interval_seconds))
    elif os.environ.get("LUY_AKB_WATCH_INTERVAL") is not None:
        resolved_watch = max(0, int(os.environ["LUY_AKB_WATCH_INTERVAL"]))
    elif "watch_interval_seconds" in file_data and file_data["watch_interval_seconds"] is not None:
        resolved_watch = max(0, int(file_data["watch_interval_seconds"]))
    else:
        resolved_watch = DEFAULT_WATCH_INTERVAL_SECONDS

    return AppConfig(
        source_dir=Path(raw_source),
        data_dir=Path(raw_data),
        max_file_bytes=resolved_max,
        host=host,
        port=port,
        watch_interval_seconds=resolved_watch,
        config_file=used_cfg_file,
    )
