"""Exercise the exact RPC command the interactive CLI hands Node, without a desktop or live account."""
import json
from pathlib import Path

import pytest

from freeloop import cli
from fake_openrouter import tool_call
from test_rpc import core  # noqa: F401 -- RPC subprocess and fake provider


@pytest.mark.parametrize(('limit', 'value', 'status'), [('--max-turns', '1', 'stopped_max_turns'),
                                                    ('--max-cost', '0.0001', 'stopped_max_cost')])
def test_interactive_limits_reach_loop(core, monkeypatch, tmp_path, limit, value, status):
    monkeypatch.setattr(cli, 'tui_entry', lambda: Path('tui/dist/main.js'))
    monkeypatch.setenv('FREELOOP_HOME', str(tmp_path / 'unused-home'))
    monkeypatch.setattr(cli.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(cli.sys.stdout, 'isatty', lambda: True)
    command = []
    monkeypatch.setattr(cli.os, 'execvpe', lambda exe, args, env: command.extend(json.loads(env['FREELOOP_CORE'])))
    assert cli.main(['-i', limit, value, '--bash-timeout', '5', '-e', 'low']) == 0
    assert command
    fake, c = core([tool_call('true')], argv=command)
    assert c.call('prompt', text='Take a step')['data']['status'] == status
    req, = fake.requests
    assert req['reasoning']['effort'] == 'low'
    tool = next(t['function'] for t in req['tools'] if t['function']['name'] == 'bash')
    assert 'default 5' in tool['description']
    assert not (c.home / 'state.json').exists()  # a one-off CLI override is not a preference


@pytest.mark.parametrize('bad', [['--max-cost', 'nan'], ['--max-cost', 'inf'], ['--max-turns', '0'],
                                 ['--bash-timeout', '86401']])
def test_invalid_launch_limit_before_tui_or_api(monkeypatch, tmp_path, bad):
    monkeypatch.setenv('FREELOOP_HOME', str(tmp_path))
    monkeypatch.setattr(cli, 'tui_entry', lambda: pytest.fail('must validate before launching the UI'))
    assert cli.main(['-i', *bad]) == 2
