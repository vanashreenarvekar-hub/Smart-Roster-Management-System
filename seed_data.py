"""Realistic fictional sample data: 32 employees, 25 brands (20 single-resource, 5 multi-resource), 4 pods.

Idempotent: seed_if_empty() only seeds an empty database, so re-running never duplicates records.
"""
import database as db
import models as m

NAMES = ["Aarav Mehta", "Diya Nair", "Rohan Iyer", "Sneha Kulkarni", "Kabir Shah", "Ananya Rao", "Vihaan Gupta",
         "Isha Verma", "Arjun Reddy", "Meera Joshi", "Rahul Desai", "Priya Menon", "Karan Malhotra", "Tanya Bose",
         "Aditya Singh", "Neha Kapoor", "Sahil Khan", "Pooja Patil", "Yash Agarwal", "Riya Chopra",
         "Dev Sharma", "Kavya Pillai", "Nikhil Bhat", "Sara Fernandes", "Manav Jain", "Ira Banerjee",
         "Omkar Pawar", "Zoya Ahmed", "Harsh Vora", "Lakshmi Naidu", "Floater Aman Roy", "Floater Tara Dsouza"]
PODS = ["Pod Alpha", "Pod Bravo", "Pod Charlie", "Pod Delta"]
PROCS = {"CS": "Customer Support", "ACC": "Abandoned Cart Conversion", "NDR": "Non-Delivery Report management",
         "RET": "Retention"}
S, D, A = "SUN_PH_OFF", "DAILY_EXCEPT_PH", "365"
# (brand, [(process, calendar)]) - the employee at the same index in NAMES is the single dedicated resource
SINGLES = [
    ("Aurora Skincare", [("CS", A), ("ACC", S)]), ("NovaWear", [("CS", S), ("ACC", S), ("NDR", S)]),
    ("Kaffeine Co", [("CS", D), ("RET", D)]), ("Bloom Botanics", [("CS", S), ("NDR", S)]),
    ("UrbanNest", [("CS", S)]), ("Zesty Bites", [("CS", A), ("NDR", D)]),
    ("FitFuel", [("CS", S), ("ACC", S), ("RET", S)]), ("PureLoom", [("CS", S)]),
    ("Glow&Co", [("CS", S), ("ACC", S)]), ("TrailBlaze Gear", [("CS", D)]),
    ("Mintleaf Tea", [("CS", S), ("NDR", S)]), ("Velvet Atelier", [("CS", S), ("ACC", S), ("RET", S)]),
    ("PetPals", [("CS", S)]), ("SnapGadgets", [("CS", A)]), ("HomeHarbor", [("CS", S), ("NDR", S)]),
    ("Saffron Spice", [("CS", S), ("ACC", S)]), ("LumaLamps", [("CS", D), ("NDR", D)]),
    ("CraftCove", [("CS", S)]), ("Pixel Toys", [("CS", S), ("RET", S)]), ("AquaPure", [("CS", S), ("ACC", S), ("NDR", S)]),
]
# multi-resource brands: (brand, [(process, calendar, min_staff, {weekday: min}, [employee indexes])])
MULTI = [
    ("Nimbus Footwear", [("CS", A, 1, {5: 2}, [20, 21]), ("NDR", D, 1, {}, [21])]),          # shared CS; Sat needs 2
    ("Terra Organics", [("CS", A, 1, {}, [22]), ("ACC", S, 1, {}, [23]), ("NDR", D, 1, {}, [21])]),
    ("ZenZest Wellness", [("CS", D, 1, {}, [24, 25]), ("RET", S, 1, {}, [25])]),
    ("BrightBite Snacks", [("CS", A, 1, {}, [26, 27]), ("ACC", S, 1, {}, [27]), ("NDR", D, 1, {}, [25])]),
    ("Ritual Candles", [("CS", S, 1, {}, [28, 29]), ("ACC", S, 1, {}, [28])]),
]
HOLIDAYS = [("2026-01-26", "Republic Day"), ("2026-03-04", "Holi"), ("2026-08-15", "Independence Day"),
            ("2026-10-02", "Gandhi Jayanti"), ("2026-10-20", "Dussehra"), ("2026-11-08", "Diwali"),
            ("2026-12-25", "Christmas"), ("2027-01-01", "New Year's Day"), ("2027-01-26", "Republic Day"),
            ("2027-03-22", "Holi")]  # illustrative dates, editable in the app


def seed_if_empty():
    db.init_db()
    if db.q("SELECT 1 FROM employees LIMIT 1"):
        return False
    pods = [m.add_pod(p) for p in PODS]
    procs = {k: m.add_process(k, v) for k, v in PROCS.items()}
    emp = []
    for i, n in enumerate(NAMES):
        pref = (None if i >= 30 else [6, 2, 3, 4, 1, 5][i % 6] if i % 3 == 0 else 6 if i < 20 else None)
        policy = "FIXED" if (i < 20 and pref == 6) else "ROTATING"
        emp.append(m.add_employee(n, pods[i % 4], n.lower().replace(" ", ".").replace("floater.", "") + "@datastraw.example",
                                  pref, policy))
    for i in range(4):
        m.set_pod_lead(pods[i], emp[i])
    for i, (brand, plist) in enumerate(SINGLES):
        b = m.add_brand(brand)
        for proc, cal in plist:
            bp = m.add_brand_process(b, procs[proc], cal, 1)
            m.assign(emp[i], bp)
    for brand, plist in MULTI:
        b = m.add_brand(brand)
        for proc, cal, mn, wmin, idxs in plist:
            bp = m.add_brand_process(b, procs[proc], cal, mn, wmin)
            for ix in idxs:
                m.assign(emp[ix], bp)
    for d, n in HOLIDAYS:
        m.add_holiday(d, n)
    # planned leaves / comp-offs (Dec 2026 - Jan 2027). Multi-resource staff leaves are coverable; singles use bench.
    m.add_leave(emp[4], "2026-12-14", "2026-12-15", "LEAVE", "APPROVED", "Family function")
    m.add_leave(emp[21], "2026-12-17", "2026-12-18", "LEAVE", "APPROVED", "Medical")
    m.add_leave(emp[26], "2026-12-21", "2026-12-21", "COMPOFF", "APPROVED", "Comp-off for Diwali duty")
    m.add_leave(emp[9], "2026-12-28", "2026-12-30", "LEAVE", "APPROVED", "Year-end travel")
    m.add_leave(emp[12], "2026-12-23", "2026-12-24", "LEAVE", "PENDING", "Awaiting approval")
    m.add_leave(emp[7], "2027-01-11", "2027-01-12", "LEAVE", "APPROVED", "Personal")
    m.add_unavailable(emp[15], "2026-12-11", "Client training")
    db.log("SEED", "Loaded sample dataset")
    return True
