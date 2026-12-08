#!/usr/bin/env bash
# Nightly pg_dump with 14-day local retention; optional upload when BACKUP_S3_URI is set and `aws` is installed.
set -euo pipefail
cd "$(dirname "$0")/.."
BACKUP_DIR="${BACKUP_DIR:-/var/backups/vendor-engine}"
KEEP_DAYS="${KEEP_DAYS:-14}"
mkdir -p "$BACKUP_DIR"
OUT="$BACKUP_DIR/vendor_engine_$(date +%F).sql.gz"
trap 'rm -f "$OUT.partial"' ERR
docker compose --env-file .env.prod -f docker-compose.prod.yml exec -T db \
  pg_dump -U vendor --no-owner vendor_engine | gzip > "$OUT.partial"
mv "$OUT.partial" "$OUT"
find "$BACKUP_DIR" -name 'vendor_engine_*.sql.gz' -mtime +"$KEEP_DAYS" -delete
if [[ -n "${BACKUP_S3_URI:-}" ]] && command -v aws >/dev/null; then
  aws s3 cp "$OUT" "$BACKUP_S3_URI/"
fi
echo "$(date '+%Y-%m-%dT%H:%M:%S%z') backup ok: $OUT ($(du -h "$OUT" | cut -f1))"
