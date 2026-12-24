#!/bin/bash
# Fetch a few GoodLinks articles via the local API and save them to samples/
# for offline testing (tests/run.py builds them).
#
# Picks links tagged "kindle-test" if any exist, otherwise the 3 most recently
# saved links. Read-only: nothing in GoodLinks is modified.
#
# Token is read from 1Password at runtime (Touch ID prompt) and is never
# printed, written to disk, or passed as a command-line argument.
#
# Usage: ./fetch_samples.sh
# Overrides: GOODLINKS_TOKEN_REF, GOODLINKS_API, SAMPLE_TAG, SAMPLE_LIMIT

set -euo pipefail

TOKEN_REF="${GOODLINKS_TOKEN_REF:-op://Dev/GoodLinks API/credential}"
API="${GOODLINKS_API:-http://localhost:9428/api/v1}"
TAG="${SAMPLE_TAG:-kindle-test}"
LIMIT="${SAMPLE_LIMIT:-3}"
OUT="$(cd "$(dirname "$0")" && pwd)/samples"

TOKEN="$(op read "$TOKEN_REF")"

# GET $1 (path + query) from the API. The auth header goes in via stdin
# (printf is a shell builtin), so the token never appears in the process list.
api_get() {
  printf 'Authorization: Bearer %s\n' "$TOKEN" |
    curl -sS --fail-with-body -m 60 -H @- "$API$1"
}

mkdir -p "$OUT"

links="$(api_get "/links?tag=$TAG&limit=20")"
if [ "$(jq '.data | length' <<<"$links")" -eq 0 ]; then
  echo "No links tagged '$TAG'; using the $LIMIT most recently saved."
  links="$(api_get "/links?limit=$LIMIT&sort=newestSaved")"
else
  echo "Using links tagged '$TAG'."
fi
jq '.data' <<<"$links" >"$OUT/links.json"

jq -r '.data[] | [.id, .title] | @tsv' <<<"$links" |
  while IFS=$'\t' read -r id title; do
    dir="$OUT/$(tr -c 'A-Za-z0-9_-' '_' <<<"$id" | sed 's/_*$//')"
    mkdir -p "$dir"
    jq --arg id "$id" '.data[] | select(.id == $id)' <<<"$links" >"$dir/meta.json"
    # Write to a temp file first so an API error body never lands in content.html.
    if api_get "/links/$id/content?format=html" >"$dir/content.html.tmp"; then
      mv "$dir/content.html.tmp" "$dir/content.html"
    else
      rm -f "$dir/content.html.tmp"
      echo "  ! content failed for: $title" >&2
    fi
    echo "  saved: $title -> ${dir#"$OUT"/}"
  done

cat <<EOF

Done. Samples are in: $OUT
Check them offline with: ./export.py --samples samples/ (or tests/run.py)
EOF
