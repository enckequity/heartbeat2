"""teamshift#6966: heartbeat2 wakes ask the workspace's shared daily nudge budget before they run, and count when accepted."""
from dataclasses import replace
import json
import pytest

from heartbeat2 import proactive
from test_engine import engine, arm, pending, session, KEY

FAKE_LEDGER = '''
import json, os
from datetime import timezone
CAP = 4
def _path(): return os.environ["FAKE_LEDGER_STATE"]
def _load():
    try: return json.load(open(_path()))
    except Exception: return {}
def _day(at, tz):
    from zoneinfo import ZoneInfo
    return at.astimezone(ZoneInfo(tz) if tz else timezone.utc).date().isoformat()
def admit(chat, source, at=None, tz=None, cap=CAP, **kw):
    used = sum(_load().get(_day(at, tz), {}).values())
    return (used < cap, "" if used < cap else "cap")
def record(chat, source, at=None, tz=None):
    s = _load(); d = s.setdefault(_day(at, tz), {}); d[source] = d.get(source, 0) + 1
    json.dump(s, open(_path(), "w"))
'''


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    (tmp_path / 'ledger').mkdir()
    (tmp_path / 'ledger' / 'proactive_ledger.py').write_text(FAKE_LEDGER)
    monkeypatch.setenv('FAKE_LEDGER_STATE', str(tmp_path / 'state.json'))
    monkeypatch.setattr(proactive, 'LEDGER_DIRS', (tmp_path / 'ledger',))
    monkeypatch.setattr(proactive, '_cache', {})
    monkeypatch.setattr(proactive, 'settings', lambda: None)
    mod = proactive.ledger()
    assert mod is not None
    return mod


def day(engine):
    return engine.policy.resolved_timezone()


def test_fifth_nudge_across_sources_is_held_then_goes_out_next_day(engine, ledger):
    engine.policy = replace(engine.policy, max_messages_per_day=50)
    from datetime import datetime, timezone
    now = datetime.fromtimestamp(engine.clock.now(), timezone.utc)
    for source in ('hyperactive', 'hyperactive', 'follow-through'):
        ledger.record('workspace', source, at=now, tz='UTC')
    w = arm(engine, creator='agent')
    o = pending(engine, w)
    assert engine.gate(w, o, engine.store.get_session(KEY))[0] == ''          # the fourth nudge of the day passes
    engine.dispatch(o)
    assert len(engine.ctx.calls) == 1
    assert json.load(open(ledger._path()))[now.date().isoformat()]['heartbeat2'] == 1   # recorded on acceptance
    engine.store.cas_occurrence(w.id, o.dedupe_key, 'claimed', 'started', attempt=1)
    engine.store.cas_occurrence(w.id, o.dedupe_key, 'started', 'done', attempt=1)   # the first turn finished
    w2 = arm(engine, creator='agent')
    o2 = pending(engine, w2, 't:second')
    assert engine.gate(w2, o2, engine.store.get_session(KEY)) == ('held_daily_cap', True, None)   # the fifth is deferred
    engine.dispatch(o2)
    held = engine.store.get_occurrence(w2.id, o2.dedupe_key)
    assert held.state == 'pending' and held.held_reason == 'held_daily_cap' and len(engine.ctx.calls) == 1
    engine.clock.advance(86400)                                                # next local day: nothing was dropped
    engine.dispatch(engine.store.get_occurrence(w2.id, o2.dedupe_key))
    assert len(engine.ctx.calls) == 2


def test_the_persons_own_reminder_is_never_held_or_counted(engine, ledger):
    from datetime import datetime, timezone
    now = datetime.fromtimestamp(engine.clock.now(), timezone.utc)
    for _ in range(4):
        ledger.record('workspace', 'hyperactive', at=now, tz='UTC')
    w = arm(engine, creator='user')
    o = pending(engine, w)
    assert engine.gate(w, o, engine.store.get_session(KEY))[0] == ''
    engine.dispatch(o)
    assert len(engine.ctx.calls) == 1
    assert 'heartbeat2' not in json.load(open(ledger._path()))[now.date().isoformat()]


def test_no_ledger_installed_caps_nothing(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(proactive, 'LEDGER_DIRS', (tmp_path / 'absent',))
    w = arm(engine, creator='agent')
    assert engine.gate(w, pending(engine, w), engine.store.get_session(KEY))[0] == ''


def test_a_broken_ledger_never_stops_a_wake(engine, tmp_path, monkeypatch):
    (tmp_path / 'bad').mkdir()
    (tmp_path / 'bad' / 'proactive_ledger.py').write_text('def admit(*a, **k): raise RuntimeError("boom")\ndef record(*a, **k): raise RuntimeError("boom")\n')
    monkeypatch.setattr(proactive, 'LEDGER_DIRS', (tmp_path / 'bad',))
    monkeypatch.setattr(proactive, '_cache', {})
    w = arm(engine, creator='agent')
    o = pending(engine, w)
    engine.dispatch(o)
    assert len(engine.ctx.calls) == 1


def test_urgent_wake_the_person_lets_through_and_their_recurring_wakes_are_not_budgeted(engine, ledger):
    from datetime import datetime, timezone
    now = datetime.fromtimestamp(engine.clock.now(), timezone.utc)
    for _ in range(4):
        ledger.record('workspace', 'hyperactive', at=now, tz='UTC')
    engine.policy = replace(engine.policy, quiet_hours_urgent=True)
    w = arm(engine, creator='agent', urgent=True)
    assert engine.gate(w, pending(engine, w), engine.store.get_session(KEY))[0] == ''
    w2 = arm(engine, 'every', creator='user')
    assert engine.gate(w2, pending(engine, w2, 't:two'), engine.store.get_session(KEY))[0] == ''


def test_a_redelivered_occurrence_counts_once(engine, ledger):
    """A group owner hold and an app-backend resend reset accepted:<id>; the nudge was still counted once (teamshift#9256)."""
    from datetime import datetime, timezone
    today = datetime.fromtimestamp(engine.clock.now(), timezone.utc).date().isoformat()
    w = arm(engine, creator='agent')
    o = pending(engine, w)
    engine.dispatch(o)
    assert len(engine.ctx.calls) == 1
    claimed = engine.store.get_occurrence(w.id, o.dedupe_key)
    assert engine.store.refund(w.id, o.dedupe_key, attempt=claimed.attempt)   # handed back for another delivery
    engine.store.set_meta('accepted:' + o.id, '0')          # what both reset paths do before the occurrence goes out again
    engine.clock.advance(3600)
    again = engine.store.get_occurrence(w.id, o.dedupe_key)
    assert engine.gate(w, again, engine.store.get_session(KEY))[0] == ''
    engine.dispatch(again)
    assert len(engine.ctx.calls) == 2
    assert json.load(open(ledger._path()))[today]['heartbeat2'] == 1
