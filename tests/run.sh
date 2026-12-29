#!/bin/bash
# Runs the tests inside the given image against a fresh, throwaway HomeBox.
set -euo pipefail
cd "$(dirname "$0")/.."
trap 'docker rm -f hbtest >/dev/null 2>&1; docker network rm hbtest >/dev/null 2>&1' EXIT
docker network create hbtest >/dev/null
docker run -d --name hbtest --network hbtest -p 127.0.0.1:7745:7745 -e HBOX_AUTH_API_KEY_PEPPER="$(openssl rand -hex 32)" -e HBOX_OPTIONS_ALLOW_REGISTRATION=true ghcr.io/sysadminsmedia/homebox:0.27.1 >/dev/null
B=http://127.0.0.1:7745/api/v1 J='content-type: application/json' P="$(openssl rand -hex 12)"
export no_proxy=127.0.0.1
for _ in $(seq 30); do curl -fs $B/status >/dev/null && break; sleep 1; done
curl -fsS $B/users/register -H "$J" -d "{\"name\":\"t\",\"email\":\"t@example.com\",\"password\":\"$P\"}"
T=$(curl -fsS $B/users/login -H "$J" -d "{\"username\":\"t@example.com\",\"password\":\"$P\"}" | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
K=$(curl -fsS $B/users/self/api-keys -H "Authorization: $T" -H "$J" -d '{"name":"test"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
docker run --rm --network hbtest -v "$PWD/tests:/srv/tests:ro" -e HOMEBOX_URL=http://hbtest:7745 -e HOMEBOX_API_KEY="$K" ${TEST_ARGS:-} "$1" \
  sh -c "pip install -q --root-user-action=ignore pytest httpx2 2>/dev/null || pip install -q --root-user-action=ignore pytest; python -m pytest -q -p no:cacheprovider tests"
