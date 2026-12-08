"""TeamShift fork: safer defaults, command watchers hard off, no /pulse warm, no report-problem skill, neutral wording."""
from pathlib import Path

import pytest
import yaml

from heartbeat2 import commands, probes, registration
from heartbeat2.model import Wake
from heartbeat2.policy import Policy

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = yaml.safe_load((ROOT/'plugin.yaml').read_text())
SETTINGS = MANIFEST['config_schema']


def test_safer_defaults_in_code_and_manifest_agree():
    policy = Policy()
    assert policy.agent_can_create == SETTINGS['agent_can_create']['default'] == 'ask_first'
    assert policy.own_time_hours == SETTINGS['own_time_hours']['default'] == 0
    assert policy.owner_silent_checkin is False and SETTINGS['owner_silent_checkin']['default'] is False
    assert policy.probe_commands == SETTINGS['probe_commands']['default'] == ''
    assert policy.source_command is False and SETTINGS['source_command']['default'] is False
    assert policy.daily_cost_limit_usd == SETTINGS['daily_cost_limit_usd']['default'] == 1.0
    assert policy.max_model_wakes_per_day == SETTINGS['max_model_wakes_per_day']['default'] == 6


@pytest.mark.parametrize('settings', [
    {'source_command': True, 'probe_commands': 'git status, gh pr view'},
    {'source_command': True, 'probe_commands': 'git status', 'probe_command_env': 'git status = GH_TOKEN'},
])
def test_settings_cannot_turn_command_watchers_back_on(settings):
    policy = Policy.from_settings(settings)
    assert policy.source_command is False and policy.probe_commands == '' and policy.probe_command_env == ''
    assert not policy.command_allowed(['git', 'status'])
    assert Policy(source_command=True, probe_commands='git status').source_command is False


def test_a_stored_command_watcher_never_runs_a_program(tmp_path, monkeypatch):
    import subprocess
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('a command watcher started a program'))
    wake = Wake('agent:telegram:dm:unit', 'Check', 'command', trigger_json={'command': ['git', 'status']},
                probe_state_json=None, next_due_at=100)
    result = probes.check(wake, policy=Policy(), home=tmp_path)
    assert result['fire'] is False and result.get('error')


def test_pulse_warm_is_gone():
    assert 'warm' not in commands.HELP
    assert not hasattr(commands, '_warm') and not hasattr(commands, 'keep_warm_id')


def test_only_the_follow_ups_skill_ships_and_registers(fake_ctx):
    assert sorted(p.name for p in (ROOT/'skills').iterdir()) == ['follow-ups']
    registration.register(fake_ctx)
    assert set(fake_ctx.skills) == {'follow-ups'}
    assert not any('report' in name for name in fake_ctx.skills)


def test_customer_visible_text_is_neutral():
    texts = [MANIFEST['description'], (ROOT/'skills/follow-ups/SKILL.md').read_text(), commands.HELP]
    from heartbeat2 import grants, tool
    texts += [grants.UNGRANTED, grants.ADMIN_LIST_HINT, tool.APP_BACKEND_REFUSAL, tool.OTHER_BACKEND_WINDOW]
    texts += [str(v.get('label', '')) + ' ' + str(v.get('description', '')) for v in SETTINGS.values()]
    for text in texts:
        for name in ('HeartBeat', 'Hermes', 'Electric Sheep', 'Claude', 'OpenAI'):
            assert name not in text, (name, text[:200])
