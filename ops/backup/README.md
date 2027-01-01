# Backup verification and restore evidence

These helpers verify uploaded Cassandra snapshot archives and capture the outcome of isolated restore drills. They do not create a backup, configure object-lock/versioning, or perform a restore.

## Verify a Cassandra archive from MinIO

After `cassandra_snapshot.sh` completes, verify the exact uploaded archive by downloading it to a temporary directory, checking the SHA-256 file, testing the gzip/tar archive, and validating its manifest:

```bash
MINIO_ALIAS=backup \
BACKUP_BUCKET=vytron-backups/cassandra \
BACKUP_HOST=cassandra-01.example.internal \
BACKUP_TAG=vytron_vytron_20270101T010000Z_cassandra-01 \
bash ops/backup/verify_remote_cassandra_backup.sh
```

Use the exact host directory and snapshot tag emitted by the backup job. The verifier prints a machine-readable evidence summary with the remote prefix, archive digest, byte size and manifest digest. It removes its temporary download on exit. A successful result proves that the remote object can be downloaded and that its checksum and archive structure validate; it does not prove that Cassandra can load the SSTables or that the backup covers a cluster-wide consistent point in time.

## Verify MinIO mirror content

After `minio_mirror.sh` completes, select a critical object key that should exist in both buckets (for example, a Cassandra archive or manifest) and compare the downloaded bytes:

```bash
SOURCE_ALIAS=primary SOURCE_BUCKET=vytron-data \\
DEST_ALIAS=offsite DEST_BUCKET=vytron-data \\
VERIFY_OBJECT=reports/daily/report-2027-01-01.csv \\
bash ops/backup/verify_minio_object.sh
```

The verifier downloads the exact object from both locations to a temporary directory, compares SHA-256 digests, reports the digest and byte count, and removes the temporary files. Run it for representative objects from each critical prefix and retain its output with the backup evidence. This is a per-object check, not a complete bucket inventory or a substitute for versioned replication.

## MinIO mirror boundaries

`minio_mirror.sh` copies current objects between configured aliases/buckets and reports aggregate sizes. It is not a version-history backup, does not prove application-level restorability, and must not be used as a substitute for MinIO bucket versioning plus independently administered replication or backup. Configure server-side encryption, versioning, replication health monitoring, retention and deletion protection on the actual MinIO deployment. Verify a sample object by retrieving it from the destination and comparing a trusted checksum; do not infer content integrity from equal bucket sizes.

## Record a restore drill

Only record a completed drill after restoring into an isolated Cassandra/MinIO/Kafka test environment and completing the application-level checks in `docs/PRODUCTION_RUNBOOK.md`. Record both passing and failed attempts:

```bash
RESTORE_EVIDENCE_FILE=/secure/audit/vytron-restore-drills.tsv \
RESTORE_DRILL_ID=DR-2027-Q1-001 \
BACKUP_TAG=vytron_vytron_20270101T010000Z_cassandra-01 \
TARGET_ENVIRONMENT=isolated \
RESTORE_RESULT=passed \
RPO_SECONDS=3600 \
RTO_SECONDS=5400 \
VERIFIED_BY=platform-ops \
EVIDENCE_REF=change-ticket-1234 \
bash ops/backup/record_restore_evidence.sh
```

The recorder rejects non-isolated targets, invalid result values and non-numeric RPO/RTO values. It appends a tab-separated, timestamped record under a restrictive umask and prints the resulting file SHA-256. Keep the evidence file in protected audit storage and externally timestamp/sign it according to the organization's audit policy. Do not put credentials, private keys, customer message content, mailbox addresses or other personal data in the record. `VERIFIED_BY` should be a team/operator identifier and `EVIDENCE_REF` should point to a protected ticket or evidence bundle, not contain the evidence itself.

The recorder is an audit aid, not an attestation service: the operator is responsible for the accuracy of the result and measurements. A passing record alone does not satisfy production acceptance unless the linked evidence includes backup identifiers, restore logs, tenant-isolation checks, application smoke tests, missing-object/row-mismatch results, and measured RPO/RTO.
