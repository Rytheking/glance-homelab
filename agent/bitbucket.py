"""Bitbucket (BITBUCKET_WORKSPACE) open PRs: mine + waiting on my review, for the Work dashboard (/bitbucket).
Token has repo/PR read scopes but no read:user, so 'me' is the Atlassian accountId (same as Jira's)."""
import os, time, json, base64, datetime, urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor

WS = os.environ.get("BITBUCKET_WORKSPACE", "")
ME = os.environ.get("BITBUCKET_ACCOUNT_ID", "")
AUTH = base64.b64encode(f'{os.environ.get("BITBUCKET_EMAIL","")}:{os.environ.get("BITBUCKET_TOKEN","")}'.encode()).decode()
API = "https://api.bitbucket.org/2.0"
_C = {"t": 0, "v": None, "repos_t": 0, "repos": []}
PR_FIELDS = ("values.id,values.title,values.draft,values.updated_on,values.comment_count,values.task_count,"
             "values.author.display_name,values.author.account_id,values.reviewers.account_id,"
             "values.participants.user.account_id,values.participants.approved,values.participants.state,"
             "values.links.html.href,values.source.branch.name")


def _get(url):
    req = urllib.request.Request(url, headers={"Authorization": "Basic " + AUTH, "Accept": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=15))


def _active_repos():
    """Repos touched in the last 30 days (refreshed hourly)."""
    if _C["repos"] and time.time() - _C["repos_t"] < 3600:
        return _C["repos"]
    d = _get(f"{API}/repositories/{WS}?pagelen=100&sort=-updated_on&fields=values.slug,values.name,values.updated_on")
    cut = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=30)).isoformat()
    repos = [(r["slug"], r["name"]) for r in d.get("values", []) if r["updated_on"] >= cut]
    _C.update(repos_t=time.time(), repos=repos)
    return repos


def _ago(iso):
    try:
        s = (datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(iso)).total_seconds()
    except Exception:
        return ""
    return "%dm" % (s // 60) if s < 3600 else "%dh" % (s // 3600) if s < 86400 else "%dd" % (s // 86400)


def _state(p):
    st = p.get("state") or {}
    if st.get("name") == "COMPLETED":
        return (st.get("result") or {}).get("name", "UNKNOWN").lower()   # successful / failed / stopped / error
    return "running" if st.get("name") in ("IN_PROGRESS", "PENDING") else st.get("name", "").lower()


def _repo_pipes(repo):
    slug, name = repo
    d = _get(f"{API}/repositories/{WS}/{slug}/pipelines/?sort=-created_on&pagelen=30")
    out = []
    for p in d.get("values", []):
        t = p.get("target") or {}
        out.append(dict(repo=name, slug=slug, n=p["build_number"], state=_state(p),
                        pr=(t.get("pullrequest") or {}).get("id"),
                        branch=t.get("ref_name") or t.get("source") or "",
                        who=(p.get("creator") or {}).get("display_name", ""),
                        mine=(p.get("creator") or {}).get("account_id") == ME,
                        created=p["created_on"], ago=_ago(p["created_on"]),
                        mins=round((p.get("duration_in_seconds") or 0) / 60),
                        url=f"https://bitbucket.org/{WS}/{slug}/pipelines/results/{p['build_number']}"))
    return out


def _repo_prs(repo):
    slug, name = repo
    d = _get(f"{API}/repositories/{WS}/{slug}/pullrequests?state=OPEN&pagelen=50&fields={urllib.parse.quote(PR_FIELDS)}")
    out = []
    for p in d.get("values", []):
        parts = p.get("participants", [])
        approvals = sum(1 for x in parts if x.get("approved"))
        changes = any(x.get("state") == "changes_requested" for x in parts)
        my_part = next((x for x in parts if (x.get("user") or {}).get("account_id") == ME), {})
        out.append(dict(repo=name, id=p["id"], title=p["title"], url=p["links"]["html"]["href"],
                        author=p["author"]["display_name"], draft=bool(p.get("draft")),
                        mine=p["author"].get("account_id") == ME,
                        reviewer=any(r.get("account_id") == ME for r in p.get("reviewers", [])),
                        i_approved=bool(my_part.get("approved")), approvals=approvals, changes=changes,
                        comments=p.get("comment_count", 0), tasks=p.get("task_count", 0),
                        updated=p["updated_on"], ago=_ago(p["updated_on"]),
                        slug=slug, branch=(p.get("source") or {}).get("branch", {}).get("name", "")))
    return out


def build():
    if not ME or not os.environ.get("BITBUCKET_TOKEN"):
        return {"ok": False, "error": "bitbucket not configured"}
    if _C["v"] is not None and time.time() - _C["t"] < 180:
        return _C["v"]
    try:
        repos = _active_repos()
        with ThreadPoolExecutor(8) as ex:
            prs = [p for lst in ex.map(_repo_prs, repos) for p in lst]
            pipes = [p for lst in ex.map(_repo_pipes, repos) for p in lst]
        pipes.sort(key=lambda p: p["created"], reverse=True)
        for pr in prs:   # newest run for this PR, else for its source branch
            run = next((r for r in pipes if r["slug"] == pr["slug"] and r["pr"] == pr["id"]), None) or \
                  next((r for r in pipes if r["slug"] == pr["slug"] and r["branch"] == pr["branch"]), None)
            pr["build"] = run["state"] if run else ""
            pr["build_url"] = run["url"] if run else ""
        recent = pipes[:10]
        day_ago = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=24)).isoformat()
        last24 = [p for p in pipes if p["created"] >= day_ago]
        prs.sort(key=lambda p: p["updated"], reverse=True)
        mine = [p for p in prs if p["mine"]]
        review = [p for p in prs if p["reviewer"] and not p["mine"] and not p["i_approved"]]
        v = {"ok": True, "mine": mine, "review": review, "pipelines": recent,
             "pipe_stats": {"runs24": len(last24), "failed24": sum(p["state"] in ("failed", "error") for p in last24),
                            "running": sum(p["state"] == "running" for p in pipes)},
             "counts": {"mine": len(mine), "review": len(review), "open": len(prs)}}
    except Exception as e:
        v = {"ok": False, "error": str(e)[:140]}
    _C.update(t=time.time(), v=v)
    return v
