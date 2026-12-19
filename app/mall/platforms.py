"""Platform entitlements resolved from persisted business identities.

HTTP checks never trust a UI selection instead of the actual account/task.
Schedulers and services reuse the same guards after asynchronous waits.
"""

from fastapi import HTTPException, Request
from sqlmodel import select

from .manager import get_manager
from .security import MallError

PLATFORMS = ("douyin", "xhs", "kuaishou", "shipinhao", "tiktok")
NAMES = {
    "douyin": "抖音",
    "xhs": "小红书",
    "kuaishou": "快手",
    "shipinhao": "视频号",
    "tiktok": "TikTok",
}


def require_platform(platform):
    c = get_manager().require()
    if (
        not isinstance(platform, str)
        or platform not in PLATFORMS
        or c["features"].get("platform_" + platform) is not True
    ):
        raise MallError(
            "当前套餐未开放"
            + (NAMES.get(platform, "该平台") if isinstance(platform, str) else "该平台")
            + "业务",
            "platform_denied",
        )
    return c


def allowed_platform(platform):
    try:
        require_platform(platform)
        return True
    except MallError:
        return False


def require_row(row, session=None):
    if row is None:
        raise HTTPException(404, "业务记录不存在")
    require_platform(row.platform)
    account_id = getattr(row, "account_id", None)
    if account_id:
        require_account(account_id, session)
    return row


def require_account(account_id, session=None):
    from ..models import DouyinAccount
    from ..db import get_session

    if session is None:
        with get_session() as local:
            return require_account(account_id, local)
    row = session.get(DouyinAccount, account_id)
    if row is None:
        raise HTTPException(404, "账号不存在")
    require_platform(row.platform)
    return row


def require_record(model_name, identifier):
    from .. import models
    from ..db import get_session

    with get_session() as session:
        return require_row(
            session.get(getattr(models, model_name), identifier), session
        )


def require_new_account(platform):
    c = require_platform(platform)
    if c["features"].get("account_unlimited") is not True:
        # All currently approved plans explicitly allow unlimited accounts.
        # Future finite tiers must implement their quota before being sold.
        raise MallError(
            "当前账号额度配置不支持新增账号，请重新同步权益", "account_policy_required"
        )


MODELS = {
    "accounts": "DouyinAccount",
    "account-works": "AccountWork",
    "monitors": "MonitorTarget",
    "contents": "ContentRecord",
    "comment-watches": "CommentWatch",
    "comments": "CommentRecord",
    "danmaku-watches": "DanmakuWatch",
    "danmaku": "DanmakuRecord",
    "collections": "KeywordCollectionJob",
    "publish": "PublishTask",
    "comment-rules": "CommentRule",
    "comment-tasks": "CommentTask",
    "account-actions": "AccountActionTask",
    "live-leads": "LiveLead",
}
LOGIN_PLATFORMS = {
    "browser": "douyin",
    "creator": "douyin",
    "xhs": "xhs",
    "xhs-creator": "xhs",
    "kuaishou": "kuaishou",
    "kuaishou-creator": "kuaishou",
    "shipinhao": "shipinhao",
    "tiktok": "tiktok",
}


def _positive_id(value):
    if isinstance(value, bool):
        raise HTTPException(422, "记录 ID 无效")
    try:
        result = int(value)
        if result <= 0:
            raise ValueError()
        return result
    except (TypeError, ValueError):
        raise HTTPException(422, "记录 ID 无效") from None


def _list(body, key):
    value = body.get(key, [])
    if not isinstance(value, list):
        raise HTTPException(422, f"{key} 必须为列表")
    return value


async def request_platform_guard(request: Request):
    from .guard import api_feature

    path, method = request.url.path, request.method
    if path.startswith("/api/mall/") or api_feature(method, path) is None:
        return
    resource = path.strip("/").split("/")[1] if path.startswith("/api/") else ""
    # These routes operate on shared settings/local uploads, with no platform I/O.
    if (
        resource
        in {
            "settings",
            "browser-backends",
            "browser-runtimes",
            "proxies",
            "notifications",
            "webhooks",
            "webhook-events",
        }
        or path == "/api/publish/upload"
    ):
        return

    query = dict(request.query_params)
    body = {}
    if request.headers.get("content-type", "").split(";")[0] == "application/json":
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(422, "请求 JSON 无效") from None
        if isinstance(body, list):
            body = {"ids": body}
        if not isinstance(body, dict):
            raise HTTPException(422, "请求必须为对象或 ID 列表")
    explicit = []
    for data in (query, body):
        if data.get("platform"):
            require_platform(data["platform"])
            explicit.append(data["platform"])
    # Query-string spoofing cannot replace an omitted body model default.
    route = request.scope.get("route")
    for field in getattr(getattr(route, "dependant", None), "body_params", []):
        platform_field = getattr(getattr(field, "type_", None), "model_fields", {}).get(
            "platform"
        )
        default = getattr(platform_field, "default", None)
        if "platform" not in body and isinstance(default, str) and default:
            require_platform(default)
            explicit.append(default)
    parts = path.strip("/").split("/")
    resource = parts[1] if len(parts) > 1 else ""
    if resource == "login":
        if len(parts) > 3 and parts[2] in LOGIN_PLATFORMS and parts[3] == "start":
            require_new_account(LOGIN_PLATFORMS[parts[2]])
        elif parts[2:] == ["cookie"]:
            require_new_account(body.get("platform", "douyin"))
        else:
            from ..main import login_tasks

            task_id = body.get("task_id") or query.get("task_id")
            state = login_tasks.get(task_id)
            if not state:
                raise HTTPException(404, "登录任务不存在")
            require_platform(state.get("platform"))
        return

    from .. import models
    from ..db import get_session

    identified = bool(explicit)
    with get_session() as session:

        def row(model_name, identifier):
            nonlocal identified
            obj = session.get(getattr(models, model_name), _positive_id(identifier))
            if obj is None:
                raise HTTPException(404, "业务记录不存在")
            require_row(obj, session)
            identified = True
            return obj

        def intent(identifier):
            obj = session.get(models.InteractionIntent, _positive_id(identifier))
            if obj is None:
                raise HTTPException(404, "互动草稿不存在")
            names = {
                "commenttask": "CommentTask",
                "accountactiontask": "AccountActionTask",
            }
            model_name = names.get(obj.task_table)
            if not model_name:
                raise MallError("互动任务来源无效", "platform_required")
            row(model_name, obj.task_id)

        for data in (query, body):
            if data.get("account_id") is not None:
                account_id = data["account_id"]
                # The existing monitor API uses integer 0 for anonymous scope.
                # Its platform still comes from the checked body/default or row.
                anonymous_monitor = (resource == "monitors" and
                                     method in {"POST", "PUT"} and
                                     type(account_id) is int and account_id == 0)
                if not anonymous_monitor:
                    row("DouyinAccount", account_id)
            for aid in _list(data, "account_ids"):
                row("DouyinAccount", aid)
        if resource in MODELS and len(parts) > 2 and parts[2].isdigit():
            row(MODELS[resource], parts[2])
        if (
            resource == "share-download"
            and len(parts) > 3
            and parts[2] == "history"
            and parts[3].isdigit()
        ):
            row("ShareDownloadRecord", parts[3])
        if resource == "risk-control":
            if len(parts) > 3 and parts[2] == "accounts":
                row("DouyinAccount", parts[3])
            else:
                return
        if resource == "dm" and parts[2:3] == ["auto-reply-rules"] and len(parts) > 3:
            row("DmAutoReplyRule", parts[3])
        if resource == "interactions":
            if parts[2:3] == ["batches"] and len(parts) > 3 and parts[3].isdigit():
                row("InteractionBatch", parts[3])
            if parts[2:3] == ["intents"] and len(parts) > 3:
                intent(parts[3])
            for item in _list(body, "items"):
                if not isinstance(item, dict):
                    raise HTTPException(422, "互动选择项格式无效")
                intent(item.get("id"))
            for target in _list(body, "targets"):
                if not isinstance(target, dict):
                    raise HTTPException(422, "互动目标格式无效")
                source = {
                    "own_work": "AccountWork",
                    "watch": "CommentWatch",
                    "keyword": "KeywordCollectionContent",
                }.get(target.get("source_type"))
                if source:
                    row(source, target.get("source_record_id"))
        if resource == "task-queue" and len(parts) > 3:
            source = {
                "collections": "KeywordCollectionJob",
                "publishes": "PublishTask",
                "comments": "CommentTask",
                "actions": "AccountActionTask",
            }.get(parts[2])
            if source:
                row(source, parts[3])
        if resource in MODELS:
            for identifier in _list(body, "ids"):
                row(MODELS[resource], identifier)
        if path == "/api/share-download/history/batch-delete":
            for identifier in _list(body, "ids"):
                row("ShareDownloadRecord", identifier)
            return
        for key, source in [
            ("watch_id", "DanmakuWatch" if "danmaku" in path else "CommentWatch"),
            ("target_id", "MonitorTarget"),
            ("rule_id", "CommentRule"),
        ]:
            if query.get(key) not in (None, "", 0, "0"):
                row(source, query[key])
        if method == "DELETE" and path in ("/api/comments", "/api/danmaku"):
            # These legacy endpoints do not consume a platform query parameter.
            # Check their complete actual deletion scope before any mutation.
            model = getattr(models, MODELS[resource])
            scope = select(model)
            if query.get("watch_id") is not None:
                scope = scope.where(model.watch_id == _positive_id(query["watch_id"]))
            for obj in session.exec(scope).all():
                require_row(obj, session)
            return
        if path.endswith("/repost-xhs"):
            require_platform("xhs")
        if path.endswith("/repost-douyin"):
            require_platform("douyin")
        if path.endswith("/repost-shipinhao"):
            require_platform("shipinhao")
        if resource == "accounts" and parts[2:] == ["assign-proxies-all"]:
            for account in session.exec(select(models.DouyinAccount)).all():
                require_row(account, session)
            return
        if path == "/api/share-download/links":
            return  # Local text parsing only; no network or business mutation.
        if path == "/api/share-download":
            from ..engine.share_downloader import require_share_urls, ShareLinkError

            text = body.get("share_text") or body.get("url") or ""
            if not isinstance(text, str):
                raise HTTPException(422, "分享文本格式无效")
            try:
                links = require_share_urls(text, limit=10)
            except ShareLinkError as exc:
                raise HTTPException(400, str(exc)) from None
            if not body.get("all_links", False):
                index = body.get("link_index", 0)
                if type(index) is not int or not 0 <= index < len(links):
                    raise HTTPException(400, "link_index 超出范围")
                links = [links[index]]
            for link in links:
                require_platform(link.platform)
            return
        if resource == "reports" and not query.get("platform"):
            # The existing report implementation otherwise exports all platforms.
            raise MallError("导出报告须明确选择已授权平台", "platform_required")
        if resource == "stats":
            return  # Local aggregate, no remote work or mutation.
        if not identified:
            # Resolve documented endpoint/model defaults, never infer from the UI.
            route = request.scope.get("route")
            fields = getattr(getattr(route, "dependant", None), "body_params", [])
            for field in fields:
                field_type = getattr(field, "type_", None)
                platform_field = getattr(field_type, "model_fields", {}).get("platform")
                default = getattr(platform_field, "default", None)
                if isinstance(default, str) and default:
                    require_platform(default)
                    identified = True
            if not identified:
                raise MallError(
                    "无法确定业务所属平台，请明确选择平台或账号", "platform_required"
                )
