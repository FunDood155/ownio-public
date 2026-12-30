-- Offline only, in one transaction as the migration owner, with stop-on-error.
SET LOCAL search_path = pg_catalog, ownio, pg_temp;
DO $$ BEGIN
 IF NOT pg_try_advisory_xact_lock(60500431) THEN RAISE EXCEPTION 'Central leadership held'; END IF;
 IF NOT pg_try_advisory_xact_lock(60500432) THEN RAISE EXCEPTION 'V3 transaction in progress'; END IF;
 IF (SELECT array_agg(version ORDER BY version) FROM ownio.migrations) IS DISTINCT FROM ARRAY[1,2,3,4,5] THEN
  RAISE EXCEPTION 'Expected exact schema history through 005';
 END IF;
 IF NOT EXISTS(SELECT FROM pg_proc WHERE oid=to_regprocedure('ownio.v3_manage_cancel(text,uuid)')
  AND proowner='ownio_v3_writer'::regrole AND prosecdef)
  OR has_schema_privilege('ownio_v3_writer','ownio','CREATE') THEN
  RAISE EXCEPTION 'Unexpected management cancellation authority';
 END IF;
END $$;

-- Replace in place as the migration owner: PostgreSQL retains function
-- ownership and ACL. Do not grant CREATE, change roles, or relax constraints.
CREATE OR REPLACE FUNCTION ownio.v3_manage_cancel(v text,r uuid) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); j management_operations; ts timestamptz;
BEGIN SELECT * INTO j FROM management_operations WHERE id=r FOR UPDATE;
 PERFORM require_ok(j.requester=a.id AND j.ended_at IS NULL AND j.cancellation_requested_at IS NULL);
 ts:=clock_timestamp();
 UPDATE management_operations SET cancellation_requested_at=ts,
 state=CASE WHEN j.dispatched_at IS NULL THEN 'cancelled' ELSE state END,
 ended_at=CASE WHEN j.dispatched_at IS NULL THEN ts END,
 failure_code=CASE WHEN j.dispatched_at IS NULL THEN 'cancelled' END WHERE id=r;
 PERFORM v3_event(a.id,'runtime.cancel','operation',r,a.id,'private');
END $$;

INSERT INTO ownio.migrations(version) VALUES(6);
