"""测试环境：把数据目录指到临时目录，避免污染真实 data/。"""

from __future__ import annotations

import os
import tempfile
import time

import pytest

# 必须在导入 app.config 之前设置——settings 在模块导入时就固化了路径
os.environ["APP_DATA_DIR"] = tempfile.mkdtemp(prefix="novel-test-")
os.environ["APP_ENV"] = "test"

# 仓库根有开发用的 .env（含真实凭据），这里逐个清空供应商种子，
# 否则测试会去连真实服务，且「未配置能力」的用例会全部失效。
# pydantic-settings 里环境变量的优先级高于 .env 文件。
for _name in (
    "SEED_LLM_BASE_URL",
    "SEED_LLM_API_KEY",
    "SEED_LLM_MODEL",
    "SEED_EMBED_BASE_URL",
    "SEED_EMBED_API_KEY",
    "SEED_EMBED_MODEL",
    "SEED_RERANK_BASE_URL",
    "SEED_RERANK_API_KEY",
    "SEED_RERANK_MODEL",
    "SEED_TTS_BASE_URL",
    "SEED_TTS_API_KEY",
    "SEED_TTS_MODEL",
    "SEED_IMAGE_BASE_URL",
    "SEED_IMAGE_API_KEY",
    "SEED_IMAGE_MODEL",
):
    os.environ[_name] = ""


@pytest.fixture
def wait_job():
    """等一个后台任务落终态；删书之类的接口现在返回 202 + job_id。"""

    def _wait(client, job_id: int, timeout: float = 20.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            response = client.get(f"/api/jobs/{job_id}")
            if response.status_code != 200:
                raise AssertionError(f"任务 {job_id} 查询失败：{response.text}")
            body = response.json()
            if body["status"] in ("done", "failed", "canceled"):
                return body
            time.sleep(0.05)
        raise AssertionError(f"任务 {job_id} 超时未完成")

    return _wait
