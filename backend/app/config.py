"""应用配置：唯一读取环境变量的地方。

约定：
- 所有配置项集中在此，其他模块只允许 `from app.config import settings`。
- 留空 = 该能力不可用，由 `services/capability.py` 统一判断降级，业务代码不做特判。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---- 应用 ----
    app_env: str = "dev"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    app_data_dir: Path = Path("data")
    log_level: str = "INFO"

    # ---- 鉴权 ----
    app_access_password_hash: str = ""
    app_secret_key: str = ""
    app_public_origin: str = ""

    # ---- 供应商种子（仅首次启动写入数据库，之后以界面为准） ----
    seed_llm_base_url: str = ""
    seed_llm_api_key: str = ""
    seed_llm_model: str = ""

    seed_embed_base_url: str = ""
    seed_embed_api_key: str = ""
    seed_embed_model: str = ""

    seed_rerank_base_url: str = ""
    seed_rerank_api_key: str = ""
    seed_rerank_model: str = ""

    seed_tts_base_url: str = ""
    seed_tts_api_key: str = ""
    seed_tts_model: str = ""

    seed_image_base_url: str = ""
    seed_image_api_key: str = ""
    seed_image_model: str = ""

    @property
    def data_dir(self) -> Path:
        return self.app_data_dir.resolve()

    @property
    def is_dev(self) -> bool:
        return self.app_env.lower() in {"dev", "development", "local"}

    @property
    def cors_origins(self) -> list[str]:
        origins = [
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            f"http://127.0.0.1:{self.app_port}",
            f"http://localhost:{self.app_port}",
        ]
        if self.app_public_origin:
            origins.append(self.app_public_origin.rstrip("/"))
        return origins


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
