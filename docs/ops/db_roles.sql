-- ==============================================================================
-- UNTESTED PRODUCTION TEMPLATE: PostgreSQL Least-Privilege Role Separation
-- ==============================================================================
-- IMPORTANT NOTE:
-- This script is an UNTESTED template for Phase 6 production deployment hardening.
-- Do NOT execute this script in standard local development environments.
-- In development / Docker, POSTGRES_USER is a superuser that owns and connects
-- to the database with a single credential set.
--
-- In Phase 6 production deployment, Django requires two distinct credential sets:
--   1. Migration / DDL User (`school_owner`): Used strictly during deployment
--      to run `python manage.py migrate` and schema maintenance.
--   2. Runtime Application User (`school_app`): Used by Gunicorn web workers and
--      Celery background workers during normal system operation.
-- ==============================================================================

-- 1. Create Migration / Schema Owner Role
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'school_owner') THEN
        CREATE ROLE school_owner WITH LOGIN PASSWORD 'CHANGE_ME_IN_PRODUCTION_OWNER_PASSWORD_123'
            NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
END $$;

-- 2. Create Restricted Runtime Application Role
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'school_app') THEN
        CREATE ROLE school_app WITH LOGIN PASSWORD 'CHANGE_ME_IN_PRODUCTION_APP_PASSWORD_123'
            NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
END $$;

-- 3. Database Connection & Schema Privileges
GRANT CONNECT ON DATABASE school_db TO school_owner;
GRANT CONNECT ON DATABASE school_db TO school_app;

GRANT ALL ON SCHEMA public TO school_owner;
GRANT USAGE ON SCHEMA public TO school_app;

-- 4. Transfer Table & Sequence Ownership to school_owner
-- Run by a superuser (or database owner) to ensure school_owner owns all public objects:
ALTER SCHEMA public OWNER TO school_owner;

-- 5. Standard Runtime Table Permissions for school_app
-- Grant DML (SELECT, INSERT, UPDATE, DELETE) on all tables in public schema
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO school_app;

-- Revoke TRUNCATE on all tables explicitly from school_app
REVOKE TRUNCATE ON ALL TABLES IN SCHEMA public FROM school_app;

-- 6. Sequence Privileges for school_app
-- Required for auto-incrementing serial/identity keys
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO school_app;

-- 7. Strict Append-Only Enforcement on Audit Tables
-- Deny UPDATE and DELETE on audit log tables even if triggers are bypassed
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE core_auditevent FROM school_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE accounts_authevent FROM school_app;

GRANT SELECT, INSERT ON TABLE core_auditevent TO school_app;
GRANT SELECT, INSERT ON TABLE accounts_authevent TO school_app;

-- 8. Default Privileges for Future Tables Created by school_owner
-- Ensure future migrations run by school_owner automatically apply these permissions
ALTER DEFAULT PRIVILEGES FOR ROLE school_owner IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO school_app;

ALTER DEFAULT PRIVILEGES FOR ROLE school_owner IN SCHEMA public
    REVOKE TRUNCATE ON TABLES FROM school_app;

ALTER DEFAULT PRIVILEGES FOR ROLE school_owner IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO school_app;

-- Note for future audit tables:
-- Whenever a new audit/event table is created by migrations, run:
-- REVOKE UPDATE, DELETE, TRUNCATE ON TABLE <new_audit_table> FROM school_app;
-- GRANT SELECT, INSERT ON TABLE <new_audit_table> TO school_app;

