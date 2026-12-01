"""加密工具：Fernet 密钥首次启动自生成，供供应商密钥落库时加密。

约定（AGENTS.md §2.5）：
- 密钥只存在 `data/.secret.key`（路径由 core/paths.py 给出），不进 git、不进日志。
- 接口一律只回打码值，明文只在本进程内存里出现。
- 密钥文件被换掉时解不开旧密文，此时**明确报错让人重填**，绝不静默当成空值——
  静默返回空会表现为「配置看着在、调用 401」，比直接报错难查得多。
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from app.core import paths
from app.core.errors import AppError, ErrorCode

logger = logging.getLogger("novel.crypto")


@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    """读取或生成密钥。进程内只做一次，换数据目录时由 reset_cache() 清掉。"""
    path = paths.secret_key_path()
    if path.exists():
        key = path.read_bytes().strip()
    else:
        key = Fernet.generate_key()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(key)
        try:
            # POSIX 上生效（600 = 只有本人可读写）；Windows 上基本无效，靠 data/ 目录权限兜底
            os.chmod(path, 0o600)
        except OSError:  # pragma: no cover - 极少数文件系统不支持
            logger.warning("无法收紧密钥文件权限：%s", path)
        logger.info("已生成加密密钥：%s", path)
    return Fernet(key)


def encrypt(plaintext: str) -> str:
    """明文字符串 → 密文。空串保持空串（表示「没配密钥」）。"""
    if not plaintext:
        return ""
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt(token: str) -> str:
    """密文 → 明文。解不开说明密钥被换过，报明确错误而不是返回空。"""
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise AppError(
            ErrorCode.PROVIDER_AUTH_FAILED,
            "存库的密钥解不开了（data/.secret.key 可能被换过）。请到「模型供应商」重填一次。",
            status_code=409,
        ) from exc


def mask(secret: str) -> str:
    """打码：留前 4 后 4，中间固定四个星。太短的直接全星，避免「等于没打码」。"""
    if not secret:
        return ""
    if len(secret) <= 10:
        return "****"
    return f"{secret[:4]}****{secret[-4:]}"


def reset_cache() -> None:
    """测试用：数据目录换掉后清缓存。"""
    _fernet.cache_clear()
