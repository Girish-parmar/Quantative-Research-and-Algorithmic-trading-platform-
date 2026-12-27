#!/bin/sh
# Writes the description of the API and the types made from it. Never edit those two files by hand.
# Nothing is started or connected: the two values below only fill required settings.
set -e
front=$(cd "$(dirname "$0")/../.." && pwd)
here=$front/src/api/generated
cd "$front/../backend"
QUANTDESK__DATABASE__PASSWORD=unused QUANTDESK__SECURITY__MASTER_KEY=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA= \
  uv run --quiet python -m quantdesk.apps.api describe > "$here/new.json"
mv "$here/new.json" "$here/openapi.json"
cd "$front"
npx openapi-typescript "$here/openapi.json" --output "$here/schema.d.ts"
