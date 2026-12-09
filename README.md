# Smart Roster Management System

A web app that helps an operations manager plan monthly rosters for many brands, processes and pods. It generates a roster, checks it for coverage gaps and conflicts, and lets the manager fix problems without rebuilding everything.

**Live app:** https://smart-roster-management-system-jccr.onrender.com/  
**Note:** the free host sleeps when idle (first load can take about a minute) and resets its data on restart. Sample data reloads automatically.

## What it does
- Stores employees, brands, processes, pods, assignments and brand operating rules.
- Supports three calendars per brand-process: 365 days, daily except public holidays, and Sundays + public holidays off. It also supports minimum staff, including different minimums on specific weekdays.
- Handles leaves, comp-offs, holidays and weekly-off preferences.
- Generates a draft roster for any month, then lets the manager publish it.
- Flags coverage gaps and other conflicts with an explanation and a suggested backup.
- Lets the manager edit the roster by hand and re-checks it after every edit.
- Never overwrites a published roster. Changes go into a new draft revision.

## Run it locally
```
pip install -r requirements.txt
python main.py
```
Then open http://127.0.0.1:8000. The first start loads sample data: 32 employees, 25 brands (20 with one employee, 5 with two or three) and 4 pods.

Run the tests with `python -m pytest tests -q`.

## Try the demo
1. Roster → choose December 2026 → **Generate roster** → **Publish**.
2. Availability → add an approved leave for **Diya Nair** on 2026-12-10. She is the only employee for NovaWear's CS, ACC and NDR.
3. Conflicts → all three processes show a coverage gap, with backup suggestions.
4. Create a revision draft, assign a backup, and watch the gaps clear.

## Project layout
| File | Purpose |
|---|---|
| `main.py`, `templates/` | The web pages (FastAPI + HTML) |
| `database.py` | SQLite tables and helpers |
| `models.py` | Adding and editing data, with validation |
| `scheduler_utils.py` | Calendars, roster state, backup search |
| `roster_generator.py` | Roster generation, edits, publishing |
| `validator.py` | Conflict detection |
| `seed_data.py` | Sample data |
| `tests/` | Automated tests |

## How the roster is generated
1. Start each employee-day as working, off, holiday or leave, based on the brand calendars and approved leave.
2. Re-apply any manual edits from the previous version.
3. Where leave leaves a gap, add a backup: a floater first, then someone skilled in the same process.
4. Give each person a weekly off, but only on a day where coverage stays met. Preferred days are tried first, and offs are spread across days.
5. Validate everything and report any problems.

It is rule-based and deterministic, with no randomness and no AI guessing, so every result can be explained.

**Must-have rules (block publishing):** every required process is staffed, nobody works while on leave, and nobody holds two incompatible shifts.  
**Soft rules (warnings only):** weekly-off preferences, missing weekly offs, and long runs of working days.

## Assumptions and limits
- One shift per day. A working employee covers all their assigned processes that day.
- Coverage comes before weekly offs. If a lone employee can't be given a day off safely, a warning is shown.
- Only approved leave blocks scheduling. Sample holidays are illustrative.
- The generator is greedy, so it is not guaranteed to find the best possible plan.
- No login or user roles. Not built: notifications, pod-lead approvals, comparing plans, CSV/Excel export, and separate pages for pods, processes and settings.
- On a free host the database resets on restart.

---

## Tell Us How You Think

**1. How did you model the data?**  
Employees belong to a pod, and a pod has a lead. A "brand-process" (for example NovaWear + CS) holds the operating rules. An assignment links an employee to a brand-process. Employee-to-brand and employee-to-process views come from that one table. Employee schedules are stored separately, so a brand's calendar is never mixed up with a person's schedule.

**2. How does it generate a roster and check it?**  
It builds a baseline from calendars and availability, adds backups for gaps, then places weekly offs only where coverage stays met. A separate validator then checks every brand-process on every day: how many people are working against the minimum required.

**3. Single-resource vs multi-employee brands?**  
The same logic covers both. Staffing is just how many people are assigned. A lone employee covers all their processes with one working day, so their absence creates a gap in each process. In shared brands, coverage is counted per process, so people can take turns off.

**4. What if the only employee is unavailable?**  
Every process they handle is flagged as uncovered for that date, publishing is blocked, and backups are suggested. The manager creates a revision draft, assigns a backup, and the issue shows as resolved.

**5. How are conflicts or short staffing handled?**  
Must-have rules beat preferences. If requirements can't all be met, the app lists the problem with an explanation and a fix idea. It never silently produces an invalid roster.

**6. What is automated and what stays manual?**  
Automated: the baseline roster, weekly-off placement, backup suggestions, validation and impact checks. Manual: approving leave, choosing backups, editing the roster, publishing and revising.

**7. If the team and brand count doubled?**  
Move to a hosted database such as Postgres and add logins. Generate rosters in background jobs per pod, and replace the greedy weekly-off step with an optimisation solver such as OR-Tools, keeping the same validator.

**8. With one more week?**  
Add real shift timings and a comp-off tracker, then a persistent database, approval steps for pod leads, notifications when a published roster changes, and the missing pages and export.
