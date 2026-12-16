"""Todoist overdue+today tasks split into work (projects under site.json todoist_work_root) and personal,
for Glance /focus and /work."""
import json, os, time, datetime, urllib.request, urllib.parse
import siteconf as site

KEY = os.environ.get("TODOIST_API_KEY", "")
API = "https://api.todoist.com/api/v1"
WORK_ROOT = site.get("todoist_work_root", "Work")
_C = {}


def _get(path, ttl):
    c = _C.get(path)
    # "today" in a filter means the day of the request, so a cached copy from before midnight is not reused
    if c and time.time() - c[0] < ttl and c[2] == site.today():
        return c[1]
    req = urllib.request.Request(API + path, headers={"Authorization": "Bearer " + KEY})
    v = json.load(urllib.request.urlopen(req, timeout=10))
    _C[path] = (time.time(), v, site.today())
    return v


def _all(path, ttl):
    v = _get(path, ttl)
    return v.get("results", v) if isinstance(v, dict) else v


def _projects():
    ps = {p["id"]: p for p in _all("/projects?limit=200", 3600)}
    work = set()
    for pid, p in ps.items():
        q = p
        while q:
            if WORK_ROOT in q["name"]:
                work.add(pid)
                break
            q = ps.get(q.get("parent_id"))
    names = {pid: p["name"].lstrip("🚗🧹🧑🏻‍💻🔧🪴☀️ ").strip() for pid, p in ps.items()}
    return names, work


def _fmt(t, names, today):
    due = t.get("due") or {}
    d = due.get("date", "")
    day = d[:10]
    tm = ""
    if "T" in d:
        try:
            tm = datetime.datetime.fromisoformat(d).strftime("%-I:%M%p").lower()
        except Exception:
            pass
    overdue = bool(day) and day < today.isoformat()
    days_late = (today - datetime.date.fromisoformat(day)).days if overdue else 0
    return dict(id=t["id"], content=t["content"], project=names.get(t["project_id"], ""),
                p=5 - int(t.get("priority", 1)),  # API 4 = p1
                overdue=overdue, late=("%dd late" % days_late) if overdue else "", time=tm,
                recurring=bool(due.get("is_recurring")),
                url="https://app.todoist.com/app/task/" + t["id"])


def _sort(ts):
    return sorted(ts, key=lambda x: (not x["overdue"], x["p"], x["time"] == "", x["time"], x["content"].lower()))


def build():
    if not KEY:
        return {"ok": False, "error": "no TODOIST_API_KEY"}
    try:
        names, work = _projects()
        q = urllib.parse.quote("overdue | today")
        raw, cursor = [], ""
        while True:   # follow next_cursor so more than 200 tasks are not silently dropped
            page = _get(f"/tasks/filter?query={q}&limit=200" + (f"&cursor={cursor}" if cursor else ""), 120)
            raw += page.get("results", []) if isinstance(page, dict) else page
            cursor = page.get("next_cursor") if isinstance(page, dict) else None
            if not cursor:
                break
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}
    today = site.today()
    w, p = [], []
    for t in raw:
        (w if t["project_id"] in work else p).append(_fmt(t, names, today))
    pack = lambda xs: dict(items=_sort(xs), count=len(xs), overdue=sum(x["overdue"] for x in xs),
                           top=sum(1 for x in xs if x["p"] <= 2))
    return {"ok": True, "work": pack(w), "personal": pack(p), "date": today.strftime("%A, %B %-d")}
