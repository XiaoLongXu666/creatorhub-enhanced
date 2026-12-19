import asyncio
import hmac
import secrets
from fastapi import APIRouter, HTTPException, Request
from .manager import get_manager
from .security import MallError

router = APIRouter(prefix="/api/mall", tags=["mall"])
_local_token = secrets.token_urlsafe(32)


@router.get("/session")
def session():
    return {"csrf_token": _local_token}


@router.get("/status")
async def status():
    return await asyncio.to_thread(get_manager().status)


@router.post("/{action}")
async def action(action: str, request: Request):
    if not hmac.compare_digest(request.headers.get("X-Mall-Session", ""), _local_token):
        raise HTTPException(403, "请从本机商城账号面板操作")
    actions = {
        "login": "start_login",
        "cancel-login": "cancel_login",
        "activate": "activate",
        "sync": "sync",
        "logout": "logout",
    }
    if action not in actions:
        raise HTTPException(404, "未知商城操作")
    try:
        return await asyncio.to_thread(getattr(get_manager(), actions[action]))
    except MallError as e:
        raise HTTPException(e.status, {"code": e.code, "message": str(e)}) from None
