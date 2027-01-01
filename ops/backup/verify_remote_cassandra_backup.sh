#!/usr/bin/env bash
set -Eeuo pipefail

: "${MINIO_ALIAS:?Set MINIO_ALIAS to the configured mc alias}"
: "${BACKUP_BUCKET:?Set BACKUP_BUCKET, e.g. vytron-backups/cassandra}"
: "${BACKUP_HOST:?Set BACKUP_HOST to the exact host directory used by cassandra_snapshot.sh}"
: "${BACKUP_TAG:?Set BACKUP_TAG to the exact snapshot tag}"
command -v mc >/dev/null
command -v sha256sum >/dev/null
command -v tar >/dev/null

REMOTE="${MINIO_ALIAS%/}/${BACKUP_BUCKET%/}/${BACKUP_HOST}/${BACKUP_TAG}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
ARCHIVE="$TMP/$BACKUP_TAG.tar.gz"
CHECKSUM="$ARCHIVE.sha256"
MANIFEST="$TMP/$BACKUP_TAG.manifest"

mc cp "$REMOTE.tar.gz" "$ARCHIVE"
mc cp "$REMOTE.tar.gz.sha256" "$CHECKSUM"
mc cp "$REMOTE.manifest" "$MANIFEST"
[[ -s "$MANIFEST" ]] || { echo "Remote manifest is missing or empty" >&2; exit 1; }
grep -Fqx "snapshot_tag=$BACKUP_TAG" "$MANIFEST" || { echo "Manifest snapshot tag mismatch" >&2; exit 1; }
grep -Eq '^sstable_file_count=[1-9][0-9]*$' "$MANIFEST" || { echo "Manifest has no valid SSTable count" >&2; exit 1; }

BACKUP_ARCHIVE="$ARCHIVE" bash "$(dirname "$0")/verify_snapshot.sh"
ARCHIVE_SHA="$(sha256sum "$ARCHIVE" | awk '{print $1}')"
ARCHIVE_BYTES="$(stat -c '%s' "$ARCHIVE")"
MANIFEST_SHA="$(sha256sum "$MANIFEST" | awk '{print $1}')"
CHECKED_UTC="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
printf 'status=verified\nchecked_utc=%s\nremote=%s\narchive_sha256=%s\narchive_bytes=%s\nmanifest_sha256=%s\n' \
  "$CHECKED_UTC" "$REMOTE" "$ARCHIVE_SHA" "$ARCHIVE_BYTES" "$MANIFEST_SHA"
