#!/usr/bin/env bash
# Validate both configs with the installed Glance binary, then restart the services.
# Glance hot-reloads glance.yml and work.yml on its own; run this after changing agent code,
# unit files or env files. Usage: scripts/deploy.sh [--no-restart]
set -euo pipefail
cd /opt/glance
set -a; . /etc/glance/glance.env; set +a
for cfg in glance.yml work.yml; do
  ./glance --config "$cfg" config:validate
  echo "ok: $cfg"
done
/opt/glance/agent/venv/bin/python -m py_compile agent/*.py editor/server.py
echo "ok: python"
[[ "${1:-}" == "--no-restart" ]] && exit 0
install -m 644 systemd/*.service /etc/systemd/system/
systemctl daemon-reload
systemctl restart glance-agent glance glance-work glance-editor
sleep 3
for u in glance-agent glance glance-work glance-editor; do printf '%-14s %s\n' "$u" "$(systemctl is-active $u)"; done
for p in focus home media homelab discovery money; do
  printf '%-10s %s\n' "$p" "$(curl -s -o /dev/null -w '%{http_code}' localhost:8080/api/pages/$p/content/)"
done
