#!/usr/bin/env bash

# The caller supplies pg() for PostgreSQL commands and upgrade_database() for Alembic.
backup_database() {
    local database=$1 archive=$2 partial
    partial=$(mktemp "${archive}.partial.XXXXXX")
    pg pg_dump --no-password --username=llm_app --format=custom "$database" > "$partial"
    pg pg_restore --list < "$partial" > /dev/null
    mv -T -- "$partial" "$archive"
}

rehearse_database() (
    local archive=$1 scratch=$2
    [[ $scratch =~ ^llm_rehearsal_[a-z0-9_]+$ ]] || return 2
    pg createdb --no-password --username=llm_app --template=template0 "$scratch"
    trap 'result=$?; pg dropdb --no-password --username=llm_app --if-exists "$scratch" || result=1; exit "$result"' EXIT
    restore_archive "$archive" "$scratch"
    upgrade_database "$scratch"
)

restore_archive() {
    local archive=$1 target=$2
    pg pg_restore --no-password --username=llm_app --exit-on-error --single-transaction \
        --no-owner --no-acl --dbname="$target" < "$archive"
}

restore_new_database() {
    local archive=$1 target=$2
    [[ $target =~ ^llm_restore_[a-z0-9_]+$ && ${#target} -le 63 ]] || return 2
    pg createdb --no-password --username=llm_app --template=template0 "$target" || return
    restore_archive "$archive" "$target"
}
