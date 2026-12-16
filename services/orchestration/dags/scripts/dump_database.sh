#!/usr/bin/env bash
set -euo pipefail

umask 077
export LC_ALL=C
ds="${1:?missing date}"
remote="${BACKUP_REMOTE:?missing destination}"
keep="${KEEP_DUMPS:?missing retention}"
[[ "$ds" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ && "$keep" =~ ^[1-9][0-9]*$ ]] || exit 1
workdir=$(mktemp -d)
trap 'rm -rf -- "$workdir"' EXIT
cp "$RCLONE_CONF" "$workdir/rclone.conf"
drive=(rclone --config "$workdir/rclone.conf")
name="itvacancies_data_${ds}.sql.gz"
out="$workdir/$name"

PGPASSWORD="$PG_PASS" pg_dump \
  -h "$HOST_APP_POSTGRES" -U "$PG_USER" -d "$PG_DB" \
  -n public \
  --data-only --no-owner --no-privileges \
  --exclude-table=flyway_schema_history \
  --exclude-table='public.staging_*' \
  | sed -E '/^\\(un)?restrict [A-Za-z0-9]+$/d' \
  | gzip > "$out"
gzip -t "$out"
"${drive[@]}" copyto --checksum "$out" "$remote/$name"
local_hash=$(md5sum "$out")
remote_hash=$("${drive[@]}" md5sum "$remote/$name")
if [[ "${remote_hash%% *}" != "${local_hash%% *}" ]]; then
  echo "Checksum mismatch for $name" >&2
  exit 1
fi
echo "Verified $name ($(du -h "$out" | cut -f1))"

# Only rotate dated dumps in this directory after a verified upload.
"${drive[@]}" lsf --files-only "$remote" |
  grep -E '^itvacancies_data_[0-9]{4}-[0-9]{2}-[0-9]{2}\.sql\.gz$' |
  sort -ru > "$workdir/list"
grep -Fxq "$name" "$workdir/list"
tail -n "+$((keep + 1))" "$workdir/list" | while IFS= read -r old; do
  "${drive[@]}" deletefile "$remote/$old"
  echo "Removed $old"
done
