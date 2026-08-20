-- Henosis Snowflake Native App — setup script.
-- Runs on consumer install/upgrade. SKELETON (feature 012): the config
-- callbacks and start procedure are validated against a private listing in
-- P2/P3 before Marketplace review. Canonical design: specs/012-snowflake-native-app/plan.md.

-- Application role the consumer's user assumes to operate the app.
CREATE APPLICATION ROLE IF NOT EXISTS app_user;

-- Versioned schema for objects created by this setup script.
CREATE OR ALTER VERSIONED SCHEMA app_public;
GRANT USAGE ON SCHEMA app_public TO APPLICATION ROLE app_user;

-- ---------------------------------------------------------------------------
-- Reference + EAI/SECRET configuration callbacks (manifest.references bind here)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE PROCEDURE config.register_reference(ref_name STRING, operation STRING, ref_or_alias STRING)
  RETURNS STRING
  LANGUAGE SQL
AS $$
  BEGIN
    CASE (operation)
      WHEN 'ADD'    THEN SELECT SYSTEM$SET_REFERENCE(:ref_name, :ref_or_alias);
      WHEN 'REMOVE' THEN SELECT SYSTEM$REMOVE_REFERENCE(:ref_name, :ref_or_alias);
      WHEN 'CLEAR'  THEN SELECT SYSTEM$REMOVE_ALL_REFERENCES(:ref_name);
      ELSE RETURN 'unknown operation: ' || operation;
    END CASE;
    RETURN 'ok';
  END;
$$;

-- Required for object_type EXTERNAL ACCESS INTEGRATION references: tells the
-- consumer's account what host(s)/secret the EAI must permit. Populated per
-- external source in P3.
CREATE OR REPLACE PROCEDURE config.get_eai_configuration(ref_name STRING)
  RETURNS STRING
  LANGUAGE SQL
AS $$
  BEGIN
    RETURN OBJECT_CONSTRUCT(
      'type', 'CONFIGURATION',
      'payload', OBJECT_CONSTRUCT(
        'host_ports', ARRAY_CONSTRUCT('<external-host>:443'),  -- TODO P3: per-source
        'allowed_secrets', 'LIST'
      )
    )::STRING;
  END;
$$;

CREATE OR REPLACE PROCEDURE config.get_secret_configuration(ref_name STRING)
  RETURNS STRING
  LANGUAGE SQL
AS $$
  BEGIN
    RETURN OBJECT_CONSTRUCT('type', 'CONFIGURATION', 'payload', OBJECT_CONSTRUCT('type', 'GENERIC_STRING'))::STRING;
  END;
$$;

-- ---------------------------------------------------------------------------
-- Start procedure: consumer calls this after granting CREATE COMPUTE POOL.
-- Creates the compute pool + the SPCS service that runs engine + canvas.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE PROCEDURE app_public.start_app()
  RETURNS STRING
  LANGUAGE SQL
AS $$
  BEGIN
    CREATE COMPUTE POOL IF NOT EXISTS henosis_pool
      MIN_NODES = 1 MAX_NODES = 1
      INSTANCE_FAMILY = CPU_X64_S;  -- TODO P2: right-size for engine+canvas

    CREATE SERVICE IF NOT EXISTS app_public.henosis_service
      IN COMPUTE POOL henosis_pool
      FROM SPECIFICATION_FILE = 'service_spec.yaml'
      EXTERNAL_ACCESS_INTEGRATIONS = ();  -- TODO P3: bound external_source_eai

    GRANT SERVICE ROLE app_public.henosis_service!app_viewer TO APPLICATION ROLE app_user;
    RETURN 'Henosis service starting';
  END;
$$;
GRANT USAGE ON PROCEDURE app_public.start_app() TO APPLICATION ROLE app_user;
