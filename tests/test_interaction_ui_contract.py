"""Minimal PR5 read projections, temporary DB and real local FastAPI contract."""
import asyncio
import shutil
import subprocess

import httpx
import pytest

from test_interaction_drafts import project, sources, create, store
from app.models import CommentTask


def test_interaction_ui_node():
    node=shutil.which('node')
    if not node:pytest.skip('Node not installed')
    result=subprocess.run([node,'tests/web_interactions.cjs'],capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stdout+result.stderr


def test_ui_projections_exact_source_counts_and_holds(project):
    import app.main as main
    body=sources(count=3);bid=create(body)['id']
    legacy=store(CommentTask(content='legacy',status='draft'))
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app,client=('127.0.0.1',123)),base_url='http://127.0.0.1') as client:
            target=body['targets'][1]
            response=await client.get('/api/interactions/targets',params={**target,'account_id':body['account_id'],'platform':'douyin','operation':body['operation']})
            assert response.status_code==200,response.text
            assert [i['record_id'] for i in response.json()['items']]==[target['record_id']]
            assert 'source_type' in response.json()['items'][0]
            result=(await client.get(f'/api/interactions/batches/{bid}')).json()
            assert result['counts']['blocked']==3 and result['counts']['generation_failed']==0
            tasks=(await client.get('/api/comment-tasks',params={'platform':'douyin'})).json()
            assert next(t for t in tasks if t['id']==legacy)['interaction_hold'] is False
            assert all(t['interaction_hold'] for t in tasks if t['id']!=legacy)
            assert all(t['status']=='draft' for t in tasks)
    asyncio.run(scenario())
