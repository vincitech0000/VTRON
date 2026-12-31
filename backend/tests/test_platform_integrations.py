import asyncio
from app.rate_limit import RateLimitMiddleware, _memory_count
from app.object_storage import ObjectStorage


def test_in_memory_rate_limit_counts_per_client_and_window():
    assert _memory_count(("api", "127.0.0.1"), 100) == 1
    assert _memory_count(("api", "127.0.0.1"), 100) == 2
    assert _memory_count(("api", "127.0.0.1"), 101) == 1
    assert _memory_count(("api", "10.0.0.1"), 100) == 1


def test_minio_uri_round_trip_parsing():
    assert ObjectStorage._parse("minio://vytron-artifacts/tenant/report.pdf") == (
        "vytron-artifacts", "tenant/report.pdf"
    )
