-- Add the reviewed subject field required for Email template approvals.
-- Apply after the original templates_by_tenant table is present.
ALTER TABLE vytron.templates_by_tenant ADD subject text;
