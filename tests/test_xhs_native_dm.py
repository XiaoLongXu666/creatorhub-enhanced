import asyncio
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.browser.xhs_native_dm import NativeDmEnvelope, native_ack


def run(coro):
    return asyncio.run(coro)


def message(**changes):
    return dict(sender='self', receiver='peer', text='你好！！！', content_type=1,
                group_chat=False, client_id='client-one', **changes)


@pytest.mark.parametrize('field,value', [('sender','other'), ('receiver','other'),
    ('text','other'), ('group_chat',True), ('content_type',2), ('client_id','')])
def test_encrypted_request_requires_exact_native_identity_and_content(field, value):
    env=NativeDmEnvelope('self','peer','你好！！！')
    m=message();m[field]=value
    env.page=NS(evaluate=AsyncMock(return_value=m))
    with pytest.raises(ValueError,match='target_mismatch'):
        run(env.verify({'message':'native-ciphertext'}))
    assert env.approved is None


def test_envelope_is_one_use_and_ciphertext_cannot_change_after_reservation():
    env=NativeDmEnvelope('self','peer','你好！！！')
    env.page=NS(evaluate=AsyncMock(return_value=message()))
    run(env.verify({'message':'native-ciphertext'}))
    with pytest.raises(ValueError,match='not_reserved'):
        env.take({'message':'changed-ciphertext'})
    assert env.take({'message':'native-ciphertext'})['client_id']=='client-one'
    with pytest.raises(ValueError,match='duplicate'):
        env.take({'message':'native-ciphertext'})
    with pytest.raises(ValueError,match='already_reserved'):
        run(env.verify({'message':'native-ciphertext'}))


@pytest.mark.parametrize('body', [{}, {'message':''}, {'message':1},
    {'message':'cipher','receiver':'other'}, {'message':'x'*65537}])
def test_unknown_encrypted_body_stops(body):
    with pytest.raises(ValueError): NativeDmEnvelope.digest(body)


@pytest.mark.parametrize('ack,expected', [
    ({'client_id':'client-one','message_id':'server-one','code':0,'message':'ok'},'submitted'),
    ({'client_id':'wrong','message_id':'server-one','code':0,'message':'ok'},'uncertain'),
    ({'client_id':'client-one','message_id':'different','code':0,'message':'ok'},'uncertain'),
    ({'client_id':'client-one','code':400,'message':'refused'},'rejected'),
    ({'client_id':'client-one','message_id':'server-one','code':0,'message':'pending'},'uncertain'),
    ({'client_id':'client-one','message_id':'server-one','code':104,'message':'ok'},'uncertain'),
])
def test_native_ack_must_match_the_reserved_client_message(ack,expected):
    env=NS(decode_ack=AsyncMock(return_value=ack))
    result=run(native_ack({'code':0,'data':{'chatAck':'native-ack','messageId':'server-one'}},env,'client-one'))
    assert result[0]==expected  # none of these is confirmed without history


def test_refusal_keeps_safe_platform_reason_and_which_ack_failed():
    env = NS(decode_ack=AsyncMock(return_value={
        'client_id': 'client', 'code': 1001, 'message': '由于对方的权限设置，你无法向TA发送消息'}))
    state, _, reason = run(native_ack({'code': 0, 'data': {'chat_ack': 'raw'}}, env, 'client'))
    assert state == 'rejected' and 'stage=chat_ack' in reason and '对方的权限设置' in reason
    state, _, reason = run(native_ack({'code': 104, 'msg': 'session token=private'}, env, 'client'))
    assert state == 'rejected' and reason == 'platform_refused:code=104:stage=http_body'


def test_raw_http_ack_uses_snake_case_before_native_sdk_normalization():
    env=NS(decode_ack=AsyncMock(return_value=dict(client_id='client',message_id='server',code=0,message='ok')))
    assert run(native_ack({'code':0,'data':{'message_id':'server','chat_ack':'raw'}},env,'client')) == (
        'submitted','server','accepted_not_confirmed')
    env.decode_ack.assert_awaited_once_with('raw')
    assert run(native_ack({'code':0,'data':{'message_id':'server','messageId':'different'}},env,'client'))[0]=='uncertain'


@pytest.mark.parametrize('wrong_uuid,duplicate', [(False,False),(True,False),(False,True)])
@pytest.mark.parametrize('state', ['submitted', 'uncertain', 'rejected'])
def test_history_reconciles_missing_ack_id_by_uuid_not_text(monkeypatch,wrong_uuid,duplicate,state):
    from app.browser.xhs_dm_evidence import confirm_message
    from app.platforms.interaction import WriteOutcome,WriteState,InteractionRequest,UserRef
    from app.browser import xhs_im
    result=WriteOutcome(WriteState(state),'xhs','dm.send_first','browser',
        evidence=('native_http_accepted',),
        related_ids=(('conversation_id','peer'),('conversation_state','absent_before_send'),('client_message_id','client')))
    request=InteractionRequest(platform='xhs',account_id=3,operation='dm.send_first',transport='browser',user=UserRef('xhs',uid='peer'),text='你好！！！')
    row=dict(server_msg_id='server',sender_uid='self',receiver_uid='peer',text=request.text,
             group_chat=False,raw={'id':'server','uuid':'different' if wrong_uuid else 'client'})
    # A same-text old message cannot become evidence for this execution.
    old={**row,'server_msg_id':'older','raw':{'uuid':'older-client'}}
    rows=[old,row]+([dict(row)] if duplicate else [])
    monkeypatch.setattr(xhs_im,'fetch_history_in_page',AsyncMock(return_value=({'messages':rows},'')))
    out=run(confirm_message(result,page=object(),sender_uid='self',request=request))
    if wrong_uuid or duplicate:
        assert out.state==WriteState(state) and not out.result_id
    else:
        assert out.state==WriteState.CONFIRMED and out.result_id=='server'
        assert dict(out.related_ids)['conversation_state']=='created'


@pytest.mark.parametrize('change', ['sender', 'receiver', 'group', 'text', 'missing_server_id'])
def test_matching_client_uuid_still_requires_exact_peer_and_server_record(monkeypatch, change):
    from app.browser.xhs_dm_evidence import confirm_message
    from app.platforms.interaction import WriteOutcome, WriteState, InteractionRequest, UserRef
    from app.browser import xhs_im
    result = WriteOutcome(WriteState.SUBMITTED, 'xhs', 'dm.send_first', 'browser',
        evidence=('native_http_accepted',),
        related_ids=(('conversation_id', 'peer'), ('client_message_id', 'client')))
    request = InteractionRequest(platform='xhs', account_id=3, operation='dm.send_first',
        transport='browser', user=UserRef('xhs', uid='peer'), text='你好！！！')
    row = dict(server_msg_id='server', sender_uid='self', receiver_uid='peer',
        text=request.text, group_chat=False, raw={'id': 'server', 'uuid': 'client'})
    if change == 'missing_server_id':
        row['raw'].pop('id')
        row['server_msg_id'] = 'client'  # shared reader's compatibility fallback
    else:
        field = {'sender': 'sender_uid', 'receiver': 'receiver_uid',
                 'group': 'group_chat', 'text': 'text'}[change]
        row[field] = True if change == 'group' else 'other'
    monkeypatch.setattr(xhs_im, 'fetch_history_in_page', AsyncMock(return_value=({'messages': [row]}, '')))
    out = run(confirm_message(result, page=object(), sender_uid='self', request=request))
    assert out.state == WriteState.SUBMITTED and not out.result_id


@pytest.mark.parametrize('data', [{}, {'out_message_list': None}, {'out_message_list': []}])
def test_history_schema_failure_is_not_an_empty_conversation(monkeypatch, data):
    from app.browser import xhs_im
    monkeypatch.setattr(xhs_im, '_page_json', AsyncMock(return_value={
        'status': 200, 'body': {'code': 0, 'data': data}}))
    history, error = run(xhs_im.fetch_history_in_page(object(), 'peer', peer_uid='peer', self_uid='self'))
    if data.get('out_message_list') == []:
        assert not error and history['messages'] == []
    else:
        assert error == 'xhs_history_response_incomplete' and not history


def test_observer_delegates_unchanged_native_encryption_and_binds_exact_chunks():
    script=Path('app/browser/xhs_native_envelope.js').read_text()
    node=r'''
const assert=require('assert').strict, vm=require('vm');
const script=JSON.parse(process.argv[1]);
const calls=[];
const original=function(plain,scheme) {
  calls.push([plain,scheme]);return Buffer.from(plain,'binary').toString('base64');
};
const nativePem=()=>({encrypt:original});
const forge={pki:{publicKeyFromPem:nativePem}};
const decode=b=>JSON.parse(Buffer.from(b).toString('utf8'));
const proto={ChatOneMessage:{decode},ChatACK:{decode}};
const modules={52336:forge,22306:{u:{xiaohongshu:{bifrost:{rrmp:proto}}}}};
const window={webpackChunkxhs_pc_web:{push:args=>args[2](id=>modules[id])}};
const install=vm.runInNewContext('('+script+')',{window,Uint8Array,Error});
install({key:'test',publicKey:'native-public-key'});
const rsa=forge.pki.publicKeyFromPem('native-public-key');
const input=Buffer.from(JSON.stringify({version:1,element:'chatSendMessage',chatSendMessage:{
  sender:'self',receiver:'peer',content:'你好！！！',contentType:1,groupChat:false,mid:'id'}})).toString('binary');
const parts=[input.slice(0,117),input.slice(117)];
const cipher=parts.map(p=>rsa.encrypt(p,'RSAES-PKCS1-V1_5')).join('');
assert.equal(calls.length,2);
assert.equal(calls[0][0],parts[0]);assert.equal(calls[0][1],'RSAES-PKCS1-V1_5');
assert.throws(()=>window.test.claim(cipher+'x'),/ciphertext_unbound/);
const m=window.test.claim(cipher);
assert.equal(m.sender,'self');assert.equal(m.receiver,'peer');assert.equal(m.text,'你好！！！');
assert.throws(()=>window.test.claim(cipher),/ciphertext_unbound/);
window.test.dispose();assert.equal(rsa.encrypt,original);
assert.equal(forge.pki.publicKeyFromPem,nativePem);assert.equal(window.test,undefined);
'''
    subprocess.run(['node','-e',node,json.dumps(script)],check=True,capture_output=True,text=True)
