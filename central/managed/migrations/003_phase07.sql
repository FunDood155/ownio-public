-- Ownio V2 -> V3. Reviewed candidate for isolated preparation; live cutover separately authorized.
-- Execute all statements in ONE transaction with stop-on-error. No intermediate commits.
SET LOCAL search_path = ownio, pg_catalog;
DO $$ BEGIN
 IF current_setting('server_version_num')::int < 150000 THEN RAISE EXCEPTION 'PostgreSQL 15+ required'; END IF;
 IF NOT pg_try_advisory_xact_lock(60500431) THEN RAISE EXCEPTION 'Central leadership held'; END IF;
 IF (SELECT array_agg(version ORDER BY version) FROM migrations) IS DISTINCT FROM ARRAY[1,2] THEN RAISE EXCEPTION 'Expected exact V2'; END IF;
 IF EXISTS (SELECT FROM requests WHERE ended IS NULL) THEN RAISE EXCEPTION 'Unfinished inference'; END IF;
 IF NOT EXISTS (SELECT FROM accounts WHERE role='owner') AND EXISTS (SELECT FROM accounts) THEN RAISE EXCEPTION 'Established database requires Owner'; END IF;
END $$;
SELECT set_config('ownio.v3_baseline_counts',jsonb_build_array(
 (SELECT count(*) FROM accounts),(SELECT count(*) FROM sessions),(SELECT count(*) FROM credentials),
 (SELECT count(*) FROM applications),(SELECT count(*) FROM servers),(SELECT count(*) FROM limits),
 (SELECT count(*) FROM requests),(SELECT COALESCE(sum(charged),0) FROM requests),(SELECT count(*) FROM audit))::text,true);
ALTER TABLE accounts ADD COLUMN is_admin boolean NOT NULL DEFAULT false,
 ADD COLUMN is_contributor boolean NOT NULL DEFAULT false,
 ADD COLUMN deletion_requested_at timestamptz,
 ADD COLUMN deletion_deadline timestamptz,
 ADD COLUMN pre_deletion_status text,
 ADD COLUMN legacy_permissions text[] NOT NULL DEFAULT '{}';
UPDATE accounts SET is_admin=(role='admin'), is_contributor=(role='contributor'), legacy_permissions=permissions;
ALTER TABLE accounts DROP CONSTRAINT accounts_check1,
 DROP CONSTRAINT accounts_role_check,
 DROP CONSTRAINT accounts_status_check;
UPDATE accounts SET permissions=array_remove(ARRAY[
 CASE WHEN 'accounts'=ANY(legacy_permissions) THEN 'accounts.view' END,
 CASE WHEN 'reset'=ANY(legacy_permissions) THEN 'accounts.reset' END,
 CASE WHEN 'contributions'=ANY(legacy_permissions) THEN 'contributors.view' END,
 CASE WHEN 'quotas'=ANY(legacy_permissions) THEN 'quotas.modify' END
]::text[],NULL), role=CASE WHEN role='owner' THEN 'owner' ELSE 'developer' END;
ALTER TABLE accounts ADD CONSTRAINT account_role_v3 CHECK(role IN ('developer','owner')),
 ADD CONSTRAINT account_owner_capabilities_v3 CHECK(role<>'owner' OR (NOT is_admin AND NOT is_contributor)),
 ADD CONSTRAINT account_status_v3 CHECK(status IN ('pending','active','rejected','suspended','deleting')),
 ADD CONSTRAINT account_permissions_v3 CHECK ((is_admin OR cardinality(permissions)=0) AND array_position(permissions,NULL) IS NULL AND (cardinality(permissions)=0 OR array_ndims(permissions)=1) AND cardinality(permissions)<=15 AND permissions <@ ARRAY['accounts.view','accounts.review','accounts.suspend','accounts.reset','contributors.view','contributors.review','contributors.revoke','servers.view_shared','servers.monitor_shared','servers.control_shared','quotas.view','quotas.modify','analytics.view','requests.view_global','audit.view']::text[]),
 ADD CONSTRAINT account_deletion_v3 CHECK ((status='deleting' AND role<>'owner' AND deletion_requested_at IS NOT NULL AND deletion_deadline IS NOT NULL AND deletion_deadline=deletion_requested_at+interval '360 hours' AND pre_deletion_status IS NOT NULL AND pre_deletion_status IN ('active','suspended')) OR (status<>'deleting' AND deletion_requested_at IS NULL AND deletion_deadline IS NULL AND pre_deletion_status IS NULL));
CREATE INDEX account_deletion_due ON accounts(deletion_deadline) WHERE status='deleting';
ALTER TABLE sessions ADD COLUMN purpose text NOT NULL DEFAULT 'normal' CHECK(purpose IN ('normal','recovery'));
ALTER TABLE servers ADD COLUMN pre_deletion_state text,
 ADD CONSTRAINT server_deletion_snapshot CHECK(pre_deletion_state IS NULL OR
 (pre_deletion_state IN ('enabled','disabled','draining') AND state IN ('disabled','draining','revoked')));
CREATE INDEX recovery_session_account ON sessions(account) WHERE purpose='recovery';

ALTER TABLE servers ADD COLUMN sharing_mode text NOT NULL DEFAULT 'shared' CHECK(sharing_mode IN ('private','shared')),
 ADD COLUMN provisioning_state text NOT NULL DEFAULT 'reconciling' CHECK(provisioning_state IN ('pending','reconciling','ready','deregistered')),
 ADD COLUMN approval_state text NOT NULL DEFAULT 'pending' CHECK(approval_state IN ('pending','approved','rejected')),
 ADD COLUMN credential_generation bigint NOT NULL DEFAULT 1 CHECK(credential_generation>0),
 ADD COLUMN authorization_epoch bigint NOT NULL DEFAULT 1 CHECK(authorization_epoch>0),
 ADD COLUMN pre_reconciliation_state text CHECK(pre_reconciliation_state IN ('enabled','disabled','draining','revoked')),
 ADD CONSTRAINT server_owner_identity UNIQUE(account,id),
 ADD CONSTRAINT server_generation_identity UNIQUE(account,id,credential_generation,authorization_epoch);
UPDATE servers SET approval_state='approved', pre_reconciliation_state=state, state=CASE WHEN state='revoked' THEN 'revoked' ELSE 'disabled' END;
ALTER TABLE servers ADD CONSTRAINT server_provisioning_guard CHECK(
 (provisioning_state='ready' AND approval_state='approved') OR state IN ('disabled','revoked')),
 ADD CONSTRAINT server_deregistered_guard CHECK(provisioning_state<>'deregistered' OR state='revoked'),
 ADD CONSTRAINT server_pending_guard CHECK(approval_state='approved' OR state IN ('disabled','revoked'));
ALTER TABLE servers ALTER COLUMN binding DROP NOT NULL,
 ADD CONSTRAINT server_binding_guard CHECK((binding IS NULL OR binding ~ '^[0-9a-f]{64}$') AND (provisioning_state<>'ready' OR binding IS NOT NULL));
-- Legacy bindings retained; fence reconciliation determines uniqueness.
CREATE TABLE server_enrollments(
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), account uuid NOT NULL REFERENCES accounts(id),
 server_id uuid, label varchar(48) NOT NULL,
 state text NOT NULL DEFAULT 'issued' CHECK(state IN ('issued','registered','approved','provisioning','complete','rejected','cancelled','expired','failed')),
 token_verifier char(64) NOT NULL UNIQUE CHECK(token_verifier ~ '^[0-9a-f]{64}$'),
 issued_at timestamptz NOT NULL, expires_at timestamptz NOT NULL, consumed_at timestamptz,
 invalidated_at timestamptz, reviewed_at timestamptz, created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(account,server_id) REFERENCES servers(account,id),
 CHECK(expires_at=issued_at+interval '15 minutes'),
 CHECK(consumed_at IS NULL OR (consumed_at>=issued_at AND consumed_at<expires_at)),
 CHECK(invalidated_at IS NULL OR invalidated_at>=issued_at),
 CHECK(state NOT IN ('registered','approved','provisioning','complete','rejected') OR (consumed_at IS NOT NULL AND server_id IS NOT NULL)),
 CHECK(state<>'issued' OR (consumed_at IS NULL AND invalidated_at IS NULL AND server_id IS NULL)),
 CHECK(state NOT IN ('approved','provisioning','complete','rejected') OR reviewed_at IS NOT NULL),
 CHECK(state NOT IN ('cancelled','expired') OR invalidated_at IS NOT NULL)
);
CREATE INDEX enrollment_account ON server_enrollments(account,created_at);
CREATE UNIQUE INDEX enrollment_server_once ON server_enrollments(server_id) WHERE server_id IS NOT NULL;
CREATE TABLE server_registry_operations(
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), account uuid NOT NULL,
 server_id uuid NOT NULL, operation text NOT NULL CHECK(operation IN ('provision','rotate','revoke','deregister','reconcile','purge')),
 from_generation bigint NOT NULL CHECK(from_generation>0), target_generation bigint NOT NULL CHECK(target_generation>=from_generation),
 authorization_epoch bigint NOT NULL CHECK(authorization_epoch>0),
 expected_binding char(64) CHECK(expected_binding ~ '^[0-9a-f]{64}$'),
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','registry_verified','complete','failed','uncertain')),
 created_at timestamptz NOT NULL DEFAULT now(), registry_verified_at timestamptz, sessions_fenced_at timestamptz, ended_at timestamptz,
 FOREIGN KEY(account,server_id) REFERENCES servers(account,id),
 CHECK(operation<>'rotate' OR target_generation=from_generation+1),
 CHECK(state NOT IN ('registry_verified','complete') OR (registry_verified_at IS NOT NULL AND sessions_fenced_at IS NOT NULL)),
 CHECK((state IN ('complete','failed'))=(ended_at IS NOT NULL))
);
CREATE UNIQUE INDEX registry_one_unresolved ON server_registry_operations(server_id) WHERE ended_at IS NULL;
CREATE INDEX registry_account ON server_registry_operations(account,server_id);
CREATE TABLE registry_orphans(
 server_id uuid PRIMARY KEY, observed_at timestamptz NOT NULL DEFAULT now(),
 registry_removed_at timestamptz, sessions_fenced_at timestamptz,
 CHECK(registry_removed_at IS NULL OR registry_removed_at>=observed_at),
 CHECK(sessions_fenced_at IS NULL OR sessions_fenced_at>=observed_at)
);
CREATE TABLE account_purge_registry(
 account uuid NOT NULL, server_id uuid NOT NULL, credential_generation bigint NOT NULL,
 authorization_epoch bigint NOT NULL, registry_removed_at timestamptz NOT NULL,
 sessions_fenced_at timestamptz NOT NULL, reconciled_at timestamptz NOT NULL,
 PRIMARY KEY(account,server_id),
 FOREIGN KEY(account,server_id,credential_generation,authorization_epoch)
 REFERENCES servers(account,id,credential_generation,authorization_epoch),
 CHECK(reconciled_at>=registry_removed_at AND reconciled_at>=sessions_fenced_at)
);
CREATE TABLE model_configurations(
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), model_id varchar(128) NOT NULL,
 artifact_digest varchar(71) NOT NULL CHECK(artifact_digest ~ '^sha256:[0-9a-f]{64}$'),
 runtime_tag varchar(256) NOT NULL CHECK(length(runtime_tag)>0),
 model_version varchar(128), quantization varchar(64), parameter_count bigint CHECK(parameter_count>0),
 supports_thinking boolean, capabilities text[] NOT NULL DEFAULT '{}',
 context_limit integer CHECK(context_limit>0), output_limit integer CHECK(output_limit>0),
 license_identifier varchar(128), license_reference varchar(512),
 publication_eligible boolean NOT NULL DEFAULT false,
 approval_state text NOT NULL DEFAULT 'pending' CHECK(approval_state IN ('pending','approved','rejected','revoked')),
 reviewed_at timestamptz, created_at timestamptz NOT NULL DEFAULT now(),
 CHECK(output_limit IS NULL OR context_limit IS NULL OR output_limit<=context_limit),
 CHECK(approval_state='pending' OR reviewed_at IS NOT NULL),
 CHECK(approval_state<>'approved' OR (publication_eligible AND license_identifier IS NOT NULL)),
 private_owner uuid REFERENCES accounts(id),
 CHECK(private_owner IS NULL OR (approval_state<>'approved' AND NOT publication_eligible)),
 UNIQUE NULLS NOT DISTINCT (private_owner,artifact_digest,runtime_tag,model_version,quantization)
);
CREATE TABLE legacy_model_aliases(
 model_id varchar(128) PRIMARY KEY, runtime_tag varchar(256) NOT NULL UNIQUE
);
INSERT INTO legacy_model_aliases VALUES
 ('qwen3.5-0.8b','qwen3.5:0.8b-q8_0'),
 ('qwen3.5-2b','qwen3.5:2b-q4_K_M'),
 ('qwen3.5-4b','qwen3.5:4b-q4_K_M'),
 ('qwen3.5-9b','qwen3.5:9b-q4_K_M');
CREATE TABLE server_model_policies(
 server_id uuid NOT NULL REFERENCES servers(id), configuration_id uuid NOT NULL REFERENCES model_configurations(id),
 personal_enabled boolean NOT NULL DEFAULT false,
 share_preference boolean NOT NULL DEFAULT false,
 PRIMARY KEY(server_id,configuration_id)
);
CREATE INDEX server_model_configuration ON server_model_policies(configuration_id);
ALTER TABLE requests ADD COLUMN quota_scope text CHECK(quota_scope IN ('standard','owner_exempt','personal_exempt')),
 ADD COLUMN route_scope text CHECK(route_scope IN ('personal','shared')),
 ADD COLUMN configuration_id uuid REFERENCES model_configurations(id),
 ADD COLUMN reservation_tokens integer CHECK(reservation_tokens>0),
 ADD COLUMN identity_detached boolean NOT NULL DEFAULT false,
 ADD CONSTRAINT request_v3_attribution CHECK(
 (quota_scope IS NULL AND route_scope IS NULL AND configuration_id IS NULL AND reservation_tokens IS NULL)
 OR (quota_scope IS NOT NULL AND route_scope IS NOT NULL AND (configuration_id IS NOT NULL OR identity_detached) AND reservation_tokens IS NOT NULL
 AND (quota_scope<>'personal_exempt' OR route_scope='personal') AND charged<=reservation_tokens));
CREATE INDEX request_configuration ON requests(configuration_id);
ALTER TABLE controls ADD COLUMN operating_mode text NOT NULL DEFAULT 'normal' CHECK(operating_mode IN ('normal','shared_maintenance','platform_maintenance'));
UPDATE controls SET operating_mode='platform_maintenance' WHERE maintenance;
CREATE TABLE management_operations(
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), server_id uuid NOT NULL,
 requester uuid NOT NULL REFERENCES accounts(id),
 credential_generation bigint NOT NULL CHECK(credential_generation>0),
 authorization_epoch bigint NOT NULL CHECK(authorization_epoch>0),
 operation text NOT NULL CHECK(operation IN ('runtime.start','runtime.stop','runtime.restart','model.download','model.delete','model.load','model.unload','inference.cancel')),
 configuration_id uuid REFERENCES model_configurations(id),
 runtime_tag varchar(256) CHECK(runtime_tag ~ '^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*){0,3}(:[A-Za-z0-9][A-Za-z0-9._-]*)?$'),
 artifact_digest varchar(71) CHECK(artifact_digest ~ '^sha256:[0-9a-f]{64}$'),
 -- Snapshot request identity; deliberately no FK to requests (independent retention).
 target_request_id uuid,
 state text NOT NULL DEFAULT 'submitted' CHECK(state IN ('submitted','acknowledged','executing','succeeded','failed','cancelled','expired','uncertain','rejected')),
 created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL,
 execution_deadline timestamptz NOT NULL, dispatched_at timestamptz,
 acknowledged_at timestamptz, started_at timestamptz, ended_at timestamptz,
 cancellation_requested_at timestamptz, uncertain_at timestamptz,
 reconciled_at timestamptz,
 failure_code text CHECK(failure_code IN ('offline','deadline','fenced','not_authorized','not_ready','busy','invalid_target','runtime_error','cancelled','unknown_outcome','verification_failed','policy_denied')),
 verified boolean NOT NULL DEFAULT false,
 FOREIGN KEY(requester,server_id) REFERENCES servers(account,id),
 CHECK(expires_at>created_at AND execution_deadline>=expires_at AND isfinite(execution_deadline)),
 CHECK((operation LIKE 'model.%' AND runtime_tag IS NOT NULL AND target_request_id IS NULL
   AND (operation='model.download' OR artifact_digest IS NOT NULL))
 OR (operation='inference.cancel' AND target_request_id IS NOT NULL AND runtime_tag IS NULL AND artifact_digest IS NULL AND configuration_id IS NULL)
 OR (operation LIKE 'runtime.%' AND target_request_id IS NULL AND runtime_tag IS NULL AND artifact_digest IS NULL AND configuration_id IS NULL)),
 CHECK(dispatched_at IS NULL OR (dispatched_at>=created_at AND dispatched_at<expires_at)),
 CHECK(acknowledged_at IS NULL OR (dispatched_at IS NOT NULL AND acknowledged_at>=dispatched_at AND acknowledged_at<=execution_deadline)),
 CHECK(started_at IS NULL OR (acknowledged_at IS NOT NULL AND started_at>=acknowledged_at AND started_at<execution_deadline)),
 CHECK(cancellation_requested_at IS NULL OR cancellation_requested_at>=created_at),
 CHECK(uncertain_at IS NULL OR (dispatched_at IS NOT NULL AND uncertain_at>=dispatched_at)),
 CHECK(reconciled_at IS NULL OR (uncertain_at IS NOT NULL AND reconciled_at>=uncertain_at)),
 CHECK(ended_at IS NULL OR (ended_at>=created_at AND ended_at>=COALESCE(started_at,acknowledged_at,dispatched_at,created_at) AND ended_at>=COALESCE(reconciled_at,created_at) AND ended_at>=COALESCE(cancellation_requested_at,created_at))),
 CHECK((state IN ('succeeded','failed','cancelled','expired','rejected'))=(ended_at IS NOT NULL)),
 CHECK(state<>'submitted' OR (acknowledged_at IS NULL AND started_at IS NULL)),
 CHECK(state<>'acknowledged' OR (acknowledged_at IS NOT NULL AND started_at IS NULL)),
 CHECK(state<>'executing' OR started_at IS NOT NULL),
 CHECK(state<>'uncertain' OR (uncertain_at IS NOT NULL AND reconciled_at IS NULL)),
 CHECK(ended_at IS NULL OR uncertain_at IS NULL OR reconciled_at IS NOT NULL),
 CHECK(state NOT IN ('expired','rejected') OR dispatched_at IS NULL),
 CHECK(state<>'succeeded' OR (verified AND started_at IS NOT NULL)),
 CHECK(NOT verified OR state='succeeded')
);
CREATE UNIQUE INDEX one_unresolved_management_per_server ON management_operations(server_id) WHERE ended_at IS NULL AND operation<>'inference.cancel';
CREATE INDEX management_requester ON management_operations(requester,created_at);
CREATE INDEX management_retention ON management_operations(ended_at);
CREATE INDEX management_configuration ON management_operations(configuration_id);
CREATE TABLE runtime_recovery_incidents(
 id uuid PRIMARY KEY,
 server_id uuid NOT NULL, account uuid NOT NULL,
 credential_generation bigint NOT NULL CHECK(credential_generation>0),
 authorization_epoch bigint NOT NULL CHECK(authorization_epoch>0),
 detected_at timestamptz NOT NULL,
 recorded_at timestamptz NOT NULL DEFAULT now(),
 restart_not_before timestamptz NOT NULL,
 local_opt_in boolean NOT NULL,
 suppression_reason text CHECK(suppression_reason IN ('opt_out','intentional_shutdown','emergency_stop','revoked','authorized_suppression')),
 state text NOT NULL CHECK(state IN ('waiting','attempting','validating','critical','suppressed','resolved')),
 attempt_started_at timestamptz,
 attempt_finished_at timestamptz,
 readiness_verified_at timestamptz,
 resolved_at timestamptz,
 outcome text CHECK(outcome IN ('automatic_recovered','manual_recovered','restart_failed','readiness_failed','uncertain','suppressed','retired')),
 FOREIGN KEY(account,server_id) REFERENCES servers(account,id),
 CHECK(isfinite(detected_at) AND restart_not_before=detected_at+interval '5 seconds'),
 CHECK(attempt_started_at IS NULL OR (local_opt_in AND attempt_started_at>=restart_not_before)),
 CHECK(attempt_finished_at IS NULL OR (attempt_started_at IS NOT NULL AND attempt_finished_at>=attempt_started_at)),
 CHECK(readiness_verified_at IS NULL OR readiness_verified_at>=COALESCE(attempt_finished_at,detected_at)),
 CHECK(state<>'waiting' OR (local_opt_in AND suppression_reason IS NULL AND attempt_started_at IS NULL)),
 CHECK(state NOT IN ('attempting','validating') OR (attempt_started_at IS NOT NULL AND suppression_reason IS NULL)),
 CHECK(state<>'validating' OR attempt_finished_at IS NOT NULL),
 CHECK(state<>'critical' OR (outcome IS NOT NULL AND outcome IN ('restart_failed','readiness_failed','uncertain'))),
 CHECK(state<>'suppressed' OR (suppression_reason IS NOT NULL AND outcome IS NOT NULL AND outcome='suppressed')),
 CHECK((state='resolved')=(resolved_at IS NOT NULL)),
 CHECK(resolved_at IS NULL OR (resolved_at>=COALESCE(readiness_verified_at,attempt_finished_at,attempt_started_at,detected_at) AND outcome IS NOT NULL AND outcome IN ('automatic_recovered','manual_recovered','retired'))),
 CHECK(outcome IS DISTINCT FROM 'automatic_recovered' OR (state='resolved' AND attempt_finished_at IS NOT NULL AND readiness_verified_at IS NOT NULL)),
 CHECK(outcome IS DISTINCT FROM 'manual_recovered' OR (state='resolved' AND readiness_verified_at IS NOT NULL))
);
CREATE UNIQUE INDEX recovery_one_open_per_server ON runtime_recovery_incidents(server_id) WHERE resolved_at IS NULL;
CREATE INDEX recovery_account ON runtime_recovery_incidents(account,detected_at);
CREATE INDEX recovery_critical ON runtime_recovery_incidents(server_id) WHERE state='critical';
CREATE TABLE audit_accounts(audit_id bigint NOT NULL REFERENCES audit(id) ON DELETE CASCADE,
 account uuid NOT NULL REFERENCES accounts(id), PRIMARY KEY(audit_id,account));
CREATE INDEX audit_account_lookup ON audit_accounts(account,audit_id);
INSERT INTO audit_accounts(audit_id,account)
 SELECT id,actor FROM audit WHERE actor IS NOT NULL;
ALTER TABLE audit ADD COLUMN attribution_complete boolean NOT NULL DEFAULT false;
ALTER TABLE audit
 ADD COLUMN contract_version smallint NOT NULL DEFAULT 1 CHECK(contract_version IN (1,2)),
 ADD COLUMN target_kind text CHECK(target_kind IN ('account','credential','server','enrollment','configuration','operation','incident','platform','restriction','command')),
 ADD COLUMN target_uuid uuid,
 ADD COLUMN visibility text NOT NULL DEFAULT 'restricted' CHECK(visibility IN ('restricted','account','shared','private','platform')),
 ADD COLUMN attribution_reason text NOT NULL DEFAULT 'unclassified' CHECK(attribution_reason IN ('unclassified','exact','missing_target','unknown_action','unexpected_payload','missing_actor')),
 ADD COLUMN event_stage text CHECK(event_stage IN ('mutation','submission','acknowledgement','verified_outcome','attempt'));
CREATE FUNCTION audit_legacy_uuid(v text) RETURNS uuid LANGUAGE sql IMMUTABLE STRICT
 SET search_path=pg_catalog AS $$ SELECT CASE WHEN v ~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$' THEN v::uuid END $$;
REVOKE ALL ON FUNCTION audit_legacy_uuid(text) FROM PUBLIC;
UPDATE audit SET target_kind=CASE
 WHEN action IN ('review','reset','contribution','quota','admin') THEN 'account'
 WHEN action IN ('key-create','key-rename','key-revoke') THEN 'credential'
 WHEN action IN ('adopt','server','assignment') THEN 'server'
 WHEN action IN ('control','model') THEN 'platform'
 WHEN action IN ('bootstrap','register','login','profile','password','logout','apply','local_owner_recovery') THEN 'account' END,
 target_uuid=CASE WHEN action IN ('bootstrap','register','login','profile','password','logout','apply','local_owner_recovery') THEN actor ELSE audit_legacy_uuid(target) END
 WHERE contract_version=1;
INSERT INTO audit_accounts(audit_id,account)
 SELECT a.id,u.id FROM audit a JOIN accounts u ON u.id=a.target_uuid WHERE a.target_kind='account'
 UNION SELECT a.id,c.account FROM audit a JOIN credentials c ON c.id=a.target_uuid WHERE a.target_kind='credential'
 UNION SELECT a.id,s.account FROM audit a JOIN servers s ON s.id=a.target_uuid WHERE a.target_kind='server'
 UNION SELECT a.id,u.id FROM audit a JOIN accounts u ON u.id=audit_legacy_uuid(a.changes->>'account') WHERE a.action='adopt'
 ON CONFLICT DO NOTHING;
ALTER TABLE controls ADD CONSTRAINT controls_maintenance_consistent
 CHECK(maintenance=(operating_mode='platform_maintenance'));
CREATE TABLE emergency_restrictions(
 id uuid PRIMARY KEY, actor uuid NOT NULL REFERENCES accounts(id),
 scope text NOT NULL CHECK(scope IN ('platform','owner_server','contributor_server')),
 server_id uuid, server_account uuid,
 kind text NOT NULL CHECK(kind IN ('scheduling_pause','api_lockdown','registration_lockdown','server_isolation','local_suspend','runtime_stop')),
 confirmed_at timestamptz NOT NULL, activated_at timestamptz NOT NULL DEFAULT now(),
 released_at timestamptz, released_by uuid REFERENCES accounts(id),
 health_verified_at timestamptz,
 activation_audit_id bigint REFERENCES audit(id) ON DELETE SET NULL,
 release_audit_id bigint REFERENCES audit(id) ON DELETE SET NULL,
 FOREIGN KEY(server_account,server_id) REFERENCES servers(account,id),
 CHECK(confirmed_at<=activated_at),
 CHECK((released_at IS NULL)=(released_by IS NULL)),
 CHECK(released_at IS NULL OR (released_at>=activated_at AND health_verified_at IS NOT NULL AND health_verified_at BETWEEN activated_at AND released_at)),
 CHECK((scope='platform' AND server_id IS NULL AND server_account IS NULL AND kind IN ('scheduling_pause','api_lockdown','registration_lockdown')) OR
 (scope='owner_server' AND server_id IS NOT NULL AND server_account IS NOT NULL AND kind='server_isolation') OR
 (scope='contributor_server' AND server_id IS NOT NULL AND server_account IS NOT NULL AND actor=server_account AND kind IN ('local_suspend','runtime_stop') AND (released_by IS NULL OR released_by=server_account)))
);
CREATE UNIQUE INDEX emergency_platform_open ON emergency_restrictions(kind) WHERE released_at IS NULL AND scope='platform';
CREATE UNIQUE INDEX emergency_server_open ON emergency_restrictions(scope,server_id,kind) WHERE released_at IS NULL AND server_id IS NOT NULL;
CREATE INDEX emergency_actor ON emergency_restrictions(actor);
CREATE INDEX emergency_server_account ON emergency_restrictions(server_account);
CREATE INDEX emergency_release_actor ON emergency_restrictions(released_by);
CREATE TABLE emergency_commands(
 id uuid PRIMARY KEY, actor uuid NOT NULL REFERENCES accounts(id),
 scope text NOT NULL CHECK(scope IN ('platform','owner_server','contributor_server')),
 server_id uuid, server_account uuid,
 restriction_id uuid REFERENCES emergency_restrictions(id),
 kind text NOT NULL CHECK(kind IN ('cancel_queued','cancel_active','runtime_stop')),
 credential_generation bigint CHECK(credential_generation>0), authorization_epoch bigint CHECK(authorization_epoch>0),
 confirmed_at timestamptz NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 expires_at timestamptz NOT NULL, acknowledged_at timestamptz, ended_at timestamptz, verified_at timestamptz,
 state text NOT NULL CHECK(state IN ('submitted','acknowledged','uncertain','succeeded','failed','expired','rejected')),
 audit_id bigint REFERENCES audit(id) ON DELETE SET NULL,
 FOREIGN KEY(server_account,server_id) REFERENCES servers(account,id),
 CHECK(confirmed_at<=created_at AND expires_at>created_at),
 CHECK((scope='platform' AND server_id IS NULL AND server_account IS NULL AND credential_generation IS NULL AND authorization_epoch IS NULL AND kind<>'runtime_stop') OR
 (scope IN ('owner_server','contributor_server') AND server_id IS NOT NULL AND server_account IS NOT NULL AND credential_generation IS NOT NULL AND authorization_epoch IS NOT NULL)),
 CHECK(scope<>'contributor_server' OR (actor=server_account AND kind<>'cancel_queued')),
 CHECK(kind<>'runtime_stop' OR scope='contributor_server'),
 CHECK(acknowledged_at IS NULL OR acknowledged_at>=created_at),
 CHECK(state<>'acknowledged' OR acknowledged_at IS NOT NULL),
 CHECK((state IN ('succeeded','failed','expired','rejected'))=(ended_at IS NOT NULL)),
 CHECK(ended_at IS NULL OR ended_at>=COALESCE(acknowledged_at,created_at)),
 CHECK(verified_at IS NULL OR (ended_at IS NOT NULL AND verified_at BETWEEN created_at AND ended_at)),
 CHECK(state<>'succeeded' OR verified_at IS NOT NULL)
);
CREATE INDEX emergency_commands_actor ON emergency_commands(actor);
CREATE INDEX emergency_commands_server ON emergency_commands(server_account,server_id);
CREATE INDEX emergency_commands_restriction ON emergency_commands(restriction_id);
CREATE INDEX emergency_commands_pending ON emergency_commands(created_at) WHERE ended_at IS NULL;

-- Exact artifact and bounded hardware evidence; legacy identifiers remain unknown.
ALTER TABLE servers ADD COLUMN label varchar(48), ADD COLUMN hardware_digest char(64)
 CHECK(hardware_digest ~ '^[0-9a-f]{64}$'), ADD COLUMN hardware jsonb,
 ADD COLUMN intended_models varchar(128)[] NOT NULL DEFAULT '{}'
 CHECK(cardinality(intended_models)<=20),
 ADD COLUMN locally_authorized boolean NOT NULL DEFAULT false,
 ADD COLUMN ready_until timestamptz, ADD COLUMN ready_evidence char(64) CHECK(ready_evidence ~ '^[0-9a-f]{64}$');
ALTER TABLE servers ADD COLUMN connected_until timestamptz,
 ADD COLUMN registry_action text CHECK(registry_action IN ('rotate','revoke','deregister'));
CREATE UNIQUE INDEX server_live_binding ON servers(binding) WHERE provisioning_state='ready' AND binding IS NOT NULL;
CREATE TABLE retired_registry_bindings(commitment bytea PRIMARY KEY);
CREATE UNIQUE INDEX server_hardware_once ON servers(hardware_digest);
CREATE UNIQUE INDEX global_public_model_id ON model_configurations(model_id)
 WHERE private_owner IS NULL AND approval_state='approved';
CREATE UNIQUE INDEX private_model_alias ON model_configurations(private_owner,model_id) WHERE private_owner IS NOT NULL;
CREATE INDEX private_model_owner ON model_configurations(private_owner);
ALTER TABLE server_enrollments ADD COLUMN terminal_at timestamptz;
-- Only non-reversible commitments of high entropy machine identifiers survive purge.
CREATE TABLE retired_machine_commitments(commitment bytea PRIMARY KEY);
ALTER TABLE server_registry_operations ADD COLUMN evidence_digest char(64)
 CHECK(evidence_digest ~ '^[0-9a-f]{64}$');
ALTER TABLE account_purge_registry ADD COLUMN registry_operation uuid NOT NULL
 REFERENCES server_registry_operations(id), ADD COLUMN evidence_digest char(64) NOT NULL
 CHECK(evidence_digest ~ '^[0-9a-f]{64}$');
ALTER TABLE requests ADD COLUMN dispatch_generation bigint, ADD COLUMN dispatch_epoch bigint,
 ADD COLUMN authorization_verifier char(64);
-- Verifier is only used while queued/running and is erased at settlement.
ALTER TABLE requests ADD CONSTRAINT v3_request_shape CHECK (
 reservation_tokens IS NULL OR (
 reservation_tokens=5120 AND (prompt_tokens IS NULL OR prompt_tokens BETWEEN 0 AND 4096)
 AND (completion_tokens IS NULL OR completion_tokens BETWEEN 0 AND 1024)
 AND ((ended IS NULL AND outcome IN ('queued','running') AND provenance='reserved'
       AND charged=5120 AND authorization_verifier IS NOT NULL AND NOT identity_detached)
 OR (ended IS NOT NULL AND outcome IN ('completed','failed','cancelled','rejected')
     AND authorization_verifier IS NULL AND (
     (provenance='released' AND charged=0)
     OR (provenance='measured' AND prompt_tokens IS NOT NULL AND completion_tokens IS NOT NULL AND charged=prompt_tokens+completion_tokens)
     OR (provenance='conservative' AND charged=5120))))
 AND (outcome<>'queued' OR server_id IS NULL)
 AND (outcome<>'running' OR (server_id IS NOT NULL AND dispatch_generation IS NOT NULL AND dispatch_epoch IS NOT NULL))
 ));
-- Actual V2 writers: typed actor/target and adopt.account are the only identity slots.
-- Unknown action/payload remains quarantined; exact known links are retained.
UPDATE audit SET attribution_complete=true, attribution_reason='exact',visibility='account'
 WHERE actor IS NOT NULL AND result='ok' AND (
 (action IN ('bootstrap','register','login','profile','password','logout','apply','local_owner_recovery') AND target IS NULL AND changes='{}')
 OR (action IN ('key-create','key-rename','key-revoke','reset') AND target_uuid IS NOT NULL AND changes='{}'
 AND EXISTS(SELECT FROM audit_accounts l WHERE l.audit_id=audit.id AND
 (l.account=target_uuid OR EXISTS(SELECT FROM credentials k WHERE k.id=target_uuid AND k.account=l.account))))
 OR (action IN ('review','contribution','quota','admin') AND EXISTS(SELECT FROM accounts u WHERE u.id=target_uuid)
 AND jsonb_typeof(changes)='object' AND NOT EXISTS(SELECT FROM jsonb_object_keys(changes) k WHERE k NOT IN ('status','approve','rpm','daily','tokens','keys','enabled','permissions')))
 OR (action IN ('adopt','server','assignment') AND EXISTS(SELECT FROM servers s WHERE s.id=target_uuid)
 AND jsonb_typeof(changes)='object' AND NOT EXISTS(SELECT FROM jsonb_object_keys(changes) k WHERE k NOT IN ('account','models','state')))
 OR (action IN ('control','model') AND jsonb_typeof(changes)='object'
 AND NOT EXISTS(SELECT FROM jsonb_object_keys(changes) k WHERE k NOT IN ('value','enabled')))
 );
UPDATE audit SET attribution_complete=false,attribution_reason='unexpected_payload',visibility='restricted'
 WHERE attribution_complete AND contract_version=1 AND EXISTS(SELECT FROM jsonb_each(changes) p WHERE
 CASE p.key
 WHEN 'status' THEN jsonb_typeof(p.value)<>'string' OR p.value#>>'{}' NOT IN ('pending','active','rejected','suspended')
 WHEN 'state' THEN jsonb_typeof(p.value)<>'string' OR p.value#>>'{}' NOT IN ('enabled','disabled','draining','revoked')
 WHEN 'approve' THEN jsonb_typeof(p.value)<>'boolean'
 WHEN 'enabled' THEN jsonb_typeof(p.value)<>'boolean'
 WHEN 'value' THEN jsonb_typeof(p.value)<>'boolean'
 WHEN 'account' THEN audit_legacy_uuid(p.value#>>'{}') IS NULL
 WHEN 'permissions' THEN jsonb_typeof(p.value)<>'array' OR NOT p.value <@ '["accounts","reset","contributions","servers","controls","quotas","usage","status","keys","priority"]'::jsonb
 WHEN 'models' THEN jsonb_typeof(p.value)<>'array' OR NOT p.value <@ '["qwen3.5-0.8b","qwen3.5-2b","qwen3.5-4b","qwen3.5-9b"]'::jsonb
 WHEN 'rpm' THEN jsonb_typeof(p.value) NOT IN ('number','null')
 WHEN 'daily' THEN jsonb_typeof(p.value) NOT IN ('number','null')
 WHEN 'tokens' THEN jsonb_typeof(p.value) NOT IN ('number','null')
 WHEN 'keys' THEN jsonb_typeof(p.value) NOT IN ('number','null')
 ELSE true END);
UPDATE audit SET visibility='shared' WHERE attribution_complete AND target_kind='server';
UPDATE audit SET visibility='platform',target_uuid=NULL WHERE attribution_complete AND target_kind='platform';
UPDATE audit SET attribution_reason='unexpected_payload' WHERE NOT attribution_complete;
-- New events have a typed operation, no legacy target text, and a small closed
-- metadata vocabulary; event construction is internal to transactional writers.
ALTER TABLE audit ADD CONSTRAINT new_audit_contract CHECK(contract_version=1 OR (
 attribution_complete AND attribution_reason='exact' AND target IS NULL AND at IS NOT NULL
 AND target_kind IS NOT NULL AND event_stage IS NOT NULL AND visibility<>'restricted'
 AND (target_kind='platform' OR target_uuid IS NOT NULL)));
ALTER TABLE audit ALTER COLUMN contract_version SET DEFAULT 2;
CREATE INDEX audit_feed ON audit(visibility,at DESC,id DESC);
CREATE TABLE notifications(
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), account uuid NOT NULL REFERENCES accounts(id),
 event_type varchar(64) NOT NULL, audit_id bigint REFERENCES audit(id) ON DELETE SET NULL,
 event_number bigint NOT NULL, subject_account uuid REFERENCES accounts(id),
 server_id uuid REFERENCES servers(id), incident_id uuid REFERENCES runtime_recovery_incidents(id),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(), read_at timestamptz,
 UNIQUE(account,event_number), CHECK(read_at IS NULL OR read_at>=created_at)
);
CREATE INDEX notifications_account ON notifications(account,created_at DESC);
CREATE INDEX notifications_retention ON notifications(created_at);
-- Per-target evidence for platform commands; no successful command without
-- all its snapshotted targets resolved. Requests themselves may later be archived.
CREATE TABLE emergency_targets(
 command_id uuid REFERENCES emergency_commands(id) ON DELETE CASCADE,
 request_id uuid NOT NULL, account uuid NOT NULL REFERENCES accounts(id),
 server_id uuid REFERENCES servers(id), verified_at timestamptz, terminal_outcome text CHECK(terminal_outcome IN ('completed','failed','cancelled','rejected')),
 PRIMARY KEY(command_id,request_id)
);
CREATE TABLE analytics_daily(
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 day date NOT NULL, account uuid NOT NULL REFERENCES accounts(id),
 key_id uuid, server_id uuid REFERENCES servers(id), configuration_id uuid REFERENCES model_configurations(id),
 model text NOT NULL, source text NOT NULL, outcome text NOT NULL, route_scope text, quota_scope text, provenance text NOT NULL,
 requests bigint NOT NULL, input_tokens bigint, output_tokens bigint, measured_tokens bigint,
 measured_samples bigint NOT NULL, charged bigint NOT NULL, wall_sum double precision,
 wall_samples bigint NOT NULL, inference_sum double precision, inference_samples bigint NOT NULL,
 FOREIGN KEY(account,key_id) REFERENCES credentials(account,id)
);
CREATE INDEX analytics_personal_day ON analytics_daily(account,day);
CREATE INDEX analytics_server_day ON analytics_daily(server_id,day);
-- All mutation entry points serialize at a separate transaction lock. In this
-- small platform this provides a simple total order for cross-account fences,
-- quota admission, expiry, archival and purge. Never use the leadership lock here.
CREATE FUNCTION v3_lock() RETURNS void LANGUAGE sql SET search_path=pg_catalog
 AS $$ SELECT pg_advisory_xact_lock(60500432) $$;
CREATE FUNCTION require_ok(ok boolean) RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN IF ok IS DISTINCT FROM true THEN RAISE EXCEPTION 'Ownio operation denied' USING ERRCODE='42501'; END IF; END $$;
CREATE FUNCTION v3_actor(v text, purpose_name text DEFAULT 'normal') RETURNS accounts
 LANGUAGE plpgsql SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts;
BEGIN
 PERFORM v3_lock();
 SELECT u.* INTO a FROM accounts u JOIN sessions s ON s.account=u.id
 WHERE s.verifier=v AND s.revoked IS NULL AND s.expires>clock_timestamp()
 AND s.purpose=purpose_name AND ((purpose_name='normal' AND u.status='active')
 OR (purpose_name='recovery' AND u.status='deleting' AND u.deletion_deadline>clock_timestamp()));
 PERFORM require_ok(a.id IS NOT NULL); RETURN a;
END $$;
CREATE FUNCTION v3_can(a accounts,p text) RETURNS boolean LANGUAGE sql SET search_path=pg_catalog
 AS $$ SELECT a.status='active' AND (a.role='owner' OR (a.is_admin AND p=ANY(a.permissions))) $$;
CREATE FUNCTION v3_target(a accounts,t uuid,p text) RETURNS accounts
 LANGUAGE plpgsql SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE b accounts;
BEGIN SELECT * INTO b FROM accounts WHERE id=t FOR UPDATE;
 PERFORM require_ok(b.id IS NOT NULL AND b.status<>'deleting' AND b.role<>'owner' AND t<>a.id
 AND v3_can(a,p) AND (a.role='owner' OR NOT b.is_admin)); RETURN b; END $$;
CREATE FUNCTION v3_event(a uuid,act text,k text,t uuid,sub uuid DEFAULT NULL,vis text DEFAULT 'account',
 result_name text DEFAULT 'ok',stage text DEFAULT 'mutation',meta jsonb DEFAULT '{}')
 RETURNS bigint LANGUAGE plpgsql SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE event bigint;
BEGIN
 PERFORM require_ok(act IN (
 'account.bootstrap','account.register','account.login','account.logout','account.owner_recovery','account.password','account.profile',
 'account.approve','account.reject','account.suspend','account.restore','account.delete','account.recover',
 'credential.create','credential.rename','credential.revoke','credential.reset','admin.change','contributor.change','contributor.apply','quota.change','quota.threshold',
 'server.enroll','server.register','server.approve','server.reject','server.cancel','server.preference','server.registry','server.shared_control',
 'model.create','model.approve','model.reject','model.revoke','model.policy','model.submit','runtime.manage','runtime.cancel','runtime.critical','runtime.recovery',
 'emergency.control','maintenance.change') AND result_name IN ('ok','succeeded','failed','cancelled')
 AND jsonb_typeof(meta)='object' AND NOT EXISTS(SELECT FROM jsonb_object_keys(meta) x WHERE x NOT IN ('rpm','daily','tokens','keys','enabled','kind','mode','operation','permissions','status'))
 AND (NOT meta?'status' OR meta->>'status' IN ('active','pending','suspended','rejected'))
 AND (NOT meta?'permissions' OR jsonb_typeof(meta->'permissions')='array' AND meta->'permissions' <@ '["accounts.view","accounts.review","accounts.suspend","accounts.reset","contributors.view","contributors.review","contributors.revoke","servers.view_shared","servers.monitor_shared","servers.control_shared","quotas.view","quotas.modify","analytics.view","requests.view_global","audit.view"]'::jsonb)
 AND (NOT meta?'operation' OR meta->>'operation' IN ('runtime.start','runtime.stop','runtime.restart','model.download','model.delete','model.load','model.unload','inference.cancel'))
 AND (NOT meta?'mode' OR meta->>'mode' IN ('normal','shared_maintenance','platform_maintenance'))
 AND (NOT meta?'kind' OR meta->>'kind' IN ('scheduling_pause','api_lockdown','registration_lockdown','server_isolation','local_suspend','runtime_stop','cancel_queued','cancel_active'))
 AND (act NOT LIKE 'credential.%' OR k=CASE WHEN act='credential.reset' THEN 'account' ELSE 'credential' END)
 AND (act NOT LIKE 'account.%' OR k='account') AND (act NOT LIKE 'model.%' OR k='configuration')
 AND (act NOT IN ('runtime.critical','runtime.recovery') OR k='incident')
 AND (act NOT IN ('runtime.manage','runtime.cancel') OR k='operation')
 AND (act<>'maintenance.change' OR k='platform') AND (k='platform' OR t IS NOT NULL));
 INSERT INTO audit(actor,action,target_kind,target_uuid,visibility,result,event_stage,changes,at,
 attribution_complete,attribution_reason,contract_version)
 VALUES(a,act,k,t,vis,result_name,stage,meta,clock_timestamp(),true,'exact',2) RETURNING id INTO event;
 INSERT INTO audit_accounts SELECT event,x FROM (SELECT DISTINCT unnest(ARRAY[a,sub]) x) q WHERE x IS NOT NULL;
 -- For user-directed events, recipient is the exact affected account. Notification
 -- is created only here, at mutation time, so expiry cannot cause replay.
 IF sub IS NOT NULL AND act IN ('account.approve','account.reject','account.suspend','account.restore',
 'admin.change','contributor.change','server.approve','server.reject','server.revoke','model.approve',
 'model.reject','runtime.manage','runtime.critical','runtime.recovery','maintenance.change',
 'emergency.control','account.delete','account.recover','quota.change','quota.threshold') THEN
 INSERT INTO notifications(account,event_type,audit_id,event_number,subject_account,server_id,incident_id)
 VALUES(sub,act,event,event,sub,CASE WHEN k='server' THEN t END,CASE WHEN k='incident' THEN t END);
 ELSIF sub IS NULL AND act IN ('maintenance.change','emergency.control','model.approve','model.reject','model.revoke') THEN
 INSERT INTO notifications(account,event_type,audit_id,event_number)
 SELECT id,act,event,event FROM accounts WHERE status='active';
 END IF;
 RETURN event;
END $$;
CREATE FUNCTION v3_revoke(a uuid, except_session text DEFAULT NULL, revoke_keys boolean DEFAULT true)
 RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog,ownio,pg_temp AS $$
BEGIN
 UPDATE sessions SET revoked=clock_timestamp() WHERE account=a AND revoked IS NULL
 AND verifier::text IS DISTINCT FROM except_session;
 IF revoke_keys THEN UPDATE credentials SET revoked=clock_timestamp() WHERE account=a AND revoked IS NULL; END IF;
END $$;
-- Separate guarded bootstrap and password-proof authority. Central verifies
-- Argon2 password policy/confirmation before passing a hash, never raw password.
CREATE FUNCTION v3_register(n text,d text,h text,owner_bootstrap boolean DEFAULT false)
 RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE u uuid;
BEGIN
 PERFORM v3_lock();
 PERFORM require_ok(n ~ '^[a-z][a-z0-9_.-]{1,31}$' AND (owner_bootstrap OR length(n)>=3)
 AND n<>ALL(ARRAY['owner','ownio','root','admin','system','support','api','null'])
 AND length(d) BETWEEN 1 AND 64 AND d !~ '[[:cntrl:]]'
 AND h LIKE '$argon2id$%' AND length(h)<=512);
 IF owner_bootstrap THEN
 PERFORM require_ok(pg_has_role(session_user,'ownio_v3_bootstrap','member') AND NOT EXISTS(SELECT FROM accounts));
 ELSE
 PERFORM require_ok(EXISTS(SELECT FROM accounts WHERE role='owner') AND (SELECT registration FROM controls) AND NOT EXISTS(SELECT FROM emergency_restrictions WHERE kind='registration_lockdown' AND released_at IS NULL));
 END IF;
 INSERT INTO accounts(username,display_name,password_hash,role,status)
 VALUES(n,d,h,CASE WHEN owner_bootstrap THEN 'owner' ELSE 'developer' END,
 CASE WHEN owner_bootstrap THEN 'active' ELSE 'pending' END) RETURNING id INTO u;
 PERFORM v3_event(u,CASE WHEN owner_bootstrap THEN 'account.bootstrap' ELSE 'account.register' END,'account',u,u);
 RETURN u;
END $$;
CREATE FUNCTION v3_login(a uuid,verified_hash text,v text) RETURNS text
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE u accounts; p text; t timestamptz;
BEGIN
 PERFORM v3_lock(); SELECT * INTO u FROM accounts WHERE id=a FOR UPDATE; t:=clock_timestamp();
 PERFORM require_ok(u.password_hash=verified_hash AND v ~ '^[0-9a-f]{64}$'
 AND (u.status='active' OR (u.status='deleting' AND u.deletion_deadline>t)));
 p:=CASE WHEN u.status='deleting' THEN 'recovery' ELSE 'normal' END;
 UPDATE sessions SET revoked=t WHERE verifier IN (SELECT verifier FROM sessions
 WHERE account=a AND revoked IS NULL ORDER BY created DESC,verifier OFFSET 7);
 INSERT INTO sessions(verifier,account,expires,purpose) VALUES(v,a,LEAST(t+interval '12 hours',COALESCE(u.deletion_deadline,'infinity')),p);
 PERFORM v3_event(a,'account.login','account',a,a); RETURN p;
END $$;
CREATE FUNCTION v3_owner_recovery(a uuid,h text) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
BEGIN
 PERFORM v3_lock(); PERFORM require_ok(h LIKE '$argon2id$%' AND length(h)<=512);
 UPDATE accounts SET password_hash=h WHERE id=a AND role='owner';
 PERFORM require_ok(FOUND); PERFORM v3_revoke(a); PERFORM v3_event(a,'account.owner_recovery','account',a,a);
END $$;
CREATE FUNCTION v3_profile(v text,d text) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN PERFORM require_ok(length(d) BETWEEN 1 AND 64 AND d !~ '[[:cntrl:]]');
 UPDATE accounts SET display_name=d WHERE id=a.id; PERFORM v3_event(a.id,'account.profile','account',a.id,a.id); END $$;
CREATE FUNCTION v3_password(v text,old_hash text,h text) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN PERFORM require_ok(a.password_hash=old_hash AND h LIKE '$argon2id$%' AND length(h)<=512);
 UPDATE accounts SET password_hash=h WHERE id=a.id; PERFORM v3_revoke(a.id,v,false);
 PERFORM v3_event(a.id,'account.password','account',a.id,a.id); END $$;
CREATE FUNCTION v3_logout(v text) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a uuid;
BEGIN PERFORM v3_lock(); UPDATE sessions SET revoked=clock_timestamp() WHERE verifier=v AND revoked IS NULL RETURNING account INTO a;
 IF a IS NOT NULL THEN PERFORM v3_event(a,'account.logout','account',a,a); END IF; END $$;
CREATE FUNCTION v3_key(v text,op text,k uuid,n text DEFAULT NULL,digest_value text DEFAULT NULL,days int DEFAULT NULL)
 RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); cap int; t timestamptz:=clock_timestamp();
BEGIN
 IF op='create' THEN
 SELECT COALESCE((SELECT keys FROM limits WHERE account=a.id),5) INTO cap;
 PERFORM require_ok((SELECT count(*) FROM credentials WHERE account=a.id AND revoked IS NULL AND (expires IS NULL OR expires>t))<cap
 AND n ~ '^[a-zA-Z0-9 ._-]{1,48}$' AND trim(n)<>'' AND digest_value ~ '^[0-9a-f]{64}$' AND (days IS NULL OR days BETWEEN 1 AND 365));
 INSERT INTO credentials(id,account,label,verifier,expires) VALUES(k,a.id,n,digest_value,t+days*interval '1 day');
 ELSIF op='rename' THEN
 PERFORM require_ok(n ~ '^[a-zA-Z0-9 ._-]{1,48}$' AND trim(n)<>'');
 UPDATE credentials SET label=n WHERE id=k AND account=a.id; PERFORM require_ok(FOUND);
 ELSIF op='revoke' THEN
 UPDATE credentials SET revoked=t WHERE id=k AND account=a.id AND revoked IS NULL; PERFORM require_ok(FOUND);
 ELSE PERFORM require_ok(false); END IF;
 PERFORM v3_event(a.id,'credential.'||op,'credential',k,a.id); RETURN k;
END $$;
CREATE FUNCTION v3_fence_account(t uuid) RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog,ownio,pg_temp AS $$
BEGIN
 DELETE FROM account_purge_registry WHERE account=t;
 UPDATE servers SET pre_reconciliation_state=COALESCE(pre_reconciliation_state,state),
 state='disabled',provisioning_state='reconciling',authorization_epoch=authorization_epoch+1,ready_until=NULL,ready_evidence=NULL,connected_until=NULL,registry_action=NULL
 WHERE account=t AND state<>'revoked';
 UPDATE server_enrollments SET state='cancelled',invalidated_at=clock_timestamp(),terminal_at=clock_timestamp()
 WHERE account=t AND state IN ('issued','registered','approved','provisioning');
END $$;
CREATE FUNCTION v3_govern(v text,op text,t uuid,status_value text DEFAULT NULL,enabled boolean DEFAULT NULL,
 permissions_value text[] DEFAULT NULL,h text DEFAULT NULL,rpm_value int DEFAULT NULL,daily_value int DEFAULT NULL,tokens_value int DEFAULT NULL,keys_value int DEFAULT NULL)
 RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); b accounts; act text;
BEGIN
 IF op='admin' THEN
 b:=v3_target(a,t,'owner'); PERFORM require_ok(a.role='owner' AND b.status='active' AND enabled IS NOT NULL AND (NOT enabled OR cardinality(permissions_value)=(SELECT count(DISTINCT x) FROM unnest(permissions_value) x)));
 UPDATE accounts SET is_admin=enabled,permissions=CASE WHEN enabled THEN permissions_value ELSE '{}' END WHERE id=t;
 PERFORM v3_revoke(t); act:='admin.change';
 ELSIF op='review' THEN
 b:=v3_target(a,t,CASE WHEN status_value='suspended' OR (SELECT status FROM accounts WHERE id=t)='suspended' THEN 'accounts.suspend' ELSE 'accounts.review' END);
 PERFORM require_ok((b.status='pending' AND status_value IN ('active','rejected')) OR
 (b.status='active' AND status_value='suspended') OR (b.status='suspended' AND status_value='active'));
 UPDATE accounts SET status=status_value WHERE id=t;
 IF status_value='suspended' THEN PERFORM v3_revoke(t); PERFORM v3_fence_account(t); END IF;
 act:=CASE status_value WHEN 'active' THEN CASE WHEN b.status='pending' THEN 'account.approve' ELSE 'account.restore' END WHEN 'rejected' THEN 'account.reject' ELSE 'account.suspend' END;
 ELSIF op='reset' THEN
 b:=v3_target(a,t,'accounts.reset'); PERFORM require_ok(h LIKE '$argon2id$%' AND length(h)<=512);
 UPDATE accounts SET password_hash=h WHERE id=t; PERFORM v3_revoke(t); act:='credential.reset';
 ELSIF op='contribution' THEN
 b:=v3_target(a,t,CASE WHEN (SELECT is_contributor FROM accounts WHERE id=t) THEN 'contributors.revoke' ELSE 'contributors.review' END);
 -- Re-read correct authority after locking (revoke differs from review).
 PERFORM require_ok(enabled IS NOT NULL AND b.status='active');
 IF b.is_contributor THEN
 PERFORM require_ok(NOT enabled AND v3_can(a,'contributors.revoke'));
 UPDATE accounts SET is_contributor=false WHERE id=t;
 UPDATE applications SET status='rejected',updated=clock_timestamp() WHERE account=t;
 PERFORM v3_fence_account(t);
 ELSE
 PERFORM require_ok(v3_can(a,'contributors.review'));
 UPDATE applications SET status=CASE WHEN enabled THEN 'approved' ELSE 'rejected' END,updated=clock_timestamp()
 WHERE account=t AND status='pending'; PERFORM require_ok(FOUND);
 UPDATE accounts SET is_contributor=enabled WHERE id=t;
 END IF; act:='contributor.change';
 ELSIF op='quota' THEN
 IF a.id=t AND a.role='owner' THEN b:=a; ELSE b:=v3_target(a,t,'quotas.modify'); END IF;
 INSERT INTO limits VALUES(t,rpm_value,daily_value,tokens_value,keys_value)
 ON CONFLICT(account) DO UPDATE SET rpm=excluded.rpm,daily=excluded.daily,tokens=excluded.tokens,keys=excluded.keys;
 act:='quota.change';
 ELSE PERFORM require_ok(false); END IF;
 PERFORM v3_event(a.id,act,'account',t,t,'account','ok','mutation',
 CASE WHEN op='quota' THEN jsonb_build_object('rpm',rpm_value,'daily',daily_value,'tokens',tokens_value,'keys',keys_value)
 WHEN op='admin' THEN jsonb_build_object('enabled',enabled,'permissions',CASE WHEN enabled THEN permissions_value ELSE '{}' END)
 WHEN op='contribution' THEN jsonb_build_object('enabled',enabled) WHEN op='review' THEN jsonb_build_object('status',status_value) ELSE '{}' END);
END $$;
CREATE FUNCTION v3_apply(v text) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN PERFORM require_ok(a.role<>'owner' AND NOT a.is_contributor);
 INSERT INTO applications(account,status) VALUES(a.id,'pending')
 ON CONFLICT(account) DO UPDATE SET status='pending',updated=clock_timestamp() WHERE applications.status='rejected';
 PERFORM require_ok(FOUND); PERFORM v3_event(a.id,'contributor.apply','account',a.id,a.id); END $$;
CREATE FUNCTION v3_delete(v text,verified_hash text) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); t timestamptz:=clock_timestamp();
BEGIN PERFORM require_ok(a.role<>'owner' AND a.password_hash=verified_hash);
 UPDATE accounts SET status='deleting',pre_deletion_status=a.status,deletion_requested_at=t,deletion_deadline=t+interval '360 hours' WHERE id=a.id;
 PERFORM v3_revoke(a.id); PERFORM v3_fence_account(a.id);
 PERFORM v3_event(a.id,'account.delete','account',a.id,a.id); END $$;
CREATE FUNCTION v3_recover(v text) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v,'recovery');
BEGIN
 PERFORM v3_fence_account(a.id);
 UPDATE accounts SET status=a.pre_deletion_status,pre_deletion_status=NULL,deletion_requested_at=NULL,deletion_deadline=NULL WHERE id=a.id;
 PERFORM v3_revoke(a.id); PERFORM v3_event(a.id,'account.recover','account',a.id,a.id); END $$;

-- The auth principal has independently verified the password, including for a
-- suspended user who cannot obtain a normal session.
CREATE FUNCTION v3_delete_authenticated(t uuid,verified_hash text) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts; ts timestamptz;
BEGIN PERFORM v3_lock(); SELECT * INTO a FROM accounts WHERE id=t FOR UPDATE; ts:=clock_timestamp();
 PERFORM require_ok(a.role<>'owner' AND a.status IN ('active','suspended') AND a.password_hash=verified_hash);
 UPDATE accounts SET status='deleting',pre_deletion_status=a.status,deletion_requested_at=ts,deletion_deadline=ts+interval '360 hours' WHERE id=t;
 PERFORM v3_revoke(t); PERFORM v3_fence_account(t); PERFORM v3_event(t,'account.delete','account',t,t);
END $$;

CREATE FUNCTION v3_hardware_owner(a accounts,s servers) RETURNS boolean
 LANGUAGE sql SET search_path=pg_catalog AS $$
 SELECT a.status='active' AND a.id=s.account AND (a.role='owner' OR a.is_contributor) $$;
CREATE FUNCTION v3_server_fence(s uuid,g bigint,e bigint) RETURNS servers
 LANGUAGE plpgsql SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE b servers;
BEGIN SELECT * INTO b FROM servers WHERE id=s FOR UPDATE;
 PERFORM require_ok(b.id IS NOT NULL AND b.credential_generation=g AND b.authorization_epoch=e);
 RETURN b; END $$;
CREATE FUNCTION v3_fence_server(s uuid) RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog,ownio,pg_temp AS $$
BEGIN
 DELETE FROM account_purge_registry WHERE server_id=s;
 UPDATE servers SET pre_reconciliation_state=COALESCE(pre_reconciliation_state,state),
 state=CASE WHEN state='revoked' THEN 'revoked' ELSE 'disabled' END,
 provisioning_state='reconciling',authorization_epoch=authorization_epoch+1,ready_until=NULL,ready_evidence=NULL,connected_until=NULL,registry_action=NULL
 WHERE id=s;
END $$;
CREATE FUNCTION v3_enroll_issue(v text,n text,token_digest text) RETURNS uuid
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); ts timestamptz:=clock_timestamp(); r uuid;
BEGIN
 PERFORM require_ok((a.role='owner' OR a.is_contributor) AND n ~ '^[a-zA-Z0-9 ._-]{1,48}$'
 AND trim(n)<>'' AND token_digest ~ '^[0-9a-f]{64}$');
 UPDATE server_enrollments SET state='expired',invalidated_at=ts,terminal_at=ts
 WHERE account=a.id AND state='issued' AND expires_at<=ts;
 PERFORM require_ok((SELECT count(*) FROM server_enrollments WHERE account=a.id AND state='issued')<5);
 INSERT INTO server_enrollments(account,label,token_verifier,issued_at,expires_at)
 VALUES(a.id,n,token_digest,ts,ts+interval '15 minutes') RETURNING id INTO r;
 PERFORM v3_event(a.id,'server.enroll','enrollment',r,a.id); RETURN r;
END $$;
CREATE FUNCTION v3_enroll_consume(token_digest text,s uuid,hardware_id uuid,spec jsonb,models_requested text[]) RETURNS uuid
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE en server_enrollments; a accounts; ts timestamptz; hd text;
BEGIN
 PERFORM v3_lock(); SELECT * INTO en FROM server_enrollments WHERE token_verifier=token_digest FOR UPDATE;
 ts:=clock_timestamp(); SELECT * INTO a FROM accounts WHERE id=en.account;
 hd:=encode(sha256(convert_to(hardware_id::text,'UTF8')),'hex');
 PERFORM require_ok(en.state='issued' AND ts<en.expires_at AND a.status='active' AND (a.role='owner' OR a.is_contributor)
 AND s IS NOT NULL AND hardware_id IS NOT NULL AND s<>hardware_id
 AND NOT EXISTS(SELECT FROM retired_machine_commitments WHERE commitment IN
 (sha256(convert_to(s::text,'UTF8')),decode(hd,'hex')))
 AND NOT EXISTS(SELECT FROM registry_orphans WHERE server_id=s AND registry_removed_at IS NULL)
 AND jsonb_typeof(spec)='object' AND octet_length(spec::text)<=2048
 AND models_requested IS NOT NULL AND cardinality(models_requested)<=20 AND array_position(models_requested,NULL) IS NULL
 AND (cardinality(models_requested)=0 OR array_ndims(models_requested)=1));
 PERFORM require_ok(NOT EXISTS(SELECT FROM jsonb_each(spec) p WHERE p.key NOT IN
 ('os','cpu','ram_mib','gpu','vram_mib','disk_mib','connector_version','runtime_version')
 OR jsonb_typeof(p.value) NOT IN ('string','number') OR length(p.value::text)>256)
 AND NOT EXISTS(SELECT FROM unnest(models_requested) m WHERE m !~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$'));
 INSERT INTO servers(id,account,binding,models,state,sharing_mode,provisioning_state,approval_state,label,
 hardware_digest,hardware,intended_models,pre_reconciliation_state)
 VALUES(s,a.id,NULL,'{}','disabled','private','pending','pending',en.label,hd,spec,models_requested,'disabled');
 UPDATE server_enrollments SET state='registered',server_id=s,consumed_at=ts WHERE id=en.id;
 PERFORM v3_event(a.id,'server.register','server',s,a.id); RETURN en.id;
END $$;
CREATE FUNCTION v3_enroll_review(v text,en_id uuid,approve boolean) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); en server_enrollments; b accounts; ts timestamptz:=clock_timestamp();
BEGIN
 SELECT * INTO en FROM server_enrollments WHERE id=en_id FOR UPDATE; SELECT * INTO b FROM accounts WHERE id=en.account;
 PERFORM require_ok(a.role='owner' AND en.state='registered' AND b.status='active'
 AND (b.role='owner' OR b.is_contributor) AND approve IS NOT NULL);
 UPDATE server_enrollments SET state=CASE WHEN approve THEN 'approved' ELSE 'rejected' END,
 reviewed_at=ts,terminal_at=CASE WHEN NOT approve THEN ts END WHERE id=en_id;
 UPDATE servers SET approval_state=CASE WHEN approve THEN 'approved' ELSE 'rejected' END,
 provisioning_state='reconciling' WHERE id=en.server_id;
 PERFORM v3_event(a.id,CASE WHEN approve THEN 'server.approve' ELSE 'server.reject' END,'server',en.server_id,b.id);
END $$;
CREATE FUNCTION v3_enroll_cancel(v text,en_id uuid) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); en server_enrollments;
BEGIN SELECT * INTO en FROM server_enrollments WHERE id=en_id FOR UPDATE;
 PERFORM require_ok(en.account=a.id AND en.state IN ('issued','registered','approved','provisioning'));
 UPDATE server_enrollments SET state='cancelled',invalidated_at=clock_timestamp(),terminal_at=clock_timestamp() WHERE id=en_id;
 IF en.server_id IS NOT NULL THEN PERFORM v3_fence_server(en.server_id);
 UPDATE servers SET approval_state='rejected' WHERE id=en.server_id; END IF;
 PERFORM v3_event(a.id,'server.cancel','enrollment',en.id,a.id);
END $$;

-- External registry worker must persist intent before I/O, fence old
-- connections, then attest the exact operation, generation, epoch and observed
-- verifier binding. No ordinary runtime session can assert registry evidence.
CREATE FUNCTION v3_registry_begin(s uuid,g bigint,e bigint,op text,new_binding text) RETURNS uuid
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE b servers; a accounts; r uuid; ng bigint; ne bigint;
BEGIN PERFORM v3_lock(); b:=v3_server_fence(s,g,e); SELECT * INTO a FROM accounts WHERE id=b.account;
 PERFORM require_ok(op IN ('provision','rotate','revoke','deregister','reconcile','purge') AND
 ((op IN ('revoke','deregister','purge') AND new_binding IS NULL) OR
 (op IN ('provision','rotate','reconcile') AND new_binding ~ '^[0-9a-f]{64}$')));
 IF op IN ('provision','rotate','reconcile') THEN
 PERFORM require_ok(b.approval_state='approved' AND a.status='active' AND (a.role='owner' OR a.is_contributor)
 AND b.state<>'revoked' AND
 ((op='provision' AND b.binding IS NULL AND EXISTS(SELECT FROM server_enrollments
 WHERE server_id=s AND state='approved')) OR (op='rotate' AND b.binding IS NOT NULL AND b.binding<>new_binding)
 OR (op='reconcile' AND b.binding=new_binding)));
 END IF;
 IF op='purge' THEN PERFORM require_ok(a.status='deleting' AND a.deletion_deadline<=clock_timestamp()); END IF;
 IF op IN ('rotate','revoke','deregister') THEN
 PERFORM require_ok(b.registry_action=op OR (op='deregister' AND b.approval_state='rejected'));
 END IF;
 IF new_binding IS NOT NULL THEN
 PERFORM require_ok(NOT EXISTS(SELECT FROM retired_registry_bindings WHERE commitment=sha256(convert_to(new_binding,'UTF8')))
 AND NOT EXISTS(SELECT FROM servers x WHERE x.id<>s AND x.binding=new_binding)
 AND NOT EXISTS(SELECT FROM server_registry_operations x WHERE x.server_id<>s AND x.ended_at IS NULL AND x.expected_binding=new_binding));
 END IF;
 PERFORM require_ok(NOT EXISTS(SELECT FROM server_registry_operations WHERE server_id=s AND ended_at IS NULL)
 AND NOT EXISTS(SELECT FROM requests WHERE server_id=s AND ended IS NULL));
 PERFORM v3_fence_server(s);
 ng:=g+CASE WHEN op IN ('rotate','revoke','deregister','purge') THEN 1 ELSE 0 END; ne:=e+1;
 UPDATE servers SET credential_generation=ng WHERE id=s;
 INSERT INTO server_registry_operations(account,server_id,operation,from_generation,target_generation,authorization_epoch,expected_binding)
 VALUES(b.account,s,op,g,ng,ne,new_binding) RETURNING id INTO r;
 IF op='provision' THEN UPDATE server_enrollments SET state='provisioning' WHERE server_id=s AND state='approved'; END IF;
 RETURN r;
END $$;
CREATE FUNCTION v3_registry_result(r uuid,g bigint,e bigint,observed_binding text,evidence text,outcome_name text) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE j server_registry_operations; b servers; ts timestamptz; a accounts;
BEGIN
 PERFORM v3_lock(); SELECT * INTO j FROM server_registry_operations WHERE id=r FOR UPDATE;
 PERFORM require_ok(j.state IN ('pending','uncertain') AND j.target_generation=g AND j.authorization_epoch=e
 AND evidence ~ '^[0-9a-f]{64}$' AND outcome_name IN ('complete','uncertain'));
 b:=v3_server_fence(j.server_id,g,e); ts:=clock_timestamp();
 IF outcome_name='uncertain' THEN UPDATE server_registry_operations SET state='uncertain',evidence_digest=evidence WHERE id=r; RETURN; END IF;
 PERFORM require_ok(j.expected_binding::text IS NOT DISTINCT FROM observed_binding);
 SELECT * INTO a FROM accounts WHERE id=b.account;
 UPDATE server_registry_operations SET state='complete',evidence_digest=evidence,registry_verified_at=ts,sessions_fenced_at=ts,ended_at=ts WHERE id=r;
 IF b.binding IS NOT NULL AND b.binding::text IS DISTINCT FROM observed_binding THEN
 INSERT INTO retired_registry_bindings VALUES(sha256(convert_to(b.binding::text,'UTF8'))) ON CONFLICT DO NOTHING;
 END IF;
 UPDATE servers SET binding=observed_binding,ready_until=NULL,ready_evidence=NULL,connected_until=NULL,registry_action=NULL,
 provisioning_state=CASE WHEN observed_binding IS NULL THEN 'deregistered'
 WHEN a.status='active' AND (a.role='owner' OR a.is_contributor) THEN 'ready' ELSE 'reconciling' END,
 state=CASE WHEN observed_binding IS NULL THEN 'revoked' ELSE 'disabled' END WHERE id=b.id;
 IF j.operation='provision' THEN UPDATE server_enrollments SET state='complete',terminal_at=ts WHERE server_id=b.id AND state='provisioning'; END IF;
 IF j.operation='purge' THEN
 INSERT INTO account_purge_registry(account,server_id,credential_generation,authorization_epoch,registry_removed_at,sessions_fenced_at,reconciled_at,registry_operation,evidence_digest)
 VALUES(b.account,b.id,g,e,ts,ts,ts,r,evidence);
 END IF;
END $$;
-- Reconciliation of a stale intent can only retire it after independent
-- evidence; it never makes a server ready or manufactures purge proof.
CREATE FUNCTION v3_registry_retire(r uuid,evidence text) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE j server_registry_operations; b servers;
BEGIN PERFORM v3_lock(); SELECT * INTO j FROM server_registry_operations WHERE id=r FOR UPDATE;
 SELECT * INTO b FROM servers WHERE id=j.server_id;
 PERFORM require_ok(j.ended_at IS NULL AND j.id IS NOT NULL AND
 (j.authorization_epoch<>b.authorization_epoch OR j.target_generation<>b.credential_generation)
 AND evidence ~ '^[0-9a-f]{64}$');
 UPDATE server_registry_operations SET state='failed',evidence_digest=evidence,ended_at=clock_timestamp() WHERE id=r;
END $$;
ALTER TABLE registry_orphans ADD COLUMN evidence_digest char(64) CHECK(evidence_digest ~ '^[0-9a-f]{64}$');
CREATE FUNCTION v3_registry_orphan(s uuid,evidence text,removed boolean) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
BEGIN PERFORM v3_lock(); PERFORM require_ok(NOT EXISTS(SELECT FROM servers WHERE id=s) AND evidence ~ '^[0-9a-f]{64}$' AND removed IS NOT NULL);
 IF NOT removed THEN
 INSERT INTO registry_orphans(server_id,evidence_digest) VALUES(s,evidence)
 ON CONFLICT(server_id) DO UPDATE SET observed_at=clock_timestamp(),registry_removed_at=NULL,sessions_fenced_at=NULL,evidence_digest=evidence;
 ELSE
 UPDATE registry_orphans SET registry_removed_at=clock_timestamp(),sessions_fenced_at=clock_timestamp(),evidence_digest=evidence
 WHERE server_id=s AND registry_removed_at IS NULL; PERFORM require_ok(FOUND);
 INSERT INTO retired_machine_commitments VALUES(sha256(convert_to(s::text,'UTF8'))) ON CONFLICT DO NOTHING;
 END IF;
END $$;

CREATE FUNCTION v3_model_create(v text,personal boolean,alias_name text,digest_value text,tag text,version_name text,
 quant text,param_count bigint,thinking boolean,context_size int,output_size int,license_name text,license_url text,capability_names text[] DEFAULT '{}') RETURNS uuid
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); r uuid;
BEGIN
 PERFORM require_ok(personal IS NOT NULL AND (a.role='owner' OR personal AND a.is_contributor)
 AND alias_name ~ '^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}$'
 AND tag ~ '^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*){0,3}(:[A-Za-z0-9][A-Za-z0-9._-]*)?$'
 AND context_size BETWEEN 1 AND 1048576 AND output_size BETWEEN 1 AND context_size
 AND capability_names <@ ARRAY['chat','streaming','thinking','tools','vision','embeddings']::text[]
 AND array_position(capability_names,NULL) IS NULL AND (cardinality(capability_names)=0 OR array_ndims(capability_names)=1)
 AND (version_name IS NULL OR version_name ~ '^[a-zA-Z0-9._-]{1,128}$')
 AND (quant IS NULL OR quant ~ '^[a-zA-Z0-9._-]{1,64}$')
 AND (license_name IS NULL OR license_name ~ '^[a-zA-Z0-9 .+_-]{1,128}$')
 AND (license_url IS NULL OR length(license_url)<=512 AND license_url ~ '^https://[a-zA-Z0-9./_:%#+-]+$'));
 INSERT INTO model_configurations(model_id,artifact_digest,runtime_tag,model_version,quantization,parameter_count,supports_thinking,
 context_limit,output_limit,license_identifier,license_reference,private_owner,capabilities)
 VALUES(alias_name,digest_value,tag,version_name,quant,param_count,thinking,context_size,output_size,license_name,license_url,CASE WHEN personal THEN a.id END,capability_names)
 RETURNING id INTO r;
 PERFORM v3_event(a.id,'model.create','configuration',r,a.id,CASE WHEN personal THEN 'private' ELSE 'platform' END); RETURN r;
END $$;
CREATE FUNCTION v3_model_review(v text,c uuid,decision text) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN PERFORM require_ok(a.role='owner' AND decision IN ('approved','rejected','revoked'));
 UPDATE model_configurations SET approval_state=decision,publication_eligible=(decision='approved'),reviewed_at=clock_timestamp()
 WHERE id=c AND private_owner IS NULL AND ((approval_state='pending' AND decision IN ('approved','rejected'))
 OR (approval_state='approved' AND decision='revoked'));
 PERFORM require_ok(FOUND);
 IF decision='revoked' THEN UPDATE servers SET ready_until=NULL WHERE id IN (SELECT server_id FROM server_model_policies WHERE configuration_id=c); END IF;
 PERFORM v3_event(a.id,CASE decision WHEN 'approved' THEN 'model.approve' WHEN 'rejected' THEN 'model.reject' ELSE 'model.revoke' END,'configuration',c,NULL,'platform');
END $$;
CREATE FUNCTION v3_model_policy(v text,s uuid,c uuid,personal boolean,shared boolean) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); b servers; m model_configurations;
BEGIN SELECT * INTO b FROM servers WHERE id=s FOR UPDATE; SELECT * INTO m FROM model_configurations WHERE id=c;
 PERFORM require_ok(v3_hardware_owner(a,b) AND b.approval_state='approved' AND b.state<>'revoked'
 AND m.id IS NOT NULL AND (m.private_owner=a.id OR m.private_owner IS NULL AND m.approval_state='approved')
 AND personal IS NOT NULL AND shared IS NOT NULL AND (NOT shared OR m.private_owner IS NULL AND m.approval_state='approved'));
 INSERT INTO server_model_policies VALUES(s,c,personal,shared)
 ON CONFLICT(server_id,configuration_id) DO UPDATE SET personal_enabled=excluded.personal_enabled,share_preference=excluded.share_preference;
 PERFORM v3_fence_server(s); PERFORM v3_event(a.id,'model.policy','configuration',c,a.id,'private');
END $$;
CREATE FUNCTION v3_server_preference(v text,s uuid,mode_name text,desired text,local_opt_in boolean) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); b servers;
BEGIN SELECT * INTO b FROM servers WHERE id=s FOR UPDATE;
 PERFORM require_ok(v3_hardware_owner(a,b) AND b.approval_state='approved' AND b.state<>'revoked'
 AND mode_name IN ('shared','private') AND desired IN ('enabled','disabled','draining') AND local_opt_in IS NOT NULL);
 PERFORM v3_fence_server(s);
 UPDATE servers SET sharing_mode=mode_name,pre_reconciliation_state=desired,locally_authorized=local_opt_in WHERE id=s;
 PERFORM v3_event(a.id,'server.preference','server',s,a.id,'private');
END $$;
-- Volatile inventory stays with Central/Connector. The worker attests a bounded
-- readiness lease of exact configurations under the current registry fence.
CREATE TABLE server_ready_models(
 server_id uuid REFERENCES servers(id) ON DELETE CASCADE, configuration_id uuid REFERENCES model_configurations(id),
 credential_generation bigint NOT NULL, authorization_epoch bigint NOT NULL,
 PRIMARY KEY(server_id,configuration_id)
);
CREATE FUNCTION v3_ready(s uuid,g bigint,e bigint,binding_value text,configs uuid[],evidence text) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE b servers; a accounts;
BEGIN PERFORM v3_lock(); b:=v3_server_fence(s,g,e); SELECT * INTO a FROM accounts WHERE id=b.account;
 PERFORM require_ok(b.provisioning_state='ready' AND b.approval_state='approved' AND b.binding=binding_value
 AND b.state<>'revoked' AND b.hardware_digest IS NOT NULL AND a.status='active' AND (a.role='owner' OR a.is_contributor)
 AND evidence ~ '^[0-9a-f]{64}$' AND cardinality(configs)<=20 AND array_position(configs,NULL) IS NULL
 AND NOT EXISTS(SELECT FROM unnest(configs) c WHERE NOT EXISTS(SELECT FROM server_model_policies p
 JOIN model_configurations m ON m.id=p.configuration_id WHERE p.server_id=s AND p.configuration_id=c
 AND (m.private_owner=b.account OR m.private_owner IS NULL AND m.approval_state='approved'))));
 DELETE FROM server_ready_models WHERE server_id=s;
 INSERT INTO server_ready_models SELECT s,c,g,e FROM (SELECT DISTINCT unnest(configs) c) x;
 UPDATE servers SET state=COALESCE(pre_reconciliation_state,state),pre_reconciliation_state=NULL,ready_until=clock_timestamp()+interval '30 seconds',ready_evidence=evidence,connected_until=clock_timestamp()+interval '60 seconds' WHERE id=s;
END $$;

-- Personal route is pinned at admission. Shared routing can select only
-- compatible Shared machines and never silently fail over to a private machine.
ALTER TABLE requests ADD COLUMN intended_server uuid REFERENCES servers(id);
ALTER TABLE requests ADD CONSTRAINT request_personal_target CHECK(reservation_tokens IS NULL OR
 (route_scope='shared' AND intended_server IS NULL) OR
 (route_scope='personal' AND (intended_server IS NOT NULL OR identity_detached)));
CREATE FUNCTION v3_eligible(a accounts,s servers,c uuid,route_name text) RETURNS boolean
 LANGUAGE sql VOLATILE SET search_path=pg_catalog,ownio,pg_temp AS $$
 SELECT a.status='active' AND s.state='enabled' AND s.provisioning_state='ready' AND s.approval_state='approved'
 AND s.ready_until>clock_timestamp() AND s.ready_evidence IS NOT NULL AND s.connected_until>clock_timestamp() AND s.binding IS NOT NULL
 AND EXISTS(SELECT FROM accounts u WHERE u.id=s.account AND u.status='active' AND (u.role='owner' OR u.is_contributor))
 AND EXISTS(SELECT FROM server_ready_models i JOIN server_model_policies p USING(server_id,configuration_id)
 JOIN model_configurations m ON m.id=p.configuration_id
 WHERE i.server_id=s.id AND i.configuration_id=c AND i.credential_generation=s.credential_generation AND i.authorization_epoch=s.authorization_epoch
 AND NOT EXISTS(SELECT FROM controls WHERE m.model_id=ANY(disabled))
 AND ((route_name='personal' AND a.id=s.account AND (a.role='owner' OR a.is_contributor)
 AND p.personal_enabled AND (m.private_owner=a.id OR m.private_owner IS NULL AND m.approval_state='approved'))
 OR (route_name='shared' AND (a.role='owner' OR NOT a.is_contributor OR a.id<>s.account) AND s.sharing_mode='shared' AND p.share_preference AND m.private_owner IS NULL AND m.approval_state='approved')))
 AND NOT EXISTS(SELECT FROM emergency_restrictions WHERE released_at IS NULL AND
 (kind IN ('api_lockdown','scheduling_pause') OR server_id=s.id))
 AND NOT EXISTS(SELECT FROM controls WHERE paused OR operating_mode='platform_maintenance' OR
 (operating_mode='shared_maintenance' AND route_name='shared'))
 $$;
CREATE FUNCTION v3_request_actor(v text,src text) RETURNS accounts
 LANGUAGE plpgsql SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts;
BEGIN
 IF src='playground' THEN RETURN v3_actor(v); END IF;
 PERFORM require_ok(src='api');
 SELECT u.* INTO a FROM credentials k JOIN accounts u ON u.id=k.account WHERE k.verifier=v
 AND k.revoked IS NULL AND (k.expires IS NULL OR k.expires>clock_timestamp()) AND u.status='active';
 PERFORM require_ok(a.id IS NOT NULL); RETURN a;
END $$;
CREATE FUNCTION v3_admit(v text,src text,r uuid,c uuid,route_name text,personal_server uuid DEFAULT NULL) RETURNS text
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts; l limits; k uuid; m model_configurations; ts timestamptz; utc_start timestamptz;
 scope_name text; cap int; n bigint; used bigint; dc int; tc int;
BEGIN PERFORM v3_lock(); a:=v3_request_actor(v,src); ts:=clock_timestamp();
 SELECT * INTO l FROM limits WHERE account=a.id; SELECT * INTO m FROM model_configurations WHERE id=c;
 PERFORM require_ok(m.id IS NOT NULL AND
 ((route_name='personal' AND personal_server IS NOT NULL AND EXISTS(SELECT FROM servers b WHERE b.id=personal_server AND v3_eligible(a,b,c,route_name)))
 OR (route_name='shared' AND personal_server IS NULL AND EXISTS(SELECT FROM servers b WHERE v3_eligible(a,b,c,route_name)))));
 scope_name:=CASE WHEN a.role='owner' THEN 'owner_exempt' WHEN route_name='personal' THEN 'personal_exempt' ELSE 'standard' END;
 cap:=COALESCE(l.rpm,CASE WHEN a.role='owner' THEN 10 WHEN scope_name='personal_exempt' THEN 5 ELSE 3 END);
 PERFORM require_ok((SELECT count(*) FROM requests WHERE account=a.id AND admitted>ts-interval '60 seconds')<cap
 AND NOT EXISTS(SELECT FROM requests WHERE account=a.id AND ended IS NULL)
 AND (SELECT count(*) FROM requests WHERE ended IS NULL)<32);
 IF scope_name='standard' THEN
 utc_start:=date_trunc('day',ts AT TIME ZONE 'UTC') AT TIME ZONE 'UTC';
 SELECT count(*),COALESCE(sum(charged),0) INTO n,used FROM requests WHERE account=a.id AND admitted>=utc_start
 AND (quota_scope='standard' OR quota_scope IS NULL);
 dc:=COALESCE(l.daily,50); tc:=COALESCE(l.tokens,25000);
 PERFORM require_ok(n<dc AND used+5120<=tc);
 IF (n*5<dc*4 AND (n+1)*5>=dc*4) OR (used*5<tc*4 AND (used+5120)*5>=tc*4) THEN
 PERFORM v3_event(a.id,'quota.threshold','account',a.id,a.id); END IF;
 END IF;
 IF src='api' THEN SELECT id INTO k FROM credentials WHERE account=a.id AND verifier=v; END IF;
 INSERT INTO requests(id,account,key_id,model,admitted,outcome,charged,provenance,source,quota_scope,route_scope,configuration_id,reservation_tokens,authorization_verifier,intended_server)
 VALUES(r,a.id,k,m.model_id,ts,'queued',5120,'reserved',src,scope_name,route_name,c,5120,v,personal_server);
 IF k IS NOT NULL THEN UPDATE credentials SET last_inference_at=ts WHERE id=k; END IF;
 RETURN scope_name;
END $$;
CREATE FUNCTION v3_dispatch(r uuid,s uuid,g bigint,e bigint) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE q requests; a accounts; b servers;
BEGIN PERFORM v3_lock(); SELECT * INTO q FROM requests WHERE id=r FOR UPDATE; b:=v3_server_fence(s,g,e);
 PERFORM require_ok(q.outcome='queued' AND q.ended IS NULL AND q.reservation_tokens=5120 AND q.server_id IS NULL);
 a:=v3_request_actor(q.authorization_verifier,q.source);
 PERFORM require_ok(a.id=q.account AND (q.source='playground' OR EXISTS(SELECT FROM credentials WHERE id=q.key_id AND verifier=q.authorization_verifier))
 AND (q.route_scope='shared' OR q.intended_server=s)
 AND (CASE WHEN a.role='owner' THEN 'owner_exempt' WHEN q.route_scope='personal' AND a.is_contributor THEN 'personal_exempt' ELSE 'standard' END)=q.quota_scope
 AND v3_eligible(a,b,q.configuration_id,q.route_scope)
 AND NOT EXISTS(SELECT FROM requests WHERE server_id=s AND ended IS NULL));
 UPDATE requests SET server_id=s,outcome='running',dispatch_generation=g,dispatch_epoch=e WHERE id=r;
END $$;
CREATE FUNCTION v3_settle(r uuid,outcome_name text,p int,c int,charge_kind text,api_status int,error_code text,
 finish text,wall double precision,infer double precision) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE q requests; amount int;
BEGIN PERFORM v3_lock(); SELECT * INTO q FROM requests WHERE id=r FOR UPDATE;
 PERFORM require_ok(q.ended IS NULL AND q.reservation_tokens=5120 AND q.outcome IN ('queued','running')
 AND outcome_name IN ('completed','failed','cancelled','rejected')
 AND (q.outcome='running' OR outcome_name<>'completed')
 AND (p IS NULL OR p BETWEEN 0 AND 4096) AND (c IS NULL OR c BETWEEN 0 AND 1024)
 AND (finish IS NULL OR outcome_name='completed' AND finish IN ('stop','length'))
 AND (error_code IS NULL OR error_code IN ('cancelled','offline','timeout','quota','revoked','fenced','runtime_error','overloaded','invalid_request','unknown_outcome'))
 AND (api_status IS NULL OR (outcome_name='completed' AND api_status BETWEEN 200 AND 299) OR (outcome_name<>'completed' AND api_status BETWEEN 400 AND 599))
 AND (wall IS NULL OR wall>=0 AND wall<'Infinity'::float8)
 AND (infer IS NULL OR infer>=0 AND infer<'Infinity'::float8 AND (wall IS NULL OR infer<=wall))
 AND ((q.outcome='queued' AND charge_kind='released' AND p IS NULL AND c IS NULL)
 OR (q.outcome='running' AND (charge_kind='released' AND outcome_name<>'completed' AND p IS NULL AND c IS NULL OR charge_kind='measured' AND p IS NOT NULL AND c IS NOT NULL OR charge_kind='conservative')))
 AND (outcome_name<>'completed' OR charge_kind IN ('measured','conservative')));
 amount:=CASE charge_kind WHEN 'released' THEN 0 WHEN 'measured' THEN p+c ELSE 5120 END;
 UPDATE requests SET ended=clock_timestamp(),outcome=outcome_name,provenance=charge_kind,charged=amount,
 prompt_tokens=p,completion_tokens=c,status=api_status,code=error_code,finish_reason=finish,
 timings=jsonb_strip_nulls(jsonb_build_object('wall_s',wall,'inference_s',infer)),authorization_verifier=NULL WHERE id=r;
END $$;

-- Management command submission is actor-bound. Only the scoped execution
-- worker can advance the operation and attest the result; acknowledgement
-- never constitutes success.
ALTER TABLE management_operations ADD COLUMN target_account uuid REFERENCES accounts(id), ADD COLUMN observed_artifact_digest varchar(71) CHECK(observed_artifact_digest ~ '^sha256:[0-9a-f]{64}$'), ADD COLUMN evidence_digest char(64) CHECK(evidence_digest ~ '^[0-9a-f]{64}$');
CREATE FUNCTION v3_manage(v text,r uuid,s uuid,op text,c uuid,target uuid,deadline_seconds int) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); b servers; m model_configurations; ts timestamptz:=clock_timestamp(); ev bigint;
BEGIN SELECT * INTO b FROM servers WHERE id=s FOR UPDATE; SELECT * INTO m FROM model_configurations WHERE id=c;
 PERFORM require_ok(v3_hardware_owner(a,b) AND b.approval_state='approved' AND b.provisioning_state='ready'
 AND b.state<>'revoked' AND b.binding IS NOT NULL AND b.connected_until>ts AND deadline_seconds BETWEEN 1 AND 86400
 AND ((op IN ('runtime.start','runtime.stop','runtime.restart') AND c IS NULL AND target IS NULL)
 OR (op IN ('model.download','model.delete','model.load','model.unload') AND m.id IS NOT NULL
 AND (m.private_owner=a.id OR m.private_owner IS NULL AND m.approval_state='approved') AND target IS NULL)
 OR (op='inference.cancel' AND c IS NULL AND EXISTS(SELECT FROM requests WHERE id=target AND server_id=s AND ended IS NULL))));
 INSERT INTO management_operations(id,server_id,requester,credential_generation,authorization_epoch,operation,configuration_id,
 runtime_tag,artifact_digest,target_request_id,target_account,created_at,expires_at,execution_deadline)
 VALUES(r,s,a.id,b.credential_generation,b.authorization_epoch,op,c,m.runtime_tag,m.artifact_digest,target,(SELECT account FROM requests WHERE id=target),ts,
 ts+interval '30 seconds',ts+(30+deadline_seconds)*interval '1 second');
 ev:=v3_event(a.id,'runtime.manage','operation',r,a.id,'private','ok','submission',jsonb_build_object('operation',op));
 IF target IS NOT NULL THEN INSERT INTO audit_accounts(audit_id,account) SELECT ev,account FROM requests WHERE id=target ON CONFLICT DO NOTHING; END IF;
END $$;
CREATE FUNCTION v3_manage_cancel(v text,r uuid) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); j management_operations;
BEGIN SELECT * INTO j FROM management_operations WHERE id=r FOR UPDATE;
 PERFORM require_ok(j.requester=a.id AND j.ended_at IS NULL AND j.cancellation_requested_at IS NULL);
 UPDATE management_operations SET cancellation_requested_at=clock_timestamp(),
 state=CASE WHEN j.dispatched_at IS NULL THEN 'cancelled' ELSE state END,
 ended_at=CASE WHEN j.dispatched_at IS NULL THEN clock_timestamp() END,
 failure_code=CASE WHEN j.dispatched_at IS NULL THEN 'cancelled' END WHERE id=r;
 PERFORM v3_event(a.id,'runtime.cancel','operation',r,a.id,'private');
END $$;
CREATE FUNCTION v3_manage_step(r uuid,g bigint,e bigint,step text,evidence text DEFAULT NULL,failure text DEFAULT NULL,observed_digest text DEFAULT NULL) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE j management_operations; b servers; a accounts; ts timestamptz;
BEGIN PERFORM v3_lock(); SELECT * INTO j FROM management_operations WHERE id=r FOR UPDATE;
 SELECT * INTO b FROM servers WHERE id=j.server_id FOR UPDATE; SELECT * INTO a FROM accounts WHERE id=b.account; ts:=clock_timestamp();
 PERFORM require_ok(j.id IS NOT NULL AND j.ended_at IS NULL AND g=j.credential_generation AND e=j.authorization_epoch);
 IF step='dispatch' THEN
 PERFORM require_ok(j.state='submitted' AND j.dispatched_at IS NULL AND ts<j.expires_at
 AND b.credential_generation=g AND b.authorization_epoch=e AND v3_hardware_owner(a,b) AND b.provisioning_state='ready'
 AND j.cancellation_requested_at IS NULL AND b.connected_until>ts
 AND (j.operation NOT IN ('runtime.stop','runtime.restart','model.delete','model.unload') OR
 NOT EXISTS(SELECT FROM requests WHERE server_id=b.id AND ended IS NULL))
 AND (j.configuration_id IS NULL OR EXISTS(SELECT FROM model_configurations m WHERE m.id=j.configuration_id
 AND (m.private_owner=b.account OR m.private_owner IS NULL AND m.approval_state='approved')))
 AND (j.operation IN ('inference.cancel','runtime.stop') OR NOT EXISTS(SELECT FROM emergency_restrictions WHERE released_at IS NULL AND (server_id=b.id OR scope='platform'))));
 UPDATE management_operations SET dispatched_at=ts WHERE id=r;
 ELSIF step='acknowledge' THEN
 PERFORM require_ok(j.state='submitted' AND j.dispatched_at IS NOT NULL AND ts<=j.execution_deadline AND b.credential_generation=g AND b.authorization_epoch=e);
 UPDATE management_operations SET state='acknowledged',acknowledged_at=ts WHERE id=r;
 ELSIF step='execute' THEN
 PERFORM require_ok(j.state='acknowledged' AND ts<j.execution_deadline AND b.credential_generation=g AND b.authorization_epoch=e AND j.cancellation_requested_at IS NULL);
 UPDATE management_operations SET state='executing',started_at=ts WHERE id=r;
 ELSIF step='uncertain' THEN
 PERFORM require_ok(j.dispatched_at IS NOT NULL AND j.state<>'uncertain');
 UPDATE management_operations SET state='uncertain',uncertain_at=ts,failure_code='unknown_outcome' WHERE id=r;
 ELSIF step='expire' THEN
 PERFORM require_ok(j.state='submitted' AND j.dispatched_at IS NULL AND ts>=j.expires_at);
 UPDATE management_operations SET state='expired',ended_at=ts,failure_code='deadline' WHERE id=r;
 ELSIF step IN ('succeeded','failed','cancelled') THEN
 PERFORM require_ok(evidence ~ '^[0-9a-f]{64}$' AND
 ((j.state='executing' AND ts<=j.execution_deadline AND b.credential_generation=g AND b.authorization_epoch=e)
 OR (j.state='uncertain' AND step<>'succeeded'))
 AND (step<>'succeeded' OR failure IS NULL)
 AND (step='succeeded' OR failure IS NOT NULL)
 AND (step<>'succeeded' OR j.operation<>'inference.cancel' OR EXISTS(SELECT FROM requests WHERE id=j.target_request_id AND ended IS NOT NULL AND outcome='cancelled'))
 AND ((step='succeeded' AND j.operation='model.download' AND observed_digest ~ '^sha256:[0-9a-f]{64}$'
 AND (j.artifact_digest IS NULL OR j.artifact_digest=observed_digest)) OR ((step<>'succeeded' OR j.operation<>'model.download') AND observed_digest IS NULL))
 AND (step<>'cancelled' OR j.cancellation_requested_at IS NOT NULL OR failure='cancelled'));
 UPDATE management_operations SET state=step,ended_at=ts,verified=(step='succeeded'),failure_code=failure,evidence_digest=evidence,observed_artifact_digest=observed_digest,
 reconciled_at=CASE WHEN j.state='uncertain' THEN ts END WHERE id=r;
 PERFORM v3_event(j.requester,'runtime.manage','operation',r,j.requester,'private',step,'verified_outcome');
 ELSE PERFORM require_ok(false); END IF;
END $$;

ALTER TABLE runtime_recovery_incidents ADD COLUMN evidence_digest char(64) CHECK(evidence_digest ~ '^[0-9a-f]{64}$');
CREATE FUNCTION v3_recovery_detect(r uuid,s uuid,g bigint,e bigint,suppression text DEFAULT NULL) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE b servers; ts timestamptz;
BEGIN PERFORM v3_lock(); b:=v3_server_fence(s,g,e); ts:=clock_timestamp();
 IF NOT b.locally_authorized THEN suppression:='opt_out'; END IF;
 IF b.state='revoked' THEN suppression:='revoked'; END IF;
 IF b.state<>'enabled' AND suppression IS NULL THEN suppression:='intentional_shutdown'; END IF;
 IF EXISTS(SELECT FROM controls WHERE paused OR operating_mode='platform_maintenance' OR (operating_mode='shared_maintenance' AND b.sharing_mode='shared'))
 THEN suppression:='authorized_suppression'; END IF;
 IF EXISTS(SELECT FROM emergency_restrictions WHERE (server_id=s OR scope='platform') AND released_at IS NULL) THEN suppression:='emergency_stop'; END IF;
 UPDATE servers SET ready_until=NULL,ready_evidence=NULL WHERE id=s;
 INSERT INTO runtime_recovery_incidents(id,server_id,account,credential_generation,authorization_epoch,detected_at,restart_not_before,
 local_opt_in,suppression_reason,state,outcome)
 VALUES(r,s,b.account,g,e,ts,ts+interval '5 seconds',b.locally_authorized,suppression,
 CASE WHEN suppression IS NULL THEN 'waiting' ELSE 'suppressed' END,CASE WHEN suppression IS NOT NULL THEN 'suppressed' END);
END $$;
CREATE FUNCTION v3_recovery_step(r uuid,g bigint,e bigint,step text,evidence text DEFAULT NULL) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE j runtime_recovery_incidents; b servers; ts timestamptz;
BEGIN PERFORM v3_lock(); SELECT * INTO j FROM runtime_recovery_incidents WHERE id=r FOR UPDATE;
 SELECT * INTO b FROM servers WHERE id=j.server_id; ts:=clock_timestamp();
 PERFORM require_ok(j.id IS NOT NULL AND j.resolved_at IS NULL AND b.credential_generation=g AND b.authorization_epoch=e);
 IF step='claim' THEN
 PERFORM require_ok(j.state='waiting' AND j.attempt_started_at IS NULL AND ts>=j.restart_not_before
 AND j.credential_generation=g AND j.authorization_epoch=e AND b.locally_authorized
 AND b.state='enabled' AND b.provisioning_state='ready'
 AND EXISTS(SELECT FROM accounts a WHERE a.id=b.account AND a.status='active' AND (a.role='owner' OR a.is_contributor))
 AND NOT EXISTS(SELECT FROM controls WHERE paused OR operating_mode='platform_maintenance' OR (operating_mode='shared_maintenance' AND b.sharing_mode='shared'))
 AND NOT EXISTS(SELECT FROM emergency_restrictions WHERE released_at IS NULL AND (server_id=b.id OR scope='platform')));
 UPDATE runtime_recovery_incidents SET state='attempting',attempt_started_at=ts WHERE id=r;
 ELSIF step='validate' THEN
 PERFORM require_ok(j.state='attempting' AND j.credential_generation=g AND j.authorization_epoch=e AND evidence ~ '^[0-9a-f]{64}$');
 UPDATE runtime_recovery_incidents SET state='validating',attempt_finished_at=ts,evidence_digest=evidence WHERE id=r;
 ELSIF step IN ('restart_failed','readiness_failed','uncertain') THEN
 PERFORM require_ok(j.state IN ('waiting','attempting','validating'));
 UPDATE runtime_recovery_incidents SET state='critical',outcome=step WHERE id=r;
 PERFORM v3_event(b.account,'runtime.critical','incident',r,b.account,'private','failed','verified_outcome');
 ELSIF step IN ('automatic_recovered','manual_recovered','retired') THEN
 PERFORM require_ok(evidence ~ '^[0-9a-f]{64}$' AND
 ((step='retired' AND b.provisioning_state='deregistered' AND b.binding IS NULL)
 OR (b.ready_until>ts AND (step='manual_recovered' OR step='automatic_recovered' AND j.state='validating' AND j.credential_generation=g AND j.authorization_epoch=e))));
 UPDATE runtime_recovery_incidents SET state='resolved',outcome=step,resolved_at=ts,
 readiness_verified_at=CASE WHEN step<>'retired' THEN ts END,evidence_digest=evidence WHERE id=r;
 PERFORM v3_event(b.account,'runtime.recovery','incident',r,b.account,'private','ok','verified_outcome');
 ELSE PERFORM require_ok(false); END IF;
END $$;

-- Durable restrictions and one-shot effects are distinct. Evidence for release
-- is attested by the worker with current fencing, then consumed by the actor.
ALTER TABLE emergency_restrictions ADD COLUMN health_evidence char(64) CHECK(health_evidence ~ '^[0-9a-f]{64}$'),
 ADD COLUMN health_generation bigint, ADD COLUMN health_epoch bigint;
ALTER TABLE emergency_commands ADD COLUMN dispatched_at timestamptz,
 ADD COLUMN evidence_digest char(64) CHECK(evidence_digest ~ '^[0-9a-f]{64}$');
CREATE FUNCTION v3_emergency_authorized(a accounts,scope_name text,b servers) RETURNS boolean
 LANGUAGE sql SET search_path=pg_catalog AS $$
 SELECT a.status='active' AND ((scope_name='platform' AND a.role='owner' AND b.id IS NULL)
 OR (scope_name='owner_server' AND a.role='owner' AND b.id IS NOT NULL)
 OR (scope_name='contributor_server' AND a.is_contributor AND a.id=b.account)) $$;
CREATE FUNCTION v3_restrict(v text,r uuid,scope_name text,s uuid,kind_name text) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); b servers; event bigint; ts timestamptz:=clock_timestamp();
BEGIN SELECT * INTO b FROM servers WHERE id=s FOR UPDATE;
 PERFORM require_ok(v3_emergency_authorized(a,scope_name,b) AND (s IS NULL)=(scope_name='platform'));
 event:=v3_event(a.id,'emergency.control','restriction',r,b.account,
 CASE WHEN s IS NULL THEN 'platform' ELSE 'private' END,'ok','mutation',jsonb_build_object('kind',kind_name));
 INSERT INTO emergency_restrictions(id,actor,scope,server_id,server_account,kind,confirmed_at,activated_at,activation_audit_id)
 VALUES(r,a.id,scope_name,s,b.account,kind_name,ts,ts,event);
 IF s IS NOT NULL THEN PERFORM v3_fence_server(s); END IF;
END $$;
CREATE FUNCTION v3_restrict_health(r uuid,g bigint,e bigint,evidence text) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE j emergency_restrictions; b servers;
BEGIN PERFORM v3_lock(); SELECT * INTO j FROM emergency_restrictions WHERE id=r FOR UPDATE;
 PERFORM require_ok(j.id IS NOT NULL AND j.released_at IS NULL AND evidence ~ '^[0-9a-f]{64}$');
 IF j.server_id IS NOT NULL THEN b:=v3_server_fence(j.server_id,g,e); ELSE PERFORM require_ok(g IS NULL AND e IS NULL); END IF;
 UPDATE emergency_restrictions SET health_verified_at=clock_timestamp(),health_evidence=evidence,health_generation=g,health_epoch=e WHERE id=r;
END $$;
CREATE FUNCTION v3_release(v text,r uuid) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); j emergency_restrictions; b servers; event bigint;
BEGIN SELECT * INTO j FROM emergency_restrictions WHERE id=r FOR UPDATE; SELECT * INTO b FROM servers WHERE id=j.server_id;
 PERFORM require_ok(j.released_at IS NULL AND v3_emergency_authorized(a,j.scope,b)
 AND j.health_verified_at>clock_timestamp()-interval '30 seconds' AND j.health_evidence IS NOT NULL
 AND (j.server_id IS NULL OR (j.health_generation=b.credential_generation AND j.health_epoch=b.authorization_epoch)));
 event:=v3_event(a.id,'emergency.control','restriction',r,b.account,
 CASE WHEN b.id IS NULL THEN 'platform' ELSE 'private' END,'ok','verified_outcome',jsonb_build_object('kind',j.kind));
 UPDATE emergency_restrictions SET released_at=clock_timestamp(),released_by=a.id,release_audit_id=event WHERE id=r;
 IF b.id IS NOT NULL THEN PERFORM v3_fence_server(b.id); END IF;
END $$;
CREATE FUNCTION v3_emergency_submit(v text,r uuid,scope_name text,s uuid,kind_name text,restriction uuid DEFAULT NULL) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); b servers; event bigint; ts timestamptz:=clock_timestamp();
BEGIN SELECT * INTO b FROM servers WHERE id=s FOR UPDATE;
 PERFORM require_ok(v3_emergency_authorized(a,scope_name,b) AND (s IS NULL)=(scope_name='platform')
 AND (restriction IS NULL OR EXISTS(SELECT FROM emergency_restrictions WHERE id=restriction AND scope=scope_name AND server_id IS NOT DISTINCT FROM s AND released_at IS NULL))
 AND (kind_name<>'runtime_stop' OR EXISTS(SELECT FROM emergency_restrictions WHERE id=restriction AND kind='runtime_stop')));
 event:=v3_event(a.id,'emergency.control','command',r,b.account,
 CASE WHEN s IS NULL THEN 'platform' ELSE 'private' END,'ok','submission',jsonb_build_object('kind',kind_name));
 INSERT INTO emergency_commands(id,actor,scope,server_id,server_account,restriction_id,kind,credential_generation,authorization_epoch,
 confirmed_at,created_at,expires_at,state,audit_id)
 VALUES(r,a.id,scope_name,s,b.account,restriction,kind_name,b.credential_generation,b.authorization_epoch,ts,ts,ts+interval '5 minutes','submitted',event);
 INSERT INTO emergency_targets(command_id,request_id,account,server_id)
 SELECT r,q.id,q.account,q.server_id FROM requests q WHERE q.ended IS NULL AND
 ((kind_name='cancel_queued' AND q.outcome='queued' AND (s IS NULL OR q.intended_server=s))
 OR (kind_name IN ('cancel_active','runtime_stop') AND q.outcome='running' AND (s IS NULL OR q.server_id=s)));
 INSERT INTO audit_accounts SELECT DISTINCT event,account FROM emergency_targets WHERE command_id=r ON CONFLICT DO NOTHING;
END $$;
CREATE FUNCTION v3_emergency_step(r uuid,g bigint,e bigint,step text,evidence text DEFAULT NULL) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE j emergency_commands; b servers; ts timestamptz; fresh boolean;
BEGIN PERFORM v3_lock(); SELECT * INTO j FROM emergency_commands WHERE id=r FOR UPDATE; SELECT * INTO b FROM servers WHERE id=j.server_id; ts:=clock_timestamp();
 PERFORM require_ok(j.id IS NOT NULL AND j.ended_at IS NULL AND j.credential_generation IS NOT DISTINCT FROM g AND j.authorization_epoch IS NOT DISTINCT FROM e);
 fresh:=j.server_id IS NULL OR (b.credential_generation=g AND b.authorization_epoch=e);
 IF step='dispatch' THEN
 PERFORM require_ok(j.state='submitted' AND j.dispatched_at IS NULL AND ts<j.expires_at AND fresh
 AND EXISTS(SELECT FROM accounts a WHERE a.id=j.actor AND v3_emergency_authorized(a,j.scope,b)));
 UPDATE emergency_commands SET dispatched_at=ts WHERE id=r;
 ELSIF step='acknowledge' THEN
 PERFORM require_ok(j.state='submitted' AND j.dispatched_at IS NOT NULL AND ts<j.expires_at AND fresh);
 UPDATE emergency_commands SET state='acknowledged',acknowledged_at=ts WHERE id=r;
 ELSIF step='uncertain' THEN
 PERFORM require_ok(j.dispatched_at IS NOT NULL AND j.state<>'uncertain');
 UPDATE emergency_commands SET state='uncertain' WHERE id=r;
 ELSIF step='expire' THEN
 PERFORM require_ok(j.dispatched_at IS NULL AND ts>=j.expires_at);
 UPDATE emergency_commands SET state='expired',ended_at=ts WHERE id=r;
 ELSIF step IN ('succeeded','failed') THEN
 PERFORM require_ok(evidence ~ '^[0-9a-f]{64}$' AND j.dispatched_at IS NOT NULL AND
 ((j.state='acknowledged' AND fresh AND ts<=j.expires_at) OR j.state='uncertain' AND step='failed')
 AND (step='failed' OR NOT EXISTS(SELECT FROM emergency_targets t LEFT JOIN requests q ON q.id=t.request_id
 WHERE t.command_id=r AND (q.id IS NULL OR q.ended IS NULL))));
 IF step='succeeded' THEN UPDATE emergency_targets x SET verified_at=ts,terminal_outcome=q.outcome FROM requests q WHERE x.command_id=r AND q.id=x.request_id; END IF;
 UPDATE emergency_commands SET state=step,ended_at=ts,evidence_digest=evidence,verified_at=CASE WHEN step='succeeded' THEN ts END WHERE id=r;
 PERFORM v3_event(j.actor,'emergency.control','command',r,j.server_account,
 CASE WHEN j.server_id IS NULL THEN 'platform' ELSE 'private' END,step,'verified_outcome');
 ELSE PERFORM require_ok(false); END IF;
END $$;
CREATE FUNCTION v3_control(v text,mode_name text,registration_enabled boolean,scheduling_paused boolean) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN PERFORM require_ok(a.role='owner' AND mode_name IN ('normal','shared_maintenance','platform_maintenance')
 AND registration_enabled IS NOT NULL AND scheduling_paused IS NOT NULL);
 UPDATE controls SET operating_mode=mode_name,maintenance=(mode_name='platform_maintenance'),registration=registration_enabled,paused=scheduling_paused;
 PERFORM v3_event(a.id,'maintenance.change','platform',NULL,NULL,'platform','ok','mutation',jsonb_build_object('mode',mode_name));
END $$;
CREATE FUNCTION v3_notifications(v text) RETURNS SETOF notifications LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN RETURN QUERY SELECT * FROM notifications WHERE account=a.id ORDER BY created_at DESC; END $$;
CREATE FUNCTION v3_notification_read(v text,n uuid) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN UPDATE notifications SET read_at=COALESCE(read_at,clock_timestamp()) WHERE id=n AND account=a.id; PERFORM require_ok(FOUND); END $$;

-- Archive retains per-requester contributions, including independent charge
-- totals and exact sample counts. Time bucketing is explicitly UTC.
ALTER TABLE analytics_daily ADD CONSTRAINT analytics_counts CHECK(requests>0 AND charged>=0
 AND measured_samples BETWEEN 0 AND requests AND wall_samples BETWEEN 0 AND requests AND inference_samples BETWEEN 0 AND requests
 AND (measured_samples=0)=(measured_tokens IS NULL) AND (wall_samples=0)=(wall_sum IS NULL)
 AND (inference_samples=0)=(inference_sum IS NULL));
CREATE FUNCTION v3_valid_time(j jsonb,k text) RETURNS double precision
 LANGUAGE plpgsql IMMUTABLE SET search_path=pg_catalog AS $$
DECLARE r double precision;
BEGIN
 IF jsonb_typeof(j->k)<>'number' THEN RETURN NULL; END IF;
 r:=(j->>k)::double precision;
 IF r>=0 AND r<'Infinity'::float8 THEN RETURN r; END IF; RETURN NULL;
 EXCEPTION WHEN numeric_value_out_of_range OR invalid_text_representation THEN RETURN NULL;
END $$;
CREATE VIEW request_daily_facts AS
 SELECT (admitted AT TIME ZONE 'UTC')::date AS day,account,key_id,server_id,configuration_id,model,source,outcome,route_scope,quota_scope,provenance,
 count(*) requests,sum(prompt_tokens) input_tokens,sum(completion_tokens) output_tokens,
 sum(prompt_tokens::bigint+completion_tokens) measured_tokens,count(prompt_tokens::bigint+completion_tokens) measured_samples,
 sum(charged) charged,sum(v3_valid_time(timings,'wall_s')) wall_sum,count(v3_valid_time(timings,'wall_s')) wall_samples,
 sum(v3_valid_time(timings,'inference_s')) inference_sum,count(v3_valid_time(timings,'inference_s')) inference_samples
 FROM requests GROUP BY 1,2,3,4,5,6,7,8,9,10,11
 UNION ALL
 SELECT day,account,key_id,server_id,configuration_id,model,source,outcome,route_scope,quota_scope,provenance,
 requests,input_tokens,output_tokens,measured_tokens,measured_samples,charged,wall_sum,wall_samples,inference_sum,inference_samples FROM analytics_daily;
CREATE FUNCTION v3_archive(batch int DEFAULT 1000) RETURNS int
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE count_rows int; cutoff timestamptz;
BEGIN PERFORM v3_lock(); PERFORM require_ok(batch BETWEEN 1 AND 10000); cutoff:=clock_timestamp()-interval '90 days';
 WITH picked AS (SELECT id FROM requests q WHERE ended<cutoff AND admitted<cutoff
 AND NOT EXISTS(SELECT FROM emergency_targets t JOIN emergency_commands j ON j.id=t.command_id WHERE t.request_id=q.id AND j.ended_at IS NULL)
 AND NOT EXISTS(SELECT FROM management_operations j WHERE j.target_request_id=q.id AND j.ended_at IS NULL)
 ORDER BY ended,id LIMIT batch),
 gone AS (DELETE FROM requests q USING picked p WHERE q.id=p.id RETURNING q.*),
 inserted AS (
 INSERT INTO analytics_daily(day,account,key_id,server_id,configuration_id,model,source,outcome,route_scope,quota_scope,provenance,
 requests,input_tokens,output_tokens,measured_tokens,measured_samples,charged,wall_sum,wall_samples,inference_sum,inference_samples)
 SELECT (admitted AT TIME ZONE 'UTC')::date,account,key_id,server_id,configuration_id,model,source,outcome,route_scope,quota_scope,provenance,
 count(*),sum(prompt_tokens),sum(completion_tokens),sum(prompt_tokens::bigint+completion_tokens),count(prompt_tokens::bigint+completion_tokens),
 sum(charged),sum(v3_valid_time(timings,'wall_s')),count(v3_valid_time(timings,'wall_s')),
 sum(v3_valid_time(timings,'inference_s')),count(v3_valid_time(timings,'inference_s'))
 FROM gone GROUP BY 1,2,3,4,5,6,7,8,9,10,11 RETURNING requests)
 SELECT COALESCE(sum(requests),0) INTO count_rows FROM inserted; RETURN count_rows;
END $$;
-- Personal analytics are complete across recent and archived batches; the
-- infrastructure projection deliberately omits requester and credential IDs.
CREATE FUNCTION v3_personal_daily(v text,from_day date,to_day date) RETURNS SETOF analytics_daily
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN PERFORM require_ok(from_day<=to_day AND to_day-from_day<=366);
 RETURN QUERY SELECT NULL::bigint,f.day,f.account,f.key_id,f.server_id,f.configuration_id,f.model,f.source,f.outcome,f.route_scope,f.quota_scope,f.provenance,
 sum(f.requests)::bigint,sum(f.input_tokens)::bigint,sum(f.output_tokens)::bigint,sum(f.measured_tokens)::bigint,
 sum(f.measured_samples)::bigint,sum(f.charged)::bigint,sum(f.wall_sum),sum(f.wall_samples)::bigint,sum(f.inference_sum),sum(f.inference_samples)::bigint
 FROM request_daily_facts f WHERE f.account=a.id AND f.day BETWEEN from_day AND to_day GROUP BY 2,3,4,5,6,7,8,9,10,11,12;
END $$;
CREATE FUNCTION v3_fleet_daily(v text,from_day date,to_day date,s uuid DEFAULT NULL)
 RETURNS TABLE(day date,server_id uuid,configuration_id uuid,model text,source text,outcome text,route_scope text,provenance text,
 requests bigint,measured_tokens bigint,measured_samples bigint,charged bigint,wall_sum double precision,wall_samples bigint,
 inference_sum double precision,inference_samples bigint)
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN PERFORM require_ok(from_day<=to_day AND to_day-from_day<=366 AND
 (a.role='owner' OR a.is_contributor OR v3_can(a,'analytics.view')));
 RETURN QUERY SELECT f.day,f.server_id,f.configuration_id,f.model,f.source,f.outcome,f.route_scope,f.provenance,
 sum(f.requests)::bigint,sum(f.measured_tokens)::bigint,sum(f.measured_samples)::bigint,sum(f.charged)::bigint,
 sum(f.wall_sum),sum(f.wall_samples)::bigint,sum(f.inference_sum),sum(f.inference_samples)::bigint
 FROM request_daily_facts f LEFT JOIN servers b ON b.id=f.server_id
 WHERE f.day BETWEEN from_day AND to_day AND (s IS NULL OR f.server_id=s)
 AND (a.role='owner' OR (a.is_contributor AND b.account=a.id) OR
 (v3_can(a,'analytics.view') AND f.route_scope='shared' AND b.sharing_mode='shared'))
 GROUP BY 1,2,3,4,5,6,7,8;
END $$;

-- Purge intentionally uses exact typed relationships only. Historic unknowns
-- are quarantined from delegated reads; exact known actor/target/adopt links
-- remain attached even when an action's payload could not be classified.
CREATE TABLE legacy_audit_review(
 audit_id bigint PRIMARY KEY REFERENCES audit(id) ON DELETE CASCADE,
 reviewed_at timestamptz NOT NULL DEFAULT clock_timestamp(), evidence_digest char(64) NOT NULL CHECK(evidence_digest ~ '^[0-9a-f]{64}$')
);
CREATE FUNCTION v3_review_legacy(v text,event_id bigint,subjects uuid[],evidence text) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN PERFORM require_ok(a.role='owner' AND cardinality(subjects)<=8 AND array_position(subjects,NULL) IS NULL
 AND evidence ~ '^[0-9a-f]{64}$' AND EXISTS(SELECT FROM audit WHERE id=event_id AND contract_version=1 AND NOT attribution_complete));
 INSERT INTO legacy_audit_review(audit_id,evidence_digest) VALUES(event_id,evidence);
 INSERT INTO audit_accounts SELECT event_id,s FROM (SELECT DISTINCT unnest(subjects) s) x ON CONFLICT DO NOTHING;
END $$;
CREATE FUNCTION v3_audit_feed(v text,before_id bigint DEFAULT NULL,n int DEFAULT 50)
 RETURNS TABLE(id bigint,actor uuid,action varchar,target_kind text,target_uuid uuid,visibility text,result varchar,at timestamptz,changes jsonb,event_stage text)
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN PERFORM require_ok(v3_can(a,'audit.view') AND n BETWEEN 1 AND 100);
 RETURN QUERY SELECT j.id,j.actor,j.action,j.target_kind,j.target_uuid,j.visibility,j.result,j.at,j.changes,j.event_stage
 FROM audit j WHERE j.attribution_complete AND (before_id IS NULL OR j.id<before_id)
 AND (a.role='owner' OR j.visibility IN ('shared','platform') AND j.target_kind NOT IN ('account','credential','enrollment','incident'))
 ORDER BY j.id DESC LIMIT n;
END $$;
-- Request detail projection excludes all verifiers and strips legacy timing keys.
CREATE FUNCTION v3_history(v text,before_time timestamptz,before_id uuid,n int DEFAULT 50)
 RETURNS TABLE(id uuid,key_id uuid,server_id uuid,configuration_id uuid,model text,source text,route_scope text,quota_scope text,
 admitted timestamptz,ended timestamptz,outcome text,charged int,provenance text,prompt_tokens int,completion_tokens int,
 code varchar,status int,wall_s double precision,inference_s double precision)
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN PERFORM require_ok(n BETWEEN 1 AND 100 AND (before_time IS NULL)=(before_id IS NULL));
 RETURN QUERY SELECT q.id,q.key_id,q.server_id,q.configuration_id,q.model,q.source,q.route_scope,q.quota_scope,q.admitted,q.ended,
 q.outcome,q.charged,q.provenance,q.prompt_tokens,q.completion_tokens,q.code,q.status,v3_valid_time(q.timings,'wall_s'),v3_valid_time(q.timings,'inference_s')
 FROM requests q WHERE q.account=a.id AND (before_time IS NULL OR (q.admitted,q.id)<(before_time,before_id))
 ORDER BY q.admitted DESC,q.id DESC LIMIT n;
END $$;
CREATE FUNCTION v3_models(v text) RETURNS SETOF model_configurations
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN RETURN QUERY SELECT * FROM model_configurations WHERE private_owner=a.id OR private_owner IS NULL AND (approval_state='approved' OR a.role='owner'); END $$;
CREATE FUNCTION v3_servers(v text)
 RETURNS TABLE(id uuid,account uuid,label varchar,hardware jsonb,state text,sharing_mode text,approval_state text,provisioning_state text,ready_until timestamptz)
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN RETURN QUERY SELECT b.id,b.account,b.label,b.hardware,b.state,b.sharing_mode,b.approval_state,b.provisioning_state,b.ready_until
 FROM servers b WHERE b.account=a.id OR a.role='owner' OR (b.sharing_mode='shared' AND v3_can(a,'servers.view_shared')); END $$;
CREATE FUNCTION v3_incidents(v text) RETURNS SETOF runtime_recovery_incidents
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN RETURN QUERY SELECT * FROM runtime_recovery_incidents WHERE account=a.id AND resolved_at IS NULL; END $$;

-- Retirement is not a claim that a runtime was restarted or stopped. Once
-- external deregistration has been attested and work drained, a local
-- restriction has no remaining executable target; preserve this fact until
-- purge. The trusted worker, not a deleting user's revoked session, attests it.
CREATE FUNCTION v3_retire_restriction(r uuid,evidence text) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE j emergency_restrictions; b servers; ts timestamptz;
BEGIN PERFORM v3_lock(); SELECT * INTO j FROM emergency_restrictions WHERE id=r FOR UPDATE;
 SELECT * INTO b FROM servers WHERE id=j.server_id; ts:=clock_timestamp();
 PERFORM require_ok(j.released_at IS NULL AND b.state='revoked' AND b.provisioning_state='deregistered' AND b.binding IS NULL
 AND evidence ~ '^[0-9a-f]{64}$' AND NOT EXISTS(SELECT FROM requests WHERE server_id=b.id AND ended IS NULL));
 UPDATE emergency_restrictions SET released_at=ts,released_by=j.actor,health_verified_at=ts,health_evidence=evidence,
 health_generation=b.credential_generation,health_epoch=b.authorization_epoch WHERE id=r;
END $$;
CREATE FUNCTION v3_purge(t uuid) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts; owned uuid[]; configs uuid[]; reqs uuid[]; cmds uuid[]; audit_ids bigint[];
BEGIN PERFORM v3_lock(); SELECT * INTO a FROM accounts WHERE id=t FOR UPDATE;
 PERFORM require_ok(a.role<>'owner' AND a.status='deleting' AND a.deletion_deadline<=clock_timestamp());
 SELECT COALESCE(array_agg(id),'{}') INTO owned FROM servers WHERE account=t;
 SELECT COALESCE(array_agg(id),'{}') INTO configs FROM model_configurations WHERE private_owner=t;
 PERFORM require_ok(NOT EXISTS(SELECT FROM requests WHERE ended IS NULL AND
 (account=t OR server_id=ANY(owned) OR intended_server=ANY(owned) OR configuration_id=ANY(configs)))
 AND NOT EXISTS(SELECT FROM server_registry_operations WHERE account=t AND ended_at IS NULL)
 AND NOT EXISTS(SELECT FROM registry_orphans WHERE server_id=ANY(owned) AND registry_removed_at IS NULL)
 AND NOT EXISTS(SELECT FROM management_operations WHERE (requester=t OR server_id=ANY(owned) OR configuration_id=ANY(configs)
 OR target_account=t OR target_request_id IN (SELECT id FROM requests WHERE account=t)) AND ended_at IS NULL)
 AND NOT EXISTS(SELECT FROM runtime_recovery_incidents WHERE account=t AND resolved_at IS NULL)
 AND NOT EXISTS(SELECT FROM emergency_restrictions WHERE (actor=t OR server_account=t OR released_by=t) AND released_at IS NULL)
 AND NOT EXISTS(SELECT FROM emergency_commands j WHERE j.ended_at IS NULL AND (j.actor=t OR j.server_account=t
 OR EXISTS(SELECT FROM emergency_targets x WHERE x.command_id=j.id AND (x.account=t OR x.server_id=ANY(owned)))))
 AND NOT EXISTS(SELECT FROM servers b WHERE b.account=t AND
 (b.state<>'revoked' OR b.provisioning_state<>'deregistered' OR b.binding IS NOT NULL
 OR NOT EXISTS(SELECT FROM account_purge_registry p JOIN server_registry_operations j ON j.id=p.registry_operation
 WHERE p.account=t AND p.server_id=b.id AND p.credential_generation=b.credential_generation
 AND p.authorization_epoch=b.authorization_epoch AND p.reconciled_at>=a.deletion_deadline
 AND j.state='complete' AND j.operation='purge' AND j.account=t AND j.server_id=b.id
 AND j.target_generation=b.credential_generation AND j.authorization_epoch=b.authorization_epoch
 AND j.expected_binding IS NULL AND j.evidence_digest=p.evidence_digest))));
 SELECT COALESCE(array_agg(id),'{}') INTO reqs FROM requests WHERE account=t;
 SELECT COALESCE(array_agg(id),'{}') INTO cmds FROM emergency_commands j WHERE actor=t OR server_account=t OR
 restriction_id IN (SELECT id FROM emergency_restrictions WHERE actor=t OR server_account=t OR released_by=t)
 OR EXISTS(SELECT FROM emergency_targets x WHERE x.command_id=j.id AND (x.account=t OR x.server_id=ANY(owned)));
 -- Preserve exact foreign accounting, including legacy NULL classifications.
 -- The legacy alias isn't assumed independent; use a neutral alias on detach
 -- unless a surviving independently reviewed global configuration proves it.
 UPDATE requests SET model=CASE WHEN EXISTS(SELECT FROM model_configurations m WHERE m.id=requests.configuration_id AND m.private_owner IS NULL) THEN model ELSE '[detached]' END,
 configuration_id=CASE WHEN configuration_id=ANY(configs) THEN NULL ELSE configuration_id END,
 server_id=CASE WHEN server_id=ANY(owned) THEN NULL ELSE server_id END,
 intended_server=CASE WHEN intended_server=ANY(owned) THEN NULL ELSE intended_server END,
 dispatch_generation=NULL,dispatch_epoch=NULL,identity_detached=true
 WHERE account<>t AND (server_id=ANY(owned) OR intended_server=ANY(owned) OR configuration_id=ANY(configs));
 UPDATE analytics_daily SET model=CASE WHEN EXISTS(SELECT FROM model_configurations m WHERE m.id=analytics_daily.configuration_id AND m.private_owner IS NULL) THEN model ELSE '[detached]' END,
 configuration_id=CASE WHEN configuration_id=ANY(configs) THEN NULL ELSE configuration_id END,
 server_id=CASE WHEN server_id=ANY(owned) THEN NULL ELSE server_id END
 WHERE account<>t AND (server_id=ANY(owned) OR configuration_id=ANY(configs));
 SELECT COALESCE(array_agg(DISTINCT j.id),'{}') INTO audit_ids FROM audit j WHERE j.actor=t OR
 EXISTS(SELECT FROM audit_accounts l WHERE l.audit_id=j.id AND l.account=t)
 OR j.target_kind='server' AND j.target_uuid=ANY(owned)
 OR j.target_kind='configuration' AND j.target_uuid=ANY(configs)
 OR j.target_kind='operation' AND EXISTS(SELECT FROM management_operations p WHERE p.id=j.target_uuid AND (p.requester=t OR p.target_account=t OR p.target_request_id=ANY(reqs)))
 OR j.target_kind='incident' AND EXISTS(SELECT FROM runtime_recovery_incidents p WHERE p.id=j.target_uuid AND p.account=t)
 OR j.target_kind='command' AND j.target_uuid=ANY(cmds)
 OR j.target_kind='restriction' AND EXISTS(SELECT FROM emergency_restrictions p WHERE p.id=j.target_uuid AND (p.actor=t OR p.server_account=t OR p.released_by=t));
 DELETE FROM notifications WHERE account=t OR subject_account=t OR server_id=ANY(owned)
 OR audit_id=ANY(audit_ids) OR incident_id IN (SELECT id FROM runtime_recovery_incidents WHERE account=t);
 DELETE FROM emergency_commands WHERE id=ANY(cmds);
 DELETE FROM emergency_restrictions WHERE actor=t OR server_account=t OR released_by=t;
 DELETE FROM management_operations WHERE requester=t OR server_id=ANY(owned) OR configuration_id=ANY(configs) OR target_account=t OR target_request_id=ANY(reqs);
 DELETE FROM runtime_recovery_incidents WHERE account=t;
 DELETE FROM server_enrollments WHERE account=t;
 DELETE FROM account_purge_registry WHERE account=t;
 DELETE FROM server_registry_operations WHERE account=t;
 DELETE FROM registry_orphans WHERE server_id=ANY(owned);
 DELETE FROM server_ready_models WHERE server_id=ANY(owned) OR configuration_id=ANY(configs);
 DELETE FROM server_model_policies WHERE server_id=ANY(owned) OR configuration_id=ANY(configs);
 DELETE FROM requests WHERE account=t;
 DELETE FROM analytics_daily WHERE account=t;
 DELETE FROM model_review_requests WHERE account=t OR private_configuration=ANY(configs);
 DELETE FROM model_configurations WHERE private_owner=t;
 INSERT INTO retired_machine_commitments SELECT sha256(convert_to(id::text,'UTF8')) FROM servers WHERE account=t ON CONFLICT DO NOTHING;
 INSERT INTO retired_machine_commitments SELECT decode(hardware_digest,'hex') FROM servers WHERE account=t AND hardware_digest IS NOT NULL ON CONFLICT DO NOTHING;
 DELETE FROM servers WHERE account=t;
 DELETE FROM audit WHERE id=ANY(audit_ids);
 DELETE FROM limits WHERE account=t;
 DELETE FROM applications WHERE account=t;
 DELETE FROM sessions WHERE account=t;
 DELETE FROM credentials WHERE account=t;
 DELETE FROM accounts WHERE id=t;
 PERFORM require_ok(FOUND);
END $$;

-- All cleanup is bounded and shares the mutation lock with admission/recovery.
-- For operations proved never dispatched the terminal state itself is evidence;
-- dispatched operations require trusted terminal evidence. Never expire an
-- unresolved/uncertain execution because of age alone.
CREATE FUNCTION v3_retention(batch int DEFAULT 1000) RETURNS jsonb
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE ts timestamptz; n int; result jsonb;
BEGIN PERFORM v3_lock(); PERFORM require_ok(batch BETWEEN 1 AND 10000); ts:=clock_timestamp();
 n:=v3_archive(batch); result:=jsonb_build_object('archived',n);
 UPDATE server_enrollments SET state='expired',invalidated_at=ts,terminal_at=ts WHERE id IN
 (SELECT id FROM server_enrollments WHERE state='issued' AND expires_at<=ts ORDER BY expires_at LIMIT batch);
 GET DIAGNOSTICS n=ROW_COUNT; result:=result||jsonb_build_object('expired_enrollments',n);
 DELETE FROM notifications WHERE id IN (SELECT id FROM notifications WHERE created_at<ts-interval '30 days' ORDER BY created_at LIMIT batch);
 GET DIAGNOSTICS n=ROW_COUNT; result:=result||jsonb_build_object('notifications',n);
 DELETE FROM audit WHERE id IN (SELECT id FROM audit WHERE at<ts-interval '180 days' ORDER BY at LIMIT batch);
 GET DIAGNOSTICS n=ROW_COUNT; result:=result||jsonb_build_object('audit',n);
 DELETE FROM sessions WHERE verifier IN (SELECT verifier FROM sessions s WHERE LEAST(expires,COALESCE(revoked,'infinity'))<ts-interval '1 day'
 AND NOT EXISTS(SELECT FROM requests q WHERE q.ended IS NULL AND q.source='playground' AND q.authorization_verifier=s.verifier) LIMIT batch);
 GET DIAGNOSTICS n=ROW_COUNT; result:=result||jsonb_build_object('sessions',n);
 DELETE FROM management_operations WHERE id IN (SELECT id FROM management_operations
 WHERE ended_at<ts-interval '90 days' AND (dispatched_at IS NULL OR evidence_digest IS NOT NULL) ORDER BY ended_at LIMIT batch);
 GET DIAGNOSTICS n=ROW_COUNT; result:=result||jsonb_build_object('operations',n);
 DELETE FROM runtime_recovery_incidents WHERE id IN (SELECT j.id FROM runtime_recovery_incidents j WHERE resolved_at<ts-interval '180 days'
 AND NOT EXISTS(SELECT FROM notifications WHERE incident_id=j.id) ORDER BY resolved_at LIMIT batch);
 GET DIAGNOSTICS n=ROW_COUNT; result:=result||jsonb_build_object('incidents',n);
 DELETE FROM emergency_commands WHERE id IN (SELECT id FROM emergency_commands WHERE ended_at<ts-interval '180 days'
 AND (dispatched_at IS NULL OR evidence_digest IS NOT NULL) ORDER BY ended_at LIMIT batch);
 GET DIAGNOSTICS n=ROW_COUNT; result:=result||jsonb_build_object('commands',n);
 DELETE FROM emergency_restrictions WHERE id IN (SELECT j.id FROM emergency_restrictions j WHERE released_at<ts-interval '180 days'
 AND NOT EXISTS(SELECT FROM emergency_commands WHERE restriction_id=j.id) ORDER BY released_at LIMIT batch);
 GET DIAGNOSTICS n=ROW_COUNT; result:=result||jsonb_build_object('restrictions',n);
 DELETE FROM server_registry_operations WHERE id IN (SELECT j.id FROM server_registry_operations j WHERE ended_at<ts-interval '90 days'
 AND evidence_digest IS NOT NULL AND NOT EXISTS(SELECT FROM account_purge_registry WHERE registry_operation=j.id)
 AND NOT EXISTS(SELECT FROM servers b WHERE b.id=j.server_id AND b.credential_generation=j.target_generation AND b.authorization_epoch=j.authorization_epoch)
 ORDER BY ended_at LIMIT batch);
 GET DIAGNOSTICS n=ROW_COUNT; result:=result||jsonb_build_object('registry_operations',n);
 DELETE FROM server_enrollments WHERE id IN (SELECT j.id FROM server_enrollments j WHERE terminal_at<ts-interval '90 days'
 AND (server_id IS NULL OR state='complete' OR EXISTS(SELECT FROM servers b WHERE b.id=j.server_id AND b.binding IS NULL AND b.provisioning_state='deregistered'))
 AND NOT EXISTS(SELECT FROM server_registry_operations WHERE server_id=j.server_id AND ended_at IS NULL) ORDER BY terminal_at LIMIT batch);
 GET DIAGNOSTICS n=ROW_COUNT; result:=result||jsonb_build_object('enrollments',n);
 DELETE FROM registry_orphans WHERE server_id IN (SELECT server_id FROM registry_orphans WHERE registry_removed_at<ts-interval '90 days'
 AND sessions_fenced_at IS NOT NULL AND evidence_digest IS NOT NULL LIMIT batch);
 RETURN result;
END $$;

CREATE FUNCTION v3_whoami(v text)
 RETURNS TABLE(id uuid,username varchar,display_name varchar,role text,status text,is_admin boolean,is_contributor boolean,permissions text[])
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN RETURN QUERY SELECT a.id,a.username,a.display_name,a.role,a.status,a.is_admin,a.is_contributor,a.permissions; END $$;
CREATE FUNCTION v3_accounts(v text,n int DEFAULT 50,skip int DEFAULT 0)
 RETURNS TABLE(id uuid,username varchar,display_name varchar,role text,status text,is_admin boolean,is_contributor boolean,permissions text[])
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN PERFORM require_ok(v3_can(a,'accounts.view') AND n BETWEEN 1 AND 100 AND skip>=0);
 RETURN QUERY SELECT b.id,b.username,b.display_name,b.role,b.status,b.is_admin,b.is_contributor,b.permissions FROM accounts b
 WHERE a.role='owner' OR b.role<>'owner' ORDER BY b.created,b.id LIMIT n OFFSET skip; END $$;
CREATE FUNCTION v3_keys(v text)
 RETURNS TABLE(id uuid,label varchar,created timestamptz,expires timestamptz,revoked timestamptz,last_inference_at timestamptz)
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN RETURN QUERY SELECT k.id,k.label,k.created,k.expires,k.revoked,k.last_inference_at FROM credentials k WHERE k.account=a.id ORDER BY k.created DESC; END $$;
CREATE FUNCTION v3_quota(v text) RETURNS jsonb
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); l limits; ts timestamptz:=clock_timestamp(); n bigint; used bigint; rpm_n bigint;
BEGIN SELECT * INTO l FROM limits WHERE account=a.id;
 SELECT count(*),COALESCE(sum(charged),0) INTO n,used FROM requests WHERE account=a.id
 AND admitted>=date_trunc('day',ts AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' AND (quota_scope='standard' OR quota_scope IS NULL);
 SELECT count(*) INTO rpm_n FROM requests WHERE account=a.id AND admitted>ts-interval '60 seconds';
 RETURN jsonb_build_object('rpm_used',rpm_n,'shared_rpm',COALESCE(l.rpm,CASE WHEN a.role='owner' THEN 10 ELSE 3 END),
 'personal_rpm',CASE WHEN a.role='owner' OR a.is_contributor THEN COALESCE(l.rpm,CASE WHEN a.role='owner' THEN 10 ELSE 5 END) END,
 'daily_used',n,'charged_tokens',used,'daily_limit',CASE WHEN a.role<>'owner' THEN COALESCE(l.daily,50) END,
 'token_limit',CASE WHEN a.role<>'owner' THEN COALESCE(l.tokens,25000) END,'key_limit',COALESCE(l.keys,5)); END $$;
CREATE FUNCTION v3_recovery_status(v text) RETURNS timestamptz
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v,'recovery');
BEGIN RETURN a.deletion_deadline; END $$;

-- Actor-bound registry intent and routine shared participation controls.
CREATE FUNCTION v3_registry_request(v text,s uuid,op text) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); b servers;
BEGIN SELECT * INTO b FROM servers WHERE id=s FOR UPDATE;
 PERFORM require_ok(op IN ('rotate','revoke','deregister') AND b.id IS NOT NULL AND b.binding IS NOT NULL
 AND (v3_hardware_owner(a,b) OR a.role='owner' AND op='revoke')
 AND NOT EXISTS(SELECT FROM server_registry_operations WHERE server_id=s AND ended_at IS NULL));
 PERFORM v3_fence_server(s);
 UPDATE servers SET registry_action=op WHERE id=s;
 PERFORM v3_event(a.id,'server.registry','server',s,b.account,'private','ok','submission');
END $$;
CREATE FUNCTION v3_legacy_hardware(s uuid,g bigint,e bigint,hardware_id uuid,n text,evidence text) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE b servers; hd text;
BEGIN PERFORM v3_lock(); b:=v3_server_fence(s,g,e); hd:=encode(sha256(convert_to(hardware_id::text,'UTF8')),'hex');
 PERFORM require_ok(b.hardware_digest IS NULL AND b.binding IS NOT NULL AND b.approval_state='approved'
 AND evidence ~ '^[0-9a-f]{64}$' AND n ~ '^[a-zA-Z0-9 ._-]{1,48}$'
 AND NOT EXISTS(SELECT FROM retired_machine_commitments WHERE commitment=decode(hd,'hex')) AND hardware_id<>s);
 UPDATE servers SET hardware_digest=hd,label=n WHERE id=s;
END $$;
CREATE FUNCTION v3_connector_presence(s uuid,g bigint,e bigint,binding_value text) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE b servers;
BEGIN PERFORM v3_lock(); b:=v3_server_fence(s,g,e);
 PERFORM require_ok(b.binding=binding_value AND b.provisioning_state='ready' AND b.approval_state='approved'
 AND b.state<>'revoked' AND EXISTS(SELECT FROM accounts a WHERE a.id=b.account AND a.status='active' AND (a.role='owner' OR a.is_contributor)));
 UPDATE servers SET connected_until=clock_timestamp()+interval '60 seconds' WHERE id=s;
END $$;
CREATE FUNCTION v3_shared_control(v text,s uuid,desired text) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); b servers;
BEGIN SELECT * INTO b FROM servers WHERE id=s FOR UPDATE;
 PERFORM require_ok(v3_can(a,'servers.control_shared') AND b.sharing_mode='shared' AND b.state<>'revoked'
 AND desired IN ('disabled','draining') AND EXISTS(SELECT FROM accounts u WHERE u.id=b.account AND (a.role='owner' OR NOT u.is_admin AND u.role<>'owner')));
 PERFORM v3_fence_server(s);
 UPDATE servers SET pre_reconciliation_state=desired WHERE id=s;
 PERFORM v3_event(a.id,'server.shared_control','server',s,b.account,'shared','ok','mutation');
END $$;
CREATE FUNCTION v3_applications(v text,n int DEFAULT 50,skip int DEFAULT 0)
 RETURNS TABLE(account uuid,username varchar,status text,updated timestamptz)
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN PERFORM require_ok(v3_can(a,'contributors.view') AND n BETWEEN 1 AND 100 AND skip>=0);
 RETURN QUERY SELECT j.account,b.username,j.status,j.updated FROM applications j JOIN accounts b ON b.id=j.account
 WHERE a.role='owner' OR NOT b.is_admin ORDER BY j.updated DESC,j.account LIMIT n OFFSET skip;
END $$;
CREATE FUNCTION v3_quota_target(v text,t uuid) RETURNS SETOF limits
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN PERFORM require_ok(v3_can(a,'quotas.view') AND EXISTS(SELECT FROM accounts b WHERE b.id=t AND
 (a.role='owner' OR b.role<>'owner' AND NOT b.is_admin)));
 RETURN QUERY SELECT * FROM limits WHERE account=t;
END $$;
-- Global request monitoring excludes private routes and all credentials;
-- Owner private spectator information is provided only by aggregate fleet view.
CREATE FUNCTION v3_global_history(v text,before_time timestamptz,before_id uuid,n int DEFAULT 50)
 RETURNS TABLE(id uuid,account uuid,server_id uuid,model text,source text,outcome text,admitted timestamptz,ended timestamptz,charged int,provenance text)
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN PERFORM require_ok(v3_can(a,'requests.view_global') AND n BETWEEN 1 AND 100 AND (before_time IS NULL)=(before_id IS NULL));
 RETURN QUERY SELECT q.id,q.account,q.server_id,q.model,q.source,q.outcome,q.admitted,q.ended,q.charged,q.provenance
 FROM requests q LEFT JOIN servers b ON b.id=q.server_id
 WHERE (q.route_scope='shared' AND (b.sharing_mode='shared' OR q.server_id IS NULL) OR a.role='owner' AND q.route_scope IS NULL)
 AND (before_time IS NULL OR (q.admitted,q.id)<(before_time,before_id)) ORDER BY q.admitted DESC,q.id DESC LIMIT n;
END $$;
-- Account-specific read projection includes exact readiness state without
-- binding verifiers, registry evidence or another owner's private configs.
CREATE FUNCTION v3_server_inventory(v text,s uuid)
 RETURNS TABLE(configuration_id uuid,model_id varchar,personal_enabled boolean,share_preference boolean,ready boolean)
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); b servers;
BEGIN SELECT * INTO b FROM servers WHERE id=s;
 PERFORM require_ok(b.account=a.id OR a.role='owner' OR b.sharing_mode='shared' AND v3_can(a,'servers.monitor_shared'));
 RETURN QUERY SELECT p.configuration_id,m.model_id,p.personal_enabled,p.share_preference,
 b.ready_until>clock_timestamp() AND EXISTS(SELECT FROM server_ready_models i WHERE i.server_id=s AND i.configuration_id=p.configuration_id
 AND i.credential_generation=b.credential_generation AND i.authorization_epoch=b.authorization_epoch)
 FROM server_model_policies p JOIN model_configurations m ON p.configuration_id=m.id WHERE p.server_id=s
 AND (b.account=a.id OR a.role='owner' OR m.private_owner IS NULL AND m.approval_state='approved' AND p.share_preference);
END $$;

CREATE TABLE model_review_requests(
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), account uuid NOT NULL REFERENCES accounts(id),
 private_configuration uuid NOT NULL REFERENCES model_configurations(id),
 global_configuration uuid REFERENCES model_configurations(id),
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','approved','rejected')),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(), reviewed_at timestamptz,
 CHECK((state='pending')=(reviewed_at IS NULL)), CHECK((state='approved')=(global_configuration IS NOT NULL))
);
CREATE UNIQUE INDEX one_pending_model_review ON model_review_requests(private_configuration) WHERE state='pending';
CREATE FUNCTION v3_model_submission(v text,c uuid) RETURNS uuid
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); r uuid;
BEGIN PERFORM require_ok((a.is_contributor OR a.role='owner') AND EXISTS(SELECT FROM model_configurations WHERE id=c AND private_owner=a.id));
 INSERT INTO model_review_requests(account,private_configuration) VALUES(a.id,c) RETURNING id INTO r;
 PERFORM v3_event(a.id,'model.submit','configuration',c,a.id,'private','ok','submission'); RETURN r;
END $$;
CREATE FUNCTION v3_model_decision(v text,r uuid,global_id uuid DEFAULT NULL) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); j model_review_requests;
BEGIN SELECT * INTO j FROM model_review_requests WHERE id=r FOR UPDATE;
 PERFORM require_ok(a.role='owner' AND j.state='pending' AND (global_id IS NULL OR EXISTS(
 SELECT FROM model_configurations p JOIN model_configurations g ON g.id=global_id
 WHERE p.id=j.private_configuration AND p.private_owner=j.account AND g.private_owner IS NULL AND g.approval_state='approved'
 AND g.artifact_digest=p.artifact_digest AND g.runtime_tag=p.runtime_tag AND g.model_version IS NOT DISTINCT FROM p.model_version
 AND g.quantization IS NOT DISTINCT FROM p.quantization AND g.context_limit=p.context_limit AND g.output_limit=p.output_limit
 AND g.supports_thinking IS NOT DISTINCT FROM p.supports_thinking AND g.parameter_count IS NOT DISTINCT FROM p.parameter_count)));
 UPDATE model_review_requests SET global_configuration=global_id,state=CASE WHEN global_id IS NULL THEN 'rejected' ELSE 'approved' END,
 reviewed_at=clock_timestamp() WHERE id=r;
 PERFORM v3_event(a.id,CASE WHEN global_id IS NULL THEN 'model.reject' ELSE 'model.approve' END,'configuration',j.private_configuration,j.account,'private');
END $$;
CREATE FUNCTION v3_model_reviews(v text) RETURNS SETOF model_review_requests
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN RETURN QUERY SELECT * FROM model_review_requests WHERE account=a.id OR a.role='owner'; END $$;
CREATE FUNCTION v3_enrollment_status(v text)
 RETURNS TABLE(id uuid,account uuid,server_id uuid,label varchar,state text,issued_at timestamptz,expires_at timestamptz,
 consumed_at timestamptz,reviewed_at timestamptz,hardware jsonb,intended_models varchar[])
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v);
BEGIN RETURN QUERY SELECT j.id,j.account,j.server_id,j.label,j.state,j.issued_at,j.expires_at,j.consumed_at,j.reviewed_at,b.hardware,b.intended_models
 FROM server_enrollments j LEFT JOIN servers b ON b.id=j.server_id WHERE j.account=a.id OR a.role='owner'; END $$;
CREATE VIEW public_model_catalog AS SELECT id,model_id,artifact_digest,runtime_tag,model_version,quantization,parameter_count,
 supports_thinking,capabilities,context_limit,output_limit,license_identifier,license_reference
 FROM model_configurations WHERE private_owner IS NULL AND approval_state='approved' AND publication_eligible;

-- Download can begin with a trusted-source tag before an exact digest is
-- discoverable. Its terminal evidence stores the independently observed
-- artifact digest; discovery does not publish, enable or approve a model.
CREATE FUNCTION v3_download(v text,r uuid,s uuid,tag text,expected_digest text,deadline_seconds int) RETURNS void
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); b servers; ts timestamptz:=clock_timestamp();
BEGIN SELECT * INTO b FROM servers WHERE id=s FOR UPDATE;
 PERFORM require_ok(v3_hardware_owner(a,b) AND b.approval_state='approved' AND b.provisioning_state='ready'
 AND b.state<>'revoked' AND b.connected_until>ts AND b.binding IS NOT NULL AND deadline_seconds BETWEEN 1 AND 86400
 AND tag ~ '^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*){0,3}(:[A-Za-z0-9][A-Za-z0-9._-]*)?$'
 AND (expected_digest IS NULL OR expected_digest ~ '^sha256:[0-9a-f]{64}$'));
 INSERT INTO management_operations(id,server_id,requester,credential_generation,authorization_epoch,operation,
 runtime_tag,artifact_digest,created_at,expires_at,execution_deadline)
 VALUES(r,s,a.id,b.credential_generation,b.authorization_epoch,'model.download',tag,expected_digest,ts,ts+interval '30 seconds',ts+(30+deadline_seconds)*interval '1 second');
 PERFORM v3_event(a.id,'runtime.manage','operation',r,a.id,'private','ok','submission',jsonb_build_object('operation','model.download'));
END $$;

CREATE FUNCTION v3_report_rows(v text,lower_bound timestamptz,upper_bound timestamptz,before_time timestamptz DEFAULT NULL,before_id uuid DEFAULT NULL,
 model_filter text DEFAULT NULL,key_filter uuid DEFAULT NULL,source_filter text DEFAULT NULL,outcome_filter text DEFAULT NULL,n int DEFAULT 50)
 RETURNS TABLE(id uuid,admitted timestamptz,ended timestamptz,model text,source text,key_id uuid,label varchar,
 prompt_tokens int,completion_tokens int,charged int,provenance text,outcome text,finish_reason text,route_scope text,quota_scope text,
 status int,code varchar,timings jsonb)
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ownio,pg_temp AS $$
DECLARE a accounts:=v3_actor(v); ts timestamptz:=clock_timestamp();
BEGIN
 PERFORM require_ok(lower_bound<upper_bound AND lower_bound>=ts-interval '90 days' AND upper_bound<=ts AND n BETWEEN 1 AND 10000
 AND (before_time IS NULL)=(before_id IS NULL) AND (source_filter IS NULL OR source_filter IN ('api','playground'))
 AND (outcome_filter IS NULL OR outcome_filter IN ('queued','running','completed','failed','cancelled','rejected')));
 RETURN QUERY SELECT q.id,q.admitted,q.ended,q.model,q.source,q.key_id,k.label,q.prompt_tokens,q.completion_tokens,q.charged,
 q.provenance,q.outcome,q.finish_reason,q.route_scope,q.quota_scope,q.status,q.code,
 COALESCE((SELECT jsonb_object_agg(name,value) FROM (SELECT x name,v3_valid_time(q.timings,x) value FROM
 unnest(ARRAY['queue_s','prepare_s','load_ns','inference_s','first_content_s','wall_s','input_tps','output_tps']) x) m WHERE value IS NOT NULL),'{}')
 FROM requests q LEFT JOIN credentials k ON k.id=q.key_id AND k.account=q.account WHERE q.account=a.id
 AND q.admitted>=lower_bound AND q.admitted<upper_bound AND (before_time IS NULL OR (q.admitted,q.id)<(before_time,before_id))
 AND (model_filter IS NULL OR q.model=model_filter) AND (key_filter IS NULL OR q.key_id=key_filter)
 AND (source_filter IS NULL OR q.source=source_filter) AND (outcome_filter IS NULL OR q.outcome=outcome_filter)
 ORDER BY q.admitted DESC,q.id DESC LIMIT n;
END $$;

-- Privilege boundary. No application principal receives direct mutation or
-- schema ownership. Separate NOLOGIN capability roles must be mapped to
-- distinct trusted server-side logins during the compatible V3 cutover.
DO $$
DECLARE p text;
BEGIN
 FOREACH p IN ARRAY ARRAY['ownio_v3_writer','ownio_v3_auth','ownio_v3_registry','ownio_v3_worker','ownio_v3_cleanup','ownio_v3_bootstrap'] LOOP
 IF EXISTS(SELECT FROM pg_roles WHERE rolname=p) THEN RAISE EXCEPTION 'Unexpected pre-existing V3 role %',p; END IF;
 EXECUTE format('CREATE ROLE %I NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',p);
 END LOOP;
 EXECUTE format('GRANT ownio_v3_writer TO %I',current_user);
END $$;
REVOKE ALL ON SCHEMA ownio FROM PUBLIC,ownio_runtime;
REVOKE ALL ON ALL TABLES IN SCHEMA ownio FROM PUBLIC,ownio_runtime;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA ownio FROM PUBLIC,ownio_runtime;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA ownio FROM PUBLIC,ownio_runtime;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA ownio REVOKE ALL ON TABLES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA ownio REVOKE ALL ON SEQUENCES FROM PUBLIC;
GRANT USAGE ON SCHEMA ownio TO ownio_runtime,ownio_v3_writer,ownio_v3_auth,ownio_v3_registry,ownio_v3_worker,ownio_v3_cleanup,ownio_v3_bootstrap;
GRANT CREATE ON SCHEMA ownio TO ownio_v3_writer;
GRANT SELECT ON ALL TABLES IN SCHEMA ownio TO ownio_v3_writer;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA ownio TO ownio_v3_writer;
DO $$
DECLARE j record;
BEGIN
 FOR j IN SELECT tablename FROM pg_tables WHERE schemaname='ownio' AND tablename<>'migrations' LOOP
 EXECUTE format('GRANT INSERT,UPDATE,DELETE ON ownio.%I TO ownio_v3_writer',j.tablename);
 END LOOP;
END $$;
GRANT SELECT ON migrations,controls,legacy_model_aliases,public_model_catalog TO ownio_runtime;
GRANT SELECT(id,username,password_hash,role,status) ON accounts TO ownio_v3_auth;
GRANT SELECT(id,account,binding,credential_generation,authorization_epoch,provisioning_state,approval_state,state,hardware_digest) ON servers TO ownio_v3_registry;
GRANT SELECT ON server_registry_operations,registry_orphans,server_enrollments TO ownio_v3_registry;
GRANT SELECT ON management_operations,runtime_recovery_incidents,emergency_commands,emergency_targets,emergency_restrictions,
 server_model_policies,model_configurations,server_ready_models,controls TO ownio_v3_worker;
GRANT SELECT(id,account,key_id,server_id,model,admitted,ended,outcome,source,quota_scope,route_scope,configuration_id,intended_server,dispatch_generation,dispatch_epoch) ON requests TO ownio_v3_worker;
GRANT SELECT(id,account,state,sharing_mode,provisioning_state,approval_state,credential_generation,authorization_epoch,ready_until) ON servers TO ownio_v3_worker;
GRANT SELECT(id,status,deletion_deadline) ON accounts TO ownio_v3_cleanup;
DO $$
DECLARE f record; p text; sig text; principal text;
BEGIN
 FOR f IN SELECT proname,oid FROM pg_proc WHERE pronamespace='ownio'::regnamespace LOOP
 sig:=format('ownio.%I(%s)',f.proname,pg_get_function_identity_arguments(f.oid));
 EXECUTE format('ALTER FUNCTION %s OWNER TO ownio_v3_writer',sig);
 p:=CASE
 WHEN f.proname IN ('v3_register','v3_login','v3_password','v3_delete','v3_delete_authenticated','v3_govern') THEN 'ownio_v3_auth'
 WHEN f.proname='v3_owner_recovery' THEN 'ownio_v3_bootstrap'
 WHEN f.proname IN ('v3_enroll_consume','v3_registry_begin','v3_registry_result','v3_registry_retire','v3_registry_orphan','v3_legacy_hardware') THEN 'ownio_v3_registry'
 WHEN f.proname IN ('v3_ready','v3_dispatch','v3_settle','v3_manage_step','v3_emergency_step','v3_restrict_health','v3_recovery_detect','v3_recovery_step','v3_retire_restriction','v3_connector_presence') THEN 'ownio_v3_worker'
 WHEN f.proname IN ('v3_archive','v3_retention','v3_purge') THEN 'ownio_v3_cleanup'
 WHEN f.proname IN ('v3_profile','v3_logout','v3_key','v3_apply','v3_recover','v3_enroll_issue','v3_enroll_review','v3_enroll_cancel',
 'v3_model_create','v3_model_review','v3_model_policy','v3_server_preference','v3_admit','v3_manage','v3_manage_cancel',
 'v3_restrict','v3_release','v3_emergency_submit','v3_control','v3_notifications','v3_notification_read','v3_personal_daily','v3_fleet_daily','v3_review_legacy',
 'v3_audit_feed','v3_history','v3_models','v3_servers','v3_incidents','v3_whoami','v3_accounts','v3_keys','v3_quota','v3_recovery_status','v3_registry_request','v3_shared_control','v3_applications','v3_quota_target','v3_global_history','v3_server_inventory','v3_model_submission','v3_model_decision','v3_model_reviews','v3_enrollment_status','v3_download','v3_report_rows') THEN 'ownio_runtime'
 ELSE NULL END;
 IF p IS NOT NULL THEN EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO %I',sig,p); END IF;
 IF f.proname='v3_register' THEN EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO ownio_v3_bootstrap',sig); END IF;
 END LOOP;
 FOREACH principal IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
 IF EXISTS(SELECT FROM pg_roles WHERE rolname=principal) THEN
 EXECUTE format('REVOKE ALL ON SCHEMA ownio FROM %I',principal);
 EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA ownio FROM %I',principal);
 EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA ownio FROM %I',principal);
 EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA ownio FROM %I',principal);
 EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE ownio_v3_writer REVOKE ALL ON FUNCTIONS FROM %I',principal);
 EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE ownio_v3_writer REVOKE ALL ON TABLES FROM %I',principal);
 EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE ownio_v3_writer REVOKE ALL ON SEQUENCES FROM %I',principal);
 PERFORM require_ok(NOT has_schema_privilege(principal,'ownio','USAGE,CREATE'));
 END IF;
 END LOOP;
END $$;
REVOKE CREATE ON SCHEMA ownio FROM ownio_v3_writer;
ALTER DEFAULT PRIVILEGES FOR ROLE ownio_v3_writer REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
-- Runtime must not inherit write authority or any unexpected broad privileges.
DO $$
DECLARE principal text; j record; p text;
BEGIN
 FOREACH principal IN ARRAY ARRAY['ownio_runtime','ownio_v3_auth','ownio_v3_registry','ownio_v3_worker','ownio_v3_cleanup','ownio_v3_bootstrap'] LOOP
 PERFORM require_ok(NOT pg_has_role(principal,'ownio_v3_writer','member') AND NOT has_schema_privilege(principal,'ownio','CREATE')
 AND NOT pg_has_role(principal,'pg_read_all_data','member') AND NOT pg_has_role(principal,'pg_write_all_data','member')
 AND NOT EXISTS(SELECT FROM pg_roles WHERE rolname=principal AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls OR rolcanlogin)));
 FOREACH p IN ARRAY ARRAY['ownio_runtime','ownio_v3_auth','ownio_v3_registry','ownio_v3_worker','ownio_v3_cleanup','ownio_v3_bootstrap'] LOOP
 IF principal<>p THEN PERFORM require_ok(NOT pg_has_role(principal,p,'member')); END IF;
 END LOOP;
 FOR j IN SELECT oid FROM pg_class WHERE relnamespace='ownio'::regnamespace AND relkind IN ('r','v','p') LOOP
 PERFORM require_ok(NOT has_table_privilege(principal,j.oid,'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER,REFERENCES'));
 END LOOP;
 END LOOP;
 FOREACH principal IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
 IF EXISTS(SELECT FROM pg_roles WHERE rolname=principal) THEN
 FOR j IN SELECT oid FROM pg_class WHERE relnamespace='ownio'::regnamespace AND relkind IN ('r','v','p') LOOP
 PERFORM require_ok(NOT has_table_privilege(principal,j.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER,REFERENCES')
 AND NOT has_any_column_privilege(principal,j.oid,'SELECT,INSERT,UPDATE,REFERENCES'));
 END LOOP;
 FOR j IN SELECT oid FROM pg_proc WHERE pronamespace='ownio'::regnamespace LOOP
 PERFORM require_ok(NOT has_function_privilege(principal,j.oid,'EXECUTE'));
 END LOOP;
 END IF;
 END LOOP;
END $$;
DO $$ BEGIN
 IF current_setting('ownio.v3_baseline_counts')::jsonb IS DISTINCT FROM jsonb_build_array(
 (SELECT count(*) FROM accounts),(SELECT count(*) FROM sessions),(SELECT count(*) FROM credentials),
 (SELECT count(*) FROM applications),(SELECT count(*) FROM servers),(SELECT count(*) FROM limits),
 (SELECT count(*) FROM requests),(SELECT COALESCE(sum(charged),0) FROM requests),(SELECT count(*) FROM audit))
 OR (SELECT array_agg(version ORDER BY version) FROM migrations) IS DISTINCT FROM ARRAY[1,2]
 OR EXISTS(SELECT FROM pg_constraint WHERE connamespace='ownio'::regnamespace AND NOT convalidated)
 THEN RAISE EXCEPTION 'Migration preservation or constraint check failed'; END IF;
END $$;
INSERT INTO migrations(version) VALUES(3);
