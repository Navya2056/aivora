"""Git helpers for hand-offs. Never touches the lead's working tree, index or branches
except to add a worktree and a `AIVORA/...` branch. Never pushes."""

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple


class GitError(RuntimeError):
    pass


def git(repo: str, *args: str, env: Optional[Dict[str, str]] = None, check: bool = True) -> str:
    full_env = dict(os.environ)
    full_env.setdefault("GIT_TERMINAL_PROMPT", "0")
    if env:
        full_env.update(env)
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", env=full_env)
    if check and p.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {p.stderr.strip() or p.stdout.strip()}")
    return p.stdout.strip()


def is_repo(path: str) -> bool:
    try:
        return git(path, "rev-parse", "--is-inside-work-tree") == "true"
    except Exception:
        return False


def toplevel(path: str) -> str:
    return str(Path(git(path, "rev-parse", "--show-toplevel")).resolve())


def head(repo: str) -> str:
    return git(repo, "rev-parse", "HEAD")


def current_branch(repo: str) -> str:
    return git(repo, "rev-parse", "--abbrev-ref", "HEAD", check=False) or "HEAD"


def snapshot_working_tree(repo: str, message: str) -> Tuple[str, bool]:
    """Commit object for the working tree *as it is now* (tracked + untracked, minus ignored),
    without changing the working tree, the real index or any branch.
    Returns (commit_sha, had_uncommitted_changes)."""
    base = head(repo)
    fd, tmp_index = tempfile.mkstemp(prefix="AIVORA-index-")
    os.close(fd)
    os.unlink(tmp_index)  # git creates it
    env = {"GIT_INDEX_FILE": tmp_index}
    try:
        git(repo, "read-tree", "HEAD", env=env)
        git(repo, "add", "-A", env=env)
        tree = git(repo, "write-tree", env=env)
    finally:
        if os.path.exists(tmp_index):
            os.unlink(tmp_index)
    if tree == git(repo, "rev-parse", "HEAD^{tree}"):
        return base, False
    sha = git(repo, "commit-tree", tree, "-p", base, "-m", message,
              env={"GIT_AUTHOR_NAME": "lead (uncommitted at hand-off)", "GIT_AUTHOR_EMAIL": "lead@AIVORA.local",
                   "GIT_COMMITTER_NAME": "AIVORA", "GIT_COMMITTER_EMAIL": "AIVORA@AIVORA.local"})
    return sha, True


def add_worktree(repo: str, path: str, branch: str, commit: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "-b", branch, path, commit)


def remove_worktree(repo: str, path: str) -> None:
    git(repo, "worktree", "remove", "--force", path, check=False)


def commit_all(worktree: str, author_name: str, author_email: str, message: str) -> Optional[str]:
    git(worktree, "add", "-A")
    if not git(worktree, "status", "--porcelain"):
        return None
    git(worktree, "-c", f"user.name={author_name}", "-c", f"user.email={author_email}",
        "commit", "-q", "--no-verify", "-m", message,
        env={"GIT_COMMITTER_NAME": "AIVORA", "GIT_COMMITTER_EMAIL": "AIVORA@AIVORA.local"})
    return head(worktree)


def diff_files(repo: str, a: str, b: str) -> List[Dict]:
    """Per-file change list between two commits, with line counts."""
    if a == b:
        return []
    # --no-renames: a rename is reported as delete + add, which keeps paths unambiguous.
    status = {}
    for line in git(repo, "-c", "core.quotepath=off", "diff", "--name-status", "--no-renames", a, b).splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            status[parts[1]] = {"A": "added", "M": "modified", "D": "deleted"}.get(parts[0][:1], "modified")
    out = []
    for line in git(repo, "-c", "core.quotepath=off", "diff", "--numstat", "--no-renames", a, b).splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        added, removed, path = parts[0], parts[1], parts[2]
        out.append({
            "path": path,
            "change_type": status.get(path, "modified"),
            "lines_added": int(added) if added.isdigit() else 0,
            "lines_removed": int(removed) if removed.isdigit() else 0,
        })
    return out


# ----------------------------------------------------------------- creating a repo for a hand-off
DEFAULT_GITIGNORE = """# Added by AIVORA when it created this repository for a hand-off
node_modules/
.venv/
venv/
__pycache__/
*.pyc
dist/
build/
.next/
.cache/
*.log
.env
.env.*
!.env.example
*.pem
*.key
*.pfx
*.p12
id_rsa*
*.token
secrets/
.DS_Store
Thumbs.db
"""
MAX_FILES = 20000
MAX_TOTAL_BYTES = 1024 ** 3  # 1 GB
MAX_FILE_BYTES = 50 * 1024 ** 2  # larger files are excluded locally (.git/info/exclude)
_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", ".cache"}


def protected_folders() -> List[Path]:
    """Folders AIVORA must never turn into a repo (too broad, or config)."""
    home = Path.home()
    names = ["", "Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music", "OneDrive",
             "OneDrive/Desktop", "OneDrive/Documents", "AppData", "AppData/Local", "AppData/Roaming",
             "AppData/Local/Temp", ".claude", ".aivora", ".config", ".local"]
    out = [(home / n).resolve() for n in names]
    out += [p.resolve() for p in home.parents]  # C:\Users, C:\
    extra = os.environ.get("AIVORA_PROTECTED_DIRS", "")
    out += [Path(x).resolve() for x in extra.split(os.pathsep) if x.strip()]
    return out


def is_protected(path: Path) -> bool:
    p = path.resolve()
    prot = protected_folders()
    if p in prot:
        return True
    home = Path.home().resolve()
    allowed = [Path(x).resolve() for x in os.environ.get("AIVORA_ALLOW_DIRS", "").split(os.pathsep) if x.strip()]
    if any(a == p or a in p.parents for a in allowed):
        return False
    # config folders and everything under AppData (temp, scratch, app data) are never project folders
    for cfg in (home / ".claude", home / ".aivora", home / ".config", home / ".local", home / "AppData"):
        if cfg == p or cfg in p.parents:
            return True
    return False


def contains_repo(folder: Path, depth: int = 4) -> bool:
    """Is there a git repo inside `folder` (a .git dir or file a few levels down)?"""
    base = len(folder.parts)
    for root, dirs, fnames in os.walk(folder):
        if ".git" in dirs or ".git" in fnames:
            return True
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS] if len(Path(root).parts) - base < depth else []
    return False


def work_folder_candidates(files: List[str], cwd: Optional[str]) -> List[Path]:
    """Folders that could become the repo for files that aren't in one, best first.

    For the edited files, the candidates are the folders between the nearest protected folder (e.g. Desktop)
    and the files: highest first, skipping any that already contain another git repo. The group with most
    edited files wins. Falls back to the session folder if it isn't protected."""
    prot = set(protected_folders())
    groups: dict = {}
    for f in files:
        fp = Path(f)
        if not fp.is_absolute():
            continue
        d = fp.parent.resolve()
        if is_protected(d):
            continue
        chain = [d, *d.parents]
        top = next((i for i, anc in enumerate(chain) if anc in prot or is_protected(anc)), len(chain))
        path_down = list(reversed(chain[:top]))  # highest allowed folder first, down to the file's folder
        if path_down:
            groups.setdefault(path_down[0], {"count": 0, "path": path_down})
            g = groups[path_down[0]]
            g["count"] += 1
            if len(path_down) < len(g["path"]):
                g["path"] = path_down  # keep the shortest chain (closest to the common ancestor)
    if groups:
        best = max(groups.values(), key=lambda g: g["count"])
        return [c for c in best["path"] if c.exists() and not contains_repo(c)]
    if cwd:
        c = Path(cwd).resolve()
        if c.exists() and c.is_dir() and not is_protected(c) and not contains_repo(c):
            return [c]
    return []


def choose_work_folder(files: List[str], cwd: Optional[str]) -> Optional[Path]:
    cands = work_folder_candidates(files, cwd)
    return cands[0] if cands else None


def safe_init(folder: str) -> Tuple[Optional[str], str]:
    """Create a git repo in `folder` with a first commit of its current contents. Returns (repo_path, message);
    repo_path is None when AIVORA refuses (protected folder, too big)."""
    p = Path(folder).resolve()
    if not p.is_dir():
        return None, f"not a folder: {p}"
    if is_repo(str(p)):
        return toplevel(str(p)), "already a git repository"
    if is_protected(p):
        return None, f"refused: {p} is a protected folder (home, Desktop, Documents, OneDrive root, config, ...)"
    n, total, big = 0, 0, []
    for root, dirs, fnames in os.walk(p):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for fn in fnames:
            try:
                size = (Path(root) / fn).stat().st_size
            except OSError:
                continue
            n += 1
            if size > MAX_FILE_BYTES:
                big.append((Path(root) / fn).relative_to(p).as_posix())
            else:
                total += size
            if n > MAX_FILES:
                return None, f"refused: {p} has more than {MAX_FILES} files"
    if total > MAX_TOTAL_BYTES:
        return None, f"refused: {p} holds {total / 1024 ** 3:.1f} GB (limit 1 GB)"
    git(str(p), "init", "-q")
    gi = p / ".gitignore"
    if not gi.exists():
        gi.write_text(DEFAULT_GITIGNORE, encoding="utf-8")
    if big:  # local-only exclude: big files stay on disk but out of git
        excl = p / ".git" / "info" / "exclude"
        excl.parent.mkdir(parents=True, exist_ok=True)
        with open(excl, "a", encoding="utf-8") as f:
            f.write("\n# AIVORA: files over 50 MB\n" + "\n".join("/" + b for b in big) + "\n")
    git(str(p), "add", "-A")
    git(str(p), "-c", "user.name=AIVORA", "-c", "user.email=AIVORA@AIVORA.local", "commit", "-q", "--allow-empty",
        "-m", "AIVORA: initial snapshot (repository created so a stand-in could continue the work)")
    return str(p), f"created git repository in {p} ({n} files" + (f", {len(big)} large files left out" if big else "") + ")"


def in_scope(path: str, allowed: List[str]) -> bool:
    if not allowed:
        return True
    p = path.replace("\\", "/")
    for a in allowed:
        a = a.replace("\\", "/").strip()
        if not a:
            continue
        if a.endswith("/**"):
            a = a[:-3]
        if p == a or p.startswith(a.rstrip("/") + "/"):
            return True
    return False
