"""场景表、回填、优先级队列、失败占位、导出。

原则和索引层测试一致：用真实 DB + 真实 SQLite，不 mock。
生图本身不在这里真连（没有图像服务时它会优雅失败），那是端到端验证的事。
"""

from __future__ import annotations

import io
import json
import sqlite3
import zipfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.core import paths
from app.core.errors import AppError, ErrorCode
from app.db.models import (
    Chapter,
    ChapterSummary,
    ImageAsset,
    Provider,
    ReadingProgress,
    Scene,
)
from app.db.session import SessionLocal, init_db
from app.main import app
from app.schemas.providers import ProviderIn
from app.services.images import cast as cast_service
from app.services.images import prompt as prompt_builder
from app.services.images import scenes as scene_service
from app.services.images import service as image_service
from app.workers.queue import DEFAULT_KIND_LIMITS, JobQueue

NOVEL = (
    "第一章 山雨\n\n"
    + "山道走到尽头，雾就浓了。" * 30
    + "\n\n第二章 夜灯\n\n"
    + "两盏灯笼浮在半空，照得石阶发青，远处传来一声犬吠。" * 20
    + "\n\n第三章 山门\n\n"
    + "「来者何人。」守门弟子按剑而立，山风把他衣角吹得猎猎作响。" * 20
    + "\n"
)

SCENES = [
    {
        "para_range": [0, 1],
        "beat": "山雨欲来，韩立独自上山。",
        "visual_prompt": "A lone traveler in worn robes climbing a foggy mountain path",
    },
    {
        "para_range": [2, 3],
        "beat": "雾里亮起两盏灯笼。",
        "visual_prompt": "Two lanterns floating in heavy mist above stone steps",
    },
]


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
async def _clean_image_providers():
    """用例里造的图像供应商必须清掉：留着会让「首启种子」用例数多一条记录。"""
    yield
    await init_db()
    async with SessionLocal() as session:
        await _clear_image_provider(session)


async def _clear_image_provider(session) -> None:
    await session.execute(delete(Provider).where(Provider.kind == "image"))
    await session.commit()


def _make_book(client: TestClient, title: str) -> tuple[int, list[int]]:
    # 每本书结尾带自己的名字：上传按 SHA-256 去重，内容完全一样会被判成同一本
    content = (NOVEL + f"\n\n{title}专用的结尾。\n").encode()
    book = client.post("/api/books", files={"file": (f"{title}.txt", content, "text/plain")}).json()
    chapters = client.get(f"/api/books/{book['id']}/chapters").json()
    return book["id"], [item["id"] for item in chapters]


async def _add_summary(book_id: int, chapter_id: int, scenes: list[dict[str, object]]) -> None:
    async with SessionLocal() as session:
        chapter = await session.get(Chapter, chapter_id)
        assert chapter is not None
        chapter.char_count = 1200  # 超过 MIN_CHAPTER_CHARS，才会进预生成
        existing = await session.get(ChapterSummary, chapter_id)
        payload = json.dumps(scenes, ensure_ascii=False)
        if existing is None:
            session.add(
                ChapterSummary(
                    chapter_id=chapter_id,
                    book_id=book_id,
                    summary="测试摘要",
                    scenes_json=payload,
                )
            )
        else:
            existing.scenes_json = payload
        await session.commit()


async def test_scenes_backfill_and_resync_is_idempotent(client: TestClient):
    await init_db()
    async with SessionLocal() as session:
        await _clear_image_provider(session)
        book_id, chapter_ids = _make_book(client, "场景回填书")
        await _add_summary(book_id, chapter_ids[0], SCENES)

        assert await scene_service.sync_chapter(session, chapter_ids[0]) == 2
        rows = await scene_service.list_for_chapter(session, chapter_ids[0])
        assert [row.idx for row in rows] == [0, 1]
        assert rows[0].seg_start == 0 and rows[0].seg_end == 1
        assert "foggy mountain" in rows[0].prompt
        assert rows[0].image_status == "pending"

        # 再同步一次：不重复插
        assert await scene_service.sync_chapter(session, chapter_ids[0]) == 0
        again = await scene_service.list_for_chapter(session, chapter_ids[0])
        assert [row.id for row in again] == [row.id for row in rows]

        # 摘要改成只剩一幕：尾部行被删，已生成的图仍保留在第一条上
        rows[0].image_status = "ready"
        rows[0].image_path = f"images/{book_id}/x.png"
        await session.commit()
        await _add_summary(book_id, chapter_ids[0], SCENES[:1])
        assert await scene_service.sync_chapter(session, chapter_ids[0]) == 0
        left = await scene_service.list_for_chapter(session, chapter_ids[0])
        assert len(left) == 1
        assert left[0].id == rows[0].id
        assert left[0].image_status == "ready"


async def test_sync_chapter_keeps_scenes_for_sceneless_summaries(client: TestClient):
    """轻量摘要 / 导入梗概本来就不产出场景：同步不能把已有场景行和已出的图删掉。"""
    await init_db()
    async with SessionLocal() as session:
        await _clear_image_provider(session)
        book_id, chapter_ids = _make_book(client, "轻量摘要场景书")
        await _add_summary(book_id, chapter_ids[0], SCENES)
        assert await scene_service.sync_chapter(session, chapter_ids[0]) == 2
        rows = await scene_service.list_for_chapter(session, chapter_ids[0])
        rows[0].image_status = "ready"
        rows[0].image_path = f"images/{book_id}/kept.png"
        await session.commit()
        kept = [row.id for row in rows]

        for prompt_key in ("chapter_summary_lite", "imported"):
            summary = await session.get(ChapterSummary, chapter_ids[0])
            summary.prompt_key = prompt_key
            summary.scenes_json = "[]"
            await session.commit()

            assert await scene_service.sync_chapter(session, chapter_ids[0]) == 0
            left = await scene_service.list_for_chapter(session, chapter_ids[0])
            assert [row.id for row in left] == kept, f"{prompt_key} 不该把场景清空"
            assert left[0].image_status == "ready", "已生成的图不能被顺手删掉"


async def test_prefetch_uses_three_level_priority(client: TestClient):
    await init_db()
    image_service.install()  # 注册 kind=image，入队时才能通过校验

    async with SessionLocal() as session:
        await _clear_image_provider(session)
        book_id, chapter_ids = _make_book(client, "优先级书")
        for chapter_id in chapter_ids:
            await _add_summary(book_id, chapter_id, SCENES)

        session.add(ReadingProgress(book_id=book_id, chapter_id=chapter_ids[1], chapter_idx=1))
        await session.commit()

        queue = JobQueue(SessionLocal, concurrency=1)
        jobs, skipped = await image_service.prefetch_chapters(
            session, queue, book_id, [0, 1, 2], per_chapter_max=1
        )
        assert skipped == 0
        assert len(jobs) == 3
        by_chapter: dict[int, int] = {}
        for job in jobs:
            assert job.kind == "image"
            scene = await session.get(Scene, job.ref_id)
            assert scene is not None
            by_chapter[scene.chapter_id] = job.priority
        assert by_chapter[chapter_ids[0]] == 2  # 当前章之前 → 全书顺序
        assert by_chapter[chapter_ids[1]] == 0  # 当前章
        assert by_chapter[chapter_ids[2]] == 1  # 下一章

        # 每章只取 1 张，其余保持 pending
        scenes = await scene_service.list_for_chapter(session, chapter_ids[1])
        assert scenes[0].image_status == "queued"
        assert scenes[1].image_status == "pending"

        # 再跑一次：排队中的不重复入队
        jobs2, _ = await image_service.prefetch_chapters(
            session, queue, book_id, [1], per_chapter_max=1
        )
        assert jobs2 == []

        # 上限设为 0 = 全关，一条都不排
        jobs3, skipped3 = await image_service.prefetch_chapters(
            session, queue, book_id, [0, 1], per_chapter_max=0
        )
        assert jobs3 == [] and skipped3 == 2


async def test_generate_without_provider_marks_failed_placeholder(client: TestClient):
    await init_db()
    async with SessionLocal() as session:
        await _clear_image_provider(session)
        book_id, chapter_ids = _make_book(client, "无图服务书")
        await _add_summary(book_id, chapter_ids[0], SCENES)
        await scene_service.sync_chapter(session, chapter_ids[0])
        scene = (await scene_service.list_for_chapter(session, chapter_ids[0]))[0]

        with pytest.raises(AppError) as exc:
            await image_service.generate_for_scene(session, scene.id)
        assert exc.value.code == ErrorCode.CAPABILITY_MISSING
        assert exc.value.retryable is False

        await session.refresh(scene)
        assert scene.image_status == "failed"
        assert scene.error
        assert scene.image_path == ""


def test_scene_api_and_image_endpoints(client: TestClient):
    book = client.post(
        "/api/books", files={"file": ("插图接口书.txt", NOVEL.encode(), "text/plain")}
    ).json()
    chapters = client.get(f"/api/books/{book['id']}/chapters").json()
    first = chapters[0]

    # 没有摘要 → 场景为空，但接口本身可用，并如实报告图像能力
    empty = client.get(f"/api/books/{book['id']}/chapters/0/scenes")
    assert empty.status_code == 200
    body = empty.json()
    assert body["scenes"] == []
    assert body["provider"]["state"] in ("missing", "ready", "degraded")

    # 塞一条摘要 → 再读就有场景卡
    with sqlite3.connect(paths.db_path()) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO chapter_summaries (chapter_id, book_id, summary, scenes_json) "
            "VALUES (?, ?, '摘要', ?)",
            (first["id"], book["id"], json.dumps(SCENES, ensure_ascii=False)),
        )
        conn.commit()

    listed = client.get(f"/api/books/{book['id']}/chapters/0/scenes").json()
    assert len(listed["scenes"]) == 2
    scene_id = listed["scenes"][0]["id"]
    assert listed["scenes"][0]["image_status"] == "pending"
    assert listed["scenes"][0]["image_url"] is None

    # 改文案与提示词
    edited = client.patch(
        f"/api/scenes/{scene_id}",
        json={"beat": "改过的画面", "prompt": "edited prompt"},
    )
    assert edited.status_code == 200
    assert edited.json()["beat"] == "改过的画面"

    # 没生成过图 → 取图和导出都是 404，而不是 500
    assert client.get(f"/api/scenes/{scene_id}/image/file").status_code == 404
    assert client.get(f"/api/books/{book['id']}/images/export").status_code == 404

    # 状态接口能数清场景
    status = client.get(f"/api/books/{book['id']}/images/status").json()
    assert status["total"] >= 2
    assert status["pending"] >= 2


def test_prompt_tiers_and_stable_seed():
    base = "a foggy mountain path"
    ambient = prompt_builder.build(base, tier="ambient")
    assert "no close-up faces" in ambient
    reference = prompt_builder.build(base, tier="reference")
    assert "reference image" in reference
    assert prompt_builder.stable_seed(9, "scene-1") == prompt_builder.stable_seed(9, "scene-1")
    assert prompt_builder.stable_seed(9, "scene-1") != prompt_builder.stable_seed(9, "scene-2")


def test_capability_inference_is_conservative():
    from app.providers import image as image_provider

    caps = image_provider.infer_capabilities(["moss-image-1", "moss-image-1-up"])
    assert caps["text_to_image"] is True
    assert caps["reference_lock"] is False  # 探不出来，必须用户勾
    assert image_provider.infer_capabilities(["qwen-image-edit"])["image_edit"] is True


async def test_export_zip_contains_manifest(client: TestClient):
    await init_db()
    async with SessionLocal() as session:
        await _clear_image_provider(session)
        book_id, chapter_ids = _make_book(client, "导出书")
        await _add_summary(book_id, chapter_ids[0], SCENES)
        await scene_service.sync_chapter(session, chapter_ids[0])
        scenes = await scene_service.list_for_chapter(session, chapter_ids[0])

        png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
        target = paths.images_dir() / str(book_id)
        target.mkdir(parents=True, exist_ok=True)
        (target / "a.png").write_bytes(png)

        scenes[0].image_status = "ready"
        scenes[0].image_path = f"images/{book_id}/a.png"
        session.add(
            ImageAsset(
                scene_id=scenes[0].id,
                book_id=book_id,
                path=f"images/{book_id}/a.png",
                model="fake",
                is_current=True,
            )
        )
        await session.commit()

        data, filename = await image_service.export_zip(session, book_id)
        assert filename.endswith(".zip")
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = zf.namelist()
            assert "manifest.json" in names
            manifest = json.loads(zf.read("manifest.json"))
            assert manifest["count"] == 1
            assert manifest["images"][0]["chapter_idx"] == 0


def test_tier_selection_is_bounded_by_capabilities():
    """用户能选档位，但选不到的不许硬上：参考图锁定要 image_edit + reference_lock。"""
    from app.db.models import Provider as ProviderRow

    full = ProviderRow(
        capabilities_json=json.dumps(
            {"text_to_image": True, "image_edit": True, "reference_lock": True}
        )
    )
    assert image_service.resolve_tier(full) == "reference"
    assert image_service.resolve_tier(full, "ambient") == "ambient"
    assert image_service.resolve_tier(full, "character") == "character"
    assert image_service.resolve_tier(full, "reference") == "reference"

    weak = ProviderRow(capabilities_json=json.dumps({"text_to_image": True}))
    assert image_service.resolve_tier(weak) == "ambient"
    assert image_service.resolve_tier(weak, "character") == "character"
    assert image_service.resolve_tier(weak, "reference") == "ambient"  # 退回能用的最高档
    assert image_service.resolve_tier(None) == "ambient"


async def test_prefetch_carries_tier_in_job_payload(client: TestClient):
    """档位和画幅/超分一样写进任务 payload，worker 执行时才知道用哪一档。"""
    await init_db()
    image_service.install()
    async with SessionLocal() as session:
        await _clear_image_provider(session)
        book_id, chapter_ids = _make_book(client, "档位书")
        await _add_summary(book_id, chapter_ids[0], SCENES)
        queue = JobQueue(SessionLocal, concurrency=1)
        jobs, _ = await image_service.prefetch_chapters(
            session, queue, book_id, [0], per_chapter_max=1, tier="character"
        )

    assert len(jobs) == 1
    payload = json.loads(jobs[0].payload_json)
    assert payload["tier"] == "character"
    assert payload["aspect_ratio"] == "16:9"


def test_detect_cast_orders_by_first_occurrence():
    """自动识别：谁先在正文里出现谁排在前面，最多 3 个。"""
    from app.db.models import Entity

    han = Entity(id=1, canonical_name="韩立", appearance="")
    doctor = Entity(id=2, canonical_name="墨大夫", appearance="")
    other = Entity(id=3, canonical_name="路人", appearance="")
    aliases = {2: ["大夫"]}
    found = cast_service.detect_in_text(
        "大夫走进来，韩立抬头看了看。", [han, doctor, other], aliases
    )
    assert [entity.id for entity in found] == [2, 1]

    # 实体表里混着书名/计划，不该进「角色」名单
    from app.db.models import Entity as EntityRow

    book = EntityRow(id=9, canonical_name="《三体》", description="一本科幻小说")
    plan = EntityRow(id=10, canonical_name="红岸工程", description="绝密计划")
    clean = cast_service.detect_in_text(
        "《三体》里写到了红岸工程，韩立也在。", [book, plan, han], {}
    )
    assert [entity.canonical_name for entity in clean] == ["韩立"]

    many = [Entity(id=index, canonical_name=f"角色{index}", appearance="") for index in range(6)]
    text = "".join(entity.canonical_name for entity in many)
    assert len(cast_service.detect_in_text(text, many, {})) == 3


async def test_character_library_import_lock_and_reference(client: TestClient):
    """角色库流程：候选 → 导入 → 编辑/锁定/参考图 → 删除 → 还能重新导入。"""
    from app.db.models import Entity, EntityAlias

    await init_db()
    book_id, chapter_ids = _make_book(client, "角色书")
    await _add_summary(book_id, chapter_ids[0], SCENES)

    async with SessionLocal() as session:
        entity = Entity(
            book_id=book_id,
            canonical_name="韩立",
            description="主角",
            kind="person",
            appearance="a young man in a grey robe",
            image_seed=123456,
        )
        place = Entity(book_id=book_id, canonical_name="黄枫谷", description="门派", kind="place")
        session.add_all([entity, place])
        await session.flush()
        session.add(EntityAlias(entity_id=entity.id, book_id=book_id, alias="立儿"))
        await session.commit()
        entity_id, place_id = entity.id, place.id

    # 导入前角色库是空的；候选里只有人物，不含地点
    assert client.get(f"/api/books/{book_id}/characters").json()["items"] == []
    candidates = client.get(f"/api/books/{book_id}/characters/candidates").json()["items"]
    assert [item["name"] for item in candidates] == ["韩立"]

    imported = client.post(
        f"/api/books/{book_id}/characters/import", json={"entity_ids": [entity_id]}
    ).json()
    assert [item["name"] for item in imported["items"]] == ["韩立"]
    assert client.get(f"/api/books/{book_id}/characters/candidates").json()["items"] == []

    card = imported["items"][0]
    assert card["appearance"] == "a young man in a grey robe"
    assert card["seed"] == 123456 and card["seed_locked"] is True

    edited = client.patch(
        f"/api/characters/{entity_id}",
        json={"appearance": "a tall swordsman in worn white robes", "seed": None},
    ).json()
    assert "swordsman" in edited["appearance"]
    assert edited["seed_locked"] is False  # seed 传 null = 回到按名字派生

    # 参考图：上传 → 能取 → 锁定后不能换 → 删除
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 16
    uploaded = client.post(
        f"/api/characters/{entity_id}/reference",
        files={"file": ("ref.png", png, "image/png")},
    ).json()
    assert uploaded["reference_url"] == f"/api/characters/{entity_id}/reference"
    assert client.get(uploaded["reference_url"]).status_code == 200

    locked = client.patch(f"/api/characters/{entity_id}", json={"locked": True}).json()
    assert locked["locked"] is True
    assert client.patch(f"/api/characters/{entity_id}", json={"appearance": "x"}).status_code == 409
    assert client.delete(f"/api/characters/{entity_id}").status_code == 409
    assert (
        client.post(
            f"/api/characters/{entity_id}/reference",
            files={"file": ("ref.png", png, "image/png")},
        ).status_code
        == 409
    )

    client.patch(f"/api/characters/{entity_id}", json={"locked": False})
    assert client.delete(f"/api/characters/{entity_id}").status_code == 204
    assert client.get(f"/api/books/{book_id}/characters").json()["items"] == []
    # 删除只是移出库：还能重新导入
    back = client.get(f"/api/books/{book_id}/characters/candidates").json()["items"]
    assert [item["id"] for item in back] == [entity_id]

    # 手动出场只能从角色库里选
    listed = client.get(f"/api/books/{book_id}/chapters/0/scenes").json()["scenes"]
    scene_id = listed[0]["id"]
    assert (
        client.patch(
            f"/api/scenes/{scene_id}/cast",
            json={"locked": True, "entity_ids": [place_id]},
        ).status_code
        == 400
    )


async def test_manual_cast_requires_library_member(client: TestClient):
    """手动出场名单只接受库内角色；导入后可以指定，场景列表回显「手动」。"""
    from app.db.models import Entity

    await init_db()
    book_id, chapter_ids = _make_book(client, "手动出场书")
    await _add_summary(book_id, chapter_ids[0], SCENES)
    async with SessionLocal() as session:
        entity = Entity(book_id=book_id, canonical_name="韩立", description="主角", kind="person")
        session.add(entity)
        await session.commit()
        entity_id = entity.id
    client.post(f"/api/books/{book_id}/characters/import", json={"entity_ids": [entity_id]})

    listed = client.get(f"/api/books/{book_id}/chapters/0/scenes").json()["scenes"]
    scene_id = listed[0]["id"]
    casted = client.patch(
        f"/api/scenes/{scene_id}/cast", json={"locked": True, "entity_ids": [entity_id]}
    ).json()
    assert casted["locked"] is True
    assert [member["name"] for member in casted["cast"]] == ["韩立"]

    after = client.get(f"/api/books/{book_id}/chapters/0/scenes").json()["scenes"]
    first = next(item for item in after if item["id"] == scene_id)
    assert first["cast_locked"] is True
    assert [member["name"] for member in first["cast"]] == ["韩立"]

    client.patch(f"/api/scenes/{scene_id}/cast", json={"locked": False})


def test_character_prompt_includes_appearance():
    text = prompt_builder.build(
        "a foggy mountain path",
        tier="character",
        cast=[("韩立", "a young man in a grey robe"), ("墨大夫", "")],
    )
    assert "Characters:" in text
    assert "韩立 — a young man in a grey robe" in text
    assert "墨大夫 — 墨大夫" in text  # 没填外貌就退回名字
    ambient = prompt_builder.build("x", tier="ambient", cast=[("韩立", "y")])
    assert "Characters:" not in ambient  # 氛围档明确不画人脸


def test_image_job_limits_are_one():
    # 本地 GPU 任务必须串行（需求 §3.9）：这条是硬约束，不是调优参数
    assert DEFAULT_KIND_LIMITS["image"] == 1


def test_aspect_sizes_and_upscale_model_resolution():
    """画幅 → size；`-up` 变体把 size 当目标尺寸（4K），服务不支持就退回原模型。"""
    assert image_service.target_size("16:9", upscale=False) == "960x540"
    assert image_service.target_size("1:1", upscale=False) == "960x960"
    assert image_service.target_size("16:9", upscale=True) == "3840x2160"

    model, used = image_service.resolve_model(
        "moss-image-sft-turbo", {"upscale": True}, upscale=True
    )
    assert used is True and model == "moss-image-sft-turbo-up"
    # 已经选了 -up 的模型：原样返回
    assert image_service.resolve_model("x-up", {}, upscale=True) == ("x-up", True)
    # 服务没声明超分能力：降级成普通模型，不报错
    assert image_service.resolve_model("cloud-image", {}, upscale=True) == ("cloud-image", False)


async def test_generate_uses_aspect_and_upscale_variant(client: TestClient, monkeypatch):
    """真实走一遍 generate_for_scene：确认 size 和模型名都被换成了超分版本。"""
    from app.providers import image as image_provider
    from app.providers.image import ImageResult
    from app.services import providers as provider_service

    await init_db()
    async with SessionLocal() as session:
        await session.execute(delete(Provider).where(Provider.kind == "image"))
        await session.commit()
        await provider_service.create_provider(
            session,
            ProviderIn(
                kind="image",
                name="本地 MOSS 测试",
                protocol="openai",
                base_url="http://127.0.0.1:8188/v1",
                model="moss-image-sft-turbo",
                api_key="local",
                capabilities={"text_to_image": True, "upscale": True},
                is_default=True,
            ),
        )
        book_id, chapter_ids = _make_book(client, "超分书")
        await _add_summary(book_id, chapter_ids[0], SCENES)
        await scene_service.sync_chapter(session, chapter_ids[0])
        scene = (await scene_service.list_for_chapter(session, chapter_ids[0]))[0]

        captured: dict[str, object] = {}

        async def fake_generate(spec, *, prompt, size, seed=None):
            captured.update(size=size, model=spec.model, prompt=prompt)
            return ImageResult(
                data=b"\x89PNG\r\n\x1a\n" + b"0" * 16,
                model=spec.model,
                width=3840,
                height=2160,
            )

        monkeypatch.setattr(image_provider, "generate", fake_generate)
        asset = await image_service.generate_for_scene(
            session, scene.id, aspect_ratio="16:9", upscale=True
        )

        assert captured["size"] == "3840x2160"
        assert str(captured["model"]).endswith("-up")
        assert asset.path.startswith(f"images/{book_id}/")
        await session.refresh(scene)
        assert scene.image_status == "ready"
        assert scene.image_path == asset.path
