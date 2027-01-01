#!/usr/bin/env bash
set -Eeuo pipefail

: "${RESTORE_EVIDENCE_FILE:?Set RESTORE_EVIDENCE_FILE to a protected evidence TSV path}"
: "${RESTORE_DRILL_ID:?Set a unique RESTORE_DRILL_ID}"
: "${BACKUP_TAG:?Set BACKUP_TAG}"
: "${TARGET_ENVIRONMENT:?Set TARGET_ENVIRONMENT; must be isolated}"
: "${RESTORE_RESULT:?Set RESTORE_RESULT to passed or failed}"
: "${RPO_SECONDS:?Set measured RPO_SECONDS}"
: "${RTO_SECONDS:?Set measured RTO_SECONDS}"
: "${VERIFIED_BY:?Set VERIFIED_BY to an operator/team identifier}"
: "${EVIDENCE_REF:?Set EVIDENCE_REF to a ticket or protected evidence location}"

[[ "$TARGET_ENVIRONMENT" == "isolated" ]] || { echo "Restore evidence may only be recorded for an isolated restore target" >&2; exit 1; }
[[ "$RESTORE_RESULT" == "passed" || "$RESTORE_RESULT" == "failed" ]] || { echo "RESTORE_RESULT must be passed or failed" >&2; exit 1; }
[[ "$RPO_SECONDS" =~ ^[0-9]+$ && "$RTO_SECONDS" =~ ^[0-9]+$ ]] || { echo "RPO_SECONDS and RTO_SECONDS must be non-negative integers" >&2; exit 1; }

for value in "$RESTORE_DRILL_ID" "$BACKUP_TAG" "$VERIFIED_BY" "$EVIDENCE_REF"; do
  [[ "$value" != *$'\t'* && "$value" != *$'\n'* && "$value" != *$'\r'* ]] || {
    echo "Evidence fields must not contain tabs or newlines" >&2
    exit 1
  }
done

mkdir -p "$(dirname "$RESTORE_EVIDENCE_FILE")"
umask 077
touch "$RESTORE_EVIDENCE_FILE"
exec 9>"$RESTORE_EVIDENCE_FILE.lock"
flock 9
if [[ -s "$RESTORE_EVIDENCE_FILE" ]] && awk -F "\t" -v id="$RESTORE_DRILL_ID" 'NR > 1 && $2 == id { found=1 } END { exit !found }' "$RESTORE_EVIDENCE_FILE"; then
  echo "RESTORE_DRILL_ID already exists in the evidence file" >&2
  exit 1
fi
if [[ ! -s "$RESTORE_EVIDENCE_FILE" ]]; then
  printf 'recorded_utc\tdrill_id\tbackup_tag\ttarget_environment\tresult\trpo_seconds\trto_seconds\tverified_by\tevidence_ref\n' > "$RESTORE_EVIDENCE_FILE"
fi
printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
  "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$RESTORE_DRILL_ID" "$BACKUP_TAG" \
  "$TARGET_ENVIRONMENT" "$RESTORE_RESULT" "$RPO_SECONDS" "$RTO_SECONDS" \
  "$VERIFIED_BY" "$EVIDENCE_REF" >> "$RESTORE_EVIDENCE_FILE"
sha256sum "$RESTORE_EVIDENCE_FILE"
echo "Restore evidence appended to $RESTORE_EVIDENCE_FILE (file permissions: $(stat -c '%a' "$RESTORE_EVIDENCE_FILE"))"
