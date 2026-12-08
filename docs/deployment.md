# Deployment and Operations

How LLSS runs in production, how to deploy a change safely, how to roll it
back, and how to test it without touching production data.

## Contents

1. [Production topology](#production-topology)
2. [Configuration](#configuration)
3. [Deploying a change](#deploying-a-change)
4. [Database migrations](#database-migrations)
5. [Rolling back](#rolling-back)
6. [Backups](#backups)
7. [Dependencies are pinned](#dependencies-are-pinned)
8. [Logs](#logs)
9. [Testing](#testing)
10. [Current production state](#current-production-state)

---

## Production topology

```
device ──HTTPS──> traefik (eink.tutu.eng.br, TLS)
                    ├── /api/admin, /api/debug, /docs, /redoc, /openapi.json
                    │      → basic auth (eink-auth middleware) → eink-llss:80
                    └── everything else → eink-llss:80  (device Bearer JWT)

eink-llss  (container, internal_containers macvlan 172.30.0.46, :80)
   ├── Postgres: container `postgres`, database eink_llss, schema eink_llss
   ├── HLSS: eink-hlss, eink-hlss-hass (other containers)
   └── /data/firmware  ← host <repo>/firmware   (OTA images)
```

- Checkout on the server: `/mnt/nvmepool/docker/eink/llss`.
- Compose file: `deploy/compose.yml` (project `eink-llss`). It inherits the
  `eink` traefik router, including the `embedded-debug` TLS options the ESP32
  needs.
- `deploy/compose.local.yml` is the host-network variant for running on a
  workstation (`:8008`).
- Devices only reach LLSS through traefik over HTTPS. The firmware pins
  public CA roots, so a device cannot be pointed at a local plain-HTTP
  instance. End-to-end device tests therefore run against production.

## Configuration

From `<repo>/.env` (never committed), read with `env_file`:

| Variable | Used for |
|---|---|
| `DATABASE_URL` | SQLAlchemy URL. `postgresql://...` uses psycopg2, the driver the image installs. |
| `SECRET_KEY` | Signs device access/refresh JWTs. Changing it logs every device out. |
| `HLSS_SHARED_KEY` | LLSS ↔ HLSS JWTs (defaults to `SECRET_KEY`) |
| `HLSS_JWT_ALGORITHM`, `HLSS_JWT_CACHE_SKEW_SECONDS` | HLSS token details (`HLSS_JWT_EXPIRATION_HOURS`, present in production's `.env`, is read by nothing) |
| `LLSS_BASE_URL`, `LLSS_SERVICE_ID` | How LLSS identifies itself to HLSS |
| `HOST`, `PORT`, `DEBUG` | Server binding (`PORT=80` is set in compose) |
| `FIRMWARE_DIR` | Where OTA images are stored. Set in compose to `/data/firmware`, which is the mounted volume. |

`.env.example` lists them with placeholder values.

## Deploying a change

The normal path is a git pull and a rebuild on the server. **If the change
adds a migration, the migration runs first**, before the new code starts
(see below).

```bash
cd /mnt/nvmepool/docker/eink/llss
B=/mnt/nvmepool/docker/eink/backups; D=$(date +%Y%m%d)

# 1. Back up the schema (see Backups) and keep the running image for rollback
docker exec postgres pg_dump -U eink_root -n eink_llss eink_llss | gzip > $B/eink_llss_$D.sql.gz
docker tag eink-llss:debug eink-llss:pre-$D

# 2. Get the code and build (the old container keeps serving meanwhile)
git pull
docker compose -f deploy/compose.yml build

# 3. Migrate with the NEW image against the live DB, before switching.
#    Borrow the running container's network namespace: `compose run` would
#    try to take the service's fixed macvlan IP, which is in use.
docker run --rm --network container:eink-llss --env-file .env eink-llss:debug alembic upgrade head

# 4. Switch, then check health
docker compose -f deploy/compose.yml up -d
docker exec eink-llss python -c "import urllib.request;print(urllib.request.urlopen('http://localhost:80/health').read())"
docker logs --since 2m eink-llss | grep -iE "traceback|error"
```

A device keeps working through a restart. It retries with backoff, so a
gap of a few seconds only delays one poll.

## Database migrations

- Alembic, in `alembic/versions/`, `001` to `007`. `alembic current`
  inside the container shows the state. Production is at
  `007_firmware_ota`.
- **Why migrations run before the new code starts:** at startup the app runs
  `Base.metadata.create_all()`. That creates missing *tables* but never adds
  *columns*. New code started against an old schema crashes or 500s on the
  first query that touches a new column, and if it created a table itself,
  the migration later has to tolerate that table already existing (`007`
  does).
- `alembic/env.py` commits right after `SET search_path`. Without that
  commit, SQLAlchemy 2.0 rolled back the whole `upgrade`/`stamp` when the
  connection closed, and it reported success anyway. Fixed 2026-12-08; keep it.
- Migrations that add a column with a value for existing rows set a
  `server_default`, then change it to the long-term default. For example,
  `007` gives existing devices `update_channel = 'none'` and new ones
  `'stable'`.
- `migrations/*.sql` and `database.sql` are the pre-Alembic history, kept for
  reference only. Don't run them.

## Rolling back

Code only (no migration involved, or a migration the old code tolerates):

```bash
docker tag eink-llss:pre-<date> eink-llss:debug
docker compose -f deploy/compose.yml up -d --no-build
```

A migration that only *adds* tables or columns is tolerated by the old code:
it ignores them. That was the case for `007`, so rolling the code back
doesn't require downgrading the database. To undo a migration:
`docker exec eink-llss alembic downgrade -1`, using the image that contains
it. Last resort: restore the schema from the backup.

## Backups

Two things make up LLSS state. Back them up together:

1. **The schema:**
   `docker exec postgres pg_dump -U eink_root -n eink_llss eink_llss | gzip > ...`
   It is about 90 MB compressed, mostly stored frames.
2. **`<repo>/firmware/`**, the OTA images. `firmware_releases` rows point at
   these files by name. A row without its file returns 500 when a device
   downloads that release.

Restore the schema into a scratch database first and check it there.
Restoring over production replaces every device's credentials, frames and
assignments.

## Dependencies are pinned

`deploy/Dockerfile` installs `requirements.txt` under
`deploy/constraints.txt`, which is a `pip freeze` of the production image.

This exists because an unpinned rebuild on 2026-12-08 pulled SQLAlchemy 2.1.
SQLAlchemy 2.1 maps `postgresql://` to psycopg 3, which isn't installed, so
the new container crash-looped and production was rolled back.

To upgrade a package on purpose:

1. Edit `requirements.txt` and/or `constraints.txt`.
2. Rebuild and run the tests (below).
3. Refreeze: `docker run --rm eink-llss:<new> pip freeze`, and keep the
   header comment.

## Logs

`docker logs eink-llss` has uvicorn's access log plus application
**warnings and errors only**. The app configures no logging, so `INFO` from
app modules is dropped.

| What happened | What to grep for |
|---|---|
| A device's polls | `GET /api/devices/<id>/state` |
| An OTA download | A run of `GET .../firmware/<v>/data?offset=...` |
| An OTA revert | `device <id> reverted out of firmware <v>` (warning) |

## Testing

**Never run tests or migrations against the production database.** The
`.env` of a workstation checkout may point at production too, so check
`DATABASE_URL` first.

### Unit tests

```bash
python -m pytest tests/test_firmware_header.py   # no DB needed
```

The other `tests/test_*.py` import the app with `TestClient` and need a
database. Run them against a throwaway one (below).

### Throwaway stack

```bash
docker network create llss-test
docker run -d --rm --name llss-pg --network llss-test \
    -e POSTGRES_USER=t -e POSTGRES_PASSWORD=t -e POSTGRES_DB=eink_llss postgres:17-alpine
docker exec llss-pg psql -U t -d eink_llss -c "CREATE SCHEMA eink_llss"
docker build --network host -f deploy/Dockerfile -t eink-llss:test .
docker run --rm --network llss-test -e DATABASE_URL=postgresql://t:t@llss-pg:5432/eink_llss \
    eink-llss:test alembic upgrade head
docker run -d --rm --name llss-app --network llss-test -p 127.0.0.1:18099:8008 \
    -e DATABASE_URL=postgresql://t:t@llss-pg:5432/eink_llss \
    -e SECRET_KEY=testsecret -e FIRMWARE_DIR=/tmp/fw eink-llss:test
```

Testing a migration against realistic data: restore a production dump into
`llss-pg` (schema only, or with data), then run `alembic upgrade head` and
`downgrade -1`. The `007` migration was tested this way, with existing
device rows.

### Firmware OTA API

```bash
docker run --rm --network llss-test -e SECRET_KEY=testsecret \
    -e DATABASE_URL=postgresql://t:t@llss-pg:5432/eink_llss \
    -v $PWD/tests:/tests:ro eink-llss:test \
    python /tests/integration/firmware_ota_check.py http://llss-app:8008
```

That is 37 checks: upload validation, offers, sliced download, auth, reverts,
rollback by deactivation, and channels. It mints device tokens with
`SECRET_KEY`, which must match the server's. See
[firmware-ota.md](firmware-ota.md).

## Current production state

As of 2026-12-08 (evening):

- The server checkout is at `main`, clean. The firmware OTA work is
  committed, and plain `git pull` + rebuild deploys work again.
- The running image `eink-llss:ota-20261208` was built from that same code
  before it was committed, and loaded with `docker save | docker load`. The
  next rebuild replaces it with an identical package set (constraints).
- Rollback points: image `eink-llss:pre-ota` (pre-OTA code; it tolerates
  the `007` schema), backup
  `/mnt/nvmepool/docker/eink/backups/eink_llss_pre_ota_20261208.sql.gz`.
- Database at `007_firmware_ota`. Releases (all `beta`):
  - `0.3.2`: battery support (power monitor, low/critical warnings, idle
    polling on battery) and the OTA fix that marks the test boot only at
    the install reboot. Active, newest;
  - `0.3.1`: WiFi supervisor (setup AP only after 15 min). Active;
  - `0.3.0`: the first field release. Active;
  - `0.2.1` and `0.2.2`: bench test images with fast timings, inactive.

  Keep the `0.2.x` images inactive.
- Devices:
  - bench board `dev_7380c1e5ca58` is on `beta`, running 0.3.1. Its false
    `0.3.1` revert (caused by a USB reflash, see the firmware's
    docs/OTA.md) was cleared on 2026-12-08;
  - Kit2 `dev_b3fa62b2e213` (on pcut) was USB-migrated to MCUboot + 0.3.0
    and is on `beta`;
  - every other device is on `none`.
