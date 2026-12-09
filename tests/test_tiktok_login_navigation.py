import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from app.browser.tiktok_login import LoginDiagnostics, navigate, safe_url, error_kind
from app.browser.login import interactive_tiktok_login


class Page:
    url='https://www.tiktok.com/?token=DO_NOT_LOG'
    main_frame=object()
    def __init__(self):
        self.listeners={}
        self.goto=AsyncMock(return_value=NS(status=200,url=self.url))
        self.evaluate=AsyncMock(return_value={'ready_state':'loading','has_login':True})
        self.wait_for_timeout=AsyncMock()
        self.bring_to_front=AsyncMock()
        self.node=NS(wait_for=AsyncMock(),click=AsyncMock())
    def on(self,name,fn):self.listeners[name]=fn
    def remove_listener(self,name,fn):self.listeners.pop(name,None)
    def locator(self,_):return NS(first=self.node)
    def is_closed(self):return False


def test_navigation_separates_commit_from_visible_ui():
    page=Page();diag=LoginDiagnostics(page)
    state=asyncio.run(navigate(page,diag))
    assert page.goto.call_args.kwargs=={'wait_until':'commit','timeout':15000}
    assert state['committed'] and state['page_state']=='login'
    assert state['ready_state']=='loading' and not state['authentication_confirmed']
    assert page.goto.await_count==1
    assert 'DO_NOT_LOG' not in str(state)


def test_navigation_timeout_is_not_success_or_retry():
    page=Page();page.goto.side_effect=TimeoutError('token=DO_NOT_LOG')
    page.evaluate.return_value={'ready_state':'interactive','has_body':True}
    state=asyncio.run(navigate(page,LoginDiagnostics(page)))
    assert not state['committed'] and not state['authentication_confirmed']
    assert state['page_state']=='partial' and page.goto.await_count==1
    assert 'DO_NOT_LOG' not in str(state)


@pytest.mark.parametrize('value',[
 'https://user:secret@www.tiktok.com/login?token=DO_NOT_LOG#secret',
 'https://www.tiktok.com/@DO_NOT_LOG/video/123?token=secret',
 'https://www.tiktok.com/api/?Cookie=DO_NOT_LOG',
])
def test_urls_never_expose_auth_queries_or_user_path(value):
    assert 'DO_NOT_LOG' not in safe_url(value) and 'secret' not in safe_url(value)


def test_navigation_events_are_allowlisted():
    page=Page();diag=LoginDiagnostics(page)
    req=NS(url='https://www.tiktok.com/login?secret=DO_NOT_LOG',frame=page.main_frame,
        redirected_from=NS(url='https://www.tiktok.com/?code=DO_NOT_LOG'),
        is_navigation_request=lambda:True,resource_type='document',failure='net::ERR_CONNECTION_RESET DO_NOT_LOG')
    diag.request(req);diag.response(NS(request=req,url=req.url,status=302));diag.failed(req)
    page.listeners['console'](NS(type='error',text='DO_NOT_LOG https://host/?token=secret'))
    page.listeners['pageerror'](RuntimeError('DO_NOT_LOG'))
    assert 'DO_NOT_LOG' not in str(diag.snapshot())
    assert diag.events[1]['http_status']==302
    assert diag.events[2]['error_kind']=='net::ERR_CONNECTION_RESET'
    diag.detach();assert not page.listeners


@pytest.mark.parametrize('flags,state',[
 ({'verification':True},'verification'),({'restricted':True},'restricted'),
 ({'has_login':True},'login'),({'has_content':True},'content')])
def test_page_state_does_not_authorize_login(flags,state):
    page=Page();page.evaluate.return_value=flags
    result=asyncio.run(LoginDiagnostics(page).inspect())
    assert result['page_state']==state and not result['authentication_confirmed']


def test_manual_window_survives_navigation_timeout_and_preserves_cookies():
    page=Page();page.goto.side_effect=TimeoutError('failed')
    # App-context remains logged out. Visible login is not authenticated identity.
    page.evaluate.return_value={'isLogin':False,'user':{'uid':'1','uniqueId':'me'}}
    ctx=NS(new_page=AsyncMock(return_value=page),close=AsyncMock(),clear_cookies=AsyncMock(),storage_state=AsyncMock())
    snapshots=[]
    async def status(value):
        assert not ctx.close.await_count  # window stays open throughout manual wait
        snapshots.append(value)
    result=asyncio.run(interactive_tiktok_login(NS(open_headed=AsyncMock(return_value=ctx)),NS(),
        timeout_seconds=.01,force_reauth=True,status_callback=status))
    assert result==(False,'','')
    assert not ctx.storage_state.await_count and not ctx.clear_cookies.await_count
    assert ctx.close.await_count==1 and not snapshots[-1]['authentication_confirmed']


def test_diagnostic_callback_failure_cannot_save_or_leak_session():
    page=Page()
    ctx=NS(new_page=AsyncMock(return_value=page),close=AsyncMock(),storage_state=AsyncMock())
    callback=AsyncMock(side_effect=RuntimeError('DO_NOT_LOG'))
    result=asyncio.run(interactive_tiktok_login(NS(open_headed=AsyncMock(return_value=ctx)),NS(),
        timeout_seconds=0,status_callback=callback))
    assert result==(False,'','') and ctx.close.await_count==1
    assert not ctx.storage_state.await_count


def test_oauth_popup_is_scoped_and_returns_to_tiktok():
    from app.browser.tiktok_login import LoginPopups
    from unittest.mock import Mock
    parent, popup = Page(), Page()
    popup.url='https://accounts.google.com/o/oauth2/auth?client_id=DO_NOT_LOG'
    attach=Mock();diag=LoginDiagnostics(parent)
    tracker=LoginPopups(parent,diag,attach)
    asyncio.run(tracker.opened(popup))
    attach.assert_called_with(popup)
    popup.listeners['close']()
    attach.assert_called_with(parent)
    assert 'DO_NOT_LOG' not in str(diag.snapshot())
    tracker.detach();assert 'popup' not in parent.listeners


def test_popup_follow_retains_login_task_context():
    from contextvars import ContextVar
    from app.browser.tiktok_login import LoginPopups
    current=ContextVar('task',default=None);seen=[]
    token=current.set('owned-login')
    parent,popup=Page(),Page()
    tracker=LoginPopups(parent,LoginDiagnostics(parent),lambda p:seen.append((current.get(),p)))
    current.reset(token)  # Browser events may arrive on the driver reader context.
    asyncio.run(tracker.opened(popup))
    assert seen==[('owned-login',popup)]


def test_popup_window_grows_within_screen_bounds():
    from app.browser.tiktok_login import enlarge_login_popup
    page=Page();page.evaluate.return_value={'width':1920,'height':1080}
    cdp=NS(send=AsyncMock(side_effect=[{'windowId':7},{},{}]),detach=AsyncMock())
    page.context=NS(new_cdp_session=AsyncMock(return_value=cdp))
    result=asyncio.run(enlarge_login_popup(page))
    assert result=={'width':1100,'height':900,'left':410,'top':90}
    assert cdp.send.call_args.args==('Browser.setWindowBounds',{'windowId':7,'bounds':result})
    cdp.detach.assert_awaited_once()


@pytest.mark.parametrize('context,expected,uid',[
 ({'isLogin':False},'logged_out',''),
 ({},'unconfirmed',''),
 ({'user':{'uid':'1','uniqueId':'me'}},'authenticated','1'),
 ({'user':{'uid':'2','uniqueId':'other'}},'unconfirmed','1')])
def test_reopened_session_requires_matching_hydrated_identity(context,expected,uid):
    from app.browser.tiktok_login import session_state
    page=Page();page.evaluate.return_value=context
    assert asyncio.run(session_state(page,uid))==expected
