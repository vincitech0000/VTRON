#!/usr/bin/env bash
set -Eeuo pipefail
: "${BACKUP_ROOT:?Set BACKUP_ROOT}"
: "${MINIO_ALIAS:?Set MINIO_ALIAS after configuring mc credentials}"
: "${BACKUP_BUCKET:?Set BACKUP_BUCKET, e.g. vytron-backups/cassandra}"
: "${KEYSPACE:=vytron}"
: "${CASSANDRA_DATA_DIR:=/var/lib/cassandra/data}"
HOST="$(hostname -f 2>/dev/null || hostname)"
UTC="$(date -u +%Y%m%dT%H%M%SZ)"
TAG="vytron_${KEYSPACE}_${UTC}_${HOST//[^A-Za-z0-9_.-]/_}"
WORK="${BACKUP_ROOT%/}/${TAG}"
mkdir -p "$WORK"
nodetool flush "$KEYSPACE"
nodetool snapshot -t "$TAG" "$KEYSPACE"
LIST="$WORK/sstable-files.list0"
find "$CASSANDRA_DATA_DIR" -type f -path "*/snapshots/$TAG/*" -print0 > "$LIST"
COUNT="$(tr -cd '\0' < "$LIST" | wc -c | tr -d ' ')"
if [[ "$COUNT" -eq 0 ]]; then echo "No snapshot SSTables found" >&2; exit 1; fi
ARCHIVE="$WORK/$TAG.tar.gz"
tar -czf "$ARCHIVE" --null --files-from="$LIST"
(
  cd "$WORK"
  sha256sum "$TAG.tar.gz" > "$TAG.tar.gz.sha256"
  {
    echo "snapshot_tag=$TAG"
    echo "created_utc=$UTC"
    echo "host=$HOST"
    echo "keyspace=$KEYSPACE"
    echo "sstable_file_count=$COUNT"
    echo "archive_bytes=$(stat -c '%s' "$ARCHIVE")"
    nodetool version 2>/dev/null | head -n 1 || true
  } > "$TAG.manifest"
)
mc cp "$ARCHIVE" "$MINIO_ALIAS/$BACKUP_BUCKET/$HOST/$TAG.tar.gz"
mc cp "$ARCHIVE.sha256" "$MINIO_ALIAS/$BACKUP_BUCKET/$HOST/$TAG.tar.gz.sha256"
mc cp "$TAG.manifest" "$MINIO_ALIAS/$BACKUP_BUCKET/$HOST/$TAG.manifest"
echo "Snapshot archived: $MINIO_ALIAS/$BACKUP_BUCKET/$HOST/$TAG"
echo "Local snapshot retained. Delete only after an independent restore verification."
