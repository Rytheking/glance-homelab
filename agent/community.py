"""Glance community-widget ports (2026-12-04), done server-side so no API key reaches the browser:
Mealie next meal, Karakeep stats + recent, Seerr trending + top requesters, nearby aircraft (adsb.lol),
Todoist close action."""
import os, math, datetime, json
from extras import _get, _cached, _seerr, TZ, SEERR_PUBLIC, LAN, PUB
import siteconf as site

# ---------- Mealie ----------
MEALIE = os.environ.get("MEALIE_URL") or LAN.get("mealie", "")
MEALIE_PUBLIC = site.public(PUB.get("mealie"))
MEALIE_TOKEN = os.environ.get("MEALIE_TOKEN", "")


def mealie():
    def f():
        today = datetime.datetime.now(TZ).date()
        end = today + datetime.timedelta(days=6)
        d = _get(f"{MEALIE}/api/households/mealplans?start_date={today}&end_date={end}&perPage=50&orderBy=date",
                 {"Authorization": "Bearer " + MEALIE_TOKEN})
        order = {"breakfast": 0, "lunch": 1, "dinner": 2, "side": 3, "snack": 4, "dessert": 5}
        items = sorted(d.get("items", []), key=lambda x: (x.get("date", ""), order.get(x.get("entryType"), 9)))
        out = []
        for x in items:
            r = x.get("recipe") or {}
            dd = datetime.date.fromisoformat(x["date"])
            day = "Today" if dd == today else "Tomorrow" if dd == today + datetime.timedelta(days=1) else dd.strftime("%A")
            name = r.get("name") or x.get("title") or "(note)"
            rid = x.get("recipeId")
            out.append(dict(day=day, today=dd == today, type=(x.get("entryType") or "").capitalize(), name=name,
                            time=r.get("totalTime") or "",
                            img=f"{MEALIE_PUBLIC}/api/media/recipes/{rid}/images/min-original.webp" if rid else "",
                            url=f"{MEALIE_PUBLIC}/g/home/r/{r['slug']}" if r.get("slug") else f"{MEALIE_PUBLIC}/household/mealplan/planner/view"))
        return {"ok": True, "next": out[:1], "later": out[1:5], "planner": f"{MEALIE_PUBLIC}/household/mealplan/planner/view"}
    return _cached("mealie", 600, f)


# ---------- Karakeep ----------
KK = os.environ.get("KARAKEEP_URL") or LAN.get("karakeep", "")
KK_PUBLIC = site.public(PUB.get("karakeep"))
KK_KEY = os.environ.get("KARAKEEP_KEY", "")


def karakeep():
    def f():
        h = {"Authorization": "Bearer " + KK_KEY}
        st = _get(KK + "/api/v1/users/me/stats", h)
        bm = _get(KK + "/api/v1/bookmarks?limit=10&sortOrder=desc", h).get("bookmarks", [])
        out = []
        for b in bm:
            c = b.get("content") or {}
            title = b.get("title") or c.get("title") or c.get("fileName") or c.get("url") or "(untitled)"
            url = c.get("url") or f"{KK_PUBLIC}/dashboard/preview/{b['id']}"
            tags = [t["name"] for t in (b.get("tags") or [])][:3]
            host = (url.split("/")[2].removeprefix("www.") if url.startswith("http") else "")
            out.append(dict(title=title[:110], url=url, host=host, tags=", ".join(tags),
                            preview=f"{KK_PUBLIC}/dashboard/preview/{b['id']}", when=(b.get("createdAt") or "")[:10]))
        return {"ok": True, "bookmarks": st.get("numBookmarks", 0), "tags": st.get("numTags", 0),
                "favorites": st.get("numFavorites", 0), "lists": st.get("numLists", 0), "recent": out}
    return _cached("karakeep", 900, f)


# ---------- Seerr: trending + top requesters ----------
def seerr_trending():
    def f():
        d = _seerr("/discover/trending?page=1&language=en")
        out = []
        for x in d.get("results", []):
            if x.get("mediaType") not in ("movie", "tv"):
                continue
            mt = x["mediaType"]
            info = x.get("mediaInfo") or {}
            status = {5: "available", 4: "partial", 3: "processing", 2: "requested"}.get(info.get("status"), "")
            out.append(dict(title=x.get("title") or x.get("name") or "", kind="Movie" if mt == "movie" else "TV",
                            year=(x.get("releaseDate") or x.get("firstAirDate") or "")[:4],
                            score=round((x.get("voteAverage") or 0) * 10), overview=(x.get("overview") or "")[:260],
                            poster=f"https://image.tmdb.org/t/p/w154{x['posterPath']}" if x.get("posterPath") else "",
                            url=f"{SEERR_PUBLIC}/{mt}/{x['id']}", status=status))
        return {"ok": True, "items": out[:12]}
    return _cached("seerr-trending", 1800, f)


def seerr_users():
    def f():
        us = _seerr("/user?take=20&sort=requests").get("results", [])
        out = [dict(name=u.get("displayName") or u.get("username") or u.get("email", "").split("@")[0],
                    n=u.get("requestCount", 0)) for u in us]
        out = [u for u in out if u["n"] > 0]
        out.sort(key=lambda u: -u["n"])
        return {"ok": True, "users": out[:8], "max": max([u["n"] for u in out] or [1])}
    return _cached("seerr-users", 3600, f)


# ---------- nearby aircraft (adsb.lol, no key) ----------
HOME = site.HOME              # site.json home.latlon
RADIUS_NM = site.S.get("home", {}).get("aircraft_radius_nm", 35)


def _dist_nm(lat, lon):
    la1, lo1, la2, lo2 = map(math.radians, (HOME[0], HOME[1], lat, lon))
    a = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 3440.065 * 2 * math.asin(math.sqrt(a))


def _bearing(lat, lon):
    la1, lo1, la2, lo2 = map(math.radians, (HOME[0], HOME[1], lat, lon))
    y = math.sin(lo2 - lo1) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)
    return "N NE E SE S SW W NW".split()[round(((math.degrees(math.atan2(y, x)) + 360) % 360) / 45) % 8]


def aircraft():
    def f():
        d = _get(f"https://api.adsb.lol/v2/point/{HOME[0]}/{HOME[1]}/{RADIUS_NM}")
        out = []
        for a in d.get("ac", []):
            if a.get("lat") is None or a.get("alt_baro") == "ground":
                continue
            call = (a.get("flight") or "").strip() or a.get("r") or a.get("hex", "")
            alt = a.get("alt_baro") if isinstance(a.get("alt_baro"), (int, float)) else a.get("alt_geom") or 0
            dist = _dist_nm(a["lat"], a["lon"])
            out.append(dict(call=call, type=a.get("t", ""), reg=a.get("r", ""), alt=int(alt or 0),
                            fl=("FL%03d" % round(alt / 100)) if alt and alt >= 18000 else ("%s ft" % format(int(alt), ",")),
                            kt=round(a.get("gs") or 0), dist=round(dist, 1), dir=_bearing(a["lat"], a["lon"]),
                            climb=(a.get("baro_rate") or 0) > 300, desc=(a.get("baro_rate") or 0) < -300,
                            url=f"https://globe.adsb.lol/?icao={a.get('hex', '')}"))
        out.sort(key=lambda x: x["dist"])
        low = sum(1 for x in out if x["alt"] < 10000)
        return {"ok": True, "count": len(out), "low": low, "items": out[:8], "radius": RADIUS_NM,
                "map": f"https://globe.adsb.lol/?lat={HOME[0]}&lon={HOME[1]}&zoom=9"}
    return _cached("aircraft", 60, f)


# ---------- Todoist close (POST, verified by api.py) ----------
def todoist_close(task_id):
    import urllib.request
    if not str(task_id).isalnum():
        return {"ok": False}
    req = urllib.request.Request(f"https://api.todoist.com/api/v1/tasks/{task_id}/close", method="POST",
                                 headers={"Authorization": "Bearer " + os.environ.get("TODOIST_API_KEY", "")})
    urllib.request.urlopen(req, timeout=10).read()
    try:
        import tasks, extras
        tasks._C.clear()
        extras._C.pop("tasks", None)   # also drop the outer cache so the completed task disappears
    except Exception:
        pass
    return {"ok": True}
