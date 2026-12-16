#!/usr/bin/env bash
# One-time setup on a fresh host (Debian 12+). Run as root from a clone at /opt/glance.
set -euo pipefail
cd /opt/glance
[[ -x glance ]] || { echo "Download the Glance binary to /opt/glance/glance first (github.com/glanceapp/glance/releases)"; exit 1; }
install -d -m 700 /etc/glance
for f in glance editor; do [[ -f /etc/glance/$f.env ]] || install -m 600 env/$f.env.example /etc/glance/$f.env; done
[[ -f /etc/glance-agent.env ]] || install -m 600 env/glance-agent.env.example /etc/glance-agent.env
[[ -f agent/site.json ]] || cp agent/site.example.json agent/site.json
[[ -d private ]] || { mkdir private; cp examples/work-bookmarks.yml private/; }
[[ -f agent/countdowns.json ]] || echo '[]' > agent/countdowns.json
[[ -d agent/venv ]] || { python3 -m venv --system-site-packages agent/venv; agent/venv/bin/pip install -r agent/requirements.txt; }
install -m 755 scripts/secret-scan.sh .git/hooks/pre-commit
echo "Now edit /etc/glance/*.env, /etc/glance-agent.env and agent/site.json, then run scripts/deploy.sh"
