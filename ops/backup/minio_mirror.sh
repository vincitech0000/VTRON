#!/usr/bin/env bash
set -Eeuo pipefail
: "${SOURCE_ALIAS:?Configure mc source alias}"
: "${SOURCE_BUCKET:?Set SOURCE_BUCKET}"
: "${DEST_ALIAS:?Configure mc destination alias}"
: "${DEST_BUCKET:?Set DEST_BUCKET}"
mc ls "$SOURCE_ALIAS/$SOURCE_BUCKET" >/dev/null
mc ls "$DEST_ALIAS/$DEST_BUCKET" >/dev/null
mc mirror --overwrite "$SOURCE_ALIAS/$SOURCE_BUCKET" "$DEST_ALIAS/$DEST_BUCKET"
echo "Current-object mirror complete. Historical versions require bucket versioning/replication."
mc du "$SOURCE_ALIAS/$SOURCE_BUCKET"
mc du "$DEST_ALIAS/$DEST_BUCKET"
