"""Per-install settings for the agent (named siteconf because "site" is a Python built-in module).

Everything that is specific to one home (domain, LAN addresses, Home Assistant entity IDs, people, map
location) lives in site.json next to this file. site.json is not in git: copy site.example.json and edit it.
Secrets do not belong here either; they come from the environment (see env/glance-agent.env.example).
"""
import datetime
import json
import os
import ssl
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
_PATH = os.environ.get("GLANCE_SITE", os.path.join(HERE, "site.json"))
with open(_PATH) as _f:
    S = json.load(_f)

DOMAIN = S.get("domain", "")
TZ = ZoneInfo(S.get("timezone", "UTC"))
HOME = tuple(S.get("home", {}).get("latlon", (0.0, 0.0)))
HA = S.get("home_assistant", {})


def get(key, default=None):
    return S.get(key, default)


def public(sub, path=""):
    """https://<sub>.<domain><path>, or "" when the service has no public hostname."""
    return f"https://{sub}.{DOMAIN}{path}" if sub and DOMAIN else ""


def data_file(name):
    """Runtime data written by other jobs (not in git), kept next to the code."""
    return os.path.join(HERE, name)


def today():
    return datetime.datetime.now(TZ).date()


def now():
    return datetime.datetime.now(TZ)


def proxmox_ssl():
    """Verify Proxmox against its own cluster CA (pve-root-ca.pem, copied from /etc/pve on the host).
    The node certificate does not list the LAN address, so the hostname check is off, but only a certificate
    signed by that CA is accepted. Without the CA file it falls back to normal verification."""
    ca = S.get("proxmox_ca", data_file("pve-root-ca.pem"))
    if os.path.exists(ca):
        ctx = ssl.create_default_context(cafile=ca)
        ctx.check_hostname = False
        return ctx
    return ssl.create_default_context()
