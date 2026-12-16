# Glance homelab dashboard

My [Glance](https://github.com/glanceapp/glance) setup: seven pages (Focus, Home, Media, Homelab,
Discovery, Money, plus a separate Work dashboard). It also includes a small Python **agent** that turns
Home Assistant, Proxmox, Jellyfin/*arr, Todoist, Mealie and other APIs into simple JSON for
`custom-api` widgets, and a drag-and-drop **layout editor** for `glance.yml`.

Nothing in this repo is secret or specific to my home. Those values live outside git:

| What | Where | Template |
|---|---|---|
| Domain, city, work links used in the YAML (`${DOMAIN}` …) | `/etc/glance/glance.env` | `env/glance.env.example` |
| API tokens and endpoints for the agent | `/etc/glance-agent.env` | `env/glance-agent.env.example` |
| LAN addresses, service list, HA entity IDs, people, map location | `agent/site.json` | `agent/site.example.json` |
| Work bookmarks | `private/work-bookmarks.yml` | `examples/work-bookmarks.yml` |
| Countdown dates | `agent/countdowns.json` | `agent/countdowns.example.json` |

## Layout

```
glance.yml, work.yml   Glance configs (main on :8080, work on :8082); assets/user.css is shared
agent/                 glance-agent on :5008 (api.py is the entry point; one module per data source)
editor/                layout editor on :5009, served at <dashboard>/_edit/
systemd/               unit files       scripts/   install, deploy, secret scan, firewall rules
```

## How it runs

- Glance reads `glance.yml` and reloads it on change. Widgets call the agent at `http://localhost:5008/<feed>`.
- The agent answers data requests from localhost only. The reverse proxy forwards two POST actions to it
  (`/_agent/todoist/<id>/close`, `/_agent/seerr/<id>/approve|decline`); each needs the proxy's IP, a known
  Origin and a valid Cloudflare Access JWT whose email is on the allow list.
- The agent caches each feed and refreshes it in the background. A cached result from before local midnight
  is never served, so labels like "Today" and "Tonight" stay correct. When a source fails, the widget says
  "unavailable" and does not show zeros or "All clear".
- Proxmox is checked against its own cluster CA (`agent/pve-root-ca.pem`, copied from `/etc/pve`). All
  other HTTPS calls use normal certificate checks.
- `scripts/glance.nft` drops traffic to the dashboard ports from anything except the proxy and the host.

## Setup

```sh
git clone <this repo> /opt/glance && cd /opt/glance
curl -L https://github.com/glanceapp/glance/releases/latest/download/glance-linux-amd64.tar.gz | tar xz
scripts/install.sh            # creates env files, site.json, venv and the pre-commit secret scan
$EDITOR /etc/glance/glance.env /etc/glance-agent.env agent/site.json
scripts/deploy.sh             # validates both configs, installs units, restarts, checks every page
```

Most widgets need their own service (Home Assistant, Jellyfin, …). Leave a variable empty and that widget
shows "unavailable"; or delete the widget from `glance.yml`.

## Before you commit

`scripts/secret-scan.sh` runs as the pre-commit hook. It refuses a commit when a staged file contains any
value from this host's env files, a common token pattern, or a literal `token:`/`password:` in YAML.
Run `scripts/secret-scan.sh --all` to check every tracked file.
