"""LocalAccessMiddleware-protected drafts and reviewed browser releases."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlmodel import select

from . import interaction_service as service
from .db import get_session
from .models import InteractionBatch, InteractionIntent

router = APIRouter(prefix='/api/interactions', tags=['interactions'])
Operation = Literal['comments.reply_exact', 'dm.send_first']
SourceType = Literal['own_work', 'watch', 'keyword']


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Target(Input):
    source_type: SourceType
    source_record_id: int = Field(gt=0)
    record_id: int = Field(gt=0)


class BatchIn(Input):
    account_id: int = Field(gt=0)
    platform: str = Field(min_length=1, max_length=32)
    operation: Operation
    targets: list[Target] = Field(min_length=1, max_length=200)
    content: str = Field(default='', max_length=500)


class EditIn(Input):
    version: int = Field(gt=0)
    content: str = Field(max_length=500)


class Versioned(Input):
    id: int = Field(gt=0)
    version: int = Field(gt=0)


class SelectionIn(Input):
    items: list[Versioned] = Field(min_length=1, max_length=200)

    @model_validator(mode='after')
    def unique_ids(self):
        if len({x.id for x in self.items}) != len(self.items):
            raise ValueError('duplicate_intent_ids')
        return self


class ReviewIn(SelectionIn):
    decision: Literal['approved', 'rejected']
    note: str = Field(default='', max_length=1000)


class GenerateIn(SelectionIn):
    instructions: str = Field(default='', max_length=2000)


def keyed(request: Request):
    if not request.headers.get('idempotency-key'):
        raise HTTPException(422, 'Idempotency-Key required; reuse the same key on retries')


def engine():
    # Lazy access avoids a main/router import cycle and uses the existing engine.
    from .main import engine as current
    return current


@router.get('/targets')
def targets(account_id: int, platform: str, operation: Operation,
            source_type: SourceType, source_record_id: int,
            offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
            record_id: int | None = Query(None, gt=0)):
    from dataclasses import asdict
    from .platforms.interaction import capability
    from .platforms.browser_interaction import execution_route
    with get_session() as session:
        account = service.sender(session, account_id, platform)
        _, page = service.source_page(session, platform,
            {'source_type': source_type, 'source_record_id': source_record_id}, offset=offset, limit=limit, record_id=record_id)
        current = engine()
        return {**asdict(page), 'sending_account_id': account.id,
                'browser_execution': execution_route(platform, operation, account),
                'capabilities': [asdict(capability(platform, operation, t).for_account(
                    account, getattr(current, 'interaction_verifications', ()))) for t in ('api', 'browser')],
                'dispatch_enabled': False}


@router.post('/batches', dependencies=[Depends(keyed)])
def create_batch(body: BatchIn, request: Request):
    return service.create_batch(body.model_dump(), request)


@router.get('/batches')
def batches(account_id: int | None = None, platform: str | None = None,
            offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)):
    with get_session() as session:
        query = select(InteractionBatch)
        if account_id is not None:
            query = query.where(InteractionBatch.account_id == account_id)
        if platform is not None:
            query = query.where(InteractionBatch.platform == platform)
        rows = session.exec(query.order_by(InteractionBatch.id.desc()).offset(offset).limit(limit + 1)).all()
        return {'items': [{'id': r.id, 'account_id': r.account_id, 'platform': r.platform,
                          'operation': r.operation, 'created_at': r.created_at} for r in rows[:limit]],
                'has_more': len(rows) > limit}


@router.get('/batches/{batch_id}')
def batch(batch_id: int):
    with get_session() as session:
        return service.batch_detail(session, batch_id, engine())


@router.get('/intents/{intent_id}')
def intent(intent_id: int):
    with get_session() as session:
        return service.detail(session, service.required(session, InteractionIntent, intent_id), engine())


@router.put('/intents/{intent_id}', dependencies=[Depends(keyed)])
def edit(intent_id: int, body: EditIn, request: Request):
    return service.edit_draft(intent_id, body.model_dump(), request, engine())


@router.post('/generate', dependencies=[Depends(keyed)])
async def generate(body: GenerateIn, request: Request):
    return await service.generate(body.model_dump(), request, engine())


@router.post('/review', dependencies=[Depends(keyed)])
def review(body: ReviewIn, request: Request):
    return service.review(body.model_dump(), request, engine())


class QualifyIn(Input):
    version: int = Field(gt=0)
    account_id: int = Field(gt=0)
    target_id: str = Field(min_length=1, max_length=256)
    observed_entry: bool
    authorized_target: bool
    evidence: str = Field(min_length=5, max_length=1000)


class ReleaseIn(Input):
    version: int = Field(gt=0)
    authorized_target: bool


class ReconcileIn(Input):
    version: int = Field(gt=0)
    outcome: Literal['done', 'canceled']
    note: str = Field(min_length=1, max_length=500)
    platform_object_id: str = Field(default='', max_length=256)


@router.get('/intents/{intent_id}/qualification')
def qualification(intent_id: int):
    return intent(intent_id)


def actor(request):
    from .main import _require_risk_admin
    return _require_risk_admin(request)


@router.post('/intents/{intent_id}/qualify', dependencies=[Depends(keyed)])
def qualify(intent_id: int, body: QualifyIn, request: Request):
    from .interaction_execution import qualify as apply
    return apply(intent_id, body.model_dump(), request, engine(), actor(request))


@router.post('/intents/{intent_id}/release', dependencies=[Depends(keyed)])
def release(intent_id: int, body: ReleaseIn, request: Request):
    from .interaction_execution import release as apply
    return apply(intent_id, body.model_dump(), request, engine(), actor(request))


@router.post('/intents/{intent_id}/reconcile', dependencies=[Depends(keyed)])
def reconcile(intent_id: int, body: ReconcileIn, request: Request):
    from .interaction_execution import reconcile as apply
    return apply(intent_id, body.model_dump(), request, engine(), actor(request))


@router.post('/intents/{intent_id}/retry-not-submitted', dependencies=[Depends(keyed)])
def retry_not_submitted(intent_id: int, body: ReleaseIn, request: Request):
    from .interaction_execution import retry_not_submitted as apply
    return apply(intent_id, body.model_dump(), request, engine(), actor(request))


class BatchReleaseIn(SelectionIn):
    authorized_target: bool


@router.post('/batches/{batch_id}/release', dependencies=[Depends(keyed)])
def release_batch(batch_id: int, body: BatchReleaseIn, request: Request):
    from .interaction_execution import release_batch as apply
    return apply(batch_id, body.model_dump(), request, engine(), actor(request))
