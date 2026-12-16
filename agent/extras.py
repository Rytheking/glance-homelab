"""Extra Glance data (2026-12-04): time bar + countdowns, Wikipedia On This Day, Jellyfin next-up/latest/
now-playing, Seerr pending requests (+ approve/decline action), US macro release calendar, mortgage rates."""
import os, json, time, threading, html, calendar, datetime, urllib.request, urllib.parse
import siteconf as site

TZ = site.TZ
LAN = site.get("lan", {})
PUB = site.get("public", {})
UA = "glance-agent/1.0 (homelab dashboard)"
_C = {}


ERROR_RETRY = 60                   # after a failed build, try again in 60 s, not a full TTL later


def _refresh(key, fn, ttl=0):
    c = _C.get(key)
    day = _today()                 # the day the build starts; a build that spans midnight expires on next lookup
    try:
        v = fn()
    except Exception as e:
        # Serve the last good result on error, but only if it is from today: yesterday's data carries
        # stale day labels ("Today", "Tonight"). Keep it for ERROR_RETRY seconds, then retry.
        if c and _BUILT.get(key) == day:
            _C[key] = (time.time() - max(ttl - ERROR_RETRY, 0), c[1])
            return c[1]
        v = {"ok": False, "error": str(e)[:160]}
        _C[key] = (time.time() - max(ttl - ERROR_RETRY, 0), v)
        _BUILT[key] = day
        return v
    _BUILT[key] = day
    _C[key] = (time.time(), v)
    return v


def _cached(key, ttl, fn):
    """Stale-while-revalidate (2026-12-13): an expired entry is returned at once and refreshed in a background
    thread, one refresh per key, so Glance never waits on a slow rebuild (it was timing out on /media)."""
    c = _C.get(key)
    if c and _BUILT.get(key) != _today():
        c = None                   # built before local midnight: day labels (Today) are stale, rebuild now (2026-12-16)
    if c and time.time() - c[0] < ttl:
        return c[1]
    lock = _LOCKS.setdefault(key, threading.Lock())
    if c:
        if lock.acquire(blocking=False):
            def bg():
                try:
                    _refresh(key, fn, ttl)
                finally:
                    lock.release()
            threading.Thread(target=bg, daemon=True).start()
        return c[1]
    with lock:                     # cold start: one builder, others wait for its result
        c = _C.get(key)
        if c and _BUILT.get(key) == _today() and time.time() - c[0] < ttl:
            return c[1]
        return _refresh(key, fn, ttl)


_LOCKS = {}
_BUILT = {}                        # key -> local date of the last successful build


def _today():
    return datetime.datetime.now(TZ).date()


def _get(url, headers=None, timeout=12, data=None, method=None):
    h = {"User-Agent": UA, "Accept": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h, data=data, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
    return json.loads(body) if body else {}


# ---------- time bar + countdowns ----------
COUNTDOWN_FILE = site.data_file("countdowns.json")


def clock():
    now = datetime.datetime.now(TZ)
    d0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    sec = (now - d0).total_seconds()
    dim = calendar.monthrange(now.year, now.month)[1]
    diy = 366 if calendar.isleap(now.year) else 365
    week = (now.weekday() * 86400 + sec) / (7 * 86400)
    bars = [("Day", sec / 86400), ("Week", week),
            ("Month", ((now.day - 1) * 86400 + sec) / (dim * 86400)),
            ("Year", ((now.timetuple().tm_yday - 1) * 86400 + sec) / (diy * 86400))]
    # working-day bar: 8am–5pm on weekdays
    wd = max(0.0, min(1.0, (sec - 8 * 3600) / (9 * 3600))) if now.weekday() < 5 else None
    out = [dict(name=n, pct=round(v * 100, 1)) for n, v in bars]
    if wd is not None:
        out.insert(1, dict(name="Workday", pct=round(wd * 100, 1)))
    cds = []
    try:
        for c in json.load(open(COUNTDOWN_FILE)):
            start = datetime.date.fromisoformat(c["date"])
            end = datetime.date.fromisoformat(c.get("end", c["date"]))
            days = (start - now.date()).days
            if (end - now.date()).days < 0:
                continue
            school = sum(1 for i in range(max(days, 0)) if (now.date() + datetime.timedelta(days=i)).weekday() < 5)
            cds.append(dict(name=c["name"], date=start.strftime("%a %b %-d, %Y"), days=days, now=days <= 0,
                            weeks="%.1f" % (days / 7), weekdays=school, note=c.get("note", "")))
    except FileNotFoundError:
        pass
    cds.sort(key=lambda c: c["days"])
    return {"ok": True, "bars": out, "countdowns": cds, "now": now.strftime("%A, %B %-d")}


# ---------- Wikipedia On This Day ----------
def onthisday():
    def f():
        now = datetime.datetime.now(TZ)
        d = _get(f"https://en.wikipedia.org/api/rest_v1/feed/onthisday/all/{now:%m}/{now:%d}",
                 {"Api-User-Agent": UA})
        def pack(items, n):
            out = []
            for e in items[:n]:
                pg = (e.get("pages") or [{}])[0]
                out.append(dict(year=e.get("year", ""), text=e.get("text", ""),
                                url=((pg.get("content_urls") or {}).get("desktop") or {}).get("page", ""),
                                thumb=(pg.get("thumbnail") or {}).get("source", "")))
            return out
        sel = sorted(d.get("selected", []), key=lambda e: e.get("year", 0))
        return {"ok": True, "date": now.strftime("%B %-d"), "selected": pack(sel, 12),
                "births": pack(d.get("births", []), 6), "deaths": pack(d.get("deaths", []), 6)}
    return _cached("otd", 6 * 3600, f)   # _cached rebuilds after local midnight


# ---------- Jellyfin ----------
JF = os.environ.get("JELLYFIN_URL") or LAN.get("jellyfin", "")
JF_PUBLIC = site.public(PUB.get("jellyfin"))
JF_KEY = os.environ.get("JELLYFIN_KEY", "")
JF_USER = os.environ.get("JELLYFIN_USER_ID", "")


def _jf(path):
    return _get(JF + path, {"Authorization": f'MediaBrowser Token="{JF_KEY}"'})


def _jf_item(i):
    kind = i.get("Type")
    if kind == "Episode":
        title, sub = i.get("SeriesName", ""), "S%02dE%02d · %s" % (i.get("ParentIndexNumber") or 0, i.get("IndexNumber") or 0, i.get("Name", ""))
        img = i.get("SeriesId") or i["Id"]
    else:
        title, sub, img = i.get("Name", ""), str(i.get("ProductionYear") or ""), i["Id"]
    pct = round((i.get("UserData") or {}).get("PlayedPercentage") or 0)
    return dict(title=title, sub=sub, pct=pct, kind=kind,
                poster=f"{JF_PUBLIC}/Items/{img}/Images/Primary?maxHeight=300&quality=85",
                url=f"{JF_PUBLIC}/web/#/details?id={i['Id']}")


def jellyfin():
    def f():
        if not JF_KEY or not JF_USER:
            return {"ok": False, "error": "jellyfin not configured"}
        fields = "&Fields=PrimaryImageAspectRatio&EnableUserData=true"
        nxt = _jf(f"/Shows/NextUp?UserId={JF_USER}&Limit=8{fields}").get("Items", [])
        resume = _jf(f"/Users/{JF_USER}/Items/Resume?Limit=6&MediaTypes=Video{fields}").get("Items", [])
        latest = _jf(f"/Users/{JF_USER}/Items/Latest?Limit=12&IncludeItemTypes=Movie,Series{fields}")
        seen, cont = set(), []
        for i in resume + nxt:          # resume first, then next-up; one entry per show
            k = i.get("SeriesId") or i["Id"]
            if k not in seen:
                seen.add(k); cont.append(_jf_item(i))
        playing = []
        for s in _jf("/Sessions?ActiveWithinSeconds=600"):
            n = s.get("NowPlayingItem")
            if not n:
                continue
            it = _jf_item(n)
            pos, dur = (s.get("PlayState") or {}).get("PositionTicks") or 0, n.get("RunTimeTicks") or 0
            it.update(user=s.get("UserName", ""), device=s.get("DeviceName", ""),
                      paused=bool((s.get("PlayState") or {}).get("IsPaused")),
                      pct=round(pos * 100 / dur) if dur else 0,
                      transcode=bool(s.get("TranscodingInfo")))
            playing.append(it)
        return {"ok": True, "continue": cont[:8], "latest": [_jf_item(i) for i in latest][:12], "playing": playing}
    return _cached("jf", 60, f)


# ---------- Seerr ----------
SEERR = os.environ.get("SEERR_URL") or LAN.get("seerr", "")
SEERR_PUBLIC = site.public(PUB.get("seerr"))
SEERR_KEY = os.environ.get("SEERR_API_KEY", "")


def _seerr(path, **kw):
    return _get(SEERR + "/api/v1" + path, {"X-Api-Key": SEERR_KEY, "Content-Type": "application/json"}, **kw)


def seerr():
    def f():
        if not SEERR_KEY:
            return {"ok": False, "error": "seerr not configured"}
        cnt = _seerr("/request/count")
        reqs = _seerr("/request?take=10&skip=0&filter=pending&sort=added").get("results", [])
        out = []
        for r in reqs:
            m = r.get("media") or {}
            kind = r.get("type", m.get("mediaType", "movie"))
            try:
                det = _seerr(f"/{'tv' if kind == 'tv' else 'movie'}/{m.get('tmdbId')}")
            except Exception:
                det = {}
            title = det.get("title") or det.get("name") or f"TMDB {m.get('tmdbId')}"
            year = (det.get("releaseDate") or det.get("firstAirDate") or "")[:4]
            poster = det.get("posterPath")
            out.append(dict(id=r["id"], title=title, year=year, kind="Show" if kind == "tv" else "Movie",
                            by=((r.get("requestedBy") or {}).get("displayName") or ""),
                            when=(r.get("createdAt") or "")[:10],
                            seasons=len(r.get("seasons") or []),
                            poster=f"https://image.tmdb.org/t/p/w154{poster}" if poster else "",
                            url=f"{SEERR_PUBLIC}/{'tv' if kind == 'tv' else 'movie'}/{m.get('tmdbId')}"))
        return {"ok": True, "pending": out, "count": cnt.get("pending", len(out)),
                "processing": cnt.get("processing", 0), "available": cnt.get("available", 0)}
    return _cached("seerr", 120, f)


def seerr_action(req_id, cmd):
    """Approve/decline one request. Caller (api.py) has already checked origin + Access JWT."""
    if cmd not in ("approve", "decline") or not str(req_id).isdigit():
        return {"ok": False, "error": "bad request"}
    _seerr(f"/request/{int(req_id)}/{cmd}", data=b"{}", method="POST")
    _C.pop("seerr", None)
    return {"ok": True, "id": int(req_id), "cmd": cmd}


# ---------- money: macro calendar + mortgage rates ----------
NAMES = {"cpi": "CPI (inflation)", "core_cpi": "Core CPI", "non_farm_payrolls": "Jobs report (NFP)",
         "unemployment": "Unemployment rate", "policy_rate": "Fed rate decision", "gdp": "GDP",
         "pce": "PCE inflation", "core_pce": "Core PCE", "retail_sales": "Retail sales", "ppi": "PPI"}


def money():
    def f():
        try:   # calendar and rates are independent: one failing must not hide the other
            d, releases_ok = _get("https://api.fxmacrodata.com/v1/calendar/usd").get("data", []), True
        except Exception:
            d, releases_ok = [], False
        now = time.time()
        rel = []
        for x in d:
            t = x.get("announcement_datetime") or 0
            if t < now - 3600 or x.get("event_importance") != "high":
                continue
            dt = datetime.datetime.fromtimestamp(t, TZ)
            rel.append(dict(name=NAMES.get(x.get("release", ""), x.get("name", x.get("release", "")))[:60],
                            day=dt.strftime("%a %b %-d"), time=dt.strftime("%-I:%M%p").lower() if x.get("time_announced", True) else "",
                            days=(dt.date() - datetime.datetime.now(TZ).date()).days))
            if len(rel) >= 8:
                break
        r, rates_ok = {}, False
        if LAN.get("mortgage_rates"):
            try:
                r, rates_ok = _get(LAN["mortgage_rates"]), True
            except Exception:
                pass
        return {"ok": True, "releases": rel, "releases_ok": releases_ok, "rates": r, "rates_ok": rates_ok}
    return _cached("money", 1800, f)
