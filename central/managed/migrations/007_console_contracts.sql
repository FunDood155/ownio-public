-- Offline only, one transaction as migration owner, with stop-on-error.
SET LOCAL search_path = pg_catalog, ownio, pg_temp;
DO $$ BEGIN
 IF NOT pg_try_advisory_xact_lock(60500431) THEN RAISE EXCEPTION 'Central leadership held'; END IF;
 IF NOT pg_try_advisory_xact_lock(60500432) THEN RAISE EXCEPTION 'V3 transaction in progress'; END IF;
 IF (SELECT array_agg(version ORDER BY version) FROM ownio.migrations) IS DISTINCT FROM ARRAY[1,2,3,4,5,6] THEN
  RAISE EXCEPTION 'Expected exact schema history through 006';
 END IF;
 IF has_schema_privilege('ownio_v3_writer','ownio','CREATE') OR NOT EXISTS(
  SELECT FROM pg_proc WHERE oid=to_regprocedure('ownio.v3_shared_control(text,uuid,text)')
  AND proowner='ownio_v3_writer'::regrole AND prosecdef) THEN
  RAISE EXCEPTION 'Unexpected console contract authority';
 END IF;
END $$;

-- New functions belong to the same NOLOGIN writer (003/005 pattern).
-- Transaction-local privilege is removed before commit; existing table ACLs
-- and role memberships are not changed.
GRANT CREATE ON SCHEMA ownio TO ownio_v3_writer;
SET LOCAL ROLE ownio_v3_writer;

CREATE FUNCTION ownio.v3_my_application(v text)
 RETURNS TABLE(status text,updated timestamptz)
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN
 RETURN QUERY SELECT COALESCE(j.status,'none'),j.updated
 FROM (SELECT a.id AS account) u LEFT JOIN applications j USING(account);
END $$;

-- Preserve scope, permission and peer checks. Restoring is an intent only:
-- require current database-side consent/authority, fence the old epoch, and
-- leave readiness disabled until registry reconciliation and worker evidence.
-- Never clear existing restrictions or pending destructive registry intent.
CREATE OR REPLACE FUNCTION ownio.v3_shared_control(v text,s uuid,desired text) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); b servers;
BEGIN SELECT * INTO b FROM servers WHERE id=s FOR UPDATE;
 PERFORM require_ok(v3_can(a,'servers.control_shared') AND b.sharing_mode='shared' AND b.state<>'revoked'
 AND desired IN ('disabled','draining','enabled') AND EXISTS(SELECT FROM accounts u WHERE u.id=b.account AND (a.role='owner' OR NOT u.is_admin AND u.role<>'owner')));
 IF desired='enabled' THEN
  PERFORM require_ok(b.approval_state='approved' AND b.binding IS NOT NULL AND b.locally_authorized
   AND COALESCE(b.pre_reconciliation_state,b.state) IN ('disabled','draining')
   AND b.registry_action IS NULL
   AND NOT EXISTS(SELECT FROM server_registry_operations WHERE server_id=s AND ended_at IS NULL)
   AND EXISTS(SELECT FROM accounts u WHERE u.id=b.account AND u.status='active' AND (u.role='owner' OR u.is_contributor))
   AND NOT EXISTS(SELECT FROM controls WHERE paused OR operating_mode<>'normal')
   AND NOT EXISTS(SELECT FROM emergency_restrictions WHERE released_at IS NULL
    AND (kind IN ('api_lockdown','scheduling_pause') OR server_id=s)));
 END IF;
 PERFORM v3_fence_server(s);
 UPDATE servers SET pre_reconciliation_state=desired WHERE id=s;
 PERFORM v3_event(a.id,'server.shared_control','server',s,b.account,'shared','ok','mutation');
END $$;

-- Same target predicate as v3_quota_target, and same rolling RPM / UTC-day
-- admission accounting as v3_quota/v3_admit. Only aggregates, never request
-- IDs, key IDs, content, verifier, or private model/server identities.
CREATE FUNCTION ownio.v3_quota_usage(v text,t uuid) RETURNS jsonb
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); b accounts; l limits; ts timestamptz:=clock_timestamp();
 utc_start timestamptz; n bigint; used bigint; rpm_n bigint; measured bigint; samples bigint;
 ex_n bigint; ex_used bigint; ex_measured bigint; ex_samples bigint; keys_n bigint;
BEGIN
 SELECT * INTO b FROM accounts WHERE id=t;
 PERFORM require_ok(v3_can(a,'quotas.view') AND b.id IS NOT NULL
  AND (a.role='owner' OR b.role<>'owner' AND NOT b.is_admin));
 SELECT * INTO l FROM limits WHERE account=t;
 utc_start:=date_trunc('day',ts AT TIME ZONE 'UTC') AT TIME ZONE 'UTC';
 SELECT count(*),COALESCE(sum(charged),0),sum(prompt_tokens::bigint+completion_tokens),
  count(prompt_tokens::bigint+completion_tokens)
 INTO n,used,measured,samples FROM requests WHERE account=t
 AND admitted>=utc_start AND (quota_scope='standard' OR quota_scope IS NULL);
 SELECT count(*),COALESCE(sum(charged),0),sum(prompt_tokens::bigint+completion_tokens),
  count(prompt_tokens::bigint+completion_tokens)
 INTO ex_n,ex_used,ex_measured,ex_samples FROM requests WHERE account=t
 AND admitted>=utc_start AND quota_scope IN ('owner_exempt','personal_exempt');
 SELECT count(*) INTO rpm_n FROM requests WHERE account=t AND admitted>ts-interval '60 seconds';
 SELECT count(*) INTO keys_n FROM credentials WHERE account=t AND revoked IS NULL AND (expires IS NULL OR expires>ts);
 RETURN jsonb_build_object('account',t,'utc_day',utc_start,'rpm_used',rpm_n,
  'shared_rpm',COALESCE(l.rpm,CASE WHEN b.role='owner' THEN 10 ELSE 3 END),
  'personal_rpm',CASE WHEN b.role='owner' OR b.is_contributor THEN COALESCE(l.rpm,CASE WHEN b.role='owner' THEN 10 ELSE 5 END) END,
  'daily_used',n,'charged_tokens',used,'measured_tokens',measured,'measured_samples',samples,
  'daily_limit',CASE WHEN b.role<>'owner' THEN COALESCE(l.daily,50) END,
  'token_limit',CASE WHEN b.role<>'owner' THEN COALESCE(l.tokens,25000) END,
  'keys_used',keys_n,'key_limit',COALESCE(l.keys,5),
  'exempt_requests',ex_n,'exempt_charged_tokens',ex_used,'exempt_measured_tokens',ex_measured,'exempt_measured_samples',ex_samples,
  'owner_exempt',b.role='owner','personal_exempt',b.role='owner' OR b.is_contributor);
END $$;

-- Keep the accepted history function and pagination as the authority.
-- Join only its returned IDs; a missing measured component stays NULL.
CREATE FUNCTION ownio.v3_global_history_measured(v text,before_time timestamptz,before_id uuid,n int DEFAULT 50)
 RETURNS TABLE(id uuid,account uuid,server_id uuid,model text,source text,outcome text,admitted timestamptz,ended timestamptz,
 charged int,provenance text,prompt_tokens int,completion_tokens int,measured_tokens bigint)
 LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
 SELECT h.id,h.account,h.server_id,h.model,h.source,h.outcome,h.admitted,h.ended,h.charged,h.provenance,
 q.prompt_tokens,q.completion_tokens,q.prompt_tokens::bigint+q.completion_tokens
 FROM ownio.v3_global_history(v,before_time,before_id,n) h JOIN ownio.requests q ON q.id=h.id
 ORDER BY h.admitted DESC,h.id DESC
$$;

REVOKE ALL ON FUNCTION ownio.v3_my_application(text),ownio.v3_quota_usage(text,uuid),
 ownio.v3_global_history_measured(text,timestamptz,uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ownio.v3_my_application(text),ownio.v3_quota_usage(text,uuid),
 ownio.v3_global_history_measured(text,timestamptz,uuid,integer) TO ownio_runtime;
RESET ROLE;
REVOKE CREATE ON SCHEMA ownio FROM ownio_v3_writer;
INSERT INTO ownio.migrations(version) VALUES(7);
