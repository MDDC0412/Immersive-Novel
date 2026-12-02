"""应用配置：唯一读取环境变量的地方。

约定：
- 所有配置项集中在此，其他模块只允许 `from app.config import settings`。
- 留空 = 该能力不可用，由 `services/capability.py` 统一判断降级，业务代码不做特判。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# 仓库根 = backend/app/config.py 往上三层。.env 一直放仓库根（见 .gitignore 与 docker-compose），
# 但后端通常是从 backend/ 目录启动的，pydantic-settings 默认只按 CWD 找 .env，
# 结果就是「配置文件明明在，却一个值都没读到」。这里两个位置都读，CWD 的优先。
REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env", ".env"),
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
    # 后台任务的 worker 数。慢的是网络（LLM/Embedding），不是 CPU：
    # 实测《三体》索引里 chunk 合计 2.6s、embed 12.6s，而 summary 合计 609.7s。
    # 调大能把「等 LLM」的时间叠起来，但同类任务另有信号量限流（见 workers/queue.py）。
    app_job_concurrency: int = 6
    # 预算的「日/周/月」按这个时区切分自然日 / ISO 周 / 自然月。
    # 花费仍以 UTC 入库（AGENTS.md §2.6），只有周期边界用本地时区算。
    app_timezone: str = "Asia/Shanghai"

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
        """数据根目录：uploads / audio / images / app.db / .secret.key 都在其下。

        相对路径一律**相对仓库根**解析，不相对进程 CWD。
        否则「从 backend/ 启动」和「从仓库根启动」会各自产生一份 data/，
        备份、Docker 挂载、删书清理就全对不上了（踩过这个坑）。
        """
        raw = str(self.app_data_dir).strip()
        path = Path(raw) if raw else REPO_ROOT / "data"
        if not path.is_absolute():
            # 允许 "data" 或 "./data"：统一挂到仓库根下
            normalized = Path(*[p for p in path.parts if p not in (".", "..")])
            path = REPO_ROOT / normalized
        return path.resolve()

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
