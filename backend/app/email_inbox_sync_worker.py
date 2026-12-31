"""Single-replica poller that mirrors Stalwart email into VYTRON Team Inbox."""
import logging
import os
import time

from app.cassandra_connection import create_cassandra_cluster

from app.email_inbox_sync import sync_registered_mailboxes_once

log = logging.getLogger("vytron.email_inbox_sync_worker")


def connect():
    cluster = create_cassandra_cluster()
    session = cluster.connect(os.getenv("CASSANDRA_KEYSPACE", "vytron"))
    return cluster, session


def main():
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    poll_seconds = max(10, min(int(os.getenv("VYTRON_MAIL_SYNC_POLL_SECONDS", "30")), 300))
    cluster, session = connect()
    log.info("Stalwart shared Inbox sync worker started (poll=%ss)", poll_seconds)
    try:
        while True:
            started = time.monotonic()
            try:
                result = sync_registered_mailboxes_once(session)
                if result["processed_messages"] or result["errors"]:
                    log.info(
                        "Mail sync cycle: mailboxes=%s imported=%s errors=%s",
                        result["mailboxes"], result["processed_messages"], result["errors"],
                    )
            except Exception:
                log.exception("Mail sync cycle failed")
            elapsed = time.monotonic() - started
            time.sleep(max(1, poll_seconds - elapsed))
    finally:
        cluster.shutdown()


if __name__ == "__main__":
    main()
