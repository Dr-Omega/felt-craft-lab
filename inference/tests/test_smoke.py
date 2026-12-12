from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from inference import smoke


@pytest.mark.parametrize("status", [0, 1, "timeout"])
def test_probe_separate_and_recover(monkeypatch, tmp_path, status):
    events = []

    @contextmanager
    def service(folder):
        events.append("start")
        yield None
        events.append("stop")

    def probe(args, timeout):
        assert args[3] == "--probe" and events[-1] == "stop"
        events.append("probe")
        if status == "timeout":
            raise smoke.subprocess.TimeoutExpired(args, timeout)
        return SimpleNamespace(returncode=status)

    def render(call, folder, name, key, prompt=smoke.PROMPT, scale=1):
        events.append(name)
        return (key if scale else "base", prompt)

    monkeypatch.setattr(smoke, "mkdtemp", lambda **kw: tmp_path)
    monkeypatch.setattr(smoke, "service", service)
    monkeypatch.setattr(smoke, "render", render)
    monkeypatch.setattr(smoke.subprocess, "run", probe)
    if status:
        with pytest.raises(SystemExit, match="2048 failed"):
            smoke.main()
    else:
        smoke.main()
    assert events[-5:] == ["stop", "probe", "start", "recovery", "stop"]
