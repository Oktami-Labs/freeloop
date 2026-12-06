"""Sign in with ChatGPT and the Responses backend, against the fake server."""
from __future__ import annotations

import json
import os
import stat
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from fake_openrouter import Fake, jwt, r_call, r_text, text  # noqa: E402

from freeloop import backends, config  # noqa: E402
from freeloop.agent import Agent  # noqa: E402
from freeloop.auth import DYNAMIC_CLIENT, AuthError, ChatGPTAuth, NeedLogin  # noqa: E402
from freeloop.openrouter import Client  # noqa: E402
from freeloop.session import Session  # noqa: E402


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr("freeloop.auth.CALLBACK_PORT", 0)  # do not occupy a real login's port
    f = Fake([])
    yield f
    f.close()


def tokens(fake: Fake, nonce: str, client_id: str = "oaiapp_1", access: str = "at-1", refresh: str = "rt-1",
           scope: str = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct") -> dict:
    return {"access_token": access, "refresh_token": refresh, "expires_in": 3600, "scope": scope,
            "id_token": jwt({"iss": fake.base, "aud": client_id, "nonce": nonce, "exp": time.time() + 3600,
                             "email": "me@example.com", "sub": "user-1"})}


def browser_returns(login: Any, **params: str) -> None:
    """What the browser does at the end of the sign-in: load the loopback redirect."""
    urllib.request.urlopen(login.redirect_uri + "?" + urllib.parse.urlencode(params), timeout=10).read()


def sign_in(fake: Fake, home: Path) -> ChatGPTAuth:
    auth = ChatGPTAuth(home, issuer=fake.base)
    login = auth.begin()
    q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(login.url).query).items()}
    fake.token_script.append((200, tokens(fake, q["nonce"])))
    browser_returns(login, code="c-1", state=q["state"], client_id="oaiapp_1")
    login.wait()
    return auth


# ---- sign-in ---------------------------------------------------------------------------------------------------- #
def test_first_sign_in_registers_and_stores_tokens(fake, tmp_path):
    auth = ChatGPTAuth(tmp_path, issuer=fake.base)
    login = auth.begin()
    q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(login.url).query).items()}
    assert login.url.startswith(fake.base + "/api/accounts/authorize?")
    assert q["client_id"] == DYNAMIC_CLIENT and q["agent_name_hint"] == "freeloop"
    assert q["redirect_uri"].startswith("http://127.0.0.1:") and q["redirect_uri"].endswith("/auth/callback")
    assert q["code_challenge_method"] == "S256" and q["resource"] == "https://api.openai.com/v1"
    assert "chatgpt.tokens.use.direct" in q["scope"].split() and q["ext_agent_host_id"].startswith("urn:uuid:")
    fake.token_script.append((200, tokens(fake, q["nonce"])))
    browser_returns(login, code="c-1", state=q["state"], client_id="oaiapp_1")
    assert login.wait() == {"email": "me@example.com"}
    form = fake.forms[0]
    assert form["grant_type"] == "authorization_code" and form["client_id"] == "oaiapp_1"
    assert form["redirect_uri"] == q["redirect_uri"] and len(form["code_verifier"]) >= 43
    assert stat.S_IMODE(os.stat(tmp_path / "auth.json").st_mode) == 0o600
    assert auth.token() == "at-1" and auth.account()["email"] == "me@example.com"


def test_sign_in_rejects_a_wrong_state_and_a_bad_nonce(fake, tmp_path):
    auth = ChatGPTAuth(tmp_path, issuer=fake.base)
    login = auth.begin()
    browser_returns(login, code="c", state="forged", client_id="oaiapp_1")
    with pytest.raises(AuthError, match="state mismatch"):
        login.wait()
    login = auth.begin()
    q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(login.url).query).items()}
    fake.token_script.append((200, tokens(fake, "another-nonce")))
    browser_returns(login, code="c", state=q["state"], client_id="oaiapp_1")
    with pytest.raises(AuthError, match="did not check out"):
        login.wait()


def test_sign_in_without_plan_scope_is_refused(fake, tmp_path):
    auth = ChatGPTAuth(tmp_path, issuer=fake.base)
    login = auth.begin()
    q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(login.url).query).items()}
    fake.token_script.append((200, tokens(fake, q["nonce"], scope="openid profile email")))
    browser_returns(login, code="c", state=q["state"], client_id="oaiapp_1")
    with pytest.raises(AuthError, match="did not grant plan usage"):
        login.wait()


def test_pasted_callback_url_works(fake, tmp_path):
    auth = ChatGPTAuth(tmp_path, issuer=fake.base)
    login = auth.begin()
    q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(login.url).query).items()}
    fake.token_script.append((200, tokens(fake, q["nonce"])))
    login.submit("http://127.0.0.1:9/auth/callback?" + urllib.parse.urlencode(
        {"code": "c", "state": q["state"], "client_id": "oaiapp_1"}))
    assert login.wait()["email"] == "me@example.com"


def test_refresh_rotates_and_relogin_keeps_the_client(fake, tmp_path):
    auth = sign_in(fake, tmp_path)
    rec = auth.record()
    rec["expires_at"] = time.time() + 10                     # inside the renewal margin
    auth._save(rec)
    fake.token_script.append((200, {"access_token": "at-2", "refresh_token": "rt-2", "expires_in": 3600}))
    assert auth.token() == "at-2"
    assert fake.forms[-1]["grant_type"] == "refresh_token" and fake.forms[-1]["refresh_token"] == "rt-1"
    assert auth.record()["refresh_token"] == "rt-2"
    fake.token_script.append((400, {"error": "refresh_token_reused"}))
    with pytest.raises(NeedLogin):
        auth.token(force=True)
    assert auth.account() is None and auth.record()["client_id"] == "oaiapp_1"
    again = auth.begin()
    q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(again.url).query).items()}
    assert q["client_id"] == "oaiapp_1" and "agent_name_hint" not in q
    again.close()


def test_logout_revokes(fake, tmp_path):
    auth = sign_in(fake, tmp_path)
    assert auth.logout() is True
    revoke = fake.forms[-1]
    assert revoke["_path"] == "/oauth/revoke" and revoke["token"] == "rt-1" and revoke["client_id"] == "oaiapp_1"
    assert auth.account() is None
    with pytest.raises(NeedLogin):
        auth.token()


# ---- the Responses backend -------------------------------------------------------------------------------------- #
class Run:
    def __init__(self, fake: Fake, home: Path, script: list[Any], model: str = "chatgpt:gpt-test", **over: Any):
        fake.script.extend(script)
        self.fake, self.home = fake, home
        self.work = home / "work"
        self.work.mkdir(exist_ok=True)
        self.cfg = config.check({**config.DEFAULTS, "api_base": fake.url, "retry_base_s": 0.01,
                                 "stream_idle_timeout_s": 2, "login_shell": False, **over})
        self.auth = sign_in(fake, home)
        self.session = Session.create(home, self.work, model, "high")
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.agent = self.make(model)

    def make(self, model: str) -> Agent:
        catalog = Client(self.fake.url, None).models(self.home / "models.json")
        b = backends.make(self.cfg, self.home, model, catalog, self.session.read_meta()["uuid"], auth=self.auth,
                          chatgpt_base=self.fake.base + "/v1", env={"OPENROUTER_API_KEY": "sk"})
        return Agent(self.cfg, self.session, b, self.home, lambda k, **d: self.events.append((k, d)))

    def body(self, n: int) -> dict[str, Any]:
        return self.fake.requests[n]


def test_responses_tool_loop_and_faithful_replay(fake, tmp_path):
    r = Run(fake, tmp_path, [r_call("echo hi"), r_text("All done.")])
    assert r.agent.run("go") == ("done", "All done.")
    b0, b1 = r.body(0), r.body(1)
    assert b0["store"] is False and b0["stream"] is True and b0["model"] == "gpt-test"
    assert b0["instructions"].startswith("You are a coding agent")
    assert b0["include"] == ["reasoning.encrypted_content"] and b0["reasoning"] == {"summary": "auto", "effort": "high"}
    for banned in ("max_output_tokens", "temperature", "top_p", "truncation", "metadata", "user",
                   "previous_response_id", "max_tokens", "messages"):
        assert banned not in b0
    assert b0["tools"][0]["name"] == "bash" and b0["tools"][0]["type"] == "function"
    assert b0["input"] == [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "go"}]}]
    kinds = [i["type"] for i in b1["input"]]
    assert kinds == ["message", "reasoning", "function_call", "function_call_output", "message"]
    assert b1["input"][1]["encrypted_content"] == "ENC==" and b1["input"][2]["id"] == "fc_1"
    assert "hi" in b1["input"][3]["output"]
    auth_header = {k.lower(): v for k, v in fake.headers[-1].items()}["authorization"]
    assert auth_header == "Bearer at-1"
    meta = r.session.read_meta()
    assert meta["cost_usd"] == 0 and meta["billing"] == "plan" and meta["cached_tokens"] == 80
    status = [d["line"] for k, d in r.events if k == "status"][-1]
    assert "chatgpt plan" in status and "$" not in status


def test_edited_assistant_text_is_replayed_plainly(fake, tmp_path):
    r = Run(fake, tmp_path, [r_text("first answer"), r_text("second")])
    r.agent.run("one")
    r.agent.items[1]["content"] = "edited answer"
    r.agent.run("two")
    replay = r.body(1)["input"]
    assert {"type": "message", "role": "assistant", "content": "edited answer"} in replay
    assert not any(i.get("id") == "msg_1" for i in replay)


def test_usage_limit_is_not_retried(fake, tmp_path):
    limit = '{"error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "limit"}}'
    r = Run(fake, tmp_path, [("status", 429, limit, {"Retry-After": "0"})])
    status, summary = r.agent.run("go")
    assert status == "error" and "usage limit" in summary and "chatgpt.com/settings/usage" in summary
    assert len(fake.requests) == 1


def test_failed_response_mid_stream_is_retried(fake, tmp_path):
    failed = [{"type": "response.failed", "response": {"error": {"code": "server_error", "message": "oops"}}}]
    r = Run(fake, tmp_path, [failed, r_text("ok")])
    assert r.agent.run("go") == ("done", "ok")
    assert len(fake.requests) == 2


def test_expired_token_is_renewed_after_a_401(fake, tmp_path):
    r = Run(fake, tmp_path, [("status", 401, '{"error": {"message": "expired"}}', {}), r_text("ok")])
    fake.token_script.append((200, {"access_token": "at-2", "refresh_token": "rt-2", "expires_in": 3600}))
    assert r.agent.run("go") == ("done", "ok")
    assert {k.lower(): v for k, v in fake.headers[-1].items()}["authorization"] == "Bearer at-2"


def test_switching_between_openrouter_and_chatgpt(fake, tmp_path):
    r = Run(fake, tmp_path, [r_call("true"), r_text("from gpt"), text("from openrouter")])
    r.agent.run("one")
    r.agent.set_backend(r.make("test/model").backend)
    assert r.agent.run("two") == ("done", "from openrouter")
    msgs = fake.requests[2]["messages"]
    assert all("reasoning" not in m and "openai" not in m and "model" not in m for m in msgs)
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "tool", "user", "assistant", "user", "user"]
    assert r.session.read_meta()["model"] == "test/model"


def test_unknown_plan_model_is_refused(fake, tmp_path):
    auth = sign_in(fake, tmp_path)
    cfg = config.check({**config.DEFAULTS})
    with pytest.raises(backends.BackendError, match="no model 'gpt-nope'"):
        backends.make(cfg, tmp_path, "chatgpt:gpt-nope", None, "", auth=auth, chatgpt_base=fake.base + "/v1")
    assert [m["slug"] for m in backends.chatgpt_models(auth, tmp_path, fake.base + "/v1", refresh=True)] == ["gpt-test"]


def test_chatgpt_without_sign_in_says_so(tmp_path):
    cfg = config.check({**config.DEFAULTS})
    with pytest.raises(backends.BackendError, match="not signed in"):
        backends.make(cfg, tmp_path, "chatgpt:gpt-test", None, "")


def test_parse_ref():
    assert backends.parse_ref("chatgpt:gpt-6.2-astra") == ("chatgpt", "gpt-6.2-astra")
    assert backends.parse_ref("anthropic/claude-opus-5.5") == ("openrouter", "anthropic/claude-opus-5.5")
    assert backends.parse_ref("openrouter:openai/gpt-6.2-astra") == ("openrouter", "openai/gpt-6.2-astra")
    assert backends.canonical("openrouter:x/y") == "x/y"
    assert json.loads(json.dumps(backends.PROVIDERS)) == ["openrouter", "chatgpt"]


def test_stream_without_a_content_type_is_read_as_a_stream(fake, tmp_path):
    """api.openai.com sends the Responses event stream with no Content-Type header at all."""
    r = Run(fake, tmp_path, [("bare", r_call("echo hi")), ("bare", r_text("All done."))])
    assert r.agent.run("go") == ("done", "All done.")
    assert len(fake.requests) == 2 and not [d for k, d in r.events if k == "retry"]


def test_image_tool_separate_credentials_and_png(fake, tmp_path, monkeypatch):
    import base64
    import io
    from unittest.mock import Mock
    from fake_openrouter import r_done
    from freeloop import images

    monkeypatch.setenv(images.KEY_ENV, 'sk-for-images')
    # A tiny PNG served by the separate Images endpoint, not embedded in model context.
    b64 = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a0uUAAAAASUVORK5CYII='
    image_api = Mock()
    image_api.open.return_value = io.BytesIO(json.dumps({'data': [{'b64_json': b64}]}).encode())
    monkeypatch.setattr(images.urllib.request, 'build_opener', lambda *args: image_api)
    call = {'type': 'function_call', 'id': 'fc_img', 'call_id': 'call_img', 'name': images.NAME,
            'arguments': '{"prompt":"a lighthouse"}'}
    r = Run(fake, tmp_path, [[r_done([call])], r_text('Done')])
    assert r.agent.run('draw a picture') == ('done', 'Done')
    assert [t['name'] for t in r.body(0)['tools']] == ['bash', images.NAME]
    image_api.open.assert_called_once()
    req = image_api.open.call_args.args[0]
    assert req.full_url == 'https://api.openai.com/v1/images/generations'
    assert req.get_header('Authorization') == 'Bearer sk-for-images'
    assert json.loads(req.data)['prompt'] == 'a lighthouse'
    png, = r.session.out.glob('*.png')
    assert png.read_bytes() == base64.b64decode(b64)
    assert png.as_uri() in json.dumps(r.body(1)['input'])
    assert 'sk-for-images' not in r.session.transcript.read_text() and b64 not in r.session.transcript.read_text()
    assert images.KEY_ENV not in r.agent.shell_env()
    r.cfg['max_cost_usd'] = 1
    assert images.NAME not in [t['function']['name'] for t in r.agent.tools]
    r.cfg['max_cost_usd'] = None
    monkeypatch.delenv(images.KEY_ENV)
    assert 'unknown tool' in r.agent.call_tool({'name': images.NAME, 'arguments': call['arguments']}, 0)


def test_fresh_sign_in_never_reuses_previous_accounts_refresh_token(fake, tmp_path):
    auth = sign_in(fake, tmp_path)
    login = auth.begin()
    second = tokens(fake, login.nonce, access='new-access')
    second.pop('refresh_token')  # the service issued an access token only this time
    second['id_token'] = jwt({'iss': fake.base, 'aud': login.client_id, 'nonce': login.nonce,
                              'exp': time.time() + 3600, 'email': 'new@example.com', 'sub': 'new-user'})
    fake.token_script.append((200, second))
    browser_returns(login, code='new-code', state=login.state)
    assert login.wait()['email'] == 'new@example.com'
    assert auth.token() == 'new-access'
    with pytest.raises(NeedLogin):
        auth.token(force=True)
    assert not any(form.get('grant_type') == 'refresh_token' for form in fake.forms)


@pytest.mark.parametrize('modes', [['text', 'image'], ['text']])
def test_chatgpt_advertised_input_and_native_image_request(fake, tmp_path, modes):
    import base64
    from freeloop import attachments

    fake.chatgpt_models[0]['input_modalities'] = modes
    r = Run(fake, tmp_path, [r_text('ok')])
    assert r.agent.supports_images() == ('image' in modes)
    pic = tmp_path / 'x.gif'
    pic.write_bytes(base64.b64decode('R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=='))
    content, caption, _, _ = attachments.prepare('look', [{'path': str(pic)}], r.session.dir, r.agent.supports_images())
    assert r.agent.run(content) == ('done', 'ok')
    expected = [{'type': 'input_text', 'text': f'look\n\nImage paths:\n{pic}'}]
    if 'image' in modes:
        expected.append({'type': 'input_image', 'image_url': 'data:image/gif;base64,' + base64.b64encode(pic.read_bytes()).decode(), 'detail': 'auto'})
    assert r.body(0)['input'][0]['content'] == expected


def test_hosted_web_search_citations_replay_and_edits(fake, tmp_path):
    from fake_openrouter import r_done, r_event
    search = {'type': 'web_search_call', 'id': 'ws_1', 'status': 'completed',
              'action': {'type': 'search', 'query': 'release date'}}
    cite = {'type': 'url_citation', 'url': 'https://example.org/release', 'title': 'Release',
            'start_index': 0, 'end_index': 6}
    msg = {'type': 'message', 'status': 'completed', 'role': 'assistant', 'id': 'msg_1',
           'content': [{'type': 'output_text', 'text': 'Friday', 'annotations': [cite]}]}
    r = Run(fake, tmp_path, [[r_event('response.web_search_call.in_progress'), r_done([search, msg])],
                             r_text('OK'), r_text('Edited')], web_search=True)
    status, summary = r.agent.run('When was it released?')
    assert status == 'done' and summary == 'Friday\n\nSources:\n- <https://example.org/release>'
    assert r.body(0)['tools'][-1] == {'type': 'web_search'} and 'max_tool_calls' not in r.body(0)
    assert ('web_search', {}) in r.events
    assert r.agent.run('next') == ('done', 'OK')
    assert search in r.body(1)['input'] and msg in r.body(1)['input']
    r.cfg['web_search'] = False
    r.agent.items[1]['content'] = 'edited'
    assert r.agent.run('continue') == ('done', 'Edited')
    assert {'type': 'web_search'} not in r.body(2)['tools']
    assert search not in r.body(2)['input'] and msg not in r.body(2)['input']


def test_plan_calls_can_continue_a_capped_session_with_unknown_metered_spend(fake, tmp_path):
    r = Run(fake, tmp_path, [r_call('echo ok'), r_text('plan work done')], max_cost_usd=1)
    r.agent.meta.update(cost_known=False, cost_usd=1.5)  # earlier metered work doesn't consume plan calls
    assert r.agent.run('go') == ('done', 'plan work done')
    meta = r.session.read_meta()
    assert meta['cost_usd'] == 1.5 and not meta['cost_known'] and len(fake.requests) == 2
