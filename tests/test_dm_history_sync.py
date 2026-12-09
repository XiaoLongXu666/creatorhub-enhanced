import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlmodel import select

import app.db as db
import app.main as main
from app.browser.douyin_im_pb import _enc_ld, _enc_v, parse_messages
from app.models import DmConversation, DmMessage, DouyinAccount
from app.platforms.douyin.client import DouyinClient


@pytest.fixture
def history_db(tmp_path, monkeypatch):
    previous = db._engine
    db.init_db(str(tmp_path / "history.db"))
    monkeypatch.setattr(main, "open_browsers", {})
    monkeypatch.setattr(main, "browser", SimpleNamespace(identity_for=lambda _: SimpleNamespace()))
    monkeypatch.setattr(main.cfg.engine, "douyin_dm_sync_mode", "browser")

    async def read(_id, _kind, _key, operation, **_kwargs):
        return await operation()

    monkeypatch.setattr(main, "engine", SimpleNamespace(
        guarded_read_pair=read, guarded_interactive_read_pair=read))
    with db.get_session() as session:
        account = DouyinAccount(platform="douyin", status="active")
        session.add(account)
        session.commit()
        session.refresh(account)
        account_id = account.id
        session.add(DmConversation(account_id=account_id, conv_id="chat", conv_short_id="42",
                                   raw_json=json.dumps({"self_uid": "self"})))
        session.add(DmMessage(account_id=account_id, conv_id="chat", msg_id="last:chat"))
        session.add(DmMessage(account_id=account_id, conv_id="other", msg_id="untouched"))
        session.commit()
    yield account_id
    db._engine.dispose()
    db._engine = previous


def test_history_pages_merge_and_refresh_does_not_delete_old_pages(history_db, monkeypatch):
    def message(mid, ts, sender="self"):
        return {"server_msg_id": mid, "text": mid, "sender_uid": sender, "create_time": ts}

    fetch = AsyncMock(side_effect=[
        ({"messages": [message("new", 20)], "next_cursor": 9223372036854775806, "has_more": True}, ""),
        ({"messages": [message("older", 10, "peer"), message("new", 20)], "has_more": False}, ""),
        ({"messages": [message("new", 20)], "has_more": False}, ""),
    ])
    monkeypatch.setattr(main, "fetch_dm_history", fetch)

    async def run():
        first = await main.fetch_dm_conversation_history(history_db, "chat")
        assert first["next_cursor"] == "9223372036854775806"
        second = await main.fetch_dm_conversation_history(history_db, "chat", cursor=int(first["next_cursor"]))
        assert second["added"] == 1
        await main.fetch_dm_conversation_history(history_db, "chat")
        rows = await main.list_dm_messages(history_db, "chat")
        assert [row["text"] for row in rows] == ["older", "new"]
        assert [row["direction"] for row in rows] == ["in", "out"]
        latest = await main.list_dm_messages(history_db, "chat", limit=1)
        assert latest[0]["text"] == "new"

    asyncio.run(run())
    assert fetch.call_args_list[1].kwargs["cursor"] == 9223372036854775806
    with db.get_session() as session:
        assert len(session.exec(select(DmMessage).where(DmMessage.conv_id == "other")).all()) == 1


def test_failed_history_keeps_saved_messages(history_db, monkeypatch):
    monkeypatch.setattr(main, "fetch_dm_history", AsyncMock(return_value=({}, "platform error")))
    with pytest.raises(HTTPException, match="platform error"):
        asyncio.run(main.fetch_dm_conversation_history(history_db, "chat"))
    assert len(asyncio.run(main.list_dm_messages(history_db, "chat"))) == 1


def test_manual_browser_handoff_releases_account_lock_and_saves_login(history_db):
    async def run():
        lock = asyncio.Lock()

        @asynccontextmanager
        async def guard():
            async with lock:
                yield

        held = guard()
        await held.__aenter__()
        state = {"cookies": [{"name": "fixture", "value": "renewed"}]}
        context = SimpleNamespace(storage_state=AsyncMock(return_value=state), close=AsyncMock())
        lease = main._OpenBrowserLease(context, held)
        main.open_browsers[history_db] = lease
        await main._handoff_browser_for_sync(history_db)
        assert not lock.locked()
        assert history_db not in main.open_browsers
        context.close.assert_awaited_once()
        with db.get_session() as session:
            assert json.loads(session.get(DouyinAccount, history_db).storage_state) == state

    asyncio.run(run())


@pytest.mark.parametrize("cursor", [7, 9223372036854775806])
def test_history_cursor_is_exact_field_two(cursor):
    response = _enc_ld(6, _enc_ld(301, _enc_v(2, cursor) + _enc_v(3, 1)))
    parsed = parse_messages(response)
    assert parsed["next_cursor"] == cursor
    assert parsed["has_more"] is True


@pytest.mark.parametrize("status_code", [0, 1001])
def test_direct_history_validates_business_status_and_preserves_cursor(status_code):
    cursor = 9223372036854775806
    raw = (_enc_v(1, 301) + _enc_v(3, status_code) + _enc_ld(4, b"OK")
           + _enc_ld(6, _enc_ld(301, _enc_v(2, cursor) + _enc_v(3, 1))))
    client = DouyinClient("sid_tt=fixture", "Mozilla/5.0 Chrome/149.0.0.0")
    client._session = SimpleNamespace(post=AsyncMock(return_value=SimpleNamespace(
        status_code=200, content=raw)))
    parsed, error = asyncio.run(client.fetch_dm_history("chat", "42", cursor=17))
    if status_code:
        assert error and not parsed
    else:
        assert not error and parsed["next_cursor"] == cursor
    request = client._session.post.call_args
    assert request.kwargs["headers"]["Cookie"] == "sid_tt=fixture"
    assert request.kwargs["timeout"] > 0
