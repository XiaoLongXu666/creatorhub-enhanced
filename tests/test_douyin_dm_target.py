"""Native conversation row bindings; synthetic DOM, no platform sessions."""
import asyncio
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.browser.douyin_dm_target import SCAN, CHECK, ROWS, open_existing_conversation


ARGS = {'conversation_id': '0:1:100:200', 'uid': '200', 'sec_uid': 'peer'}
NODE = r"""
const data=JSON.parse(require('fs').readFileSync(0,'utf8'));
global.getComputedStyle=e=>({visibility:e.hidden?'hidden':'visible'});
const rows=data.rows.map(s=>{
 const el={nodeType:1,isConnected:true,hidden:s.hidden,getClientRects:()=>s.hidden?[]:[{}]};
 const props={conversation:Object.create({get id(){return s.id},get toParticipantUserId(){return s.uid},get toParticipantSecUserId(){return s.sec}})};
 el.__reactFiber$test={stateNode:el,memoizedProps:{},return:{stateNode:s.parentDOM?{nodeType:1}:null,memoizedProps:props}};
 if(s.conflict)el.__reactProps$test={conversation:{id:'other',toParticipantUserId:s.uid,toParticipantSecUserId:s.sec}};
 return el;
});
global.document={querySelectorAll:()=>rows};
console.log(JSON.stringify(require('vm').runInThisContext(data.script)(data.args)));
"""


def scan(rows):
    return json.loads(subprocess.run(['node', '-e', NODE],input=json.dumps(
        {'rows': rows, 'script': SCAN, 'args': ARGS}),text=True,capture_output=True,
        check=True,timeout=5).stdout)


def row(**kwargs):
    return dict(id=ARGS['conversation_id'], uid='200', sec='peer', **kwargs)


def test_current_row_native_getters_prove_full_conversation_identity():
    assert scan([row()]) == [0]
    assert scan([row(), row(hidden=True)]) == [0]
    assert scan([row(), row()]) == [0, 1]


@pytest.mark.parametrize('change',[{'id':'0:1:100:300'},{'uid':'300'},{'sec':'other'},
    {'id':''},{'uid':9007199254740992},{'parentDOM':True},{'conflict':True}])
def test_wrong_missing_unsafe_or_borrowed_identity_never_selects(change):
    assert scan([dict(row(), **change)]) == []


def test_existing_conversation_is_rechecked_and_clicked_once_in_page_world():
    async def scenario():
        node=SimpleNamespace(evaluate=AsyncMock(return_value=True),click=AsyncMock())
        panel=SimpleNamespace(is_visible=AsyncMock(return_value=True))
        locator=SimpleNamespace(count=AsyncMock(return_value=1),nth=lambda i:panel)
        page=SimpleNamespace(locator=lambda s: SimpleNamespace(nth=lambda i:node) if s==ROWS else locator,
            evaluate=AsyncMock(return_value=[0]),wait_for_timeout=AsyncMock())
        request=SimpleNamespace(conversation_id=ARGS['conversation_id'],user=SimpleNamespace(uid='200',sec_uid='peer'))
        await open_existing_conversation(page,request)
        page.evaluate.assert_awaited_once_with(SCAN,ARGS,isolated_context=False)
        node.evaluate.assert_awaited_once_with(CHECK,ARGS,isolated_context=False)
        node.click.assert_awaited_once()
        page.evaluate.return_value=[0,1]
        with pytest.raises(ValueError,match='identity_conflict'):await open_existing_conversation(page,request)
        assert node.click.await_count==1
    asyncio.run(scenario())
