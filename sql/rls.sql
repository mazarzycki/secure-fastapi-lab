-- Run as the table owner (app_owner), e.g. in a migration.
CREATE TABLE invoice (
    id           bigserial PRIMARY KEY,
    tenant_id    int  NOT NULL,
    customer     text NOT NULL,
    amount_cents int  NOT NULL
);
CREATE INDEX ON invoice (tenant_id);

-- The application role can use the table but does not own it
GRANT SELECT, INSERT, UPDATE, DELETE ON invoice TO app_rw;
GRANT USAGE, SELECT ON SEQUENCE invoice_id_seq TO app_rw;

ALTER TABLE invoice ENABLE ROW LEVEL SECURITY;
ALTER TABLE invoice FORCE ROW LEVEL SECURITY;      -- applies to the owner too

-- current_setting(..., true) returns NULL instead of failing when the setting is missing;
-- NULLIF turns the empty string left behind by an ended transaction into NULL as well.
-- NULL never equals anything, so "no tenant set" means "no rows": fail closed.
CREATE POLICY tenant_isolation ON invoice
    USING      (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::int)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::int);
