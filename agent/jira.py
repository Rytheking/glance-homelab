"""Jira issues assigned to me (JIRA_SITE), for the Work dashboard (/jira)."""
import os, time, json, html, base64, datetime, urllib.request, urllib.parse

SITE = os.environ.get("JIRA_SITE", "")
AUTH = base64.b64encode(f'{os.environ.get("ATLASSIAN_EMAIL","")}:{os.environ.get("ATLASSIAN_TOKEN","")}'.encode()).decode()
_C = {"t": 0, "v": None}


def _q(jql, n=20):
    qs = urllib.parse.urlencode({"jql": jql, "maxResults": n,
                                 "fields": "summary,status,priority,issuetype,updated,statuscategorychangedate"})
    req = urllib.request.Request(f"{SITE}/rest/api/3/search/jql?{qs}",
                                 headers={"Authorization": "Basic " + AUTH, "Accept": "application/json"})
    out = []
    for x in json.load(urllib.request.urlopen(req, timeout=15)).get("issues", []):
        f = x["fields"]
        out.append(dict(key=x["key"], summary=html.unescape(f["summary"]), status=f["status"]["name"],
                        type=f["issuetype"]["name"], priority=(f.get("priority") or {}).get("name", ""),
                        url=f"{SITE}/browse/{x['key']}",
                        when=(f.get("statuscategorychangedate") or f.get("updated") or "")[:10]))
    return out


# JIRA_BOARDS="KEY:Display name:board id,..." e.g. "WEB:Website:12,OPS:Operations:7"
BOARDS = [(k, n, int(b)) for k, n, b in (x.split(":") for x in os.environ.get("JIRA_BOARDS", "").split(",") if x.count(":") == 2)]


def build():
    """Compact per-board summary: tickets are a tracking formality, so counts + anything in flight."""
    if not os.environ.get("ATLASSIAN_TOKEN"):
        return {"ok": False, "error": "no ATLASSIAN_TOKEN"}
    if _C["v"] is not None and time.time() - _C["t"] < 300:
        return _C["v"]
    try:
        boards = []
        for key, name, bid in BOARDS:
            me = f"project = {key} AND assignee = currentUser()"
            doing = _q(f"{me} AND statusCategory = 'In Progress' ORDER BY updated DESC", 10)
            todo = _q(f"{me} AND statusCategory = 'To Do'", 100)
            done = _q(f"{me} AND statusCategory = Done AND statusCategoryChangedDate >= -7d", 100)
            boards.append(dict(key=key, name=name, url=f"{SITE}/jira/software/projects/{key}/boards/{bid}",
                               doing=doing, n_doing=len(doing), n_todo=len(todo), n_done=len(done)))
        v = {"ok": True, "boards": boards}
    except Exception as e:
        v = {"ok": False, "error": str(e)[:140]}
    _C.update(t=time.time(), v=v)
    return v
