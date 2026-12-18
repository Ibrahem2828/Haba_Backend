#!/bin/bash
set -e
psql -v ON_ERROR_STOP=1 --username postgres --dbname "$POSTGRES_DB" --set=pw="$APP_PASSWORD" --set=db="$POSTGRES_DB" <<'SQL'
CREATE ROLE habat_api LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'pw';
GRANT CONNECT ON DATABASE :"db" TO habat_api;
GRANT USAGE, CREATE ON SCHEMA public TO habat_api;
SQL
