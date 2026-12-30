-- Offline only, in one transaction as the migration owner, with stop-on-error.
SET LOCAL search_path = pg_catalog, ownio, pg_temp;
DO $$ BEGIN
 IF NOT pg_try_advisory_xact_lock(60500431) THEN RAISE EXCEPTION 'Central leadership held'; END IF;
 IF NOT pg_try_advisory_xact_lock(60500432) THEN RAISE EXCEPTION 'V3 transaction in progress'; END IF;
 IF (SELECT array_agg(version ORDER BY version) FROM ownio.migrations) IS DISTINCT FROM ARRAY[1,2,3,4] THEN
  RAISE EXCEPTION 'Expected exact schema history through 004';
 END IF;
 IF has_schema_privilege('ownio_v3_writer','ownio','CREATE') THEN RAISE EXCEPTION 'Unexpected writer authority'; END IF;
END $$;

-- As in 003, function creation requires CREATE for the NOLOGIN function owner.
-- This temporary privilege is revoked before the transaction can commit.
GRANT CREATE ON SCHEMA ownio TO ownio_v3_writer;
SET LOCAL ROLE ownio_v3_writer;
CREATE FUNCTION ownio.v3_api_scope(v text)
 RETURNS TABLE(id uuid, is_owner boolean, is_contributor boolean)
 LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
 SELECT a.id,a.role='owner',a.is_contributor
 FROM ownio.credentials k JOIN ownio.accounts a ON a.id=k.account
 WHERE k.verifier=v AND k.revoked IS NULL AND (k.expires IS NULL OR k.expires>clock_timestamp())
 AND a.status='active'
$$;
REVOKE ALL ON FUNCTION ownio.v3_api_scope(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ownio.v3_api_scope(text) TO ownio_runtime;

-- Preserve 003's signature, ACL, locking, charge calculation and mutation order.
-- Explicit SQLSTATEs keep policy denials separate from database ACL failures.
CREATE OR REPLACE FUNCTION ownio.v3_admit(v text,src text,r uuid,c uuid,route_name text,personal_server uuid DEFAULT NULL) RETURNS text
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts; l limits; k uuid; m model_configurations; ts timestamptz; utc_start timestamptz;
 scope_name text; cap int; n bigint; used bigint; dc int; tc int;
BEGIN
 PERFORM v3_lock();
 -- Revalidate under the lock. A real ACL error must propagate as 42501.
 IF src='api' THEN
  SELECT u.* INTO a FROM accounts u JOIN ownio.v3_api_scope(v) actor ON actor.id=u.id;
 ELSIF src='playground' THEN
  SELECT u.* INTO a FROM accounts u JOIN sessions s ON s.account=u.id
  WHERE s.verifier=v AND s.revoked IS NULL AND s.expires>clock_timestamp()
    AND s.purpose='normal' AND u.status='active';
 END IF;
 IF a.id IS NULL THEN RAISE EXCEPTION 'Invalid credential' USING ERRCODE='OA401'; END IF;
 ts:=clock_timestamp();
 SELECT * INTO l FROM limits WHERE account=a.id; SELECT * INTO m FROM model_configurations WHERE id=c;
 -- Never distinguish foreign personal targets from nonexistent targets.
 IF (m.id IS NOT NULL AND (
    (route_name='personal' AND personal_server IS NOT NULL AND (a.role='owner' OR a.is_contributor)
     AND EXISTS(SELECT FROM servers b JOIN server_model_policies p ON p.server_id=b.id
       WHERE b.id=personal_server AND b.account=a.id AND p.configuration_id=c AND p.personal_enabled)
     AND (m.private_owner=a.id OR m.private_owner IS NULL AND m.approval_state='approved'))
    OR (route_name='shared' AND personal_server IS NULL AND m.private_owner IS NULL
        AND m.approval_state='approved' AND m.publication_eligible))) IS NOT TRUE THEN
  RAISE EXCEPTION 'Forbidden' USING ERRCODE='OA403';
 END IF;
 IF NOT EXISTS(SELECT FROM servers b WHERE (personal_server IS NULL OR b.id=personal_server)
               AND v3_eligible(a,b,c,route_name)) THEN
  RAISE EXCEPTION 'Unavailable' USING ERRCODE='OA503';
 END IF;
 scope_name:=CASE WHEN a.role='owner' THEN 'owner_exempt' WHEN route_name='personal' THEN 'personal_exempt' ELSE 'standard' END;
 cap:=COALESCE(l.rpm,CASE WHEN a.role='owner' THEN 10 WHEN scope_name='personal_exempt' THEN 5 ELSE 3 END);
 IF EXISTS(SELECT FROM requests WHERE account=a.id AND ended IS NULL) THEN
  RAISE EXCEPTION 'Account busy' USING ERRCODE='OA409';
 END IF;
 IF (SELECT count(*) FROM requests WHERE account=a.id AND admitted>ts-interval '60 seconds')>=cap THEN
  RAISE EXCEPTION 'Rate limit' USING ERRCODE='OA429';
 END IF;
 IF (SELECT count(*) FROM requests WHERE ended IS NULL)>=32 THEN
  RAISE EXCEPTION 'Queue full' USING ERRCODE='OA532';
 END IF;
 IF scope_name='standard' THEN
 utc_start:=date_trunc('day',ts AT TIME ZONE 'UTC') AT TIME ZONE 'UTC';
 SELECT count(*),COALESCE(sum(charged),0) INTO n,used FROM requests WHERE account=a.id AND admitted>=utc_start
 AND (quota_scope='standard' OR quota_scope IS NULL);
 dc:=COALESCE(l.daily,50); tc:=COALESCE(l.tokens,25000);
 IF n>=dc THEN RAISE EXCEPTION 'Daily limit' USING ERRCODE='OA450'; END IF;
 IF used+5120>tc THEN RAISE EXCEPTION 'Token limit' USING ERRCODE='OA451'; END IF;
 IF (n*5<dc*4 AND (n+1)*5>=dc*4) OR (used*5<tc*4 AND (used+5120)*5>=tc*4) THEN
 PERFORM v3_event(a.id,'quota.threshold','account',a.id,a.id); END IF;
 END IF;
 IF src='api' THEN SELECT id INTO k FROM credentials WHERE account=a.id AND verifier=v; END IF;
 INSERT INTO requests(id,account,key_id,model,admitted,outcome,charged,provenance,source,quota_scope,route_scope,configuration_id,reservation_tokens,authorization_verifier,intended_server)
 VALUES(r,a.id,k,m.model_id,ts,'queued',5120,'reserved',src,scope_name,route_name,c,5120,v,personal_server);
 IF k IS NOT NULL THEN UPDATE credentials SET last_inference_at=ts WHERE id=k; END IF;
 RETURN scope_name;
END $$;
RESET ROLE;
REVOKE CREATE ON SCHEMA ownio FROM ownio_v3_writer;
INSERT INTO ownio.migrations(version) VALUES(5);
