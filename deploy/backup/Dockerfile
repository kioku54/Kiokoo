# Backup runner (architecture Part II §7-§8): nightly encrypted pg_dump + MinIO mirror to an
# off-site S3-compatible bucket. See deploy/backup/restore.md.
FROM alpine:3.25.1

# postgresql17-client must match the server major version (postgres:17).
RUN apk add --no-cache bash coreutils age rclone postgresql17-client supercronic tzdata ca-certificates

# Remotes are configured through RCLONE_CONFIG_* variables in backup.sh; an empty config
# file keeps rclone from looking for (and warning about) ~/.config/rclone/rclone.conf.
ENV RCLONE_CONFIG=/etc/rclone/rclone.conf
RUN install -d /etc/rclone && touch /etc/rclone/rclone.conf

COPY backup.sh entrypoint.sh /usr/local/bin/
RUN chmod 0755 /usr/local/bin/backup.sh /usr/local/bin/entrypoint.sh

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["cron"]
