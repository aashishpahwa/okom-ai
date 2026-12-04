# Deploying the Okom pilot

This is the operator runbook for the pilot. The manually triggered `Deploy pilot` GitHub
Actions workflow is the normal deployment path; direct SSH is the fallback. For the routing
model, production authentication requirements, and application configuration background,
see [`../docs/DEPLOY.md`](../docs/DEPLOY.md). This runbook covers only the pilot-specific path.

## What runs where

Images are published to GHCR by the `Release images` workflow. The shared VPS pulls the
immutable release images; no source checkout is required on the server.

The VPS stores the Compose file and its root-owned environment file in the pilot deployment
directory. Compose project `okom-pilot` owns four services and no host ports:

| Service | Purpose | Persistent state |
|---|---|---|
| `postgres` | Pilot-only PostgreSQL | Named volume selected by `POSTGRES_VOLUME_NAME` |
| `api` | HTTP API behind the existing Traefik instance | None |
| `worker` | Background campaign execution | None |
| `web` | nginx serving the built SPA behind Traefik | None |

The profiled `migrate` service is a one-shot runner, not a long-running service. Every pilot
service opts out of Watchtower updates.

## Configure

Copy [`deploy/.env.example`](.env.example) to the VPS pilot deployment directory as `.env`,
fill every value needed by the selected provider, and set its mode to `600`. Keep that file
only on the host; never commit it or print it in a terminal transcript.

Use immutable image tags, normally the seven-character Git commit ID. Keep the Postgres
image digest-pinned. `PUBLIC_URL`, `BETTER_AUTH_URL`, and the two `VITE_*` build arguments
are baked into the web image, so a URL change requires rebuilding it.

Image selection belongs only in `/opt/okom-pilot/.env`: set `API_IMAGE`, `WEB_IMAGE`, and
`MIGRATE_IMAGE` there. The Compose services must keep their variable references exactly as
`${API_IMAGE:?set API_IMAGE}` and `${WEB_IMAGE:?set WEB_IMAGE}` (with the worker sharing
`API_IMAGE`); never replace those expressions with hard-coded release tags. A hard-coded
tag silently overrides `.env` and prevents the intended release from being recreated.

The pilot Compose file manages `INTERNAL_NETWORK_NAME`: on a fresh host, Compose creates
the network on the first `up` and can remove it after the project's containers are gone.
Do not mark it `external` for a clean deployment, because an external network must be
created separately before Compose can start anything. When adopting a pre-existing network
whose Compose ownership labels do not match this file's `okom-pilot-internal` key, a host-local
override may instead set that network to `external: true` and omit `driver`; Compose will
then attach services by the configured name without creating or deleting the network.

## Configure deployment access

Set the server address as the `DEPLOY_HOST` repository variable. The deploy workflow also
requires two GitHub Actions repository secrets:

- `DEPLOY_SSH_KEY`: the private half of a dedicated, unencrypted Ed25519 key whose public
  half is installed for `root` on the VPS.
- `DEPLOY_KNOWN_HOSTS`: a pinned `known_hosts` entry for `<your-server-ip>`, verified against
  the host key fingerprint through an already trusted channel before it is saved in GitHub.

Generate a new key pair specifically for Actions; do not reuse a personal key:

```bash
ssh-keygen -t ed25519 -N '' -C okom-github-actions-deploy -f okom-github-actions-deploy
ssh-keyscan -H <your-server-ip> > okom-github-actions-known-hosts
ssh-keygen -lf okom-github-actions-known-hosts
```

Verify the scanned fingerprint through the Hostinger console or an existing trusted SSH
connection. Add `okom-github-actions-deploy.pub` to `/root/.ssh/authorized_keys`, then set
the two repository secrets without printing their contents:

```bash
gh secret set DEPLOY_SSH_KEY < okom-github-actions-deploy
gh secret set DEPLOY_KNOWN_HOSTS < okom-github-actions-known-hosts
```

The workflow's read-only `GITHUB_TOKEN` is provided automatically and is used only to
resolve the current `main` SHA. GHCR authentication remains on the VPS; its existing
read-only package credential is not copied into GitHub Actions.

## Deploy through GitHub Actions

In the repository's Actions tab, select `Deploy pilot`, choose **Run workflow**, and leave
`image_tag` as `auto` to deploy the immutable `sha-` tag for the current tip of `main`.
To deploy another published revision, enter its exact seven-character tag, such as
`sha-1a2b3c4`; mutable tags such as `main` and `latest` are rejected.

The workflow serializes pilot deployments, verifies the pinned SSH host identity, and then:

1. backs up `/opt/okom-pilot/docker-compose.pilot.yml` and `.env` under
   `/opt/okom-pilot/backups/`;
2. copies `deploy/docker-compose.pilot.yml` from the checkout over the one on the box and
   checks that `.env` still satisfies it, then updates the three image variables and the
   non-secret settings in `deploy/pilot.settings.env` inside `.env`, and pulls the matching
   GHCR images;
3. runs the one-shot migration with `--no-deps`;
4. recreates only `api`, `worker`, and `web` with `--no-deps`;
5. waits for the API container to become healthy and for the worker and web containers to
   be running, then polls the public health response and site status against a bounded
   readiness deadline before reporting running image digests.

The workflow never starts or recreates Postgres. Any command failure stops the deployment
and prints the exact backup-based revert command in the job log; it never auto-reverts.
Database migrations remain forward-only, so review a migration failure before restoring
older application images.

## Manual SSH fallback

Use the remaining instructions only if GitHub Actions is unavailable. They perform the same
release selection, migration, and narrowly scoped application recreation directly over SSH.

### Select and pull a release

GHCR packages inherit repository visibility and this repository is private, so the VPS
needs a one-time registry login before any pull will succeed. Without it every `docker
pull` below fails with `denied`. A classic PAT with only `read:packages` is enough; see
[`../docs/DEPLOY.md`](../docs/DEPLOY.md) for the same step on the panel route.

```bash
ssh "root@${PUBLIC_HOST}" \
  'echo "$GITHUB_PAT" | docker login ghcr.io -u aashishpahwa --password-stdin'
```

After the `Release images` workflow succeeds, use its seven-character commit SHA. It
publishes all three images under the same `sha-` tag:

```bash
TAG="sha-$(git rev-parse --short=7 HEAD)"
IMAGE_ROOT="ghcr.io/aashishpahwa"
API_IMAGE="${IMAGE_ROOT}/okom-api:${TAG}"
WEB_IMAGE="${IMAGE_ROOT}/okom-web:${TAG}"
MIGRATE_IMAGE="${IMAGE_ROOT}/okom-migrate:${TAG}"

ssh "root@${PUBLIC_HOST}" \
  docker pull "$API_IMAGE"
ssh "root@${PUBLIC_HOST}" \
  docker pull "$WEB_IMAGE"
ssh "root@${PUBLIC_HOST}" \
  docker pull "$MIGRATE_IMAGE"
```

All three pulls must succeed before you continue. The migrate image is built as the last
step of the `okom-api` matrix leg, so a workflow that failed partway can leave `okom-api`
and `okom-web` published at a `sha-` tag that `okom-migrate` never reached. A `manifest
unknown` here means the release is incomplete, not that the tag is wrong: re-run the
workflow rather than mixing tags across images.

Update `API_IMAGE`, `WEB_IMAGE`, and `MIGRATE_IMAGE` in the VPS `.env` to those exact tags.
Keep the previous values recorded for rollback. Do not replace the existing `.env` when
copying an updated Compose file.

### Migrate, deploy, and verify

Every command in this section passes `--no-deps`, so none of them starts the database. On a
fresh host, or after the Postgres container has been stopped, bring it up first and confirm
it is healthy. Compose does not recreate a running service whose image and configuration are
unchanged, so on a routine release this is a no-op and safe to repeat:

```bash
ssh "root@${PUBLIC_HOST}"
cd /opt/okom-pilot
docker compose -p okom-pilot -f docker-compose.pilot.yml up -d --no-build postgres
docker compose -p okom-pilot -f docker-compose.pilot.yml ps postgres
```

Then run the migration deliberately, before replacing the application containers:

```bash
cd /opt/okom-pilot
docker compose -p okom-pilot -f docker-compose.pilot.yml \
  --profile migrate run --rm --no-deps migrate
docker compose -p okom-pilot -f docker-compose.pilot.yml \
  up -d --no-deps --no-build api worker web
docker compose -p okom-pilot -f docker-compose.pilot.yml ps
```

The migrate runner deliberately uses `--no-deps`. Without it, Compose evaluates the
`depends_on` relationship and may recreate Postgres before starting the one-shot container.
Postgres must already be healthy and must remain untouched during an application release.

Verify the public health endpoint described in [`../docs/DEPLOY.md`](../docs/DEPLOY.md), then
walk the application flow affected by the release.

## Read logs

Read logs only through the pilot project and name the pilot services explicitly:

```bash
cd /opt/okom-pilot
docker compose -p okom-pilot -f docker-compose.pilot.yml \
  logs --tail=200 -f api worker web postgres
```

Do not print the `.env`, pass secret values on command lines, or use bare `docker inspect`.

## Roll back

Keep the previous immutable images loaded on the VPS. To roll back application code, restore
the previous `API_IMAGE`, `WEB_IMAGE`, and `MIGRATE_IMAGE` values in `.env`, then recreate
only the stateless application services:

```bash
cd /opt/okom-pilot
docker compose -p okom-pilot -f docker-compose.pilot.yml \
  up -d --no-deps --no-build api worker web
```

Database migrations are forward-only. Do not improvise a schema rollback or remove the
Postgres volume; stop and escalate if a migration itself must be reversed.

## Shared-host boundaries

This VPS runs other people's live services. Never touch these protected containers:
`hermes`, `hermes-dashboard`, `searxng-core`, `searxng-valkey`,
`matrix_xsign_bootstrap-homeserver-1`, `crawl4ai`, `watchtower`, or
`traefik-traefik-1`.

Never run `docker prune`. Never change the firewall, DNS, or global Traefik configuration.
Never run `docker compose down` without the explicit project name and Compose file path.
Do not inspect or read logs from non-pilot containers. The unhealthy Matrix homeserver and
Watchtower restart loop are pre-existing faults and must be left alone.
