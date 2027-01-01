#!/usr/bin/env bash
set -Eeuo pipefail

: "${SOURCE_ALIAS:?Set SOURCE_ALIAS}"
: "${SOURCE_BUCKET:?Set SOURCE_BUCKET}"
: "${DEST_ALIAS:?Set DEST_ALIAS}"
: "${DEST_BUCKET:?Set DEST_BUCKET}"
: "${VERIFY_OBJECT:?Set VERIFY_OBJECT to an exact object key present in both buckets}"
command -v mc >/dev/null
command -v sha256sum >/dev/null

SOURCE="${SOURCE_ALIAS%/}/${SOURCE_BUCKET%/}/${VERIFY_OBJECT#/}"
DEST="${DEST_ALIAS%/}/${DEST_BUCKET%/}/${VERIFY_OBJECT#/}"
[[ "$SOURCE" != "$DEST" ]] || { echo "Source and destination object are identical" >&2; exit 1; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mc cp "$SOURCE" "$TMP/source-object"
mc cp "$DEST" "$TMP/destination-object"
SOURCE_SHA="$(sha256sum "$TMP/source-object" | awk '{print $1}')"
DEST_SHA="$(sha256sum "$TMP/destination-object" | awk '{print $1}')"
[[ "$SOURCE_SHA" == "$DEST_SHA" ]] || {
  echo "Object content mismatch for $VERIFY_OBJECT" >&2
  echo "source_sha256=$SOURCE_SHA destination_sha256=$DEST_SHA" >&2
  exit 1
}
printf 'status=verified\nobject=%s\nsha256=%s\nbytes=%s\n' \
  "$VERIFY_OBJECT" "$SOURCE_SHA" "$(stat -c '%s' "$TMP/source-object")"
