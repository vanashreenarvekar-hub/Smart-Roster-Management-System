"""SQLite access layer: schema, connections, transactions and small query helpers.

The DB file location can be overridden with the ROSTER_DB_PATH environment variable
(used by the tests and useful for deployments with a mounted volume).
"""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime

DB_PATH = os.environ.get(
    "ROSTER_DB_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "roster.db")
)

DEFAULT_SETTINGS = {
    "min_days_for_weekly_off": "5",   # a clipped week with fewer days in the month needs no weekly off
    "max_consecutive_days": "6",      # soft rule: warn above this many working days in a row
    "max_cover_bps_per_day": "3",     # a backup may cover at most this many brand-processes per day
    "auto_cover": "1",                # generator may add backup cover (bench / same-skill staff)
}

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS pods(
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    lead_id INTEGER REFERENCES employees(id));
CREATE TABLE IF NOT EXISTS employees(
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, email TEXT DEFAULT '',
    pod_id INTEGER REFERENCES pods(id), active INTEGER NOT NULL DEFAULT 1,
    preferred_off_weekday INTEGER CHECK(preferred_off_weekday BETWEEN 0 AND 6),
    off_policy TEXT NOT NULL DEFAULT 'ROTATING' CHECK(off_policy IN ('FIXED','ROTATING')));
CREATE TABLE IF NOT EXISTS brands(
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, active INTEGER NOT NULL DEFAULT 1, notes TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS processes(
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, description TEXT DEFAULT '');
-- Operating rule of one process inside one brand (the "operating calendar" lives here, NOT on employees)
CREATE TABLE IF NOT EXISTS brand_processes(
    id INTEGER PRIMARY KEY,
    brand_id INTEGER NOT NULL REFERENCES brands(id) ON DELETE CASCADE,
    process_id INTEGER NOT NULL REFERENCES processes(id),
    calendar_type TEXT NOT NULL CHECK(calendar_type IN ('365','DAILY_EXCEPT_PH','SUN_PH_OFF')),
    min_staff INTEGER NOT NULL DEFAULT 1 CHECK(min_staff >= 0),
    weekday_min TEXT NOT NULL DEFAULT '{}',   -- JSON {"5": 2}: weekday(0=Mon) -> minimum staff override
    UNIQUE(brand_id, process_id));
-- Employee <-> brand-process responsibility (employee-brand / employee-process are derived from this)
CREATE TABLE IF NOT EXISTS assignments(
    id INTEGER PRIMARY KEY,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    bp_id INTEGER NOT NULL REFERENCES brand_processes(id) ON DELETE CASCADE,
    shift TEXT NOT NULL DEFAULT 'GENERAL' CHECK(shift IN ('GENERAL','MORNING','EVENING')),
    UNIQUE(employee_id, bp_id));
CREATE TABLE IF NOT EXISTS holidays(date TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS leaves(
    id INTEGER PRIMARY KEY,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    start_date TEXT NOT NULL, end_date TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'LEAVE' CHECK(kind IN ('LEAVE','COMPOFF')),
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','APPROVED','REJECTED')),
    reason TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS availability(   -- single-date unavailability (training, sick, etc.)
    id INTEGER PRIMARY KEY,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    date TEXT NOT NULL, reason TEXT DEFAULT '', UNIQUE(employee_id, date));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rosters(
    id INTEGER PRIMARY KEY, year INTEGER NOT NULL, month INTEGER NOT NULL, version INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'DRAFT' CHECK(status IN ('DRAFT','PUBLISHED','SUPERSEDED','ARCHIVED')),
    created_at TEXT NOT NULL, notes TEXT DEFAULT '', UNIQUE(year, month, version));
CREATE TABLE IF NOT EXISTS roster_entries(   -- one row per employee per day
    id INTEGER PRIMARY KEY,
    roster_id INTEGER NOT NULL REFERENCES rosters(id) ON DELETE CASCADE,
    employee_id INTEGER NOT NULL REFERENCES employees(id),   -- RESTRICT: protects roster history
    date TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('WORK','OFF','LEAVE','HOLIDAY','COMPOFF')),
    manual INTEGER NOT NULL DEFAULT 0, note TEXT DEFAULT '',
    UNIQUE(roster_id, employee_id, date));
CREATE TABLE IF NOT EXISTS roster_cover(     -- backup employee covering a brand-process on a day
    id INTEGER PRIMARY KEY,
    roster_id INTEGER NOT NULL REFERENCES rosters(id) ON DELETE CASCADE,
    date TEXT NOT NULL,
    bp_id INTEGER NOT NULL REFERENCES brand_processes(id),
    employee_id INTEGER NOT NULL REFERENCES employees(id),
    manual INTEGER NOT NULL DEFAULT 0,
    UNIQUE(roster_id, date, bp_id, employee_id));
CREATE TABLE IF NOT EXISTS conflict_log(
    id INTEGER PRIMARY KEY,
    roster_id INTEGER NOT NULL REFERENCES rosters(id) ON DELETE CASCADE,
    key TEXT NOT NULL, type TEXT, severity TEXT, mandatory INTEGER, employee TEXT, brand TEXT,
    process TEXT, date TEXT, explanation TEXT, suggestion TEXT,
    status TEXT NOT NULL DEFAULT 'OPEN', first_seen TEXT, resolved_at TEXT,
    UNIQUE(roster_id, key));
CREATE TABLE IF NOT EXISTS change_log(
    id INTEGER PRIMARY KEY, ts TEXT NOT NULL, category TEXT, description TEXT);
CREATE VIEW IF NOT EXISTS employee_brand AS
    SELECT DISTINCT a.employee_id, bp.brand_id FROM assignments a JOIN brand_processes bp ON bp.id = a.bp_id;
CREATE VIEW IF NOT EXISTS pod_leads AS
    SELECT p.id AS pod_id, p.name AS pod, e.id AS employee_id, e.name AS lead FROM pods p JOIN employees e ON e.id = p.lead_id;
"""


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def connect():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


@contextmanager
def tx():
    """Transaction: commit on success, roll back on any error."""
    c = connect()
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def init_db():
    c = connect()
    c.executescript(SCHEMA)
    for k, v in DEFAULT_SETTINGS.items():
        c.execute("INSERT OR IGNORE INTO settings VALUES(?,?)", (k, v))
    c.commit()
    c.close()


def q(sql, params=()):
    c = connect()
    try:
        return [dict(r) for r in c.execute(sql, params).fetchall()]
    finally:
        c.close()


def x(sql, params=()):
    with tx() as c:
        return c.execute(sql, params).lastrowid


def log(category, description, c=None):
    sql = "INSERT INTO change_log(ts, category, description) VALUES(?,?,?)"
    if c is not None:
        c.execute(sql, (now(), category, description))
    else:
        x(sql, (now(), category, description))


def get_settings():
    s = dict(DEFAULT_SETTINGS)
    s.update({r["key"]: r["value"] for r in q("SELECT * FROM settings")})
    return s


def set_setting(key, value):
    x("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    log("SETTINGS", f"Setting {key} = {value}")
