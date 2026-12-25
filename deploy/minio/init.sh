#!/bin/sh
# One-shot MinIO setup, run by the `minio-init` service on every `docker compose up`.
# Idempotent: every step either creates or overwrites to the same state.
#
#   1. bucket ${S3_BUCKET} and the lifecycle rule (cache/ expires after 30 days)
#   2. user ${S3_ACCESS_KEY} for the backend: read/write on that bucket only
#   3. user ${MINIO_BACKUP_USER} for the backup job: read-only on that bucket
#   4. a bearer token for Prometheus, written to /prometheus-auth/minio_token
#
# Secrets come from /run/secrets (Docker secrets), never from the environment.
set -eu

: "${S3_BUCKET:?}" "${S3_ACCESS_KEY:?}" "${MINIO_ROOT_USER:?}" "${MINIO_BACKUP_USER:?}"
secret() { tr -d '\r\n' < "/run/secrets/$1"; }

mc alias set local http://minio:9000 "$MINIO_ROOT_USER" "$(secret minio_root_password)" >/dev/null

# 1. Bucket + lifecycle. `ilm import` replaces the whole lifecycle configuration.
mc mb --ignore-existing "local/${S3_BUCKET}"
mc anonymous set none "local/${S3_BUCKET}" >/dev/null
echo '{"Rules":[{"ID":"expire-cache","Status":"Enabled","Filter":{"Prefix":"cache/"},"Expiration":{"Days":30}}]}' \
  | mc ilm import "local/${S3_BUCKET}"

# 2-3. Policies (create overwrites) and users (add overwrites the secret key).
policy_dir=$(mktemp -d)
cat > "${policy_dir}/app.json" <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect": "Allow",
     "Action": ["s3:GetBucketLocation", "s3:ListBucket", "s3:ListBucketMultipartUploads"],
     "Resource": ["arn:aws:s3:::${S3_BUCKET}"]},
    {"Effect": "Allow",
     "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject",
                "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"],
     "Resource": ["arn:aws:s3:::${S3_BUCKET}/*"]}
  ]
}
EOF
cat > "${policy_dir}/backup.json" <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect": "Allow",
     "Action": ["s3:GetBucketLocation", "s3:ListBucket"],
     "Resource": ["arn:aws:s3:::${S3_BUCKET}"]},
    {"Effect": "Allow",
     "Action": ["s3:GetObject"],
     "Resource": ["arn:aws:s3:::${S3_BUCKET}/*"]}
  ]
}
EOF
mc admin policy create local kioku-app "${policy_dir}/app.json" >/dev/null
mc admin policy create local kioku-backup "${policy_dir}/backup.json" >/dev/null
rm -rf "$policy_dir"

# The image has no grep/sed/awk: shell pattern matching only.
ensure_user() { # <user> <secret file> <policy>
  mc admin user add local "$1" "$(secret "$2")" >/dev/null
  case "$(mc admin user info local "$1")" in
    *"PolicyName: $3"*) ;;
    *) mc admin policy attach local "$3" --user "$1" >/dev/null ;;
  esac
  echo "user $1: policy $3"
}
ensure_user "$S3_ACCESS_KEY" s3_secret_key kioku-app
ensure_user "$MINIO_BACKUP_USER" minio_backup_secret_key kioku-backup

# 4. Prometheus bearer token (JWT signed with the root credentials; long-lived).
#    Regenerated on each run, so rotating the root password only needs a re-run.
if [ -d /prometheus-auth ]; then
  token=$(mc admin prometheus generate local | while read -r key value; do
    if [ "$key" = "bearer_token:" ]; then printf '%s' "$value"; fi
  done)
  [ -n "$token" ] || { echo "could not generate the Prometheus token" >&2; exit 1; }
  umask 022
  printf '%s' "$token" > /prometheus-auth/minio_token.tmp
  mv /prometheus-auth/minio_token.tmp /prometheus-auth/minio_token
  echo "prometheus token written"
fi

mc ilm rule ls "local/${S3_BUCKET}"
echo "minio-init done"
