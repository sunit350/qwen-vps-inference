# Production readiness and release runbook

## Gateway security

- Browser writes must come from the gateway origin. The gateway rejects cross-origin Origin and Fetch Metadata values, duplicate origins, and browser form content types on unsafe methods. Same-origin JSON and direct API clients continue to work.
- Login attempts are limited before Argon2 verification by both connection source and normalized email. PostgreSQL serializes admission across workers. The default rolling five-minute allowances are 60 attempts per source and 10 per account. Set `LOGIN_SOURCE_LIMIT` and `LOGIN_ACCOUNT_LIMIT` consistently across workers. Both successful and failed attempts count. Buckets store digests and are pruned on subsequent admissions.
- Password rotation in **Account security** or `POST /auth/change-password` requires the current password and an active session. It revokes previous session cookies and issues a new one. API keys retain their independent expiration and revocation lifecycle. Revoke a suspected key through the existing key endpoint.
- TLS termination is opt-in in `compose.production.yaml`. Caddy handles certificates and HTTP redirects. Only Caddy publishes ports in the production overlay. Keep DNS pointed at the host, reserve the edge subnet `172.30.94.0/28`, and retain Caddy’s data volume. Uvicorn trusts forwarded client addresses only from the fixed Caddy address. HTTPS forces secure session cookies. The edge blocks gateway scraper and API doc routes. [Caddy Automatic HTTPS](https://caddyserver.com/docs/automatic-https)

## Before an approved production release

1. Configure the GitHub `production` environment with required reviewers and restrict deployment to `main`. Set `PUBLIC_HOST`, the SSH connection secrets, and `VPS_KNOWN_HOSTS` from the independently verified server host key.
2. Verify the pinned llama.cpp build with the intended model files in staging. Rehearse the full release from the current database revision with a separate backup and scratch database. Check model generation, streamed output, and TLS there.
3. Ensure the existing Compose PostgreSQL service is running and allow space for the archive, a restored database, and a new gateway image. The default backup directory is `/var/backups/qwen-inference`. Set `BACKUP_DIR` on the release host if needed. Restrict access and copy the verified archive to approved protected storage. The archive contains the full gateway database.
4. Choose a maintenance window, prevent other writers from using the database, and drain work. Resolve unreleased provider attempts through the existing recovery procedure before cutover. Set `ENABLE_MONITORING=1` in the GitHub environment only when its private overlay is configured.

The manual workflow requires the exact selected `main` commit to have passed CI and still be the tip of `main`. The release builds the image, records previous image IDs, checks for pending work, and stops the gateway. It validates a PostgreSQL archive, restores it into a fresh temporary database, and runs migrations plus `alembic check` there. After the backend health probe passes, it upgrades the release database, starts the gateway, and verifies both service health checks and the public HTTPS readiness endpoint. `/health` is liveness. `/health/ready` requires a reachable PostgreSQL database at the image’s expected Alembic revision.

## Rollback after approval

1. Stop the new gateway and keep the failed database and release archive intact. Read the adjacent `.release-info` file for the previous gateway and backend image IDs.
2. Restore the verified pre-release archive into a **new** database. From the repository directory, source the helper and define the existing Compose PostgreSQL connection. Use a unique target name and an absolute archive path.

   ```bash
   source ops/database.sh
   pg() { docker compose -f compose.yaml -f compose.production.yaml exec -T postgres "$@"; }
   restore_new_database /var/backups/qwen-inference/approved-release.dump llm_restore_approved
   ```

3. Tag the previous image IDs with local rollback tags and use those tags for `GATEWAY_IMAGE` and `LLAMA_IMAGE`. Point `APP_DATABASE_NAME` at the restored database. Verify the restored Alembic revision using the previous gateway image before starting services. Keep the approved TLS overlay and monitoring overlay if applicable.
4. Verify the gateway and backend through the approved health paths and run a test inference. Update the GitHub `production` environment’s `APP_DATABASE_NAME` before a future release if the restored database remains active. Writes after the pre-release backup remain in the failed database and need deliberate reconciliation.

The workflow leaves a failed cutover stopped for review. The restore helper refuses names outside the rollback namespace and creates the target database before loading the archive. [PostgreSQL backup documentation](https://www.postgresql.org/docs/16/app-pgdump.html) · [PostgreSQL restore documentation](https://www.postgresql.org/docs/16/app-pgrestore.html)
