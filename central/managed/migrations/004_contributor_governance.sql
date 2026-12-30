-- Ownio V3 contributor governance privilege correction (schema migration 004).
-- Execute offline as the migration owner in ONE transaction with stop-on-error.
-- Migration 003 and its SECURITY DEFINER governance contract remain unchanged.
SET LOCAL search_path = ownio, pg_catalog;
DO $$ BEGIN
 IF NOT pg_try_advisory_xact_lock(60500431) THEN RAISE EXCEPTION 'Central leadership held'; END IF;
 IF NOT pg_try_advisory_xact_lock(60500432) THEN RAISE EXCEPTION 'V3 transaction in progress'; END IF;
 IF (SELECT array_agg(version ORDER BY version) FROM ownio.migrations) IS DISTINCT FROM ARRAY[1,2,3] THEN
  RAISE EXCEPTION 'Expected exact V3';
 END IF;
END $$;
GRANT SELECT (is_contributor) ON ownio.accounts TO ownio_v3_auth;
INSERT INTO ownio.migrations(version) VALUES(4);
