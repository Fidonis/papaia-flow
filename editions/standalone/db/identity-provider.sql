-- Role and database of the identity provider in the PostgreSQL of the
-- delivery. Run by the one-shot service flow-db-init at every start; it
-- creates what is missing and changes nothing that exists. The password is
-- read from the environment of that container and quoted by the server
-- (format %L), never written into a file.
\set ON_ERROR_STOP on
\getenv idp_password FLOW_IDP_DB_PASSWORD
SELECT format('CREATE ROLE flow_idp LOGIN PASSWORD %L', :'idp_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'flow_idp') \gexec
SELECT 'CREATE DATABASE flow_idp OWNER flow_idp'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'flow_idp') \gexec
REVOKE ALL ON DATABASE flow_idp FROM PUBLIC;
