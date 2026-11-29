#!/bin/sh
set -eu
cd "$(git rev-parse --show-toplevel)"
scanner="${GITLEAKS_BIN:-gitleaks}"
if ! command -v "$scanner" >/dev/null 2>&1; then
  if [ -x ../gitleaks/gitleaks.exe ]; then
    scanner=../gitleaks/gitleaks.exe
  else
    echo 'Install Gitleaks or set GITLEAKS_BIN before publishing this fork.' >&2
    exit 1
  fi
fi
"$scanner" dir . --redact --no-banner
"$scanner" git . --log-opts='c3756a90..HEAD' --redact --no-banner
