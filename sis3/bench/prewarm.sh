#!/bin/bash
# usage: prewarm.sh <schema> [port]  -- load all relations of the schema into shared_buffers
psql -h /tmp -p ${2:-5433} -U postgres -d pastebin -qAt -c "select sum(pg_prewarm(c.oid)) from pg_class c join pg_namespace n on n.oid=c.relnamespace where n.nspname='$1' and c.relkind in ('r','i') and c.relname not like 'pg_toast%'" >/dev/null
