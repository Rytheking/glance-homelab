"""Glance /media page data (2026-12-04): upcoming episodes/movies (Sonarr/Radarr calendars), library stats,
recently watched (Jellyfin activity log, all users), missing counts. Read-only."""
import os, re, datetime
from concurrent.futures import ThreadPoolExecutor
from extras import _get, _cached, _jf, TZ, JF_PUBLIC
import siteconf as site

HOST = os.environ.get("ARR_HOST") or site.S.get("lan", {}).get("arr_host", "")
RK, SK = os.environ.get("RADARR_KEY", ""), os.environ.get("SONARR_KEY", "")


def _arr(port, key, path):
    return _get(f"http://{HOST}:{port}/api/v3{path}", {"X-Api-Key": key})


def _poster(images):
    for i in images or []:
        if i.get("coverType") == "poster":
            u = i.get("remoteUrl") or ""
            return u.replace("/original/", "/w154/") if "image.tmdb.org" in u else u
    return ""


def _day(d, today):
    if d == today:
        return "Today"
    if d == today + datetime.timedelta(days=1):
        return "Tomorrow"
    if (d - today).days < 7:
        return d.strftime("%a")
    return d.strftime("%b %-d")


def upcoming():
    now = datetime.datetime.now(TZ)
    today = now.date()
    start, end = today - datetime.timedelta(days=1), today + datetime.timedelta(days=30)
    eps = _arr(8989, SK, f"/calendar?start={start}&end={end}&includeSeries=true&unmonitored=false")
    shows = {}
    for e in eps:
        if not e.get("airDateUtc"):
            continue
        t = datetime.datetime.fromisoformat(e["airDateUtc"].replace("Z", "+00:00")).astimezone(TZ)
        if t.date() < today and e.get("hasFile"):
            continue
        s = e.get("series") or {}
        k = (s.get("id"), t.date())
        if k in shows:                     # collapse multi-episode drops into one card
            shows[k]["n"] += 1
            continue
        shows[k] = dict(title=s.get("title", ""), sub="S%02dE%02d · %s" % (e.get("seasonNumber", 0), e.get("episodeNumber", 0), e.get("title", "")),
                        t=t, day=_day(t.date(), today), time=t.strftime("%-I:%M%p").lower(), have=bool(e.get("hasFile")),
                        poster=_poster(s.get("images")), kind="TV", n=1,
                        url=f"{JF_PUBLIC}/web/#/search?query=" + re.sub(r"\s+", "%20", s.get("title", "")))
    mv = _arr(7878, RK, f"/calendar?start={today}&end={today + datetime.timedelta(days=60)}&unmonitored=false")
    movies = []
    for m in mv:
        rel = []
        for field, label in (("inCinemas", "Theaters"), ("digitalRelease", "Digital"), ("physicalRelease", "Blu-ray")):
            if m.get(field):
                d = datetime.datetime.fromisoformat(m[field].replace("Z", "+00:00")).astimezone(TZ).date()
                rel.append((d, label))
        rel.sort()
        nxt = next(((d, l) for d, l in rel if d >= today), None)
        if not nxt:
            continue
        d, label = nxt
        movies.append(dict(title=m.get("title", ""), year=m.get("year", ""), t=d, day=_day(d, today), release=label,
                           rel=label.lower().replace("-", ""), have=bool(m.get("hasFile")),
                           all=" · ".join(f"{l} {x.strftime('%b %-d')}" for x, l in rel),
                           poster=_poster(m.get("images")), kind="Movie",
                           url=f"https://www.themoviedb.org/movie/{m.get('tmdbId')}"))
    tv = sorted(shows.values(), key=lambda x: x["t"])
    for x in tv:
        if x["n"] > 1:
            x["sub"] += f" +{x['n'] - 1} more"
        x.pop("t")
    movies.sort(key=lambda x: x["t"])
    for x in movies:
        x.pop("t")
    return tv[:16], movies[:10]


def library():
    c = _jf("/Items/Counts")
    out = dict(movies=c.get("MovieCount", 0), shows=c.get("SeriesCount", 0), episodes=c.get("EpisodeCount", 0))
    try:
        rf = _arr(7878, RK, "/rootfolder") + _arr(8989, SK, "/rootfolder")
        free = {r["path"]: r.get("freeSpace", 0) for r in rf}
        out["free_tb"] = "%.1f" % (min(free.values()) / 1e12) if free else "?"
    except Exception:
        out["free_tb"] = "?"
    try:
        out["missing_eps"] = _arr(8989, SK, "/wanted/missing?pageSize=1&monitored=true").get("totalRecords", 0)
        out["missing_movies"] = _arr(7878, RK, "/wanted/missing?pageSize=1&monitored=true").get("totalRecords", 0)
        out["missing_known"] = True
    except Exception:
        out["missing_eps"] = out["missing_movies"] = 0
        out["missing_known"] = False   # template shows "unknown" rather than a false 0
    return out


def watched():
    """Last played items per user (UserData.LastPlayedDate), merged newest-first across all users."""
    now = datetime.datetime.now(datetime.timezone.utc)
    out = []
    for u in _jf("/Users"):
        if (u.get("Policy") or {}).get("IsDisabled"):
            continue
        items = _jf(f"/Users/{u['Id']}/Items?Recursive=true&SortBy=DatePlayed&SortOrder=Descending&Limit=6"
                    "&IncludeItemTypes=Movie,Episode&EnableUserData=true").get("Items", [])
        for i in items:
            lp = (i.get("UserData") or {}).get("LastPlayedDate")
            if not lp:
                continue
            t = datetime.datetime.fromisoformat(lp[:26].rstrip("Z") + "+00:00")
            what = (f"{i.get('SeriesName')} S{i.get('ParentIndexNumber') or 0:02d}E{i.get('IndexNumber') or 0:02d}"
                    if i.get("Type") == "Episode" else i.get("Name", ""))
            pct = (i.get("UserData") or {}).get("PlayedPercentage")
            out.append(dict(user=u["Name"], what=what, t=t, done=bool((i.get("UserData") or {}).get("Played")),
                            pct=round(pct or 0), url=f"{JF_PUBLIC}/web/#/details?id={i['Id']}"))
    out.sort(key=lambda x: x["t"], reverse=True)
    for x in out:
        mins = int((now - x.pop("t")).total_seconds() // 60)
        x["ago"] = f"{mins}m" if mins < 60 else f"{mins // 60}h" if mins < 1440 else f"{mins // 1440}d"
    return out[:12]


def build():
    def f():
        with ThreadPoolExecutor(3) as ex:
            fu, fl, fw = ex.submit(upcoming), ex.submit(library), ex.submit(watched)
            res = {"ok": True}
            try:
                res["tv"], res["movies"] = fu.result()
            except Exception as e:
                res["tv"], res["movies"], res["up_error"] = [], [], str(e)[:120]
            for k, fut in (("library", fl), ("watched", fw)):
                try:
                    res[k] = fut.result()
                except Exception as e:
                    res[k] = {} if k == "library" else []
                    res[k + "_error"] = str(e)[:120]
        return res
    return _cached("media", 300, f)
