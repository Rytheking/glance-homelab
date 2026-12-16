#!/usr/bin/env bash
# Fail if anything staged for commit (or, with --all, anything tracked) contains a secret.
# Two checks: (1) the actual values from this host's env files, (2) common token patterns.
# Installed as .git/hooks/pre-commit by scripts/install.sh.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
if [[ "${1:-}" == "--all" ]]; then files=$(git ls-files); else files=$(git diff --cached --name-only --diff-filter=ACMR); fi
files=$(grep -v "^scripts/secret-scan.sh$" <<< "$files" || true)
[[ -z "$files" ]] && exit 0
bad=0
values=$(cat /etc/glance-agent.env /etc/glance/*.env 2>/dev/null | grep -E '^[A-Z_]+=' | cut -d= -f2- | tr -d '"' | awk 'length($0)>=12' || true)
while IFS= read -r f; do
  [[ -f "$f" ]] || continue
  while IFS= read -r v; do
    [[ -z "$v" ]] && continue
    if grep -qF -- "$v" "$f"; then echo "secret-scan: $f contains the value of a variable from an env file" >&2; bad=1; fi
  done <<< "$values"
  if grep -nE '(PVEAPIToken=[^<]|eyJ[A-Za-z0-9_-]{20,}\.|ghp_[A-Za-z0-9]{20,}|xox[bp]-|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY)' "$f" >/dev/null; then
    echo "secret-scan: $f matches a token pattern:" >&2
    grep -nE '(PVEAPIToken=[^<]|eyJ[A-Za-z0-9_-]{20,}\.|ghp_[A-Za-z0-9]{20,}|xox[bp]-|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY)' "$f" | cut -c1-60 >&2
    bad=1
  fi
  if grep -nEi '^\s*(token|password|api-key|secret)\s*:\s*[^$ <]' "$f" >/dev/null; then
    echo "secret-scan: $f has a literal token/password in YAML (use \${VAR}):" >&2
    grep -nEi '^\s*(token|password|api-key|secret)\s*:\s*[^$ <]' "$f" | cut -d: -f1-2 >&2
    bad=1
  fi
done <<< "$files"
exit $bad
