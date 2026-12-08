# Smart Roster Management System

Browser-based roster planner (FastAPI + Jinja2 + Tailwind) for an operations company running support processes (CS, ACC, NDR, Retention) for many D2C brands.
It **generates** monthly rosters with a deterministic engine, **validates** them against mandatory constraints, flags every coverage gap
with an explanation and suggested backup, and lets the manager edit and re-validate without rebuilding anything.

> **Status (honest summary)**
> | Item | State |
> |---|---|
> | Engine, validator, DB, FastAPI web UI | Implemented and run locally |
> | Automated tests | 16 tests (15 scheduling/data + 1 web flow) - all passing locally |
> | Visual review of the UI in a real browser | **Pending** (pages return HTTP 200 and the flow is tested; not yet looked at in a browser) |
> | Public deployment / URL / GitHub repo | **Pending** - not deployed, no URL exists yet |
> | Notifications, approval workflow per pod lead, plan comparison | Not implemented |

## Run it locally (2 steps)
```bash
pip install -r requirements.txt     # step 1: install (a virtual env is recommended)
python main.py                      # step 2: start, then open http://127.0.0.1:8000
```
Tests: `python -m pytest tests -q`. The first start creates `roster.db` with the sample data (32 employees, 25 brands, 4 pods); seeding only runs on an empty DB.
The UI loads Tailwind CSS from a CDN, so the browser needs internet access.

**Demo walkthrough (3-5 min):** Monthly Roster -> pick *December 2026* -> *Generate roster* -> browse Company/Pod/Brand/Process/Employee views -> *Publish*.
Then **Availability -> Leaves**: add an APPROVED leave for **Diya Nair** (NovaWear, the single employee for CS+ACC+NDR) on 10 Dec 2026. The impact panel immediately lists
`NO_COVERAGE` for all three processes plus `MULTI_COVERAGE_LOSS`, with bench backups suggested. Open **Conflicts**, *Create revision draft* (published rosters are never overwritten), assign the backup, and watch the conflicts move to *resolved*.
Multi-resource demo: **Nimbus Footwear** CS is shared by Dev Sharma and Kavya Pillai (Saturdays need 2). Leave for one of them on a weekday leaves coverage intact; on Saturday 12 Dec it raises `INSUFFICIENT_STAFF`.

## Features
Master data CRUD (employees, brands, processes, pods/leads, assignments, shifts) - per-process operating calendars (`365`, `DAILY_EXCEPT_PH`, `SUN_PH_OFF`), minimum staffing and per-weekday overrides - leaves/comp-offs (approve/reject), unavailable dates, holidays, weekly-off preferences - monthly generation with versions (DRAFT / PUBLISHED / SUPERSEDED / ARCHIVED) - 5 roster views - manual edits with before/after validation - backup recommendations and assignment - conflict log with OPEN/RESOLVED history - change log - CSV/Excel export.

## Architecture
```
main.py                 FastAPI routes (thin; no business logic)
templates/*.html        Jinja2 + Tailwind dark-mode UI, top navigation bar
models.py               validated CRUD operations (transactional, logged)
database.py             SQLite schema + connection/transaction helpers
scheduler_utils.py      calendars, month Context snapshot, State, backup search
roster_generator.py     deterministic engine + roster versioning/edit/publish
validator.py            pure validation: (context, state) -> conflicts
seed_data.py            idempotent sample data        tests/   pytest suite
```
**Schema** (SQLite, foreign keys on): `pods`, `employees` (pod, preference, policy), `brands`, `processes`, `brand_processes` (operating rule: calendar, min staff, weekday overrides),
`assignments` (employee x brand-process, shift), `holidays`, `leaves` (LEAVE/COMPOFF, approval status), `availability` (unavailable dates), `settings`,
`rosters` (month, version, status), `roster_entries` (employee x day status, manual flag), `roster_cover` (backup per brand-process/day), `conflict_log`, `change_log`;
views `employee_brand`, `pod_leads`. Roster rows reference employees with RESTRICT, so history cannot be silently broken (employees with history are deactivated, not deleted).

## Scheduling algorithm
1. **Baseline** per employee/day: approved leave/comp-off/unavailable -> LEAVE/COMPOFF; else if none of their processes operate that day -> OFF/HOLIDAY; else WORK. Bench staff work Mon-Sat.
2. **Locks**: manual edits of a previous version are re-applied (except where the person is now unavailable - mandatory wins).
3. **Gap fill**: any brand-process below its requirement (e.g. because of leave) gets backup(s): bench first, then same-process staff; ranked by already-working, bench, already covering that day, same pod, least cover so far.
4. **Weekly offs**: for each ISO week with no rest day, try days in order (preferred weekday, then the day with fewest offs so far = fair spread). A day is accepted only if coverage stays satisfied, adding a backup if needed. If impossible, the week keeps no off and a warning is raised.
5. **Validate** and persist. Everything is deterministic (stable ordering, no randomness, no AI model, no solver) so any output can be explained.

*Why not OR-Tools?* A greedy, rule-ordered engine is easy to explain and debug in an interview and meets the stated scale; the validator is independent of the generator so a future solver could be dropped in.

## Mandatory vs soft
| Mandatory (CRITICAL, blocks publishing) | Soft (WARNING / INFO) |
|---|---|
| `NO_COVERAGE`, `INSUFFICIENT_STAFF`, `NO_ASSIGNED_EMPLOYEE`, `LEAVE_WORKING`, `MULTI_COVERAGE_LOSS`, `INCOMPATIBLE_SHIFTS` | `WEEKLY_OFF_MISSING`, `CONSECUTIVE_DAYS`, `CLOSED_DAY_WORKING`, `NOT_IN_ROSTER`, `OFF_PREFERENCE` |

A roster is shown as valid only when no mandatory conflict exists. Colours: red = critical, amber = warning, blue = info, green = valid.

## Assumptions and limitations
See the *Settings & Assumptions* page. Main ones: one shift per day (a working employee covers all their operating processes that day); coverage outranks weekly offs; only APPROVED leave blocks scheduling; sample holidays are illustrative; no real shift timings, no labour-law rules beyond a soft consecutive-days warning; the greedy engine does not guarantee a globally optimal plan; no authentication or per-role permissions; no notifications.

## Deployment
**Hosting:** run `python main.py` behind any Python host (Render, Railway, Fly.io...) with start command `uvicorn main:app --host 0.0.0.0 --port $PORT`. **Limitation:** free tiers often have an ephemeral filesystem - the SQLite file can be reset when the app restarts or redeploys, in which case the sample data is re-seeded and manager edits are lost. For a real deployment use a host with a persistent volume (set `ROSTER_DB_PATH`), or migrate the data layer to a hosted database (e.g. Postgres/Supabase). *That migration is not implemented.* For the assessment demo the re-seeding is acceptable and keeps the app self-contained.

## Screenshots
*Pending - add after reviewing the running app.*

**Not carried over from the Streamlit version:** separate Pods / Processes / Settings pages, pod-wise, process-wise and employee-wise roster views, Excel/CSV export. Pods and processes are still editable through the database layer (`models.py`) and shown in the other pages; these screens can be added as routes + templates.

---
## Tell Us How You Think
1. **Modelling.** Employees belong to a pod; pods have a lead (an employee). A *brand-process* (brand x process) carries the operating rule. An *assignment* links employee to brand-process; employee-brand and employee-process relations are derived from it, so one table covers dedicated, shared, multi-process and cross-brand staffing. Employee schedules live separately in `roster_entries`.
2. **Generation and checking.** Baseline from calendars and availability, backup fill, then coverage-safe weekly offs (see above). A separate validator recomputes every brand-process/day: staffed vs required, leave/shift/holiday rules, weekly-off and preference checks. Validation runs against *current* data, so later changes surface immediately.
3. **Single vs multiple resource.** No special case in the data model: staffing is just the number of assigned people. A single-resource brand's employee covers all its processes on one WORK row; a gap is therefore reported for each process plus one `MULTI_COVERAGE_LOSS`. In multi-resource brands, coverage is counted per process (distinct people vs minimum), so shared processes can alternate offs and one absence may or may not break coverage.
4. **Sole employee unavailable.** Validation flags `NO_COVERAGE` for every process on that date (and `LEAVE_WORKING` if the old roster still shows WORK), blocks publishing, and suggests backups (bench, then same-skill staff, then off-day extra duty). The manager creates a revision draft, assigns a backup in one click and sees the issue move to *resolved*.
5. **Conflicting requirements.** Mandatory beats soft: coverage wins over weekly-off preferences, leave always wins over generator choices. If requirements cannot all be met (e.g. minimum 2 with one assigned) the engine does not fake it: the conflict is listed with an explanation and a fix suggestion, and publishing is refused.
6. **Automation vs human control.** Automated: baseline, backup suggestions, weekly-off placement, validation, impact analysis. Human: approving leave, choosing/assigning backups on gaps, manual edits, publishing, revising published rosters. Auto-cover during generation can be switched off in Settings.
7. **Doubling the team.** Move to Postgres with a hosted API/auth, add indexes and per-pod/brand roster generation in background jobs, replace the greedy weekly-off step with a CP-SAT model (OR-Tools) behind the same validator, add role-based access and a calendar-level cache of coverage cells.
8. **One more week.** First: real shift support and a fair-off/compensation ledger (comp-off accrual), then a persistent hosted DB, approval workflow for pod leads, notifications on published-roster changes, and screenshots/UX polish from real user feedback.
