"""把场景 + 一致性档位拼成最终提示词。

三档来自需求 §3.9：
- `ambient`   氛围插画：只画环境与意境，规避人脸。首版默认，最不容易翻车。
- `character` 角色卡：文本锁外貌 + 固定 seed，弱一致性。
- `reference` 参考图锁定：需要图像模型支持图生图，做不到就由调用方降级回 ambient。

提示词一律用英文：主流图像模型对英文构图词的理解明显更稳（摘要产出的 visual_prompt 本来就是英文）。
"""

from __future__ import annotations

import hashlib

TIERS: tuple[str, ...] = ("ambient", "character", "reference")

# 各档位的固定后缀。写成常量而不是拼在场景文案里，方便以后调风格只改一处。
_SUFFIX: dict[str, str] = {
    "ambient": (
        "cinematic atmospheric illustration, wide establishing shot, "
        "no close-up faces, muted cinematic color grading, soft volumetric light, "
        "high detail, 16:9 composition, no text, no watermark"
    ),
    "character": (
        "cinematic illustration, consistent character design with fixed facial features, "
        "full-body composition, soft volumetric light, high detail, no text, no watermark"
    ),
    "reference": (
        "cinematic illustration, keep the character's appearance exactly as in the reference image, "
        "same face and costume, soft volumetric light, high detail, no text, no watermark"
    ),
}

_MAX_PROMPT_CHARS = 900


def stable_seed(book_id: int, entity_key: str) -> int:
    """同一角色在整本书里用同一个 seed（弱一致性），不同书互不影响。"""
    digest = hashlib.sha256(f"{book_id}:{entity_key}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % (2**31 - 1)


def build(
    prompt: str,
    *,
    tier: str = "ambient",
    style: str = "",
    cast: list[tuple[str, str]] | None = None,
) -> str:
    """拼接最终提示词；未知档位按 ambient 处理（降级不报错）。

    `cast` 是「角色名 + 英文外貌描述」；只有 character / reference 档位才拼进去
    （ambient 明确不画人脸，拼了反而容易出人脸）。
    """
    head = ", ".join(part for part in ((prompt or "").strip(), (style or "").strip()) if part)
    people = ""
    if tier in ("character", "reference") and cast:
        lines = []
        for name, appearance in cast:
            detail = appearance.strip() or name
            lines.append(f"{name} — {detail}")
        people = "Characters: " + "; ".join(lines) + ". "
    suffix = _SUFFIX.get(tier, _SUFFIX["ambient"])
    text = f"{head}. {people}{suffix}" if head else f"{people}{suffix}"
    return text[:_MAX_PROMPT_CHARS]
