# Firmware Update Over the Air (OTA)

LLSS delivers firmware updates to the e-Ink devices. It stores signed
release images, decides which release each device should run, and serves the
image in slices. The device does the rest: it writes the image into its
inactive flash bank, and its bootloader (MCUboot) checks the signature, swaps
the image in, and rolls it back if it doesn't confirm itself.

- Device side: `hello_eink/docs/OTA.md` in the firmware repo (`src/llss_ota.c`).
- Server side: `app/routers/firmware.py`, migration `alembic/versions/007_firmware_ota.py`.
- Wire contract: `llss_openapi.yaml`, tag `Firmware`.

## Contents

1. [Trust model](#trust-model)
2. [Data model](#data-model)
3. [Update channels](#update-channels)
4. [Device flow](#device-flow)
5. [Device API](#device-api)
6. [Admin API](#admin-api)
7. [Runbook: shipping a release](#runbook-shipping-a-release)
8. [Runbook: pulling a bad release](#runbook-pulling-a-bad-release)
9. [Runbook: a device reverted](#runbook-a-device-reverted)
10. [Device-side timing](#device-side-timing)
11. [Troubleshooting](#troubleshooting)
12. [Verification log](#verification-log)

---

## Trust model

**LLSS cannot make a device run unsigned code.** Images are MCUboot images
signed offline with the product's ECDSA-P256 key, which lives with the
firmware sources (`hello_eink/keys/`) and is never uploaded here. MCUboot
checks the signature before it swaps an image in. LLSS only delivers bytes:
a compromised LLSS or a corrupted file can at worst make a device download
something it then refuses to boot.

Two checks happen before MCUboot's:

| Where | Check |
|---|---|
| LLSS upload | MCUboot magic, header + body fit in the file, TLV area present (signed), build number 0 |
| Device, after download | SHA-256 of the whole slot equals the `sha256` LLSS offered |

**The signing key** is `keys/mcuboot-ecdsa-p256.pem` in the firmware repo
(not in git). Its backup is Guilherme's personal KeePass, entry
**"Key firmware LLSS"**. If it were lost, no shipped device could ever be
updated again. A newly generated key is no substitute: devices refuse images
signed with it.

## Data model

### `firmware_releases`

| Column | Meaning |
|---|---|
| `version` | `"M.m.r"`, parsed from the image header. Unique. |
| `channel` | `stable` or `beta` |
| `size`, `sha256` | Of the whole signed file, as offered to devices |
| `file_name` | `hello_eink-{version}-{sha12}.signed.bin`, inside `FIRMWARE_DIR` |
| `notes` | Free text |
| `is_active` | Offered and downloadable only when true |
| `created_at` | Upload time. The newest active release on a channel wins. |

### Columns added to `devices`

| Column | Meaning |
|---|---|
| `update_channel` | `stable` (default for new devices), `beta` or `none` |
| `ota_reverted_version` | The last version this device rolled back out of. Never offered to it again until cleared. |
| `firmware_reported_at` | Time of the last firmware check |
| `firmware_version` | Existing column; now updated on every firmware check, not just at registration |

Migration `007_firmware_ota` set `update_channel = 'none'` on every device
that existed before OTA. Those were bench units running USB-flashed builds,
and they are opted in by hand. The column's server default is `stable`, so a
device inserted after the migration, even by older code, is on `stable`.

### Image storage

Files live in `FIRMWARE_DIR` (default `/data/firmware`). In production that is
the host directory `<repo>/firmware`, mounted by `deploy/compose.yml`. The
database row and the file go together: back up both, delete neither alone.

## Update channels

| Device channel | Takes releases from |
|---|---|
| `stable` | `stable` |
| `beta` | `beta` and `stable` |
| `none` | nothing |

Within those, the device is offered the **most recently uploaded active**
release, not the highest version number. That is deliberate: to roll back,
deactivate the bad release and the previous one becomes the newest active
release again (see the runbook). Nothing is offered if that release:

- is the version the device already runs, or
- is the device's `ota_reverted_version`.

Recommended practice: put bench units on `beta`, field units on `stable`.
Upload new releases to `beta`, let the bench take them, then promote.

## Device flow

```
device                                   LLSS
------                                   ----
boot, then every 6 h (30 s on retry):
GET /devices/{id}/firmware?current=0.2.0 ---> records firmware_version
                                         <--- {"update":true,"version":"0.2.1",
                                                "size":1538892,"sha256":"7735..."}
loop, ~2 s of work between polls:
GET .../firmware/0.2.1/data?offset=0&length=16384      ---> 16 KiB
GET .../firmware/0.2.1/data?offset=16384&length=16384  ---> ...
  (connection lost? resume from the last offset on the next loop)
verify SHA-256 of slot1
request a TEST boot from MCUboot
wait: 01:00-05:00 local time, external power, 2 min without button presses
show "Atualizando dispositivo. Aguarde e não desconecte do carregador...", reboot
                  MCUboot: verify signature, swap slot1 <-> slot0
boot 0.2.1, unconfirmed
GET /devices/{id}/firmware?current=0.2.1 ---> records firmware_version = 0.2.1
up 2 min + that successful check:
  confirm the image (permanent)
```

If 0.2.1 resets before confirming (crash, hang ended by a power cycle, power
cut), MCUboot swaps 0.2.0 back. On its next check 0.2.0 sends
`?current=0.2.0&reverted=0.2.1`. LLSS logs a warning and stores
`ota_reverted_version = 0.2.1`, so 0.2.1 is not offered to that device again.

Device rules that bound what LLSS can cause:

- It never downloads while running an unconfirmed image, because slot1 then
  holds the rollback image.
- It attempts a given version at most 2 times, whatever LLSS offers.
- Losing the network never makes it reboot. An unconfirmed image with no
  network simply keeps running unconfirmed.
- An offer equal to the running version is ignored.

## Device API

Both endpoints use the device's normal Bearer access token. The `device_id`
in the path must be the token's device: another device's id gets 403.

### `GET /devices/{device_id}/firmware?current=X[&reverted=Y]`

```json
{"update": false}
```
```json
{"update": true, "version": "0.2.1", "size": 1538892,
 "sha256": "77352f23247a318f6043633889da502f2ffc270d2a0c04b2b4529185452f7c9b"}
```

Fields that don't apply are **omitted, not null**
(`response_model_exclude_none`). The device's Zephyr JSON parser rejects
nulls. Keep this in mind before adding fields.

### `GET /devices/{device_id}/firmware/{version}/data?offset=N&length=M`

Raw bytes `[N, N+M)`, `application/octet-stream`. `length` ≤ 65536; the device
uses 16384. The last slice is short. Responses:

| Code | Meaning / device reaction |
|---|---|
| 200 | Bytes |
| 404 | Release unknown or **deactivated**: the device aborts the download |
| 416 | Offset past the end: the device aborts |
| 500 | File missing from `FIRMWARE_DIR`: the device retries later |

Why query parameters and not `Range:`? The device's HTTP client is minimal,
and a plain GET with a known body length is the most robust thing it does.

## Admin API

Under `/api/admin`, behind the traefik basic-auth like every admin route.
Examples assume `ADMIN=https://eink.tutu.eng.br/api/admin` and `-u <user>`.

### Upload a release

```bash
curl -u <user> -F channel=beta -F notes="fix clock drift" \
     -F file=@build/hello_eink/zephyr/zephyr.signed.bin \
     $ADMIN/firmware
```

| Code | Reason |
|---|---|
| 201 | Created and active immediately |
| 409 | That version already exists: bump `VERSION` |
| 422 | Not MCUboot (`zephyr.bin` instead of `zephyr.signed.bin`), truncated, unsigned, build number ≠ 0, or bad channel |

Note: **the release is live as soon as it is uploaded.** Every device on a
matching channel is offered it on its next check.

### List releases

```bash
curl -u <user> $ADMIN/firmware
```

### Deactivate, reactivate or promote

```bash
curl -u <user> -X PATCH -H 'Content-Type: application/json' \
     -d '{"is_active": false}' $ADMIN/firmware/0.2.1
curl -u <user> -X PATCH -H 'Content-Type: application/json' \
     -d '{"channel": "stable"}' $ADMIN/firmware/0.2.1
```

### Device channel and revert state

```bash
curl -u <user> -X POST -H 'Content-Type: application/json' \
     -d '{"channel": "beta"}' $ADMIN/devices/dev_xxx/update-channel
curl -u <user> -X POST $ADMIN/devices/dev_xxx/clear-ota-revert
curl -u <user> $ADMIN/devices/dev_xxx  # firmware_version, update_channel, ota_reverted_version
```

## Runbook: shipping a release

1. In the firmware repo, bump `VERSION` (`PATCHLEVEL` or `VERSION_MINOR`,
   never `VERSION_TWEAK`) and do a **pristine** build.
2. Upload `zephyr.signed.bin` to `beta`.
3. Watch a beta device take it: `GET /admin/devices/dev_xxx` shows
   `firmware_version` change when the device comes back on the new version.
   (The app's own `INFO` log lines are not emitted: LLSS configures no
   logging, so only uvicorn's access log and app warnings reach
   `docker logs`. A download shows there as a run of
   `GET .../firmware/0.2.1/data?offset=...` requests.)
4. Wait at least a day on beta, since installs happen 01:00–05:00, then
   promote: `PATCH {"channel": "stable"}`.
5. Field devices download during the day and install the following night.

## Runbook: pulling a bad release

1. `PATCH /admin/firmware/<bad> {"is_active": false}`.
2. Effect on devices:
   - not yet downloaded: they are no longer offered it;
   - mid-download: the next slice returns 404, so they abort;
   - downloaded but not yet installed: **they still install it that night.**
     The image is already in their slot1 and the test boot is already
     requested; the device doesn't re-check before rebooting. If that
     matters, see the troubleshooting note on this gap;
   - running it: their next check offers the previous active release as a
     normal update, so the rollback is an ordinary OTA.
3. Fix, bump the version, upload the fix.

A release cannot be re-uploaded under the same version (409). Every fix
gets a new version number.

## Runbook: a device reverted

Symptoms: the LLSS log shows
`device dev_xxx reverted out of firmware 0.2.1 (now running 0.2.0)`, and
`GET /admin/devices/dev_xxx` shows `ota_reverted_version: "0.2.1"`.

That means 0.2.1 reset before it stayed up 2 minutes and completed a firmware
check: it crashed, could not reach LLSS, or lost power during the test boot.

1. Get the device's console log of the test boot if you can. Use serial on
   the bench, or the remote console once phase 2 lands.
2. Fix and ship a **new** version. The block applies only to 0.2.1, so a
   0.2.2 is offered normally.
3. If the revert was spurious (for example someone unplugged it), clear it
   with `POST /admin/devices/dev_xxx/clear-ota-revert`. The device also caps
   attempts at 2 per version on its own side, and that counter is not
   cleared from here.

## Device-side timing

From the firmware's Kconfig (`CONFIG_LLSS_OTA_*`). These are firmware build
options, not LLSS settings.

| Setting | Field image | Bench `ota-test.conf` |
|---|---|---|
| Check interval | 6 h | 60 s |
| Retry after a failed check | 5 min | 30 s |
| Slice size | 16 KiB | 16 KiB |
| Work per loop iteration | 2 s | 2 s |
| Install window (local time) | 01:00–05:00 | any time |
| Idle before reboot | 120 s | 10 s |
| Confirm after | 120 s up + 1 check | 45 s up + 1 check |
| Attempts per version | 2 | 2 |

Downloads run at any hour. Download start and install both also need
external power, through a firmware hook that is always true until battery
management exists. Local time is UTC plus the device's configured timezone
offset; without a valid clock the device does not install.

A 1.5 MB image takes about 1.5 minutes to download on the bench, interleaved
with normal polling.

## Troubleshooting

| Symptom | Look at |
|---|---|
| Device never offered anything | `update_channel` (`none`?), release `is_active`, release channel vs device channel, `ota_reverted_version` |
| Offered but never downloads | Device is running an unconfirmed image (still confirming, or stuck without LLSS), or it already used up its 2 attempts at that version |
| Downloaded, never installs | Outside 01:00–05:00, buttons pressed in the last 2 min, or no valid clock (no SNTP) |
| Upload 422 "bad magic" | You uploaded `zephyr.bin`; upload `zephyr.signed.bin` |
| Upload 422 "build number" | `VERSION_TWEAK` ≠ 0; bump `PATCHLEVEL` instead |
| Device offered the same version forever | Image header version ≠ what the device reports. The build was not pristine after changing `VERSION`, so the header kept the old version. |
| 500 on `/data` | DB row exists but the file is gone: is the `firmware/` volume mounted? |

Known gap: a release deactivated after a device has downloaded it is still
installed that night. Closing that gap means re-checking the offer just
before the reboot. It has not been needed so far because releases go through
beta first.

## Verification log

Tests in the repo:

- `tests/test_firmware_header.py`: image header validation (pytest, no DB).
- `tests/integration/firmware_ota_check.py`: 37 end-to-end API checks
  against a throwaway stack (`docs/deployment.md`, "Testing").

On hardware, 2026-12-08, against production, with bench board
`dev_7380c1e5ca58` (ESP32-S3, firmware built with `ota-test.conf`):

| Step | Result |
|---|---|
| Migration 006 → 007 | Applied, and the 6 existing devices set to `none` |
| Board on 0.2.0, put on `beta`, 0.2.1 uploaded | Offered on the next check |
| Download | 1538892 B in about 1.5 min, interleaved with normal polling; SHA-256 matched |
| Install | Rebooted; MCUboot "Swap type: test", move algorithm, booted v0.2.1 unconfirmed |
| Confirm | `Firmware 0.2.1 confirmed` at 47 s uptime; LLSS `firmware_version = 0.2.1` |
| 0.2.2 uploaded, downloaded, test-booted | As above |
| Board hard-reset during 0.2.2's test boot | MCUboot swapped 0.2.1 back. The firmware logged "Update 0.2.2 did not stick — running 0.2.1 (rolled back)" and reported `reverted=0.2.2`. LLSS logged the warning, stored `ota_reverted_version = 0.2.2` and stopped offering it. |
| Device credentials and settings | Survived every swap: no re-authorization, same `device_id` throughout |

Both test releases were then deactivated.
