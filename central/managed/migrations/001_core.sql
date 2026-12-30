CREATE SCHEMA ownio;
REVOKE ALL ON SCHEMA ownio FROM PUBLIC;
SET LOCAL search_path = ownio, pg_catalog;
CREATE TABLE migrations(version integer PRIMARY KEY, applied timestamptz DEFAULT now());
CREATE TABLE accounts(
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), username varchar(32) NOT NULL UNIQUE CHECK(username=lower(username)),
 display_name varchar(64) NOT NULL, password_hash text NOT NULL,
 role text NOT NULL DEFAULT 'developer' CHECK(role IN ('developer','contributor','admin','owner')),
 status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','active','rejected','suspended')),
 permissions text[] NOT NULL DEFAULT '{}', created timestamptz NOT NULL DEFAULT now(),
 CHECK(role <> 'owner' OR status='active'), CHECK(role='admin' OR cardinality(permissions)=0));
CREATE UNIQUE INDEX sole_owner ON accounts(role) WHERE role='owner';
CREATE TABLE sessions(verifier char(64) PRIMARY KEY, account uuid NOT NULL REFERENCES accounts,
 expires timestamptz NOT NULL, revoked timestamptz, created timestamptz DEFAULT now());
CREATE INDEX session_account ON sessions(account);
CREATE TABLE credentials(id uuid PRIMARY KEY DEFAULT gen_random_uuid(), account uuid NOT NULL REFERENCES accounts,
 label varchar(48) NOT NULL, verifier char(64) NOT NULL UNIQUE, created timestamptz NOT NULL DEFAULT now(),
 expires timestamptz, revoked timestamptz);
CREATE INDEX account_keys ON credentials(account,created DESC);
CREATE TABLE applications(account uuid PRIMARY KEY REFERENCES accounts, status text NOT NULL
 CHECK(status IN ('pending','approved','rejected')), updated timestamptz DEFAULT now());
CREATE TABLE servers(id uuid PRIMARY KEY, account uuid NOT NULL REFERENCES accounts,
 binding char(64) NOT NULL, models text[] NOT NULL CHECK(cardinality(models)<=20),
 state text NOT NULL CHECK(state IN ('enabled','disabled','draining','revoked')), updated timestamptz DEFAULT now());
CREATE INDEX server_owner ON servers(account);
CREATE TABLE limits(account uuid PRIMARY KEY REFERENCES accounts, rpm int CHECK(rpm BETWEEN 1 AND 60),
 daily int CHECK(daily BETWEEN 1 AND 10000), tokens int CHECK(tokens BETWEEN 1 AND 10000000),
 keys int CHECK(keys BETWEEN 1 AND 20));
CREATE TABLE controls(singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
 registration boolean NOT NULL DEFAULT true, paused boolean NOT NULL DEFAULT false,
 maintenance boolean NOT NULL DEFAULT false, disabled text[] NOT NULL DEFAULT '{}');
INSERT INTO controls DEFAULT VALUES;
CREATE TABLE requests(id uuid PRIMARY KEY, account uuid NOT NULL REFERENCES accounts, key_id uuid NOT NULL REFERENCES credentials,
 server_id uuid REFERENCES servers, model text NOT NULL, admitted timestamptz NOT NULL DEFAULT clock_timestamp(),
 ended timestamptz, outcome text NOT NULL CHECK(outcome IN ('queued','running','failed','completed','cancelled','rejected')),
 charged integer NOT NULL CHECK(charged>=0), provenance text NOT NULL CHECK(provenance IN ('reserved','released','measured','conservative')),
 prompt_tokens int, completion_tokens int, code varchar(64), status int, timings jsonb NOT NULL DEFAULT '{}');
CREATE UNIQUE INDEX one_outstanding ON requests(account) WHERE ended IS NULL;
CREATE INDEX quota_window ON requests(account,admitted DESC);
CREATE INDEX request_retention ON requests(ended);
CREATE INDEX session_retention ON sessions(expires);
CREATE INDEX server_usage ON requests(server_id,admitted);
CREATE TABLE audit(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, actor uuid REFERENCES accounts,
 changes jsonb NOT NULL DEFAULT '{}', action varchar(40) NOT NULL,target varchar(64),result varchar(24) NOT NULL,at timestamptz DEFAULT now());
CREATE INDEX audit_retention ON audit(at);
REVOKE ALL ON ALL TABLES IN SCHEMA ownio FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA ownio FROM PUBLIC;
DO $$
DECLARE principal text;
BEGIN
  FOREACH principal IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
    IF EXISTS (SELECT FROM pg_roles WHERE rolname=principal) THEN
      EXECUTE format('REVOKE ALL ON SCHEMA ownio FROM %I', principal);
      EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA ownio FROM %I', principal);
      EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA ownio FROM %I', principal);
    END IF;
  END LOOP;
END $$;
CREATE ROLE ownio_runtime NOLOGIN;
GRANT USAGE ON SCHEMA ownio TO ownio_runtime;
GRANT SELECT ON ALL TABLES IN SCHEMA ownio TO ownio_runtime;
GRANT INSERT,UPDATE ON accounts,sessions,credentials,applications,servers,limits,requests TO ownio_runtime;
GRANT UPDATE ON controls TO ownio_runtime;
GRANT INSERT ON audit TO ownio_runtime;
GRANT DELETE ON requests,sessions,audit TO ownio_runtime;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA ownio TO ownio_runtime;
INSERT INTO migrations(version) VALUES(1);
