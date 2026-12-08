"""FastAPI web app. Run with:  python main.py   ->  http://127.0.0.1:8000"""
import os
from datetime import date
from urllib.parse import quote

import uvicorn
from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

import database as db
import models as md
import roster_generator as rg
import seed_data
from scheduler_utils import CAL_TYPES, WD, backup_candidates, grid_codes, to_date
from validator import coverage_cells, coverage_stats, is_valid

seed_data.seed_if_empty()
app = FastAPI(title="Smart Roster")
T = Jinja2Templates(directory=os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates"))


def ym(y, m):
    t = date.today()
    return int(y or t.year), int(m or t.month)


def pick(y, m, v=None):
    rs = rg.list_rosters(y, m)
    by = {r["id"]: r for r in rs}
    if v and int(v) in by:
        return by[int(v)], rs
    return next((r for r in rs if r["status"] == "PUBLISHED"), rs[0] if rs else None), rs


def render(request, name, y=None, m=None, **c):
    y, m = ym(y, m)
    c.update(y=y, m=m, WD=WD, msg=request.query_params.get("msg", ""), err=request.query_params.get("err", ""),
             path=request.url.path)
    return T.TemplateResponse(request, name, c)


def go(path, msg="", err=""):
    params = [f"{k}={quote(v)}" for k, v in (("msg", msg), ("err", err)) if v]
    sep = "&" if "?" in path else "?"
    return RedirectResponse(path + (sep + "&".join(params) if params else ""), status_code=303)


def act(back, ok, fn, *a, **k):
    try:
        fn(*a, **k)
        return go(back, msg=ok)
    except ValueError as e:
        return go(back, err=str(e))


def impact(start, end):
    s, e, n = str(start), str(end), 0
    for y, m in {(start.year, start.month), (end.year, end.month)}:
        r, _ = pick(y, m)
        if r:
            n += sum(1 for c in rg.revalidate(r["id"]) if c["severity"] == "CRITICAL" and c["date"] and s <= c["date"] <= e)
    return n


# ---------------------------------------------------------------- dashboard
@app.get("/")
def dashboard(request: Request, y: int = None, m: int = None, v: int = None):
    y, m = ym(y, m)
    r, rs = pick(y, m, v)
    tables = [("Employees", "employees WHERE active=1"), ("Brands", "brands WHERE active=1"),
              ("Brand-processes", "brand_processes"), ("Pods", "pods")]
    c = dict(r=r, rs=rs, counts={k: db.q(f"SELECT COUNT(*) n FROM {t}")[0]["n"] for k, t in tables},
             changes=db.q("SELECT * FROM change_log ORDER BY id DESC LIMIT 8"))
    if r:
        ctx, st, _ = rg.load_state(r["id"])
        cf = rg.revalidate(r["id"])
        cells = coverage_cells(ctx, st)
        daily = []
        for d in ctx.dates:
            req = [(s, q) for (b, dd), (s, q) in cells.items() if dd == d and q]
            daily.append((d.day, round(100 * sum(1 for s, q in req if s >= q) / len(req)) if req else 100))
        c.update(stats=coverage_stats(ctx, st), valid=is_valid(cf), crit=sum(x["severity"] == "CRITICAL" for x in cf),
                 warn=sum(x["severity"] == "WARNING" for x in cf), daily=daily)
    return render(request, "dashboard.html", y, m, **c)


# ---------------------------------------------------------------- employees
@app.get("/employees")
def employees(request: Request):
    rows = db.q("""SELECT e.*, p.name AS pod, (SELECT GROUP_CONCAT(DISTINCT b.name) FROM assignments a JOIN brand_processes bp ON bp.id=a.bp_id
                   JOIN brands b ON b.id=bp.brand_id WHERE a.employee_id=e.id) AS brands FROM employees e LEFT JOIN pods p ON p.id=e.pod_id ORDER BY e.name""")
    return render(request, "employees.html", rows=rows, pods=db.q("SELECT * FROM pods"))


@app.post("/employees/add")
def emp_add(name: str = Form(""), pod_id: int = Form(None), pref: str = Form(""), policy: str = Form("ROTATING")):
    return act("/employees", "Employee added", md.add_employee, name, pod_id, "", int(pref) if pref != "" else None, policy)


@app.post("/employees/{eid}/toggle")
def emp_toggle(eid: int, active: int = Form(...)):
    return act("/employees", "Updated", md.update_employee, eid, active=1 - active)


# ---------------------------------------------------------------- brands
@app.get("/brands")
def brands(request: Request):
    bs = db.q("SELECT * FROM brands ORDER BY name")
    for b in bs:
        b["rules"] = db.q("""SELECT bp.*, pr.name AS process, (SELECT GROUP_CONCAT(e.name, ', ') FROM assignments a JOIN employees e ON e.id=a.employee_id
                             WHERE a.bp_id=bp.id) AS people FROM brand_processes bp JOIN processes pr ON pr.id=bp.process_id WHERE bp.brand_id=?""", (b["id"],))
        n = len({p for r in b["rules"] for p in (r["people"] or "").split(", ") if p})
        b["kind"] = "Unstaffed" if n == 0 else "Dedicated" if n == 1 else f"Shared ({n})"
    return render(request, "brands.html", brands=bs, procs=db.q("SELECT * FROM processes"), cals=CAL_TYPES,
                  emps=db.q("SELECT id,name FROM employees WHERE active=1 ORDER BY name"))


@app.post("/brands/add")
def brand_add(name: str = Form("")):
    return act("/brands", "Brand added", md.add_brand, name)


@app.post("/brands/rule")
def rule_add(brand_id: int = Form(...), process_id: int = Form(...), cal: str = Form(...), min_staff: int = Form(1)):
    return act("/brands", "Operating rule added", md.add_brand_process, brand_id, process_id, cal, min_staff)


@app.post("/brands/assign")
def assign(bp_id: int = Form(...), emp_id: int = Form(...), remove: int = Form(0)):
    return act("/brands", "Assignment updated", md.unassign if remove else md.assign, emp_id, bp_id)


# ---------------------------------------------------------------- availability
@app.get("/availability")
def availability(request: Request):
    leaves = db.q("SELECT l.*, e.name AS employee FROM leaves l JOIN employees e ON e.id=l.employee_id ORDER BY start_date DESC")
    return render(request, "availability.html", leaves=leaves, holidays=db.q("SELECT * FROM holidays ORDER BY date"),
                  emps=db.q("SELECT id,name FROM employees WHERE active=1 ORDER BY name"))


@app.post("/availability/leave")
def leave_add(emp_id: int = Form(...), start: str = Form(...), end: str = Form(...), kind: str = Form("LEAVE"),
              status: str = Form("APPROVED"), reason: str = Form("")):
    try:
        md.add_leave(emp_id, start, end, kind, status, reason)
        n = impact(to_date(start), to_date(end)) if status == "APPROVED" else 0
        return go("/availability", msg="Saved. " + (f"IMPACT: {n} critical coverage conflict(s) in the affected dates - open Conflicts." if n else "No critical conflicts caused."))
    except ValueError as e:
        return go("/availability", err=str(e))


@app.post("/availability/leave/{lid}/{status}")
def leave_status(lid: int, status: str):
    return act("/availability", "Leave " + status.lower(), md.set_leave_status, lid, status.upper())


@app.post("/availability/holiday")
def holiday_add(d: str = Form(...), name: str = Form("")):
    return act("/availability", "Holiday added", md.add_holiday, d, name)


# ---------------------------------------------------------------- roster
@app.get("/roster")
def roster(request: Request, y: int = None, m: int = None, v: int = None, view: str = "company", brand: str = ""):
    y, m = ym(y, m)
    r, rs = pick(y, m, v)
    c = dict(r=r, rs=rs, view=view, brand=brand)
    if r:
        ctx, st, manual = rg.load_state(r["id"])
        cf = rg.revalidate(r["id"])
        ids = sorted(ctx.emps, key=lambda e: (ctx.emps[e]["pod_name"] or "", ctx.emps[e]["name"]))
        g = grid_codes(ctx, st, ids)
        c.update(cols=list(g.columns), grid=[(n, ctx.emps[e]["pod_name"], list(g.loc[n])) for n, e in zip(g.index, ids)],
                 valid=is_valid(cf), crit=sum(x["severity"] == "CRITICAL" for x in cf), stats=coverage_stats(ctx, st),
                 emps=[(e, ctx.emps[e]["name"]) for e in ids], brands=sorted({b["brand"] for b in ctx.bps.values()}))
        if view == "brand" and brand:
            bids = [i for i, b in ctx.bps.items() if b["brand"] == brand]
            from scheduler_utils import required_staff
            c["cov"] = [(f"{ctx.bps[i]['process']}", [(len(st.staff(i, d)), required_staff(ctx.bps[i], d, ctx.holidays)) for d in ctx.dates]) for i in bids]
    return render(request, "roster.html", y, m, **c)


@app.post("/roster/generate")
def r_generate(y: int = Form(...), m: int = Form(...), keep_from: int = Form(0)):
    try:
        res = rg.generate_roster(y, m, keep_from or None)
        return go(f"/roster?y={y}&m={m}&v={res['roster_id']}", msg="Draft generated: " + ("valid." if res["valid"] else "has unresolved mandatory conflicts."))
    except ValueError as e:
        return go(f"/roster?y={y}&m={m}", err=str(e))


@app.post("/roster/{rid}/publish")
def r_publish(rid: int):
    r = rg.get_roster(rid)
    return act(f"/roster?y={r['year']}&m={r['month']}&v={rid}", "Published", rg.publish, rid)


@app.post("/roster/{rid}/revise")
def r_revise(rid: int):
    r = rg.get_roster(rid)
    new = rg.clone_roster(rid)
    return go(f"/roster?y={r['year']}&m={r['month']}&v={new}", msg="Revision draft created")


@app.post("/roster/{rid}/edit")
def r_edit(rid: int, emp_id: int = Form(...), start: str = Form(...), end: str = Form(...), status: str = Form(...)):
    r = rg.get_roster(rid)
    back = f"/roster?y={r['year']}&m={r['month']}&v={rid}"
    try:
        s, e = to_date(start), to_date(end)
        days = [d for d in rg.load_state(rid)[0].dates if s <= d <= e]
        diff = rg.edit_status(rid, emp_id, days, status)
        return go(back, msg=f"Edit applied: {len(diff['new'])} new conflict(s), {len(diff['resolved'])} resolved.")
    except ValueError as e:
        return go(back, err=str(e))


# ---------------------------------------------------------------- conflicts
@app.get("/conflicts")
def conflicts(request: Request, y: int = None, m: int = None, v: int = None, sev: str = ""):
    y, m = ym(y, m)
    r, rs = pick(y, m, v)
    c = dict(r=r, rs=rs, sev=sev, items=[])
    if r:
        ctx, st, _ = rg.load_state(r["id"])
        items = rg.revalidate(r["id"])
        for it in items:
            it["cands"] = backup_candidates(ctx, st, to_date(it["date"]), it["bp_id"], allow_off=True)[:3] \
                if it["type"] in ("NO_COVERAGE", "INSUFFICIENT_STAFF") else []
        c["items"] = [i for i in items if not sev or i["severity"] == sev]
        c["resolved"] = db.q("SELECT * FROM conflict_log WHERE roster_id=? AND status='RESOLVED' ORDER BY resolved_at DESC LIMIT 30", (r["id"],))
    return render(request, "conflicts.html", y, m, **c)


@app.post("/conflicts/cover")
def cover(rid: int = Form(...), d: str = Form(...), bp_id: int = Form(...), emp_id: int = Form(...)):
    r = rg.get_roster(rid)
    return act(f"/conflicts?y={r['year']}&m={r['month']}&v={rid}", "Backup assigned and roster revalidated", rg.assign_cover, rid, d, bp_id, emp_id)


if __name__ == "__main__":
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=False)
