"""Deterministic roster engine + roster persistence (versions, edits, backups, publishing).

Algorithm (no randomness, fully explainable):
  1. BASELINE   per employee/day: leave/comp-off/unavailable > closed-day (OFF/HOLIDAY) > WORK.
  2. LOCKS      manual edits from a previous version are re-applied (unless the person is now unavailable).
  3. LEAVE FILL for every brand-process/day below its requirement, add backup cover (bench / same-skill staff).
  4. WEEKLY OFF per employee per ISO week with no rest day: pick a day (preferred weekday first, then the
                day with the fewest offs so far = fair spread) where coverage stays satisfied; if only possible
                with a backup, add one; otherwise leave the week without an off and report it (coverage wins).
  5. VALIDATE   run validator; unresolved mandatory conflicts are reported, never hidden.
"""
from collections import defaultdict

import database as db
from scheduler_utils import (State, backup_candidates, iso_weeks, load_context, required_staff, to_date)
from validator import validate, is_valid


# ----------------------------------------------------------------------------- generation
def _baseline(ctx):
    st = State(ctx)
    for e in ctx.emps:
        for d in ctx.dates:
            un = ctx.unav.get((e, d))
            if un:
                s = "COMPOFF" if un == "COMPOFF" else "LEAVE"
            elif e in ctx.bench:                      # floaters: work Mon-Sat, off Sunday/holidays
                s = "HOLIDAY" if d in ctx.holidays else ("OFF" if d.weekday() == 6 else "WORK")
            elif any(required_staff(ctx.bps[b], d, ctx.holidays) > 0 for b in ctx.emp_bps[e]):
                s = "WORK"
            else:
                s = "HOLIDAY" if d in ctx.holidays else "OFF"
            st.status[(e, d)] = s
    return st


def _fill_gaps(ctx, st):
    for d in ctx.dates:
        for bp in sorted(ctx.bps):
            need = required_staff(ctx.bps[bp], d, ctx.holidays) - len(st.staff(bp, d))
            ref = next((e for e in ctx.bp_emps[bp] if not st.working(e, d)), None)
            for _ in range(max(need, 0)):
                c = backup_candidates(ctx, st, d, bp, ref_emp=ref)
                if not c:
                    break
                st.add_cover(d, bp, c[0]["emp_id"])


def _try_off(ctx, st, e, d, auto_cover):
    """Try to give employee e a day off on d without breaking coverage. Returns True if granted."""
    if st.day_cnt[(e, d)]:
        return False
    old = st.status[(e, d)]
    st.status[(e, d)] = "OFF"
    added = []
    ok = True
    for bp in ctx.emp_bps[e]:
        need = required_staff(ctx.bps[bp], d, ctx.holidays) - len(st.staff(bp, d))
        while need > 0:
            c = backup_candidates(ctx, st, d, bp, ref_emp=e, exclude=(e,)) if auto_cover else []
            if not c:
                ok = False
                break
            st.add_cover(d, bp, c[0]["emp_id"])
            added.append((d, bp, c[0]["emp_id"]))
            need -= 1
        if not ok:
            break
    if not ok:
        for a in added:
            st.remove_cover(*a)
        st.status[(e, d)] = old
    return ok


def _weekly_offs(ctx, st, locked, auto_cover):
    min_days = int(ctx.settings["min_days_for_weekly_off"])
    offs = defaultdict(int)
    for (e, d), s in st.status.items():
        if s == "OFF":
            offs[d] += 1
    unmet = []
    for e in sorted(ctx.emps, key=lambda x: (-len(ctx.emp_bps[x]), x)):
        if e in ctx.bench:
            continue
        emp = ctx.emps[e]
        pref = emp["preferred_off_weekday"]
        for wk in iso_weeks(ctx.dates):
            if len(wk) < min_days or any(st.status[(e, d)] != "WORK" for d in wk):
                continue
            cands = [d for d in wk if (e, d) not in locked]
            if emp["off_policy"] == "FIXED" and pref is not None:
                cands = [d for d in cands if d.weekday() == pref]
            cands.sort(key=lambda d: (0 if d.weekday() == pref else 1, offs[d], d))
            for d in cands:
                if _try_off(ctx, st, e, d, auto_cover):
                    offs[d] += 1
                    break
            else:
                unmet.append((e, wk[0]))
    return unmet


def generate_roster(year, month, preserve_from=None, notes=""):
    """Generate a new DRAFT roster version. Returns summary dict (roster_id, conflicts, valid...)."""
    ctx = load_context(year, month)
    st = _baseline(ctx)
    locked = set()
    if preserve_from:
        for r in db.q("SELECT * FROM roster_entries WHERE roster_id=? AND manual=1", (preserve_from,)):
            e, d = r["employee_id"], to_date(r["date"])
            if e in ctx.emps and (e, d) in st.status and (e, d) not in ctx.unav:  # mandatory unavailability wins
                st.status[(e, d)] = r["status"]
                locked.add((e, d))
        for r in db.q("SELECT * FROM roster_cover WHERE roster_id=? AND manual=1", (preserve_from,)):
            if r["bp_id"] in ctx.bps and r["employee_id"] in ctx.emps and st.status.get((r["employee_id"], to_date(r["date"]))) == "WORK":
                st.add_cover(to_date(r["date"]), r["bp_id"], r["employee_id"])
    auto = ctx.settings["auto_cover"] == "1"
    if auto:
        _fill_gaps(ctx, st)
    unmet = _weekly_offs(ctx, st, locked, auto)
    rid = _save_new(ctx, st, locked, preserve_from, notes)
    conflicts = revalidate(rid)
    return dict(roster_id=rid, conflicts=conflicts, valid=is_valid(conflicts), unmet_weekly_offs=len(unmet))


# ----------------------------------------------------------------------------- persistence
def _save_new(ctx, st, locked, preserve_from, notes):
    manual_cov = set()
    if preserve_from:
        manual_cov = {(to_date(r["date"]), r["bp_id"], r["employee_id"])
                      for r in db.q("SELECT * FROM roster_cover WHERE roster_id=? AND manual=1", (preserve_from,))}
    with db.tx() as c:
        v = (c.execute("SELECT COALESCE(MAX(version),0) FROM rosters WHERE year=? AND month=?",
                       (ctx.year, ctx.month)).fetchone()[0]) + 1
        c.execute("UPDATE rosters SET status='ARCHIVED' WHERE year=? AND month=? AND status='DRAFT'", (ctx.year, ctx.month))
        rid = c.execute("INSERT INTO rosters(year,month,version,status,created_at,notes) VALUES(?,?,?,?,?,?)",
                        (ctx.year, ctx.month, v, "DRAFT", db.now(), notes)).lastrowid
        c.executemany("INSERT INTO roster_entries(roster_id,employee_id,date,status,manual) VALUES(?,?,?,?,?)",
                      [(rid, e, d.isoformat(), s, 1 if (e, d) in locked else 0) for (e, d), s in st.status.items()])
        c.executemany("INSERT INTO roster_cover(roster_id,date,bp_id,employee_id,manual) VALUES(?,?,?,?,?)",
                      [(rid, d.isoformat(), bp, e, 1 if (d, bp, e) in manual_cov else 0)
                       for (d, bp), lst in st.covers.items() for e in lst])
        db.log("ROSTER", f"Generated roster {ctx.year}-{ctx.month:02d} v{v} (draft)", c)
    return rid


def get_roster(roster_id):
    r = db.q("SELECT * FROM rosters WHERE id=?", (roster_id,))
    if not r:
        raise ValueError("Roster not found")
    return r[0]


def list_rosters(year, month):
    return db.q("SELECT * FROM rosters WHERE year=? AND month=? ORDER BY version DESC", (year, month))


def load_state(roster_id):
    """Returns (ctx, state, manual_set) using CURRENT master data against the stored roster."""
    r = get_roster(roster_id)
    ctx = load_context(r["year"], r["month"])
    status, manual = {}, set()
    for row in db.q("SELECT * FROM roster_entries WHERE roster_id=?", (roster_id,)):
        k = (row["employee_id"], to_date(row["date"]))
        status[k] = row["status"]
        if row["manual"]:
            manual.add(k)
    covers = defaultdict(list)
    for row in db.q("SELECT * FROM roster_cover WHERE roster_id=?", (roster_id,)):
        covers[(to_date(row["date"]), row["bp_id"])].append(row["employee_id"])
    return ctx, State(ctx, status, covers), manual


def revalidate(roster_id):
    """Validate against current data, sync the conflict log (OPEN / RESOLVED) and return live conflicts."""
    ctx, st, _ = load_state(roster_id)
    conflicts = validate(ctx, st)
    now = db.now()
    existing = {r["key"]: r for r in db.q("SELECT * FROM conflict_log WHERE roster_id=?", (roster_id,))}
    live = {c["key"]: c for c in conflicts}
    with db.tx() as c:
        for k, cf in live.items():
            row = existing.get(k)
            if row is None:
                c.execute("""INSERT INTO conflict_log(roster_id,key,type,severity,mandatory,employee,brand,process,date,
                             explanation,suggestion,status,first_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?,'OPEN',?)""",
                          (roster_id, k, cf["type"], cf["severity"], int(cf["mandatory"]), cf["employee"], cf["brand"],
                           cf["process"], cf["date"], cf["explanation"], cf["suggestion"], now))
            elif row["status"] == "RESOLVED":
                c.execute("UPDATE conflict_log SET status='OPEN', resolved_at=NULL WHERE id=?", (row["id"],))
        for k, row in existing.items():
            if k not in live and row["status"] == "OPEN":
                c.execute("UPDATE conflict_log SET status='RESOLVED', resolved_at=? WHERE id=?", (now, row["id"]))
    for cf in conflicts:
        cf["first_seen"] = existing.get(cf["key"], {}).get("first_seen", now)
    return conflicts


def _require_draft(roster_id):
    r = get_roster(roster_id)
    if r["status"] != "DRAFT":
        raise ValueError(f"Roster is {r['status']}; only DRAFT rosters can be edited. "
                         "Create a revision draft instead (published rosters are never overwritten).")
    return r


def _diff(before, after):
    b, a = {c["key"] for c in before}, {c["key"] for c in after}
    return dict(new=[c for c in after if c["key"] not in b], resolved=[c for c in before if c["key"] not in a],
                critical_after=sum(1 for c in after if c["severity"] == "CRITICAL"))


def edit_status(roster_id, emp_id, dates, status, note=""):
    """Manual schedule edit with before/after validation. Returns diff (new/resolved conflicts)."""
    _require_draft(roster_id)
    if status not in ("WORK", "OFF", "LEAVE", "HOLIDAY", "COMPOFF"):
        raise ValueError("Invalid status")
    before = revalidate(roster_id)
    with db.tx() as c:
        for d in dates:
            c.execute("""INSERT INTO roster_entries(roster_id,employee_id,date,status,manual,note) VALUES(?,?,?,?,1,?)
                         ON CONFLICT(roster_id,employee_id,date) DO UPDATE SET status=excluded.status, manual=1, note=excluded.note""",
                      (roster_id, emp_id, to_date(d).isoformat(), status, note))
        db.log("ROSTER", f"Manual edit roster #{roster_id}: employee {emp_id} -> {status} on {len(dates)} day(s)", c)
    return _diff(before, revalidate(roster_id))


def assign_cover(roster_id, d, bp_id, emp_id):
    """Assign a backup employee to a brand-process on a date (marks them WORK if they were off)."""
    _require_draft(roster_id)
    ctx, st, _ = load_state(roster_id)
    d = to_date(d)
    if (emp_id, d) in ctx.unav:
        raise ValueError("That employee is unavailable (leave/comp-off) on this date.")
    if emp_id in ctx.bp_emps[bp_id]:
        raise ValueError("Employee is already assigned to this process; edit their status instead.")
    before = revalidate(roster_id)
    with db.tx() as c:
        c.execute("""INSERT INTO roster_entries(roster_id,employee_id,date,status,manual,note) VALUES(?,?,?,'WORK',1,'backup cover')
                     ON CONFLICT(roster_id,employee_id,date) DO UPDATE SET status='WORK', manual=1""",
                  (roster_id, emp_id, d.isoformat()))
        c.execute("INSERT OR IGNORE INTO roster_cover(roster_id,date,bp_id,employee_id,manual) VALUES(?,?,?,?,1)",
                  (roster_id, d.isoformat(), bp_id, emp_id))
        db.log("ROSTER", f"Backup cover: employee {emp_id} covers bp {bp_id} on {d} (roster #{roster_id})", c)
    return _diff(before, revalidate(roster_id))


def clone_roster(roster_id):
    """Create a new DRAFT revision of any roster (used to revise a published roster)."""
    r = get_roster(roster_id)
    with db.tx() as c:
        v = c.execute("SELECT MAX(version) FROM rosters WHERE year=? AND month=?", (r["year"], r["month"])).fetchone()[0] + 1
        c.execute("UPDATE rosters SET status='ARCHIVED' WHERE year=? AND month=? AND status='DRAFT'", (r["year"], r["month"]))
        rid = c.execute("INSERT INTO rosters(year,month,version,status,created_at,notes) VALUES(?,?,?,?,?,?)",
                        (r["year"], r["month"], v, "DRAFT", db.now(), f"Revision of v{r['version']}")).lastrowid
        c.execute("INSERT INTO roster_entries(roster_id,employee_id,date,status,manual,note) "
                  "SELECT ?,employee_id,date,status,manual,note FROM roster_entries WHERE roster_id=?", (rid, roster_id))
        c.execute("INSERT INTO roster_cover(roster_id,date,bp_id,employee_id,manual) "
                  "SELECT ?,date,bp_id,employee_id,manual FROM roster_cover WHERE roster_id=?", (rid, roster_id))
        db.log("ROSTER", f"Created revision draft v{v} of {r['year']}-{r['month']:02d}", c)
    revalidate(rid)
    return rid


def publish(roster_id):
    """Publish a draft. Refused while mandatory conflicts remain."""
    r = _require_draft(roster_id)
    conflicts = revalidate(roster_id)
    crit = [c for c in conflicts if c["mandatory"]]
    if crit:
        raise ValueError(f"Cannot publish: {len(crit)} mandatory conflict(s) unresolved. Open the Conflicts page.")
    with db.tx() as c:
        c.execute("UPDATE rosters SET status='SUPERSEDED' WHERE year=? AND month=? AND status='PUBLISHED'", (r["year"], r["month"]))
        c.execute("UPDATE rosters SET status='PUBLISHED' WHERE id=?", (roster_id,))
        db.log("ROSTER", f"Published roster {r['year']}-{r['month']:02d} v{r['version']}", c)
