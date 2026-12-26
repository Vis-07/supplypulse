import json
from types import SimpleNamespace

import pytest

from scripts import watch_realtime as watch


def test_guard_releases_on_battery_and_on_exception(monkeypatch):
    calls = []
    status = iter([True, True, False, True])
    kernel = SimpleNamespace(SetThreadExecutionState=lambda flag: calls.append(flag) or 1)
    monkeypatch.setattr(watch.ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False)
    monkeypatch.setattr(watch, "on_ac_power", lambda: next(status))
    with pytest.raises(RuntimeError):
        with watch.idle_guard(True) as guard:
            assert guard() and guard()
            assert not guard()
            assert guard()
            raise RuntimeError("interrupted")
    assert calls == [0x80000001, 0x80000000] * 2


def test_missing_minutes_and_feed_outage_do_not_pass(tmp_path, monkeypatch):
    output = tmp_path / "sample.jsonl"
    monkeypatch.setattr(watch.sys, "argv", ["watch", str(output), "--minutes", "4"])
    ticks = iter([0, 0, 0, 1, 240])
    monkeypatch.setattr(watch, "time", SimpleNamespace(time=lambda: next(ticks), sleep=lambda _: None))
    monkeypatch.setattr(watch, "dotenv_values", lambda _: {})
    monkeypatch.setattr(watch, "sample", lambda cfg: dict(core_ok=True, ok=False))
    assert watch.main() == 1
    assert [json.loads(line)["minute"] for line in output.read_text().splitlines()] == [0, 4]
    assert json.loads(output.with_suffix(".summary.json").read_text()) == dict(
        expected=5, samples=2, unhealthy=2, missing=3, missing_minute_ranges=[[1, 3]], core_unhealthy=0
    )
