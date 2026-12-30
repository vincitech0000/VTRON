-- Alert SLA management reports, configurable sections and scheduled report configuration.
-- Apply after database/analytics_alert_reporting.cql.

ALTER TABLE vytron.analytics_report_schedules_by_tenant ADD report_config_json text;
