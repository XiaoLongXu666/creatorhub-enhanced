"""Backend policy. Missing/unknown features deny; no runtime bypass switch."""

from functools import wraps
import inspect
from contextvars import ContextVar
from .manager import get_manager
from .security import MallError


_platform_context = ContextVar("mall_platform", default=None)


def require(feature="workspace_use", count=None):
    claims = get_manager().require(feature, count)
    platform = _platform_context.get()
    if platform and claims["features"].get("platform_" + platform) is not True:
        raise MallError("当前套餐未开放此平台业务", "platform_denied")
    return claims


def guarded(feature, *, record=None, id_arg=None):
    def decorate(fn):
        signature = inspect.signature(fn)

        @wraps(fn)
        async def run(*args, **kwargs):
            require(feature)
            from .platforms import require_platform, require_record, require_account

            bound = signature.bind_partial(*args, **kwargs)
            bound.apply_defaults()
            values = bound.arguments
            platform = None
            if record:
                platform = require_record(record, values[id_arg]).platform
            if values.get("platform"):
                require_platform(values["platform"])
                platform = values["platform"]
            if values.get("account_id"):
                platform = require_account(values["account_id"]).platform
            if values.get("account") is not None:
                require_platform(values["account"].platform)
                platform = values["account"].platform
            if values.get("aweme") is not None:
                require_platform(values["aweme"].platform)
                platform = values["aweme"].platform
            token = _platform_context.set(platform or _platform_context.get())
            try:
                return await fn(*args, **kwargs)
            finally:
                _platform_context.reset(token)

        return run

    return decorate


def allowed(feature="workspace_use"):
    try:
        require(feature)
        return True
    except MallError:
        return False


# Reading existing data remains available without a subscription. Unknown APIs
# default to protected, including GET APIs that start work or access platforms.
LOCAL_READS = (
    r"/api/(overview/summary|accounts|task-queue|account-works|follows|dm/conversations|dm/messages|dm/auto-reply-rules|hub/summary|dm/inbox|accounts/workbench)",
    r"/api/(monitors|contents|comments|comment-watches|danmaku|danmaku-watches|publish|comment-rules|comment-tasks|account-actions|account-operations|groups|live-leads|browser-grid|webhooks|webhook-events|notifications)",
    r"/api/(settings(?:/engine|/transport-matrix)?|browser-backends|browser-runtimes|proxies(?:/options)?|risk-control/(?:config|accounts|summary|audit))",
    r"/api/(account-stats/\d+|accounts/\d+/(?:environment|fingerprint|follows/sync-job|dm/automation/status)|risk-control/accounts/\d+/events)",
    r"/api/(collections(?:/\d+(?:/contents|/comments)?)?|monitors/\d+/contents|account-works/\d+/(?:comments|danmaku)|follows/\d+|groups/\d+/(?:members|events)|follow-sync-jobs/[^/]+)",
    r"/api/(share-download/history|interactions/batches(?:/\d+)?|interactions/intents/\d+)",
    r"/api/(contents/\d+/(?:media|local-media)|share-download/history/\d+/(?:preview|media/\d+)|collections/\d+/contents/\d+/(?:media|local-media/\d+))",
)


def api_feature(method, path):
    import re

    if not path.startswith("/api/") or path.startswith("/api/mall/"):
        return None
    if method in ("GET", "HEAD") and any(re.fullmatch(p, path) for p in LOCAL_READS):
        return None
    if method == "POST" and (
        re.fullmatch(
            r"/api/(?:follow-sync-jobs/[^/]+|(?:collections|account-actions|comment-tasks)/\d+)/cancel",
            path,
        )
        or path == "/api/task-queue/batch-stop"
    ):
        return None
    if "/reports/" in path or path.endswith(".xlsx"):
        return "data_export"
    if "generate" in path or path == "/api/settings/ai-test":
        return "ai_copy"
    if "/dm/auto-reply-rules" in path:
        return "automation"
    if "/interactions/" in path or "/account-actions" in path or "/dm/" in path:
        return "interactions"
    if "/comment-rules" in path or "/comment-tasks" in path:
        return "automation"
    if "/publish" in path or "/repost-" in path:
        return "publishing"
    if "/share-download" in path or path.endswith("/retry-download"):
        return "downloads"
    if "/collections" in path:
        return "collection"
    if "/follows/" in path or "/follow-sync-jobs/" in path:
        return "collection"
    if "/account-works/" in path and path.endswith("/sync"):
        return "monitoring"
    if any(p in path for p in ("/monitors", "/comment-watches", "/danmaku-watches")):
        return "monitoring"
    return "workspace_use"


class MallAccessMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            feature = api_feature(scope["method"], scope["path"])
            if feature:
                try:
                    require(feature)
                except MallError as e:
                    from starlette.responses import JSONResponse

                    await JSONResponse(
                        {"detail": str(e), "code": e.code}, status_code=e.status
                    )(scope, receive, send)
                    return
        await self.app(scope, receive, send)
