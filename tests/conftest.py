"""FakeCtx follows fish-audio-hermes's Hermes-loader package pattern."""
import importlib.util
import sys
import socket
import ipaddress
import urllib.parse
from types import ModuleType
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))


def clear_gateway_turn_registry():
    registry = vars(sys).pop('_heartbeat2_gateway_turn_state_v1', {})
    for lock, state in registry.values():
        # Restart simulations reuse the fixture's Store, which still holds these containers.
        with lock:
            for container in vars(state).values():
                container.clear()


@pytest.fixture(autouse=True)
def isolate_gateway_turn_registry():
    # Clear last, after monkeypatch has restored any registry a test temporarily removed.
    clear_gateway_turn_registry()
    yield
    clear_gateway_turn_registry()


class FakeClock:
    def __init__(self, wall=1760270400.0, elapsed=100.0):
        self.wall = wall
        self.elapsed = elapsed

    def now(self):
        return self.wall

    def monotonic(self):
        return self.elapsed

    def advance(self, seconds):
        self.wall += seconds
        self.elapsed += seconds


class FakeCtx:
    def __init__(self):
        self.tools = {}
        self.hooks = {}
        self.commands = {}
        self.cli_commands = {}
        self.skills = {}
        self.skill_descriptions = {}

    def register_tool(self, name, **kwargs):
        self.tools[name] = kwargs

    def register_hook(self, name, fn):
        self.hooks.setdefault(name, []).append(fn)

    def register_command(self, name, **kwargs):
        self.commands[name] = kwargs

    def register_cli_command(self, name, **kwargs):
        self.cli_commands[name] = kwargs

    def register_skill(self, name, path, description=""):
        self.skills[name] = Path(path)
        self.skill_descriptions[name] = description


def load_plugin_package():
    name = "hermes_plugins_test.heartbeat2"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, PLUGIN_ROOT / "__init__.py", submodule_search_locations=[str(PLUGIN_ROOT)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("hermes_plugins_test", type(sys)("hermes_plugins_test"))
    sys.modules[name] = module
    spec.loader.exec_module(module)
    _apply_policy_defaults()
    return module


# TeamShift: the fork ships safer Policy defaults (tests/test_teamshift.py covers them). The upstream suite was written
# against upstream's defaults, so every other test runs with these three restored. Command watchers stay hard off: no
# default can turn them back on, and the upstream tests for them are removed.
UPSTREAM_DEFAULTS = {"agent_can_create": "yes", "max_model_wakes_per_day": 24, "daily_cost_limit_usd": 0.0}
_ACTIVE_DEFAULTS = {}
_ORIGINAL_DEFAULTS = {}


def _policy_classes():
    import dataclasses
    for key, module in list(sys.modules.items()):
        if (key == "heartbeat2.policy" or key.endswith(".heartbeat2.policy")) and dataclasses.is_dataclass(getattr(module, "Policy", None)):
            yield module.Policy


def _set_policy_defaults(cls, values):
    import dataclasses
    names = [f.name for f in dataclasses.fields(cls) if f.init]
    defaults = list(cls.__init__.__defaults__)
    offset = len(names) - len(defaults)
    for key, value in values.items():
        defaults[names.index(key) - offset] = value
        cls.__dataclass_fields__[key].default = value
        setattr(cls, key, value)
    cls.__init__.__defaults__ = tuple(defaults)


def _apply_policy_defaults():
    for cls in _policy_classes():
        _ORIGINAL_DEFAULTS.setdefault(cls, {k: cls.__dataclass_fields__[k].default for k in UPSTREAM_DEFAULTS})
        _set_policy_defaults(cls, _ACTIVE_DEFAULTS or _ORIGINAL_DEFAULTS[cls])


def _teamshift_skips():
    skips, reason = {}, ''
    for line in (Path(__file__).parent/'teamshift_skips.txt').read_text().splitlines():
        if line.startswith('## '): reason = line[3:]
        elif line.strip() and not line.startswith('#'): skips[line.strip()] = reason
    return skips


def pytest_collection_modifyitems(config, items):
    # TeamShift: skip exactly the upstream tests for removed features; a listed id that no longer exists is an error, so the list
    # cannot go stale silently.
    skips = _teamshift_skips()
    collected = {item.nodeid for item in items}
    for item in items:
        if item.nodeid in skips: item.add_marker(pytest.mark.skip(reason=skips[item.nodeid]))
    if not config.args or config.args == [str(Path(__file__).parent)] or config.args == ['tests']:
        missing = sorted(set(skips) - collected)
        if missing: raise pytest.UsageError('tests/teamshift_skips.txt lists tests that no longer exist: ' + ', '.join(missing[:5]))


@pytest.fixture(autouse=True)
def upstream_policy_defaults(request):
    if request.node.path.name == "test_teamshift.py":
        yield
        return
    import heartbeat2.policy  # noqa: F401  (the sys.path copy the unit tests import directly)
    _ACTIVE_DEFAULTS.update(UPSTREAM_DEFAULTS)
    _apply_policy_defaults()
    try:
        yield
    finally:
        _ACTIVE_DEFAULTS.clear()
        _apply_policy_defaults()


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture(autouse=True)
def no_network(isolate_gateway_turn_registry, monkeypatch):
    def refused(*args, **kwargs):
        raise AssertionError("U1 unit tests must not use network")
    monkeypatch.setattr(socket.socket, "connect", refused)
    monkeypatch.setattr(socket.socket, "connect_ex", refused)
    monkeypatch.setattr(socket.socket, "sendto", refused)
    monkeypatch.setattr(socket, "create_connection", refused)
    monkeypatch.setattr(socket, "getaddrinfo", refused)


@pytest.fixture
def fake_ctx():
    return FakeCtx()


def install_probe_helpers(monkeypatch):
    """Hermes seams for stdlib-only units; integration always uses real modules."""
    def module(name):
        result = ModuleType(name)
        monkeypatch.setitem(sys.modules, name, result)
        return result
    for name in ('tools', 'agent'):
        if name not in sys.modules:
            module(name).__path__ = []
    safety = module('tools.url_safety')
    safety._BLOCKED_HOSTNAMES = frozenset({'metadata.google.internal', 'metadata.goog'})
    def reason(ip, allow_private):
        if str(ip) == '169.254.169.254': return 'cloud metadata address'
        if not allow_private and not ip.is_global: return 'private/internal address'
        return None
    def blocked(url):
        host = urllib.parse.urlsplit(url).hostname.rstrip('.').lower()
        if host in safety._BLOCKED_HOSTNAMES: return True
        try: return reason(ipaddress.ip_address(host), True) is not None
        except ValueError: return False
    def safe(url):
        host = urllib.parse.urlsplit(url).hostname.rstrip('.').lower()
        if blocked(url) or host == 'localhost': return False
        try: return reason(ipaddress.ip_address(host), False) is None
        except ValueError: return True
    safety._resolved_ip_block_reason = reason
    safety.is_always_blocked_url = blocked
    safety.is_safe_url = safe
    files = module('agent.file_safety')
    files.get_read_block_error = lambda path: None
    return safety, files


@pytest.fixture(autouse=True)
def hermes_probe_helpers(request, isolate_gateway_turn_registry, monkeypatch):
    if 'integration' not in request.node.path.parts:
        return install_probe_helpers(monkeypatch)


@pytest.fixture
def plugin():
    return load_plugin_package()
