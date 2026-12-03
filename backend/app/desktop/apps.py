"""Generic desktop application discovery, catalog and launcher.

There is no list of known applications. Every sync asks Windows what is installed
(registry uninstall keys, App Paths and Start Menu shortcuts), so an app installed
next week is found without a code change. The model may only launch a resolved
target from this catalog — it can never run an arbitrary command string.
"""

from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from app.auth import Principal
from app.db import SessionLocal
from app.events import bus
from app.models import DesktopApp

try:  # Windows-only sources; the module imports and tests elsewhere as well
    import winreg
except ImportError:  # pragma: no cover
    winreg = None  # type: ignore

# Script hosts and shells are dual-use: never let a model launch them directly.
BLOCKED_TARGETS = {
    "cmd.exe", "powershell.exe", "pwsh.exe", "wscript.exe", "cscript.exe",
    "mshta.exe", "regsvr32.exe", "rundll32.exe", "certutil.exe", "bitsadmin.exe",
}


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip().strip('"').strip()


def _reg_value(key: Any, name: Optional[str]) -> str:
    try:
        value, _ = winreg.QueryValueEx(key, name)
        return _clean(value)
    except Exception:
        return ""


def _exists(path: str) -> bool:
    return bool(path) and os.path.isfile(path)


def _icon_to_exe(icon: str) -> str:
    target = icon.split(",")[0].strip().strip('"')
    return target if _exists(target) and target.lower().endswith(".exe") else ""


def _one_exe_in(folder: str) -> str:
    if not folder or not os.path.isdir(folder):
        return ""
    try:
        exes = [p for p in Path(folder).glob("*.exe") if p.is_file()]
    except Exception:
        return ""
    return str(exes[0]) if len(exes) == 1 else ""


def _registry_apps() -> List[Dict[str, Any]]:
    if winreg is None:
        return []
    found: List[Dict[str, Any]] = []
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for root, subkey in roots:
        try:
            base = winreg.OpenKey(root, subkey)
        except Exception:
            continue
        index = 0
        while True:
            try:
                child_name = winreg.EnumKey(base, index)
            except OSError:
                break
            index += 1
            try:
                child = winreg.OpenKey(base, child_name)
            except Exception:
                continue
            name = _reg_value(child, "DisplayName")
            if not name:
                continue
            icon = _reg_value(child, "DisplayIcon")
            install = _reg_value(child, "InstallLocation")
            found.append({
                "name": name[:255],
                "publisher": _reg_value(child, "Publisher")[:255],
                "launch_target": _icon_to_exe(icon) or _one_exe_in(install),
                "arguments": "",
                "icon": icon[:1000],
                "source": "registry",
            })
    return found


def _app_paths() -> List[Dict[str, Any]]:
    if winreg is None:
        return []
    found: List[Dict[str, Any]] = []
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            base = winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths")
        except Exception:
            continue
        index = 0
        while True:
            try:
                child_name = winreg.EnumKey(base, index)
            except OSError:
                break
            index += 1
            try:
                child = winreg.OpenKey(base, child_name)
            except Exception:
                continue
            target = _reg_value(child, None)
            if _exists(target):
                found.append({
                    "name": Path(child_name).stem[:255],
                    "publisher": "",
                    "launch_target": target,
                    "arguments": "",
                    "icon": target,
                    "source": "app_paths",
                })
    return found


def _start_menu_apps() -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    folders = []
    for env_name in ("APPDATA", "ProgramData"):
        base = os.environ.get(env_name)
        if base:
            folders.append(os.path.join(base, "Microsoft", "Windows", "Start Menu", "Programs"))
    try:
        from win32com.client import Dispatch  # type: ignore

        shell = Dispatch("WScript.Shell")
    except Exception:
        return found
    for folder in folders:
        if not os.path.isdir(folder):
            continue
        for root, _dirs, files in os.walk(folder):
            for filename in files:
                if not filename.lower().endswith(".lnk"):
                    continue
                try:
                    shortcut = shell.CreateShortcut(os.path.join(root, filename))
                    target = _clean(shortcut.TargetPath)
                    if not _exists(target):
                        continue
                    found.append({
                        "name": Path(filename).stem[:255],
                        "publisher": "",
                        "launch_target": target,
                        "arguments": _clean(shortcut.Arguments)[:1000],
                        "icon": _clean(shortcut.IconLocation).split(",")[0][:1000],
                        "source": "start_menu",
                    })
                except Exception:
                    continue
    return found


def discover() -> List[Dict[str, Any]]:
    """Return the current OS application catalog, deduplicated by launch target."""
    raw = _start_menu_apps() + _app_paths() + _registry_apps()
    by_key: Dict[str, Dict[str, Any]] = {}
    for row in raw:
        target = row.get("launch_target") or ""
        key = (target.lower() if target else row["name"].lower())[:500]
        existing = by_key.get(key)
        if existing:
            # Prefer an entry that has a real launch target and shorter (cleaner) name.
            if (not existing.get("launch_target") and target) or (
                target and len(row["name"]) < len(existing["name"])
            ):
                by_key[key] = row
        else:
            by_key[key] = row
    return list(by_key.values())


def _app_key(row: Dict[str, Any]) -> str:
    target = row.get("launch_target") or ""
    return (target.lower() if target else row["name"].lower())[:500]


def sync_catalog(principal: Principal) -> Dict[str, Any]:
    """Refresh the catalog from the OS. Future installs are picked up here."""
    rows = discover()
    now = datetime.utcnow()
    db = SessionLocal()
    try:
        seen: set[str] = set()
        added = updated = 0
        for row in rows:
            key = _app_key(row)
            if not key:
                continue
            seen.add(key)
            existing = db.query(DesktopApp).filter(DesktopApp.key == key).first()
            if existing:
                existing.name = row["name"]
                existing.publisher = row.get("publisher") or ""
                existing.launch_target = row.get("launch_target") or ""
                existing.arguments = row.get("arguments") or ""
                existing.icon = row.get("icon") or ""
                existing.source = row.get("source") or "registry"
                existing.active = True
                existing.last_seen = now
                updated += 1
            else:
                db.add(DesktopApp(
                    key=key,
                    name=row["name"],
                    publisher=row.get("publisher") or "",
                    launch_target=row.get("launch_target") or "",
                    arguments=row.get("arguments") or "",
                    icon=row.get("icon") or "",
                    source=row.get("source") or "registry",
                    active=True,
                    last_seen=now,
                    created_at=now,
                ))
                added += 1
        missing = 0
        for app in db.query(DesktopApp).filter(DesktopApp.active.is_(True)).all():
            if app.key not in seen:
                app.active = False
                missing += 1
        db.commit()
    finally:
        db.close()
    bus.emit(principal.id, "desktop.catalog_synced", f"Apps discovered: {len(rows)} (new {added}, updated {updated})")
    return {"discovered": len(rows), "added": added, "updated": updated, "inactive": missing, "at": now.isoformat()}


def list_apps(principal: Principal, search: str = "", limit: int = 200) -> List[DesktopApp]:
    db = SessionLocal()
    try:
        query = db.query(DesktopApp).filter(DesktopApp.active.is_(True))
        if search:
            pattern = f"%{search.lower()}%"
            from sqlalchemy import or_

            query = query.filter(or_(
                DesktopApp.name.ilike(pattern),
                DesktopApp.publisher.ilike(pattern),
                DesktopApp.key.ilike(pattern),
            ))
        return query.order_by(DesktopApp.name.asc()).limit(min(limit, 500)).all()
    finally:
        db.close()


def resolve(query: str) -> Tuple[Optional[DesktopApp], List[DesktopApp]]:
    """Exact match first, then a bounded fuzzy match. Returns (best, candidates)."""
    q = re.sub(r"\s+", " ", (query or "").strip().lower())
    if not q:
        return None, []
    db = SessionLocal()
    try:
        rows = db.query(DesktopApp).filter(DesktopApp.active.is_(True)).all()
    finally:
        db.close()
    for row in rows:
        if row.key.lower() == q or row.name.lower() == q:
            return row, [row]
    starts = [r for r in rows if r.name.lower().startswith(q)]
    if starts:
        starts.sort(key=lambda r: (len(r.name), r.name.lower()))
        return starts[0], starts[:10]
    contains = [r for r in rows if q in r.name.lower() or q in r.key.lower()]
    contains.sort(key=lambda r: (len(r.name), r.name.lower()))
    if contains:
        return contains[0], contains[:10]
    return None, []


def launch(query: str, principal: Principal, args: Optional[List[str]] = None) -> Dict[str, Any]:
    """Launch a catalog app. Only a resolved .exe target is ever executed."""
    app = None
    if re.match(r"^[0-9a-f]{8}-[0-9a-f-]{27,}$", query, re.I):
        db = SessionLocal()
        try:
            app = db.query(DesktopApp).filter(DesktopApp.id == query, DesktopApp.active.is_(True)).first()
        finally:
            db.close()
    if app is None:
        app, _ = resolve(query)
    if not app:
        raise HTTPException(status_code=404, detail=f"Application not found: {query}")

    target = app.launch_target
    if not target or not _exists(target) or not target.lower().endswith(".exe"):
        raise HTTPException(status_code=422, detail=f"Application has no launchable executable: {app.name}")
    if Path(target).name.lower() in BLOCKED_TARGETS:
        raise HTTPException(status_code=403, detail=f"Launching {Path(target).name} is not allowed")

    safe_args = [str(a)[:200] for a in (args or [])]
    if any(re.search(r"[|&;<>`$]", a) for a in safe_args):
        raise HTTPException(status_code=422, detail="Arguments contain shell metacharacters")

    try:
        proc = subprocess.Popen(
            [target] + safe_args,
            shell=False,
            cwd=str(Path(target).parent),
            close_fds=True,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not launch {app.name}: {exc}") from exc

    bus.emit(principal.id, "desktop.app_launched", f"Launched {app.name} (pid {proc.pid})")
    return {"id": app.id, "name": app.name, "target": target, "pid": proc.pid}
