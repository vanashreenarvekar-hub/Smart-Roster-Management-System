"""Shared scheduling primitives: operating calendars, data context, roster state, backup search.

Key separation: a brand-process has an *operating calendar* (when coverage is required);
an employee has a *working schedule* (WORK/OFF/LEAVE/...). The engine reconciles the two.
"""
import calendar
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

import database as db

CAL_TYPES = {
    "365": "365 days (incl. Sundays & public holidays)",
    "DAILY_EXCEPT_PH": "Daily except public holidays",
    "SUN_PH_OFF": "Sundays & public holidays off",
}
STATUSES = ["WORK", "OFF", "LEAVE", "HOLIDAY", "COMPOFF"]
WD = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def to_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()


def month_dates(year, month):
    return [date(year, month, i) for i in range(1, calendar.monthrange(year, month)[1] + 1)]


def operates(cal_type, d, holidays):
    if cal_type == "365":
        return True
    if cal_type == "DAILY_EXCEPT_PH":
        return d not in holidays
    if cal_type == "SUN_PH_OFF":
        return d.weekday() != 6 and d not in holidays
    raise ValueError(f"Unknown calendar type {cal_type}")


def required_staff(bp, d, holidays):
    """Minimum people required for a brand-process on a date (0 = closed)."""
    if not operates(bp["calendar_type"], d, holidays):
        return 0
    return int(bp["wmin"].get(str(d.weekday()), bp["min_staff"]))


def iso_weeks(dates):
    weeks = defaultdict(list)
    for d in dates:
        weeks[d.isocalendar()[:2]].append(d)
    return [weeks[k] for k in sorted(weeks)]


class Context:
    """Snapshot of master data + availability for one month."""


def load_context(year, month):
    c = Context()
    c.year, c.month = year, month
    c.dates = month_dates(year, month)
    c.holidays = {to_date(r["date"]): r["name"] for r in db.q("SELECT * FROM holidays")}
    c.emps = {r["id"]: r for r in db.q(
        "SELECT e.*, p.name AS pod_name FROM employees e LEFT JOIN pods p ON p.id=e.pod_id WHERE e.active=1")}
    c.bps = {}
    for r in db.q("""SELECT bp.*, b.name AS brand, pr.name AS process FROM brand_processes bp
                     JOIN brands b ON b.id=bp.brand_id JOIN processes pr ON pr.id=bp.process_id WHERE b.active=1"""):
        r["wmin"] = json.loads(r["weekday_min"] or "{}")
        c.bps[r["id"]] = r
    c.emp_bps, c.bp_emps, c.shift = defaultdict(list), defaultdict(list), {}
    for a in db.q("SELECT * FROM assignments ORDER BY id"):
        if a["employee_id"] in c.emps and a["bp_id"] in c.bps:
            c.emp_bps[a["employee_id"]].append(a["bp_id"])
            c.bp_emps[a["bp_id"]].append(a["employee_id"])
            c.shift[(a["employee_id"], a["bp_id"])] = a["shift"]
    first, last = c.dates[0], c.dates[-1]
    c.unav = {}
    for r in db.q("SELECT * FROM leaves WHERE status='APPROVED'"):
        s, e = to_date(r["start_date"]), to_date(r["end_date"])
        d = max(s, first)
        while d <= min(e, last):
            c.unav[(r["employee_id"], d)] = r["kind"]
            d += timedelta(days=1)
    for r in db.q("SELECT * FROM availability"):
        d = to_date(r["date"])
        if first <= d <= last:
            c.unav.setdefault((r["employee_id"], d), "UNAVAILABLE")
    c.settings = db.get_settings()
    c.bench = {e for e in c.emps if not c.emp_bps[e]}  # active employees with no assignment = floaters
    return c


class State:
    """Mutable roster state: employee-day status plus backup-cover rows."""

    def __init__(self, ctx, status=None, covers=None):
        self.ctx = ctx
        self.status = dict(status or {})
        self.covers = defaultdict(list)
        self.day_cnt, self.total_cnt = Counter(), Counter()
        for (d, bp), lst in (covers or {}).items():
            for e in lst:
                self.add_cover(d, bp, e)

    def add_cover(self, d, bp, e):
        if e not in self.covers[(d, bp)]:
            self.covers[(d, bp)].append(e)
            self.day_cnt[(e, d)] += 1
            self.total_cnt[e] += 1

    def remove_cover(self, d, bp, e):
        if e in self.covers.get((d, bp), []):
            self.covers[(d, bp)].remove(e)
            self.day_cnt[(e, d)] -= 1
            self.total_cnt[e] -= 1

    def working(self, e, d):
        """Effective availability: rostered WORK and not on approved leave/comp-off/unavailable."""
        return self.status.get((e, d)) == "WORK" and (e, d) not in self.ctx.unav

    def staff(self, bp, d):
        """Distinct people covering a brand-process: assigned workers + backups."""
        out = [e for e in self.ctx.bp_emps[bp] if self.working(e, d)]
        out += [e for e in self.covers.get((d, bp), []) if self.working(e, d) and e not in out]
        return out


def backup_candidates(ctx, st, d, bp_id, ref_emp=None, allow_off=False, exclude=()):
    """Eligible backups for a brand-process on a date, best first.

    Eligible = working that day (or on an off day if allow_off), not unavailable, not already
    assigned to this brand-process, below the per-day cover limit, and either a bench floater or
    skilled in the same process elsewhere. Ranked: already-working > bench > already covering
    that day > same pod as the absent person > least total cover so far.
    """
    bp = ctx.bps[bp_id]
    maxc = int(ctx.settings["max_cover_bps_per_day"])
    staffed = set(st.staff(bp_id, d))
    out = []
    for e, emp in ctx.emps.items():
        if e in staffed or e in exclude or e in ctx.bp_emps[bp_id] or (e, d) in ctx.unav:
            continue
        s = st.status.get((e, d))
        if s != "WORK" and not (allow_off and s in ("OFF", "HOLIDAY")):
            continue
        if st.day_cnt[(e, d)] >= maxc:
            continue
        bench = e in ctx.bench
        if not (bench or any(ctx.bps[x]["process_id"] == bp["process_id"] for x in ctx.emp_bps[e])):
            continue
        same_pod = ref_emp is not None and emp["pod_id"] == ctx.emps[ref_emp]["pod_id"]
        key = (0 if s == "WORK" else 1, 0 if bench else 1, 0 if st.day_cnt[(e, d)] else 1,
               0 if same_pod else 1, st.total_cnt[e], e)
        out.append((key, dict(emp_id=e, name=emp["name"], pod=emp["pod_name"], bench=bench,
                              needs_off_day=s != "WORK")))
    out.sort(key=lambda t: t[0])
    return [o for _, o in out]


def grid_codes(ctx, st, emp_ids):
    """Roster grid (employee x day) as a pandas DataFrame of short codes."""
    import pandas as pd
    code = {"WORK": "W", "OFF": "OFF", "LEAVE": "L", "HOLIDAY": "PH", "COMPOFF": "CO"}
    cols = [f"{d.day:02d} {WD[d.weekday()]}" for d in ctx.dates]
    rows = {}
    for e in emp_ids:
        row = []
        for d in ctx.dates:
            s = st.status.get((e, d))
            if (e, d) in ctx.unav and s == "WORK":
                row.append("W!")            # rostered to work while unavailable -> flagged
            elif s == "WORK" and st.day_cnt[(e, d)]:
                row.append("W*")            # working incl. backup cover duty
            else:
                row.append(code.get(s, "?"))
        rows[ctx.emps[e]["name"]] = row
    return pd.DataFrame.from_dict(rows, orient="index", columns=cols)
