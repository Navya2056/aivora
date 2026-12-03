"""Creating a git repo at hand-off time for work that isn't in one, with guards."""

import subprocess
import time
from pathlib import Path

from conftest import OWNER

from app.handoff import gitops


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True).stdout.strip()


def test_protected_folders_are_refused():
    home = Path.home()
    for p in (home, home / "Desktop", home / "OneDrive" / "Desktop", home / "Documents", home / ".claude",
              home / ".claude" / "projects", home.parent, Path(home.anchor)):
        assert gitops.is_protected(p), p
    assert not gitops.is_protected(home / "OneDrive" / "Desktop" / "Dashboard shOWROOM")
    for p in (home / "AppData" / "Local" / "Temp" / "claude", home / "AppData" / "Roaming" / "Claude" / "x"):
        assert gitops.is_protected(p), p  # nothing under AppData ever becomes a repo
    assert gitops.choose_work_folder([str(home / "AppData" / "Local" / "Temp" / "claude" / "s" / "a.py")], None) is None
    desktop = next(d for d in (home / "OneDrive" / "Desktop", home / "Desktop", home) if d.is_dir())
    repo, why = gitops.safe_init(str(desktop))
    assert repo is None and "refused" in why and not (desktop / ".git").exists()


def test_choose_work_folder(tmp_root):
    proj = tmp_root / "plain-proj"
    (proj / "src").mkdir(parents=True, exist_ok=True)
    (tmp_root / "other").mkdir(exist_ok=True)
    files = [str(proj / "src" / "a.js"), str(proj / "b.js"), str(tmp_root / "other" / "x.js")]
    assert gitops.choose_work_folder(files, None) == proj.resolve()
    # a file sitting directly in a protected folder gives no candidate; the session folder is used instead
    assert gitops.choose_work_folder([str(tmp_root / "loose.txt")], str(proj)) == proj.resolve()
    assert gitops.choose_work_folder([str(tmp_root / "loose.txt")], str(tmp_root)) is None


def test_never_wraps_an_existing_repo(tmp_root):
    top = tmp_root / "other"  # plays Desktop\OpenCode: holds a repo and a plain project side by side
    (top / "existing-repo").mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(top / "existing-repo"), "init", "-q"], check=True)
    plain = top / "plain" / "src"
    plain.mkdir(parents=True, exist_ok=True)
    assert gitops.choose_work_folder([str(plain / "a.js")], None) == (top / "plain").resolve()


def test_safe_init_keeps_secrets_and_big_files_out(tmp_root, monkeypatch):
    monkeypatch.setattr(gitops, "MAX_FILE_BYTES", 1000)
    p = tmp_root / "init-me"
    (p / "src").mkdir(parents=True, exist_ok=True)
    (p / "src" / "app.js").write_text("x = 1\n")
    (p / ".env").write_text("PASSWORD=secret\n")
    (p / "server.key").write_text("KEY\n")
    (p / "video.mp4").write_bytes(b"0" * 5000)
    (p / "node_modules" / "lib").mkdir(parents=True, exist_ok=True)
    (p / "node_modules" / "lib" / "i.js").write_text("y\n")
    repo, why = gitops.safe_init(str(p))
    assert repo == str(p.resolve()), why
    tracked = set(git(p, "ls-files").splitlines())
    assert {"src/app.js", ".gitignore"} <= tracked
    assert not {".env", "server.key", "video.mp4", "node_modules/lib/i.js"} & tracked
    assert (p / "video.mp4").exists() and (p / ".env").exists()  # nothing deleted from disk
    assert "initial snapshot" in git(p, "log", "-1", "--format=%s")
    assert gitops.safe_init(str(p))[1] == "already a git repository"


def test_safe_init_refuses_huge_folders(tmp_root, monkeypatch):
    monkeypatch.setattr(gitops, "MAX_FILES", 3)
    p = tmp_root / "too-many"
    p.mkdir(exist_ok=True)
    for i in range(5):
        (p / f"f{i}.txt").write_text("x")
    repo, why = gitops.safe_init(str(p))
    assert repo is None and "more than 3 files" in why and not (p / ".git").exists()


def test_handoff_from_plain_folder_creates_repo(client, tmp_root):
    p = tmp_root / "plain-app"
    (p / "public").mkdir(parents=True, exist_ok=True)
    (p / "public" / "app.js").write_text("const a = 1;\n// claude: half done\n")
    session = {"title": "Plain folder work", "requests": ["Finish the retry"], "files": [str(p / "public" / "app.js")],
               "plan": [{"text": "Add retry", "status": "doing"}], "recent_assistant": ["Working on it"], "cwd": str(Path.home())}
    r = client.post("/api/v1/handoffs/dispatch", headers=OWNER,
                    json={"repo_path": str(Path.home()), "create_repo": True, "auto_register": True, "session": session})
    assert r.status_code == 200, r.text
    run_id = r.json()["id"]
    for _ in range(200):
        run = next(x for x in client.get("/api/v1/runs", headers=OWNER).json() if x["id"] == run_id)
        if run["status"] not in ("queued", "running"):
            break
        time.sleep(0.2)
    assert run["status"] == "finished" and run["project_id"] == "plain-app", run
    assert (p / ".git").exists()
    assert "retry" in git(p, "show", f"{run['branch']}:public/app.js")
    assert git(p, "rev-parse", "--abbrev-ref", "HEAD") in ("master", "main")  # your folder stays on its own branch
