"""The timing test waits for a quiet machine, but never forever."""
import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_tests.py"


@pytest.fixture
def runner(monkeypatch):
    spec = importlib.util.spec_from_file_location("quiet_run_tests", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.os, "cpu_count", lambda: 10)
    return module


class Machine:
    def __init__(self, *loads):
        self.loads, self.now = list(loads), 0.0

    def load(self):
        value = self.loads.pop(0) if len(self.loads) > 1 else self.loads[0]
        return value, value, value

    def wait(self, runner, limit):
        return runner.wait_for_quiet(limit, load=self.load, clock=lambda: self.now, sleep=self.sleep)

    def sleep(self, seconds):
        self.now += seconds


def test_quiet_machine_starts_at_once(runner):
    machine = Machine(4.0)
    assert machine.wait(runner, 600) and machine.now == 0


def test_busy_machine_is_waited_for(runner):
    machine = Machine(30.0, 12.0, 3.9)
    assert machine.wait(runner, 600) and machine.now == 10


def test_wait_ends_at_its_limit_and_says_so(runner, capsys):
    machine = Machine(30.0)
    assert not machine.wait(runner, 12) and machine.now == 12
    assert "still busy" in capsys.readouterr().out


def test_zero_disables_the_wait(runner):
    machine = Machine(30.0)
    assert not machine.wait(runner, 0) and machine.now == 0


def test_platform_without_load_average_does_not_wait(runner, monkeypatch):
    monkeypatch.delattr(runner.os, "getloadavg", raising=False)
    assert runner.wait_for_quiet(600)
