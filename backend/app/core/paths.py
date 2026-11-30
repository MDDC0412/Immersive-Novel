"""data/ 目录的唯一入口。

硬约束（AGENTS.md §2.10）：任何模块都不得自己拼路径，一律走这里。
这样「换数据目录」只需要改一处，也保证所有落盘都在 data/ 之内。
"""

from __future__ import annotations

from pathlib import Path

from app.config import settings


def data_dir() -> Path:
    return settings.data_dir


def db_path() -> Path:
    return data_dir() / "app.db"


def uploads_dir() -> Path:
    return data_dir() / "uploads"


def audio_dir() -> Path:
    return data_dir() / "audio"


def images_dir() -> Path:
    return data_dir() / "images"


def secret_key_path() -> Path:
    return data_dir() / ".secret.key"


def log_dir() -> Path:
    return data_dir() / "logs"


def ensure_dirs() -> None:
    """启动时调用一次，幂等。"""
    for path in (data_dir(), uploads_dir(), audio_dir(), images_dir(), log_dir()):
        path.mkdir(parents=True, exist_ok=True)


def rel_to_data(path: Path) -> str:
    """数据库里存相对路径，避免绝对路径写进库导致迁移困难。"""
    return path.resolve().relative_to(data_dir()).as_posix()
