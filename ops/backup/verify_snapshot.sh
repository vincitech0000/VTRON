#!/usr/bin/env bash
set -Eeuo pipefail
: "${BACKUP_ARCHIVE:?Set BACKUP_ARCHIVE to the downloaded archive path}"
CHECKSUM_FILE="${BACKUP_ARCHIVE}.sha256"
[[ -s "$BACKUP_ARCHIVE" && -s "$CHECKSUM_FILE" ]] || { echo "Archive/checksum missing" >&2; exit 1; }
(cd "$(dirname "$BACKUP_ARCHIVE")" && sha256sum --check "$(basename "$CHECKSUM_FILE")")
LIST="$(mktemp)"
trap 'rm -f "$LIST"' EXIT
tar -tzf "$BACKUP_ARCHIVE" > "$LIST"
[[ -s "$LIST" ]] || { echo "Archive is empty" >&2; exit 1; }
echo "Archive verified; file entries: $(wc -l < "$LIST" | tr -d ' ')"
