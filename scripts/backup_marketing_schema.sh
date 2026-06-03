#!/usr/bin/env bash
# scripts/backup_marketing_schema.sh — Phase 1.11 weekly backup
#
# Dumps the `marketing` schema from the Supabase Postgres database to a
# timestamped .sql.gz file under $BACKUP_DIR (default: ./backups/).
#
# Why this exists (Phase 1.11 in PLAN.md):
#   Supabase free tier has no point-in-time recovery. After Phase 7 lands the
#   `marketing.creative_learning` rollups, the learning history is
#   irreplaceable — every campaign's contribution to "what worked" lives in
#   those rows. Weekly logical dumps to a separate location are the only V1
#   safety net.
#
# Scope (D-022 schema namespacing):
#   This script ONLY dumps the `marketing` schema. The unrelated `public`
#   tables (9 tables from another app sharing this Supabase project) are
#   excluded. A clean restore on a fresh project is `psql -f <dump.sql>`
#   after `CREATE SCHEMA IF NOT EXISTS marketing;`.
#
# Reproducibility (D-024):
#   No client identifiers in this script. The DB URL comes from env. The
#   dump file is named by timestamp + project ref — also from env.
#
# Storage bucket data:
#   `pg_dump` does NOT cover the `storage.buckets` objects we store under
#   marketing_creative_assets / marketing_audit_logs (Phase 1.7). Those are
#   in Supabase Storage, not Postgres. A future Phase 1.11 extension may add
#   `supabase storage download` calls; for V1 the audit-logs bucket is
#   append-only-by-convention with the rows on `approval_actions` carrying
#   the same data, and the creative-assets bucket can be regenerated from
#   the Producer agent against the same inputs.
#
# Usage:
#   DATABASE_URL=postgres://... PROJECT_REF=ftliypuoitbxqnxlbzpa \
#     bash scripts/backup_marketing_schema.sh [BACKUP_DIR]
#
#   # Optional: pin to a specific Postgres version via PG_DUMP_BIN
#   PG_DUMP_BIN=/usr/local/opt/postgresql@17/bin/pg_dump \
#     DATABASE_URL=... bash scripts/backup_marketing_schema.sh
#
# Scheduling:
#   Windows Task Scheduler (operator machine) — weekly on Sunday 03:00 local:
#     schtasks /Create /SC WEEKLY /D SUN /ST 03:00 \
#       /TN "marketing_schema_backup" \
#       /TR "bash 'c:/Users/Owner/OneDrive/GitHub/Agents/scripts/backup_marketing_schema.sh'"
#
# Validation:
#   The script verifies the output file is non-empty and contains at least
#   one `CREATE TABLE marketing.` line. Exit non-zero on either failure so
#   a Task Scheduler "last run result" surfaces the problem.

set -euo pipefail

# ---- Inputs ----

: "${DATABASE_URL:?DATABASE_URL is required (postgres://... connection string)}"
: "${PROJECT_REF:?PROJECT_REF is required (e.g., ftliypuoitbxqnxlbzpa — used in the filename)}"

BACKUP_DIR="${1:-${BACKUP_DIR:-./backups}}"
PG_DUMP_BIN="${PG_DUMP_BIN:-pg_dump}"

# Verify pg_dump on PATH (or at PG_DUMP_BIN).
if ! command -v "$PG_DUMP_BIN" >/dev/null 2>&1; then
    echo "ERROR: pg_dump not found at '$PG_DUMP_BIN'. Install Postgres client tools or set PG_DUMP_BIN." >&2
    exit 2
fi

mkdir -p "$BACKUP_DIR"

# Timestamp in UTC, no colons (Windows-filesystem safe).
TS=$(date -u +%Y%m%dT%H%M%SZ)
OUT_FILE="$BACKUP_DIR/marketing_${PROJECT_REF}_${TS}.sql.gz"

# ---- Dump ----

echo "[backup] Dumping marketing schema → $OUT_FILE"
"$PG_DUMP_BIN" \
    --dbname="$DATABASE_URL" \
    --schema=marketing \
    --no-owner \
    --no-privileges \
    --quote-all-identifiers \
    --serializable-deferrable \
    | gzip --best > "$OUT_FILE"

# ---- Validation ----

# Non-empty check.
if [ ! -s "$OUT_FILE" ]; then
    echo "ERROR: backup file is empty: $OUT_FILE" >&2
    rm -f "$OUT_FILE"
    exit 3
fi

# Sanity check: at least one CREATE TABLE marketing.<name> line in the dump.
# gzip -dc streams the decompressed body for grep without writing a temp file.
if ! gzip -dc "$OUT_FILE" | grep -q "CREATE TABLE \"marketing\""; then
    echo "ERROR: backup does not contain any marketing.* CREATE TABLE statements: $OUT_FILE" >&2
    exit 4
fi

# ---- Retention (default 8 weeks; override via BACKUP_RETENTION_WEEKS) ----

RETENTION_WEEKS="${BACKUP_RETENTION_WEEKS:-8}"
RETENTION_DAYS=$(( RETENTION_WEEKS * 7 ))

echo "[backup] Pruning backups older than ${RETENTION_DAYS} days under $BACKUP_DIR"
find "$BACKUP_DIR" -maxdepth 1 -type f \
    -name "marketing_${PROJECT_REF}_*.sql.gz" \
    -mtime "+${RETENTION_DAYS}" \
    -print -delete \
    || true  # find can return non-zero on permission edge cases; do not fail the backup on prune

SIZE=$(wc -c <"$OUT_FILE" | tr -d '[:space:]')
echo "[backup] OK: $OUT_FILE (${SIZE} bytes)"
