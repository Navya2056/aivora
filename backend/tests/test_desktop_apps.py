"""The desktop app layer discovers whatever is installed, including future installs."""

import sys
from pathlib import Path

from conftest import OWNER  # the `client` fixture is discovered from conftest


def _fake_catalog(extra=None):
    python = str(Path(sys.executable))
    rows = [
        {
            "name": "Python",
            "publisher": "Python Software Foundation",
            "launch_target": python,
            "arguments": "",
            "icon": python,
            "source": "start_menu",
        },
        {
            "name": "Terminal",
            "publisher": "Microsoft",
            "launch_target": str(Path("C:/Windows/System32/cmd.exe")),
            "arguments": "",
            "icon": "",
            "source": "app_paths",
        },
        {"name": "Help", "publisher": "", "launch_target": "", "arguments": "", "icon": "", "source": "registry"},
    ]
    if extra:
        rows.extend(extra)
    return rows


class FakeProcess:
    pid = 4242


def test_sync_discovers_and_launches_apps(client, monkeypatch):
    from app.desktop import apps as mod

    monkeypatch.setattr(mod, "discover", lambda: _fake_catalog())
    out = client.post("/api/v1/desktop/apps/sync", headers=OWNER).json()
    assert out["discovered"] == 3
    assert out["added"] == 3

    rows = client.get("/api/v1/desktop/apps", headers=OWNER).json()
    names = {r["name"] for r in rows}
    assert names == {"Python", "Terminal", "Help"}
    assert not any(r["launch_target"] for r in rows if r["name"] == "Help")

    calls = []
    monkeypatch.setattr(mod.subprocess, "Popen", lambda *a, **k: calls.append((a, k)) or FakeProcess())
    launched = client.post(
        "/api/v1/desktop/apps/launch", headers=OWNER, json={"name": "Python"}
    ).json()
    assert launched["pid"] == 4242
    assert calls and calls[0][0][0][0].lower().endswith("python.exe")
    assert calls[0][1]["shell"] is False

    blocked = client.post(
        "/api/v1/desktop/apps/launch", headers=OWNER, json={"name": "Terminal"}
    )
    assert blocked.status_code == 403
    assert len(calls) == 1  # blocked target never reached Popen


def test_future_install_appears_after_resync(client, monkeypatch):
    from app.desktop import apps as mod

    monkeypatch.setattr(mod, "discover", lambda: _fake_catalog())
    client.post("/api/v1/desktop/apps/sync", headers=OWNER)

    future = {
        "name": "Future Designer 9000",
        "publisher": "Tomorrow Ltd",
        "launch_target": str(Path(sys.executable)),
        "arguments": "",
        "icon": "",
        "source": "start_menu",
    }
    # Same target as Python would dedupe; give it a distinct real executable.
    future["launch_target"] = str(Path(sys.executable).with_name("pythonw.exe"))
    if not Path(future["launch_target"]).exists():
        future["launch_target"] = str(Path(sys.executable))

    monkeypatch.setattr(mod, "discover", lambda: _fake_catalog([future]))
    out = client.post("/api/v1/desktop/apps/sync", headers=OWNER).json()
    assert out["added"] >= 1

    rows = client.get("/api/v1/desktop/apps?search=Future", headers=OWNER).json()
    assert any(r["name"] == "Future Designer 9000" for r in rows)
