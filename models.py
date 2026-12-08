"""Data-management operations with input validation. All writes are transactional and logged."""
import json
import sqlite3

import database as db
from scheduler_utils import CAL_TYPES, to_date


def _name(v, what):
    v = (v or "").strip()
    if not v:
        raise ValueError(f"{what} name is required.")
    return v


def _insert(sql, params, dup_msg, log_msg=None, cat="MASTER"):
    try:
        with db.tx() as c:
            rid = c.execute(sql, params).lastrowid
            if log_msg:
                db.log(cat, log_msg, c)
            return rid
    except sqlite3.IntegrityError as e:
        raise ValueError(dup_msg if "UNIQUE" in str(e) else f"Invalid data: {e}")


# ---- pods / employees -----------------------------------------------------------------
def add_pod(name, lead_id=None):
    pid = _insert("INSERT INTO pods(name) VALUES(?)", (_name(name, "Pod"),), "A pod with this name already exists.",
                  f"Added pod {name}")
    if lead_id:
        set_pod_lead(pid, lead_id)
    return pid


def set_pod_lead(pod_id, emp_id):
    with db.tx() as c:
        if emp_id is not None:
            if not c.execute("SELECT 1 FROM employees WHERE id=? AND active=1", (emp_id,)).fetchone():
                raise ValueError("Pod lead must be an active employee.")
            c.execute("UPDATE employees SET pod_id=? WHERE id=?", (pod_id, emp_id))
        c.execute("UPDATE pods SET lead_id=? WHERE id=?", (emp_id, pod_id))
        db.log("MASTER", f"Pod {pod_id} lead set to employee {emp_id}", c)


def add_employee(name, pod_id=None, email="", preferred_off=None, policy="ROTATING"):
    return _insert("INSERT INTO employees(name,email,pod_id,preferred_off_weekday,off_policy) VALUES(?,?,?,?,?)",
                   (_name(name, "Employee"), email or "", pod_id, preferred_off, policy),
                   "An employee with this name already exists.", f"Added employee {name}")


def update_employee(emp_id, **f):
    allowed = {"name", "email", "pod_id", "active", "preferred_off_weekday", "off_policy"}
    f = {k: v for k, v in f.items() if k in allowed}
    if "name" in f:
        f["name"] = _name(f["name"], "Employee")
    if not f:
        return
    try:
        with db.tx() as c:
            c.execute(f"UPDATE employees SET {', '.join(k + '=?' for k in f)} WHERE id=?", (*f.values(), emp_id))
            if f.get("active") == 0:
                c.execute("UPDATE pods SET lead_id=NULL WHERE lead_id=?", (emp_id,))
            db.log("MASTER", f"Updated employee {emp_id}: {', '.join(f)}", c)
    except sqlite3.IntegrityError as e:
        raise ValueError("Duplicate employee name." if "UNIQUE" in str(e) else f"Invalid data: {e}")


def delete_employee(emp_id):
    """Hard delete only if the employee has no roster history; otherwise deactivate."""
    if db.q("SELECT 1 FROM roster_entries WHERE employee_id=? LIMIT 1", (emp_id,)) or \
       db.q("SELECT 1 FROM roster_cover WHERE employee_id=? LIMIT 1", (emp_id,)):
        raise ValueError("Employee appears in roster history and cannot be deleted. Mark them inactive instead.")
    with db.tx() as c:
        c.execute("UPDATE pods SET lead_id=NULL WHERE lead_id=?", (emp_id,))
        c.execute("DELETE FROM employees WHERE id=?", (emp_id,))
        db.log("MASTER", f"Deleted employee {emp_id}", c)


# ---- brands / processes / rules -----------------------------------------------------
def add_brand(name, notes=""):
    return _insert("INSERT INTO brands(name,notes) VALUES(?,?)", (_name(name, "Brand"), notes),
                   "A brand with this name already exists.", f"Added brand {name}")


def update_brand(brand_id, **f):
    f = {k: v for k, v in f.items() if k in {"name", "notes", "active"}}
    if "name" in f:
        f["name"] = _name(f["name"], "Brand")
    if f:
        try:
            with db.tx() as c:
                c.execute(f"UPDATE brands SET {', '.join(k + '=?' for k in f)} WHERE id=?", (*f.values(), brand_id))
                db.log("MASTER", f"Updated brand {brand_id}: {', '.join(f)}", c)
        except sqlite3.IntegrityError:
            raise ValueError("Duplicate brand name.")


def delete_brand(brand_id):
    if db.q("""SELECT 1 FROM roster_cover rc JOIN brand_processes bp ON bp.id=rc.bp_id WHERE bp.brand_id=? LIMIT 1""", (brand_id,)):
        raise ValueError("Brand appears in roster history and cannot be deleted. Mark it inactive instead.")
    with db.tx() as c:
        c.execute("DELETE FROM brands WHERE id=?", (brand_id,))
        db.log("MASTER", f"Deleted brand {brand_id}", c)


def add_process(name, description=""):
    return _insert("INSERT INTO processes(name,description) VALUES(?,?)", (_name(name, "Process"), description),
                   "A process with this name already exists.", f"Added process {name}")


def delete_process(process_id):
    if db.q("SELECT 1 FROM brand_processes WHERE process_id=? LIMIT 1", (process_id,)):
        raise ValueError("Process is configured for one or more brands; remove it from them first.")
    db.x("DELETE FROM processes WHERE id=?", (process_id,))


def _check_rule(cal, min_staff, wmin):
    if cal not in CAL_TYPES:
        raise ValueError("Invalid operating calendar.")
    if int(min_staff) < 0:
        raise ValueError("Minimum staff cannot be negative.")
    wmin = {str(k): int(v) for k, v in (wmin or {}).items()}
    if any(not (0 <= int(k) <= 6) or v < 0 for k, v in wmin.items()):
        raise ValueError("Weekday overrides need weekday 0-6 and non-negative staff.")
    return json.dumps(wmin)


def add_brand_process(brand_id, process_id, cal="SUN_PH_OFF", min_staff=1, wmin=None):
    return _insert("INSERT INTO brand_processes(brand_id,process_id,calendar_type,min_staff,weekday_min) VALUES(?,?,?,?,?)",
                   (brand_id, process_id, cal, int(min_staff), _check_rule(cal, min_staff, wmin)),
                   "This process is already configured for the brand.", f"Added process {process_id} to brand {brand_id}")


def update_brand_process(bp_id, cal, min_staff, wmin=None):
    db.x("UPDATE brand_processes SET calendar_type=?, min_staff=?, weekday_min=? WHERE id=?",
         (cal, int(min_staff), _check_rule(cal, min_staff, wmin), bp_id))
    db.log("RULES", f"Updated operating rule of brand-process {bp_id}: {cal}, min {min_staff}, overrides {wmin or {}}")


def remove_brand_process(bp_id):
    if db.q("SELECT 1 FROM roster_cover WHERE bp_id=? LIMIT 1", (bp_id,)):
        raise ValueError("This brand-process appears in roster history (backup cover) and cannot be removed.")
    db.x("DELETE FROM brand_processes WHERE id=?", (bp_id,))
    db.log("RULES", f"Removed brand-process {bp_id}")


# ---- assignments ----------------------------------------------------------------------
def assign(emp_id, bp_id, shift="GENERAL"):
    e = db.q("SELECT active FROM employees WHERE id=?", (emp_id,))
    b = db.q("SELECT b.active FROM brand_processes bp JOIN brands b ON b.id=bp.brand_id WHERE bp.id=?", (bp_id,))
    if not e or not b:
        raise ValueError("Employee or brand-process does not exist.")
    if not e[0]["active"]:
        raise ValueError("Cannot assign an inactive employee.")
    if not b[0]["active"]:
        raise ValueError("Cannot assign to an inactive brand.")
    return _insert("INSERT INTO assignments(employee_id,bp_id,shift) VALUES(?,?,?)", (emp_id, bp_id, shift),
                   "Employee is already assigned to this brand-process.", f"Assigned employee {emp_id} to brand-process {bp_id}", "ASSIGNMENT")


def unassign(emp_id, bp_id):
    db.x("DELETE FROM assignments WHERE employee_id=? AND bp_id=?", (emp_id, bp_id))
    db.log("ASSIGNMENT", f"Unassigned employee {emp_id} from brand-process {bp_id}")


def set_shift(emp_id, bp_id, shift):
    db.x("UPDATE assignments SET shift=? WHERE employee_id=? AND bp_id=?", (shift, emp_id, bp_id))


# ---- availability ---------------------------------------------------------------------
def add_leave(emp_id, start, end, kind="LEAVE", status="APPROVED", reason=""):
    s, e = to_date(start), to_date(end)
    if e < s:
        raise ValueError("End date cannot be before start date.")
    if db.q("""SELECT 1 FROM leaves WHERE employee_id=? AND status!='REJECTED' AND start_date<=? AND end_date>=?""",
            (emp_id, e.isoformat(), s.isoformat())):
        raise ValueError("This overlaps an existing leave/comp-off for the employee.")
    rid = db.x("INSERT INTO leaves(employee_id,start_date,end_date,kind,status,reason) VALUES(?,?,?,?,?,?)",
               (emp_id, s.isoformat(), e.isoformat(), kind, status, reason))
    db.log("AVAILABILITY", f"{kind} {status} for employee {emp_id}: {s} to {e}")
    return rid


def set_leave_status(leave_id, status):
    db.x("UPDATE leaves SET status=? WHERE id=?", (status, leave_id))
    db.log("AVAILABILITY", f"Leave {leave_id} -> {status}")


def delete_leave(leave_id):
    db.x("DELETE FROM leaves WHERE id=?", (leave_id,))
    db.log("AVAILABILITY", f"Deleted leave {leave_id}")


def add_unavailable(emp_id, d, reason=""):
    rid = _insert("INSERT INTO availability(employee_id,date,reason) VALUES(?,?,?)",
                  (emp_id, to_date(d).isoformat(), reason), "Already marked unavailable on that date.",
                  f"Employee {emp_id} unavailable on {to_date(d)}", "AVAILABILITY")
    return rid


def delete_unavailable(rec_id):
    db.x("DELETE FROM availability WHERE id=?", (rec_id,))


def add_holiday(d, name):
    _insert("INSERT INTO holidays(date,name) VALUES(?,?)", (to_date(d).isoformat(), _name(name, "Holiday")),
            "A holiday already exists on that date.", f"Added holiday {name} on {to_date(d)}", "AVAILABILITY")
    return True


def delete_holiday(d):
    db.x("DELETE FROM holidays WHERE date=?", (to_date(d).isoformat(),))
    db.log("AVAILABILITY", f"Removed holiday {d}")
