#!/usr/bin/env python3
"""Glance layout editor: a small GUI over /opt/glance/glance.yml.

The config is split into text snippets (settings, pages, columns, widgets) and
reassembled as text, so widget YAML (templates, comments, quoting) is never
reformatted. Every save is validated with `glance config:validate` first and
the previous file is copied into history/.
"""
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ruamel.yaml import YAML

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.environ.get("GE_CONFIG", "/opt/glance/glance.yml")
GLANCE = os.environ.get("GE_GLANCE", "/opt/glance/glance")
PORT = int(os.environ.get("GE_PORT", "5009"))
HIST = os.environ.get("GE_HISTORY", os.path.join(HERE, "history"))
KEEP = int(os.environ.get("GE_KEEP", "60"))
PREFIX = "/_edit"
ACCESS_AUD = os.environ.get("GE_ACCESS_AUD", "")
ACCESS_TEAM = os.environ.get("GE_ACCESS_TEAM", "")
OPEN_IPS = set(filter(None, os.environ.get("GE_OPEN_IPS", "127.0.0.1").split(",")))
CONTAINERS = ("group", "split-column")
LOCK = threading.Lock()


class Bad(Exception):
    pass


# ---------- YAML text helpers ----------

def yload(text):
    y = YAML()
    y.preserve_quotes = True
    return y.load(text)


def indent_of(line):
    return len(line) - len(line.lstrip(" "))


def blank(line):
    return not line.strip()


def item_end(lines, start, col):
    """End (exclusive) of a block whose content sits at indent >= col."""
    i = start + 1
    while i < len(lines) and (blank(lines[i]) or indent_of(lines[i]) >= col):
        i += 1
    while i > start + 1 and blank(lines[i - 1]):
        i -= 1
    return i


def key_end(lines, start, col, is_seq):
    """End (exclusive) of the value block of a mapping key at (start, col)."""
    i = start + 1
    while i < len(lines):
        l = lines[i]
        if blank(l):
            i += 1
            continue
        ind = indent_of(l)
        s = l.strip()
        if ind > col or (is_seq and ind == col and (s == "-" or s.startswith("- "))):
            i += 1
            continue
        break
    while i > start + 1 and blank(lines[i - 1]):
        i -= 1
    return i


def cut(lines, start, end, col, skip=()):
    """Lines [start,end) dedented by col, minus the absolute ranges in skip."""
    out = []
    for n in range(start, end):
        if any(a <= n < b for a, b in skip):
            continue
        l = lines[n]
        out.append(l[col:] if len(l) > col else "")
    while out and blank(out[-1]):
        out.pop()
    while out and blank(out[0]):
        out.pop(0)
    return "\n".join(out) + ("\n" if out else "")


def key_range(lines, node, key):
    kl, kc = node.lc.key(key)
    return (kl, key_end(lines, kl, kc, isinstance(node[key], list)))


def extract_widget(lines, node, line, col):
    if not isinstance(node, dict):
        raise Bad("a widget must be a YAML mapping (key: value lines)")
    if lines[line][:col].replace("-", "", 1).strip():
        raise Bad("unsupported widget layout near line %d" % (line + 1))
    end = item_end(lines, line, col)
    wtype = node.get("type")
    children = None
    skip = []
    if wtype in CONTAINERS:
        children = []
        if "widgets" in node:
            kids = node["widgets"]
            skip.append(key_range(lines, node, "widgets"))
            if isinstance(kids, list):
                for i, kid in enumerate(kids):
                    kl, kc = kids.lc.item(i)
                    children.append(extract_widget(lines, kid, kl, kc))
    title = node.get("title")
    return {
        "type": str(wtype) if wtype is not None else "",
        "title": str(title) if title is not None else "",
        "yaml": cut(lines, line, end, col, skip),
        "children": children,
    }


def normalize_widget(text):
    """Parse a user-edited snippet into a widget (splitting nested widgets)."""
    text = textwrap.dedent(text.replace("\t", "  ").replace("\r", "")).strip("\n") + "\n"
    try:
        doc = yload(text)
    except Exception as e:
        raise Bad("YAML error: " + str(e))
    lines = text.split("\n")
    if isinstance(doc, list) and len(doc) == 1:
        kl, kc = doc.lc.item(0)
        w = extract_widget(lines, doc[0], kl, kc)
    elif isinstance(doc, dict):
        w = extract_widget(lines, doc, 0, 0)
    else:
        raise Bad("expected a single widget (a mapping starting with `type:`)")
    if not w["type"]:
        raise Bad("widget needs a `type:`")
    return w


def load_model(text):
    doc = yload(text)
    if not isinstance(doc, dict) or not isinstance(doc.get("pages"), list):
        raise Bad("config has no pages list")
    lines = text.split("\n")
    pr = key_range(lines, doc, "pages")
    settings = cut(lines, 0, len(lines), 0, [pr])
    pages = []
    for i, p in enumerate(doc["pages"]):
        pl, pc = doc["pages"].lc.item(i)
        pend = item_end(lines, pl, pc)
        skip = [key_range(lines, p, k) for k in ("name", "columns") if k in p]
        cols = []
        for c in p.get("columns") or []:
            extra = set(c.keys()) - {"size", "widgets"}
            if extra:
                raise Bad("unsupported column keys: %s" % ", ".join(sorted(extra)))
            ws = c.get("widgets") or []
            widgets = []
            for j, w in enumerate(ws):
                wl, wc = ws.lc.item(j)
                widgets.append(extract_widget(lines, w, wl, wc))
            cols.append({"size": str(c.get("size", "full")), "widgets": widgets})
        pages.append({
            "name": str(p.get("name", "")),
            "options_yaml": cut(lines, pl, pend, pc, skip),
            "columns": cols,
        })
    return {"settings_yaml": settings, "pages": pages}


PLAIN = re.compile(r"[A-Za-z][A-Za-z0-9 _.()&/+-]*")
RESERVED = {"true", "false", "null", "yes", "no", "on", "off", "y", "n"}


def scalar(s):
    s = str(s)
    if PLAIN.fullmatch(s) and s.strip() == s and s.lower() not in RESERVED:
        return s
    return json.dumps(s, ensure_ascii=False)


def put(out, text, ind, dash=False):
    pad = " " * ind
    first = True
    for l in text.rstrip("\n").split("\n"):
        if dash and first:
            out.append(" " * (ind - 2) + "- " + l)
        else:
            out.append(pad + l if l else "")
        first = False


def emit_widgets(out, ws, ind):
    for n, w in enumerate(ws):
        if n:
            out.append("")
        put(out, w["yaml"], ind + 2, dash=True)
        if w.get("children") is not None:
            out.append(" " * (ind + 2) + "widgets:")
            emit_widgets(out, w["children"], ind + 4)


def assemble(model):
    out = []
    s = (model.get("settings_yaml") or "").strip("\n")
    if s.strip():
        out += s.split("\n") + [""]
    out.append("pages:")
    for n, p in enumerate(model["pages"]):
        if n:
            out.append("")
        out.append("  - name: " + scalar(p["name"]))
        if (p.get("options_yaml") or "").strip():
            put(out, p["options_yaml"], 4)
        out.append("    columns:")
        for c in p["columns"]:
            out.append("      - size: " + scalar(c["size"]))
            if c["widgets"]:
                out.append("        widgets:")
                emit_widgets(out, c["widgets"], 10)
            else:
                out.append("        widgets: []")
    return "\n".join(out) + "\n"


def check_snippets(model):
    def mapping(text, where, banned):
        if not (text or "").strip():
            return
        try:
            d = yload(text)
        except Exception as e:
            raise Bad("%s: YAML error: %s" % (where, e))
        if d is None:
            return
        if not isinstance(d, dict):
            raise Bad("%s: expected key: value lines" % where)
        for b in banned:
            if b in d:
                raise Bad("%s: `%s` is managed by the editor, remove it here" % (where, b))
        return d

    def widgets(ws, where):
        for w in ws:
            label = "%s › %s" % (where, w.get("title") or w.get("type") or "widget")
            d = mapping(w.get("yaml"), label, ["widgets"] if w.get("children") is not None else [])
            if not d or "type" not in d:
                raise Bad("%s: widget needs a `type:`" % label)
            if w.get("children") is not None:
                widgets(w["children"], label)

    mapping(model.get("settings_yaml"), "Settings", ["pages"])
    if not model.get("pages"):
        raise Bad("need at least one page")
    for p in model["pages"]:
        if not str(p.get("name", "")).strip():
            raise Bad("every page needs a name")
        mapping(p.get("options_yaml"), "Page %s options" % p["name"], ["name", "columns"])
        for n, c in enumerate(p["columns"]):
            if c.get("size") not in ("small", "full"):
                raise Bad("Page %s: column size must be small or full" % p["name"])
            widgets(c["widgets"], "%s › column %d" % (p["name"], n + 1))


# ---------- glance / files ----------

def glance_env():
    try:
        pid = subprocess.check_output(
            ["systemctl", "show", "-p", "MainPID", "--value", "glance"], text=True).strip()
        raw = open("/proc/%s/environ" % pid, "rb").read().decode()
        env = dict(x.split("=", 1) for x in raw.split("\0") if "=" in x)
        if env:
            return env
    except Exception:
        pass
    return dict(os.environ)


def glance_validate(text):
    tmp = os.path.join(os.path.dirname(CONFIG), ".glance-editor-check.yml")
    with open(tmp, "w") as f:
        f.write(text)
    try:
        r = subprocess.run([GLANCE, "-config", tmp, "config:validate"], env=glance_env(),
                           capture_output=True, text=True, timeout=30,
                           cwd=os.path.dirname(CONFIG))
        msg = (r.stdout + r.stderr).strip().replace(tmp, "glance.yml")
        return r.returncode == 0, msg
    finally:
        os.unlink(tmp)


def read_config():
    with open(CONFIG) as f:
        text = f.read()
    return text, hashlib.sha256(text.encode()).hexdigest()


def backup():
    os.makedirs(HIST, exist_ok=True)
    name = time.strftime("glance-%Y%m%d-%H%M%S.yml")
    shutil.copy2(CONFIG, os.path.join(HIST, name))
    for old in sorted(os.listdir(HIST))[:-KEEP]:
        os.unlink(os.path.join(HIST, old))
    return name


def write_config(text):
    backup()
    # in place (no rename) so Glance's file watcher hot-reloads it
    with open(CONFIG, "w") as f:
        f.write(text)


def diff(a, b):
    return "".join(difflib.unified_diff(a.splitlines(True), b.splitlines(True),
                                        "current", "new", n=2))


def state():
    text, h = read_config()
    m = load_model(text)
    m["hash"] = h
    return m


def do_save(body):
    with LOCK:
        cur, h = read_config()
        if body.get("base_hash") != h:
            raise Bad("glance.yml changed on disk since you loaded it. Reload the editor.")
        model = body["model"]
        check_snippets(model)
        new = assemble(model)
        try:
            yload(new)
        except Exception as e:
            raise Bad("assembled config is not valid YAML: %s" % e)
        d = diff(cur, new)
        ok, msg = glance_validate(new)
        res = {"valid": ok, "message": msg, "diff": d, "changed": new != cur, "saved": False}
        if ok and res["changed"] and not body.get("dry_run"):
            write_config(new)
            res["saved"] = True
            res["state"] = state()
        return res


def do_restore(body):
    name = os.path.basename(body.get("name", ""))
    path = os.path.join(HIST, name)
    if not name or not os.path.isfile(path):
        raise Bad("no such backup")
    with LOCK:
        new = open(path).read()
        cur, _ = read_config()
        ok, msg = glance_validate(new)
        res = {"valid": ok, "message": msg, "diff": diff(cur, new), "saved": False}
        if ok and not body.get("dry_run"):
            load_model(new)
            write_config(new)
            res["saved"] = True
            res["state"] = state()
        return res


# ---------- auth (Cloudflare Access JWT) ----------

_jwk = None
_seen = {}


def authorized(handler):
    if handler.client_address[0] in OPEN_IPS:
        return True
    if not ACCESS_AUD:
        return False
    tok = handler.headers.get("Cf-Access-Jwt-Assertion", "")
    if not tok:
        return False
    now = time.time()
    if _seen.get(tok, 0) > now:
        return True
    try:
        import jwt
        global _jwk
        if _jwk is None:
            _jwk = jwt.PyJWKClient("https://%s/cdn-cgi/access/certs" % ACCESS_TEAM)
        key = _jwk.get_signing_key_from_jwt(tok).key
        claims = jwt.decode(tok, key, algorithms=["RS256"], audience=ACCESS_AUD,
                            issuer="https://%s" % ACCESS_TEAM)
        if len(_seen) > 200:
            _seen.clear()
        _seen[tok] = min(claims["exp"], now + 300)
        return True
    except Exception as e:
        print("auth rejected:", e, flush=True)
        return False


# ---------- http ----------

STATIC = {"Sortable.min.js": "application/javascript"}


class H(BaseHTTPRequestHandler):
    server_version = "glance-editor"

    def log_message(self, fmt, *args):
        pass

    def send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body)
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def route(self):
        path = self.path.split("?")[0]
        if path == PREFIX:
            self.send_response(302)
            self.send_header("Location", PREFIX + "/")
            self.end_headers()
            return None
        if not path.startswith(PREFIX + "/"):
            self.send(404, {"error": "not found"})
            return None
        if not authorized(self):
            self.send(403, {"error": "forbidden: open this through the dashboard's public address"})
            return None
        return path[len(PREFIX) + 1:]

    def do_GET(self):
        p = self.route()
        if p is None:
            return
        try:
            if p == "":
                self.send(200, open(os.path.join(HERE, "index.html"), "rb").read(),
                          "text/html; charset=utf-8")
            elif p.startswith("static/") and p[7:] in STATIC:
                self.send(200, open(os.path.join(HERE, "static", p[7:]), "rb").read(),
                          STATIC[p[7:]])
            elif p == "api/config":
                self.send(200, state())
            elif p == "api/history":
                names = sorted(os.listdir(HIST), reverse=True) if os.path.isdir(HIST) else []
                self.send(200, [{"name": n, "size": os.path.getsize(os.path.join(HIST, n))}
                                for n in names])
            else:
                self.send(404, {"error": "not found"})
        except Bad as e:
            self.send(400, {"error": str(e)})
        except Exception as e:
            self.send(500, {"error": "%s: %s" % (type(e).__name__, e)})

    def do_POST(self):
        p = self.route()
        if p is None:
            return
        try:
            if "application/json" not in self.headers.get("Content-Type", ""):
                raise Bad("JSON only")
            origin = self.headers.get("Origin")
            if origin and origin.split("://", 1)[-1] != self.headers.get("Host"):
                raise Bad("cross-origin request refused")
            n = int(self.headers.get("Content-Length", "0"))
            if n > 4_000_000:
                raise Bad("too large")
            body = json.loads(self.rfile.read(n) or b"{}")
            if p == "api/normalize":
                self.send(200, normalize_widget(body.get("yaml", "")))
            elif p == "api/save":
                self.send(200, do_save(body))
            elif p == "api/restore":
                self.send(200, do_restore(body))
            else:
                self.send(404, {"error": "not found"})
        except Bad as e:
            self.send(400, {"error": str(e)})
        except Exception as e:
            self.send(500, {"error": "%s: %s" % (type(e).__name__, e)})


if __name__ == "__main__":
    print("glance-editor on :%d editing %s" % (PORT, CONFIG), flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
