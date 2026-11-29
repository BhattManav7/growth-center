"""SQLite access. The working DB is a copy of data/growth_original.db created on first run."""
import os
import shutil
import sqlite3
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
ORIGINAL = os.path.join(DATA, "growth_original.db")
WORKING = os.environ.get("GROWTH_DB", os.path.join(DATA, "growth.db"))


def ensure_db():
    if not os.path.exists(WORKING):
        if not os.path.exists(ORIGINAL):
            raise SystemExit("data/growth_original.db missing - run: python scripts/seed.py")
        shutil.copyfile(ORIGINAL, WORKING)


def reset_db():
    """Restore the original dataset (also discards tasks and any edits)."""
    shutil.copyfile(ORIGINAL, WORKING)


def connect(path=None, readonly=False):
    path = path or WORKING
    if readonly:
        uri = "file:" + path.replace("\\", "/") + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=10)
        con.execute("PRAGMA query_only=ON")
    else:
        con = sqlite3.connect(path, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def rows(con, sql, args=()):
    return [dict(r) for r in con.execute(sql, args).fetchall()]


def one(con, sql, args=()):
    r = con.execute(sql, args).fetchone()
    return dict(r) if r else None


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def setting(con, key, default=None):
    r = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def audit(con, actor, action, detail=""):
    con.execute("INSERT INTO audit_log(at,actor,action,detail) VALUES (?,?,?,?)", (now_str(), actor, action, detail))
