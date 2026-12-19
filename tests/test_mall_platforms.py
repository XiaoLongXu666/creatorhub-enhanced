"""Per-plan entitlement regressions with isolated DB and signed test tickets."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlmodel import select

from test_mall_integration import env
from test_project_optimizations import local_project, store
from app.mall.platforms import require_platform, require_new_account
from app.mall.security import MallError
import app.mall.manager as manager_module
import app.db as db
import app.main as main
from app.models import (
    DouyinAccount,
    PublishTask,
    CommentTask,
    CommentWatch,
    MonitorTarget,
    KeywordCollectionJob,
    InteractionBatch,
    InteractionIntent,
    CommentRecord,
    ShareDownloadRecord,
)


def features(*platforms):
    value = {
        k: True
        for k in (
            "workspace_use",
            "collection",
            "monitoring",
            "interactions",
            "ai_copy",
            "publishing",
            "downloads",
            "automation",
            "data_export",
            "account_unlimited",
            "device_unlimited",
        )
    }
    value.update(
        platform_douyin="douyin" in platforms,
        platform_xhs="xhs" in platforms,
        interaction_batch_limit=200,
    )
    return value


@pytest.fixture
def plans(env, monkeypatch):
    manager, sign, _ = env
    monkeypatch.setattr(manager_module, "_manager", manager)

    def use(*platforms, **changes):
        manager.ticket = sign(features=features(*platforms), **changes)
        return manager

    use("douyin")
    return manager, use


@pytest.mark.parametrize(
    "allowed",
    [("douyin",), ("xhs",), ("douyin", "xhs"), ("douyin", "xhs")],
    ids=["douyin", "xhs", "dual", "studio"],
)
@pytest.mark.parametrize(
    "platform", ["douyin", "xhs", "kuaishou", "shipinhao", "tiktok", "generic"]
)
def test_four_plans_exact_platform_scope(plans, allowed, platform):
    _, use = plans
    use(*allowed)
    if platform in allowed:
        assert require_platform(platform)["features"]["platform_" + platform] is True
        require_new_account(platform)
    else:
        with pytest.raises(MallError):
            require_platform(platform)


def client():
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1",
    )


def accounts():
    return (
        store(DouyinAccount(platform="douyin", nickname="test DY")),
        store(DouyinAccount(platform="xhs", nickname="test XHS")),
    )


def test_cross_platform_ids_and_spoofed_fields_cannot_write(local_project, plans):
    dy, xhs = accounts()
    task = store(
        PublishTask(platform="xhs", account_id=xhs, status="draft", title="original")
    )

    async def scenario():
        async with client() as c:
            for path, body in [
                (
                    f"/api/publish/{task}?platform=douyin",
                    {"title": "unauthorized", "account_id": dy},
                ),
                ("/api/publish?platform=douyin", {"account_id": xhs}),
                (
                    f"/api/accounts/{xhs}/proxy?platform=douyin",
                    {"proxy": "http://invalid.test:99"},
                ),
            ]:
                method = "POST" if path.startswith("/api/publish?") else "PUT"
                r = await c.request(method, path, json=body)
                assert r.status_code == 403, r.text
            r = await c.post(
                "/api/interactions/batches",
                headers={"Idempotency-Key": "mall-test-cross-platform"},
                json={
                    "account_id": xhs,
                    "platform": "douyin",
                    "operation": "comments.reply_exact",
                    "targets": [
                        {"source_type": "watch", "source_record_id": 1, "record_id": 1}
                    ],
                },
            )
            assert r.status_code == 403, r.text

    asyncio.run(scenario())
    with db.get_session() as s:
        assert s.get(PublishTask, task).title == "original"
        assert not s.get(DouyinAccount, xhs).proxy
        assert not s.exec(select(InteractionBatch)).all()


def test_mixed_batch_rejected_atomically_and_cancel_stays_available(
    local_project, plans
):
    dy, xhs = accounts()
    a = store(CommentTask(platform="douyin", account_id=dy, status="draft"))
    b = store(CommentTask(platform="xhs", account_id=xhs, status="draft"))

    async def scenario():
        async with client() as c:
            r = await c.post("/api/comment-tasks/batch-approve", json={"ids": [a, b]})
            assert r.status_code == 403, r.text
            assert (await c.get("/api/comment-tasks?platform=xhs")).status_code == 200
            assert (await c.post(f"/api/comment-tasks/{b}/cancel")).status_code == 200

    asyncio.run(scenario())
    with db.get_session() as s:
        assert s.get(CommentTask, a).status == "draft"
        assert s.get(CommentTask, b).status == "canceled"


def test_paid_upgrade_unlocks_real_api_and_expiration_relocks(local_project, plans):
    m, use = plans
    dy, xhs = accounts()
    task = store(
        PublishTask(platform="xhs", account_id=xhs, status="draft", title="before")
    )

    async def scenario():
        async with client() as c:
            url = f"/api/publish/{task}"
            assert (await c.put(url, json={"title": "blocked"})).status_code == 403
            use("douyin", "xhs", entitlement_version=3)
            assert (await c.put(url, json={"title": "allowed"})).status_code == 200
            use("douyin", "xhs", exp=1)
            assert (await c.put(url, json={"title": "expired"})).status_code == 403

    asyncio.run(scenario())
    with db.get_session() as s:
        assert s.get(PublishTask, task).title == "allowed"


def test_unscoped_export_and_wrong_platform_login_denied(local_project, plans):
    async def scenario():
        async with client() as c:
            for path in [
                "/api/reports/contents.xlsx",
                "/api/reports/contents.xlsx?platform=xhs",
                "/api/reports/contents.xlsx?platform=kuaishou",
            ]:
                assert (await c.get(path)).status_code == 403
            for path in [
                "/api/login/xhs/start?platform=douyin",
                "/api/login/tiktok/start",
            ]:
                assert (await c.post(path)).status_code == 403
            assert (
                await c.post(
                    "/api/login/cookie?platform=douyin",
                    json={"cookie": "not-a-secret", "platform": "xhs"},
                )
            ).status_code == 403

    asyncio.run(scenario())
    with db.get_session() as s:
        assert not s.exec(select(DouyinAccount)).all()


def test_direct_scheduler_and_cli_cannot_bypass_platform(local_project, plans):
    from app.engine.monitor import MonitorEngine
    from app.engine.share_downloader import ShareDownloader
    from app.config import Config

    dy, xhs = accounts()
    ids = [
        (MonitorTarget, {"sec_uid": "x"}, "scan_target"),
        (CommentWatch, {"aweme_id": "x"}, "scan_comment_watch"),
        (PublishTask, {"status": "pending"}, "publish_task"),
        (CommentTask, {"status": "pending"}, "execute_comment_task"),
        (KeywordCollectionJob, {}, "run_collection_job"),
    ]
    for model, values, method in ids:
        identifier = store(model(platform="xhs", account_id=xhs, **values))
        with pytest.raises(MallError):
            asyncio.run(getattr(MonitorEngine, method)(object(), identifier))
    downloader = ShareDownloader(str(local_project.root / "new-download"))
    for method in ("_inspect_sync", "_download_sync"):
        with pytest.raises(MallError):
            getattr(downloader, method)("https://www.xiaohongshu.com/explore/test")
    assert not (local_project.root / "new-download").exists()


def test_authorized_queue_not_starved_by_foreign_platform(local_project, plans):
    from app.engine.monitor import MonitorEngine

    dy, xhs = accounts()
    foreign = store(PublishTask(platform="xhs", account_id=xhs, status="pending"))
    own = store(PublishTask(platform="douyin", account_id=dy, status="pending"))
    fake = SimpleNamespace(_task_due=lambda *a: True, publish_task=AsyncMock())
    asyncio.run(MonitorEngine._process_publish(fake))
    fake.publish_task.assert_awaited_once_with(own)
    with db.get_session() as s:
        assert s.get(PublishTask, foreign).status == "pending"


def test_platform_downgrade_checked_at_download_checkpoint(plans):
    from app.mall.guard import guarded, require

    m, use = plans
    use("douyin", "xhs")

    @guarded("downloads")
    async def job(platform):
        use("douyin")
        require("downloads")
        pytest.fail("must stop after platform revoked")

    with pytest.raises(MallError):
        asyncio.run(job("xhs"))
    require_platform("douyin")


def test_unsigned_display_entitlements_do_not_grant_platform(plans):
    m, _ = plans
    m.entitlement = {"features": {"platform_xhs": True}, "plan_name": "工作室版"}
    with pytest.raises(MallError):
        require_platform("xhs")


def test_legacy_clear_checks_actual_scope_not_spoofed_query(local_project, plans):
    dy = store(CommentRecord(platform="douyin", comment_id="dy", aweme_id="dy-work"))
    xhs = store(CommentRecord(platform="xhs", comment_id="xhs", aweme_id="xhs-work"))

    async def scenario():
        async with client() as c:
            r = await c.delete("/api/comments?platform=douyin")
            assert r.status_code == 403, r.text

    asyncio.run(scenario())
    with db.get_session() as s:
        assert s.get(CommentRecord, dy) and s.get(CommentRecord, xhs)


def test_share_download_batch_checks_all_actual_records(local_project, plans):
    dy = store(ShareDownloadRecord(platform="douyin"))
    xhs = store(ShareDownloadRecord(platform="xhs"))

    async def scenario():
        async with client() as c:
            url = "/api/share-download/history/batch-delete?platform=douyin"
            r = await c.post(url, json={"ids": [dy, xhs]})
            assert r.status_code == 403, r.text
            r = await c.post(url, json={"ids": [dy]})
            assert r.status_code == 200 and r.json()["deleted"] == 1

    asyncio.run(scenario())
    with db.get_session() as s:
        assert s.get(ShareDownloadRecord, dy) is None
        assert s.get(ShareDownloadRecord, xhs)


def test_invalid_input_returns_client_errors_before_side_effects(local_project, plans):
    async def scenario():
        async with client() as c:
            for body in ({"items": None}, {"items": [None]}, {"items": [{}]}):
                r = await c.post("/api/interactions/generate", json=body)
                assert r.status_code == 422, r.text
            r = await c.post("/api/share-download", json={"share_text": "no link"})
            assert r.status_code == 400, r.text
            r = await c.post("/api/share-download/links", json={"share_text": "no link"})
            assert r.status_code == 200 and r.json()["count"] == 0

    asyncio.run(scenario())


def test_ai_platform_checked_before_provider_and_neutral_settings_test(plans):
    from app.engine.compose import generate

    with pytest.raises(MallError):
        asyncio.run(generate({"platform": "xhs"}, {}))
    # Connectivity test has no business platform and still requires ai_copy.
    with pytest.raises(RuntimeError, match="AI 配置不完整"):
        asyncio.run(generate({"platform": ""}, {}))


def test_anonymous_monitor_zero_does_not_bypass_platform_entitlement(local_project, plans):
    async def scenario():
        async with client() as c:
            response = await c.post("/api/monitors", json={
                "platform": "xhs", "account_id": 0, "url_or_secuid": "no-network"
            })
            assert response.status_code == 403
    asyncio.run(scenario())
    with db.get_session() as session:
        assert not session.exec(select(MonitorTarget)).all()
