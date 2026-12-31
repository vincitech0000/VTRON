-- PRODUCTION ONLY. Check the actual DC name using nodetool status first.
-- Replace datacenter1 below with the exact Cassandra DC name from nodetool status.
-- This safely upgrades an existing dev SimpleStrategy keyspace after a full backup.
CREATE KEYSPACE IF NOT EXISTS vytron
WITH replication = {'class': 'NetworkTopologyStrategy', 'datacenter1': 3};

ALTER KEYSPACE vytron
WITH replication = {'class': 'NetworkTopologyStrategy', 'datacenter1': 3};
