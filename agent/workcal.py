"""Work Google Calendar (secret iCal URL in WORK_ICS_URL) -> today's + next meetings for the Work dashboard."""
import os, time, datetime, urllib.request
import siteconf as site

URL = os.environ.get("WORK_ICS_URL", "")
TZ = site.TZ
ME = (os.environ.get("WORK_EMAIL") or site.get("work_email", "")).lower()
_C = {"t": 0, "cal": None}


def _cal():
    if _C["cal"] is not None and time.time() - _C["t"] < 600:
        return _C["cal"]
    import icalendar
    raw = urllib.request.urlopen(urllib.request.Request(URL, headers={"User-Agent": "glance-agent"}), timeout=20).read()
    _C.update(t=time.time(), cal=icalendar.Calendar.from_ical(raw))
    return _C["cal"]


def _declined(ev):
    """True when I declined (my ATTENDEE line has PARTSTAT=DECLINED)."""
    att = ev.get("attendee")
    if att is None:
        return False
    for a in att if isinstance(att, list) else [att]:
        if ME and ME in str(a).lower() and str(a.params.get("PARTSTAT", "")).upper() == "DECLINED":
            return True
    return False


def _link(ev):
    for k in ("x-google-conference", "location", "description"):
        v = str(ev.get(k, "") or "")
        for token in v.replace("\n", " ").split():
            if token.startswith("https://meet.google.com/") or token.startswith("https://zoom.us/") or ".zoom.us/j/" in token:
                return token.strip("<>()")
    return ""


def _fmt(ev, now):
    s, e = ev["dtstart"].dt, ev.get("dtend") and ev["dtend"].dt
    allday = not isinstance(s, datetime.datetime)
    if allday:
        return dict(title=str(ev.get("summary", "(no title)")), allday=True, start="", end="", now=False, past=False,
                    link="", sort="0")
    s = s.astimezone(TZ)
    e = (e.astimezone(TZ) if isinstance(e, datetime.datetime) else s + datetime.timedelta(minutes=30))
    f = lambda d: d.strftime("%-I:%M%p").lower().replace(":00", "")
    mins = int((s - now).total_seconds() // 60)
    return dict(title=str(ev.get("summary", "(no title)")), allday=False, start=f(s), end=f(e),
                now=s <= now < e, past=e <= now, soon=0 <= mins <= 15, in_min=mins, in_txt=("%dh %02dm" % divmod(mins, 60)) if mins >= 60 else "%d min" % mins, link=_link(ev),
                sort=s.isoformat())


def build():
    if not URL:
        return {"ok": False, "error": "no WORK_ICS_URL"}
    try:
        import recurring_ical_events
        cal = _cal()
        now = datetime.datetime.now(TZ)
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
        evs = recurring_ical_events.of(cal).between(day0, day0 + datetime.timedelta(days=8))
    except Exception as e:
        return {"ok": False, "error": str(e)[:140]}
    today, later = [], []
    for ev in evs:
        if _declined(ev):
            continue
        s = ev["dtstart"].dt
        d = (s.astimezone(TZ).date() if isinstance(s, datetime.datetime) else s)
        item = _fmt(ev, now)
        if d <= now.date():          # includes events that started before today and are still running
            today.append(item)
        elif d > now.date():
            item["day"] = "Tomorrow" if d == now.date() + datetime.timedelta(days=1) else d.strftime("%a %-m/%-d")
            later.append((d, item))
    today.sort(key=lambda x: x["sort"])
    later.sort(key=lambda x: (x[0], x[1]["sort"]))
    nxt = next((x for x in today if not x["past"] and not x["allday"]), None)
    return {"ok": True, "today": today, "next": nxt, "upcoming": [i for _, i in later][:8],
            "left": sum(1 for x in today if not x["past"] and not x["allday"])}
