from datetime import date, datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from app.analytics_rollup_worker import METRICS, process_dirty_rollup, process_shard_once
from app.telemetry import record_analytics_event


class RollupSession:
    def __init__(self, applied=True):
        self.applied = applied
        self.calls = []
        self.dirty_row = None

    def execute(self, query, params):
        self.calls.append((query, params))
        if "SELECT tenant_id,metric_day,dirty_token FROM analytics_rollup_dirty_by_shard" in query:
            if self.dirty_row is None:
                return []
            row, self.dirty_row = self.dirty_row, None
            return [row]
        if "SELECT COUNT(*) AS total FROM analytics_events_by_tenant_day" in query:
            return SimpleNamespace(one=lambda: SimpleNamespace(total=2))
        if "DELETE FROM analytics_rollup_dirty_by_shard" in query:
            return SimpleNamespace(one=lambda: SimpleNamespace(applied=self.applied))
        return None


def test_daily_rollup_counts_authoritative_metric_partitions_and_cas_clears_dirty_marker():
    session = RollupSession(applied=True)
    tenant_id, dirty_token = uuid4(), uuid4()
    metric_day = date(2026, 12, 31)
    result = process_dirty_rollup(session, 3, tenant_id, metric_day, dirty_token)
    assert result["event_count"] == len(METRICS) * 2
    assert result["metrics"] == {metric: 2 for metric in METRICS}
    assert result["cleared"] is True
    rollup = next(call for call in session.calls if "INSERT INTO analytics_daily_rollups_by_tenant_day" in call[0])
    assert rollup[1][0:2] == (tenant_id, metric_day)
    cleanup = next(call for call in session.calls if "DELETE FROM analytics_rollup_dirty_by_shard" in call[0])
    assert "IF dirty_token=%s" in cleanup[0]
    assert cleanup[1] == (3, tenant_id, metric_day, dirty_token)


def test_daily_rollup_does_not_clear_marker_changed_during_aggregation():
    session = RollupSession(applied=False)
    result = process_dirty_rollup(session, 5, uuid4(), date(2026, 12, 31), uuid4())
    assert result["cleared"] is False


def test_shard_worker_processes_and_clears_dirty_entries():
    session = RollupSession(applied=True)
    tenant_id, dirty_token = uuid4(), uuid4()
    session.dirty_row = SimpleNamespace(
        tenant_id=tenant_id,
        metric_day=date(2026, 12, 31),
        dirty_token=dirty_token,
    )
    result = process_shard_once(session, 2, now=datetime.now(timezone.utc), page_limit=10)
    assert result == {"shard": 2, "processed": 1, "cleared": 1, "errors": 0}


def test_analytics_event_marks_tenant_day_dirty_after_ledger_insert():
    session = RollupSession()
    tenant_id, resource_id = uuid4(), uuid4()
    occurred_at = datetime(2026, 12, 31, 22, 0, tzinfo=timezone.utc)
    event_id = record_analytics_event(
        session, tenant_id, "contacts_created", "created", "contact", resource_id, occurred_at
    )
    assert event_id is not None
    ledger = next(call for call in session.calls if "INSERT INTO analytics_events_by_tenant_day" in call[0])
    marker = next(call for call in session.calls if "INSERT INTO analytics_rollup_dirty_by_shard" in call[0])
    assert ledger[1][0:3] == (tenant_id, date(2026, 12, 31), "contacts_created")
    assert marker[1][0:3] == (tenant_id.int % 16, tenant_id, date(2026, 12, 31))
