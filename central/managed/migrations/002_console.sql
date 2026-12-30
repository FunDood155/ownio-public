-- Executed under the migration transaction and exclusive Central lock.
SET LOCAL search_path = ownio, pg_catalog;
ALTER TABLE credentials
    ADD COLUMN last_inference_at timestamptz,
    ADD CONSTRAINT credential_owner UNIQUE(account,id);
ALTER TABLE requests
    ADD COLUMN source text NOT NULL DEFAULT 'api',
    ADD COLUMN finish_reason text CHECK (finish_reason IN ('stop','length')),
    ALTER COLUMN key_id DROP NOT NULL,
    ADD CONSTRAINT source_key CHECK (
        (source='api' AND key_id IS NOT NULL) OR
        (source='playground' AND key_id IS NULL)),
    ADD CONSTRAINT request_owner FOREIGN KEY(account,key_id) REFERENCES credentials(account,id);
-- quota_window already supports the account and admission range scan.
INSERT INTO migrations(version) VALUES(2);
