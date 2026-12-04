from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from aira.watch_rules import (
    DEFAULT_WATCH_EXCLUDE_KEYWORDS,
    parse_exclude_keywords,
    parse_watch_dirs,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"
ENV_LOCAL_FILE = PROJECT_ROOT / ".env.local"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(ENV_FILE, ENV_LOCAL_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    llm_timeout: int = 180
    llm_max_retries: int = 2

    workdir: Path = Path("workspace")
    watch_dirs: str = "inbox"
    watch_stable_seconds: float = 5.0
    watch_exclude_keywords: str = ",".join(DEFAULT_WATCH_EXCLUDE_KEYWORDS)
    auto_monitor: bool = True
    recycle_extracted_sources: bool = True
    auto_clean_junk: bool = False
    password_book_path: Path = Path(r"D:\password.txt")
    password_book_max_candidates: int = 100
    seven_zip_path: str = ""

    unpack_info_api_url: str = ""
    unpack_info_api_timeout: int = 20
    unpack_info_api_auto: bool = True

    webdav_url: str = ""
    webdav_username: str = ""
    webdav_password: str = ""
    webdav_root: str = ""
    webdav_verify_ssl: bool = True
    webdav_timeout: int = 120
    webdav_max_workers: int = 4
    webdav_skip_existing: bool = True

    @property
    def workdir_path(self) -> Path:
        return self.workdir.expanduser().resolve()

    def resolve_workdir_child(self, value: Path) -> Path:
        path = value.expanduser()
        if not path.is_absolute():
            path = self.workdir_path / path
        return path.resolve()

    @property
    def watch_dir_paths(self) -> list[Path]:
        directories = parse_watch_dirs(self.watch_dirs) or ["inbox"]
        paths: list[Path] = []
        for directory in directories:
            path = Path(directory).expanduser()
            if not path.is_absolute():
                path = self.workdir_path / path
            path = path.resolve()
            if path not in paths:
                paths.append(path)
        filtered: list[Path] = []
        for path in sorted(paths, key=lambda item: len(item.parts)):
            if any(path == parent or parent in path.parents for parent in filtered):
                continue
            filtered.append(path)
        return filtered or [self.workdir_path / "inbox"]

    @property
    def watch_exclude_list(self) -> list[str]:
        keywords = parse_exclude_keywords(self.watch_exclude_keywords)
        if not keywords:
            return list(DEFAULT_WATCH_EXCLUDE_KEYWORDS)
        return keywords

    @property
    def webdav_ready(self) -> bool:
        return bool(self.webdav_url.strip())

    def ensure_workdir(self) -> Path:
        path = self.workdir_path
        path.mkdir(parents=True, exist_ok=True)
        return path

    def ensure_watch_dirs(self) -> list[Path]:
        paths = self.watch_dir_paths
        for path in paths:
            path.mkdir(parents=True, exist_ok=True)
        return paths


@lru_cache
def get_settings() -> Settings:
    return Settings()
