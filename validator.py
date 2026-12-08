"""Roster validation. Pure functions: (context, state) -> list of conflict dicts.

MANDATORY (severity CRITICAL / mandatory=True) - roster cannot be published while any exist:
  NO_COVERAGE, INSUFFICIENT_STAFF, NO_ASSIGNED_EMPLOYEE, LEAVE_WORKING, MULTI_COVERAGE_LOSS,
  INCOMPATIBLE_SHIFTS
WARNING / INFO (soft or advisory):
  WEEKLY_OFF_MISSING, CONSECUTIVE_DAYS, CLOSED_DAY_WORKING, NOT_IN_ROSTER, OFF_PREFERENCE
"""
from collections import defaultdict

from scheduler_utils import WD, backup_candidates, iso_weeks, required_staff

CRITICAL, WARNING, INFO = "CRITICAL", "WARNING", "INFO"


def _mk(ctx, type_, sev, mandatory, expl, sugg="", emp=None, bp=None, d=None):
    b = ctx.bps.get(bp) if bp else None
    return dict(
        key=f"{type_}|{emp or ''}|{bp or ''}|{d or ''}", type=type_, severity=sev, mandatory=mandatory,
        employee_id=emp, employee=ctx.emps[emp]["name"] if emp in ctx.emps else "",
        bp_id=bp, brand=b["brand"] if b else "", process=b["process"] if b else "",
        date=d, explanation=expl, suggestion=sugg)


def _why_absent(ctx, st, e, d):
    un = ctx.unav.get((e, d))
    if un:
        return {"LEAVE": "on approved leave", "COMPOFF": "on comp-off", "UNAVAILABLE": "marked unavailable"}[un]
    s = st.status.get((e, d))
    return {"OFF": "on weekly off", "HOLIDAY": "on public holiday", "LEAVE": "on leave", "COMPOFF": "on comp-off",
            None: "not in roster"}.get(s, "not working")


def coverage_cells(ctx, st):
    """{(bp, date): (staffed, required)} for every brand-process/day."""
    return {(bp, d): (len(st.staff(bp, d)), required_staff(b, d, ctx.holidays))
            for bp, b in ctx.bps.items() for d in ctx.dates}


def coverage_stats(ctx, st):
    cells = coverage_cells(ctx, st)
    req = [(k, v) for k, v in cells.items() if v[1] > 0]
    ok = sum(1 for _, (s, r) in req if s >= r)
    return dict(required=len(req), covered=ok, pct=round(100 * ok / len(req), 1) if req else 100.0,
                gaps=len(req) - ok)


def validate(ctx, st):
    out, hol = [], ctx.holidays
    gap_causes = defaultdict(list)  # (emp, date) -> [bp ids left uncovered by that employee's absence]

    # ---- Mandatory: coverage ----
    for bp_id, bp in ctx.bps.items():
        for d in ctx.dates:
            req = required_staff(bp, d, hol)
            if req == 0:
                continue
            staff = st.staff(bp_id, d)
            if len(staff) >= req:
                continue
            ds = d.isoformat()
            label = f"{bp['brand']} / {bp['process']}"
            assigned = ctx.bp_emps[bp_id]
            if not assigned:
                out.append(_mk(ctx, "NO_ASSIGNED_EMPLOYEE", CRITICAL, True,
                               f"{label} requires {req} on {ds} but nobody is assigned to it.",
                               "Assign at least one employee to this brand-process (Processes page).", bp=bp_id, d=ds))
                continue
            absent = [e for e in assigned if e not in staff]
            reasons = ", ".join(f"{ctx.emps[e]['name']} ({_why_absent(ctx, st, e, d)})" for e in absent)
            cands = backup_candidates(ctx, st, d, bp_id, ref_emp=absent[0] if absent else None)
            allow_off = [] if cands else backup_candidates(ctx, st, d, bp_id, allow_off=True)
            if cands:
                sugg = "Assign backup: " + "; ".join(
                    f"{c['name']}{' (bench)' if c['bench'] else ''}" for c in cands[:3])
            elif allow_off:
                sugg = ("No one free that day. Possible with extra duty on an off day (comp-off due): "
                        + ", ".join(c["name"] for c in allow_off[:3]))
            else:
                sugg = ("No eligible backup. Move leave to another date, add a trained floater, "
                        "or reduce the requirement for that day.")
            type_ = "NO_COVERAGE" if not staff else "INSUFFICIENT_STAFF"
            out.append(_mk(ctx, type_, CRITICAL, True,
                           f"{label} needs {req} on {ds} ({WD[d.weekday()]}) but only {len(staff)} available. "
                           f"Unavailable: {reasons or 'n/a'}.", sugg, emp=absent[0] if len(absent) == 1 else None,
                           bp=bp_id, d=ds))
            for e in absent:
                gap_causes[(e, d)].append(bp_id)

    # ---- Mandatory: one person's absence breaks several processes/brands ----
    for (e, d), bps in gap_causes.items():
        if len(bps) >= 2:
            brands = sorted({ctx.bps[b]["brand"] for b in bps})
            procs = ", ".join(f"{ctx.bps[b]['brand']}/{ctx.bps[b]['process']}" for b in bps)
            out.append(_mk(ctx, "MULTI_COVERAGE_LOSS", CRITICAL, True,
                           f"{ctx.emps[e]['name']} ({_why_absent(ctx, st, e, d)}) on {d} leaves {len(bps)} processes "
                           f"across {len(brands)} brand(s) uncovered: {procs}.",
                           "Resolve by arranging one backup for all listed processes (a backup may cover several "
                           "compatible processes in one day) or changing the absence date.", emp=e, d=d.isoformat()))

    # ---- Per-employee checks ----
    max_consec = int(ctx.settings["max_consecutive_days"])
    min_days = int(ctx.settings["min_days_for_weekly_off"])
    for e, emp in ctx.emps.items():
        has_bps = bool(ctx.emp_bps[e])
        if not any((e, d) in st.status for d in ctx.dates):
            if has_bps:
                out.append(_mk(ctx, "NOT_IN_ROSTER", WARNING, False,
                               f"{emp['name']} is active with assignments but has no entries in this roster.",
                               "Regenerate the roster (keeping manual edits) to include this employee.", emp=e))
            continue
        # leave-working
        for d in ctx.dates:
            if st.status.get((e, d)) == "WORK" and (e, d) in ctx.unav:
                out.append(_mk(ctx, "LEAVE_WORKING", CRITICAL, True,
                               f"{emp['name']} is rostered WORK on {d} but is {_why_absent(ctx, st, e, d)}.",
                               "Change the status to LEAVE/COMP-OFF or revise the leave.", emp=e, d=d.isoformat()))
            # working on a closed day (holiday violation)
            if st.status.get((e, d)) == "WORK" and has_bps and (e, d) not in ctx.unav:
                if not any(required_staff(ctx.bps[b], d, hol) > 0 for b in ctx.emp_bps[e]) and not st.day_cnt[(e, d)]:
                    ph = d in hol
                    out.append(_mk(ctx, "CLOSED_DAY_WORKING", WARNING, False,
                                   f"{emp['name']} works on {d}"
                                   f"{' (public holiday: ' + hol[d] + ')' if ph else ''} but all their processes are closed.",
                                   "Set to OFF/HOLIDAY, or record a comp-off if the extra duty is intended.",
                                   emp=e, d=d.isoformat()))
        # incompatible shifts
        for d in ctx.dates:
            shifts = {ctx.shift[(e, b)] for b in ctx.emp_bps[e]
                      if required_staff(ctx.bps[b], d, hol) > 0 and ctx.shift[(e, b)] != "GENERAL"}
            if len(shifts) > 1 and st.working(e, d):
                out.append(_mk(ctx, "INCOMPATIBLE_SHIFTS", CRITICAL, True,
                               f"{emp['name']} holds simultaneous {'/'.join(sorted(shifts))} responsibilities on {d}; "
                               "one person cannot work both shifts in the one-shift-per-day model.",
                               "Change one assignment's shift to GENERAL or reassign it.", emp=e, d=d.isoformat()))
        # weekly off present? (soft)
        for wk in iso_weeks(ctx.dates):
            if len(wk) >= min_days and all(st.status.get((e, d)) == "WORK" for d in wk):
                out.append(_mk(ctx, "WEEKLY_OFF_MISSING", WARNING, False,
                               f"{emp['name']} has no day off in the week of {wk[0]} (coverage has priority over weekly off).",
                               "Grant a comp-off later, or add a trained backup so a weekly off can be given.",
                               emp=e, d=wk[0].isoformat()))
        # consecutive days (soft)
        run = 0
        for d in ctx.dates:
            run = run + 1 if st.status.get((e, d)) == "WORK" else 0
            if run == max_consec + 1:
                out.append(_mk(ctx, "CONSECUTIVE_DAYS", WARNING, False,
                               f"{emp['name']} works more than {max_consec} consecutive days up to {d}.",
                               "Give a rest day or comp-off.", emp=e, d=d.isoformat()))
        # preferred weekly off (soft, aggregated)
        p = emp["preferred_off_weekday"]
        if p is not None:
            weeks = [wk for wk in iso_weeks(ctx.dates) if len(wk) >= min_days and any(d.weekday() == p for d in wk)]
            missed = [wk[0] for wk in weeks if all(st.status.get((e, d)) == "WORK" for d in wk if d.weekday() == p)
                      and any(st.status.get((e, d)) == "OFF" for d in wk)]
            if missed:
                out.append(_mk(ctx, "OFF_PREFERENCE", INFO, False,
                               f"{emp['name']} prefers {WD[p]} off; not honoured in {len(missed)} of {len(weeks)} weeks "
                               "(coverage took priority).", "No action needed unless the preference is a hard rule.", emp=e))
    order = {CRITICAL: 0, WARNING: 1, INFO: 2}
    out.sort(key=lambda c: (order[c["severity"]], c["date"] or "", c["brand"], c["process"], c["employee"]))
    return out


def is_valid(conflicts):
    """A roster is valid only if no mandatory (critical) conflicts remain."""
    return not any(c["mandatory"] for c in conflicts)
