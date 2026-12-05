"""TeamShift: the workspace's one shared daily budget for proactive nudges (teamshift#6966).

heartbeat2 wakes, hyperactive pulses and follow-through cards each had their own cap, so three features could add up to a dozen
texts a day. The shared ledger (`proactive_ledger.py`, installed by the workspace follow-through plugin) is the one place they all
ask. This module is heartbeat2's side: `admit` before a wake is dispatched (a capped or quiet-hours wake is held, never dropped:
its occurrence stays pending and is asked again on the next tick) and `record` once the wake was accepted.

Where the ledger is not installed, nothing here caps anything. A broken ledger never stops a wake. The ledger is found only beside
this plugin's own install directory, never from the environment, a config value or a path in a message.
"""
import importlib.util
import logging
from datetime import datetime, timezone
from pathlib import Path

LOG = logging.getLogger('heartbeat2')
SOURCE = 'heartbeat2'        # a fixed source name in the ledger, never matched from message text
PERSON = 'workspace'         # proactive_ledger.WORKSPACE: one budget per workspace, shared with hyperactive and follow-through
LEDGER_DIRS = (Path(__file__).resolve().parent.parent.parent / 'workspace-follow-through',)
_cache = {}


def ledger():
    """The shared ledger module, or None where it is not installed or does not load."""
    for base in LEDGER_DIRS:
        path = base / 'proactive_ledger.py'
        if not path.is_file():
            continue
        if path not in _cache:
            try:
                spec = importlib.util.spec_from_file_location('ts_proactive_ledger_hb2', path)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                _cache[path] = mod
            except Exception:
                LOG.warning('heartbeat2 shared nudge ledger failed to load')
                _cache[path] = None
        return _cache[path]
    return None


def settings():
    """(daily cap or None for the ledger default) from Hermes' config: teamshift.proactive_daily_cap."""
    try:
        from hermes_cli.config import load_config_readonly
        ts = (load_config_readonly() or {}).get('teamshift')
    except Exception:
        return None
    cap = ts.get('proactive_daily_cap') if isinstance(ts, dict) else None
    return cap if isinstance(cap, int) and not isinstance(cap, bool) else None


def _args(tz, now):
    cap = settings()
    at = datetime.fromtimestamp(now, timezone.utc) if now is not None else None
    return {'tz': getattr(tz, 'key', tz), 'at': at, **({'cap': cap} if cap is not None else {})}


def admit(tz, now):
    """True when one more proactive wake may be delivered now. A wake that is not admitted is held, so nothing is lost."""
    mod = ledger()
    if mod is None:
        return True
    try:
        return bool(mod.admit(PERSON, SOURCE, **_args(tz, now))[0])
    except Exception:
        return True


def record(tz, now):
    """Count one proactive wake that was accepted for delivery."""
    mod = ledger()
    if mod is None:
        return
    try:
        mod.record(PERSON, SOURCE, **{k: v for k, v in _args(tz, now).items() if k != 'cap'})
    except Exception:
        pass
