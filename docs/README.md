# LLSS documentation

| Document | What it covers |
|---|---|
| [`../llss_openapi.yaml`](../llss_openapi.yaml) | The wire contract: every device, instance and admin endpoint |
| [`../hlss_openapi.yaml`](../hlss_openapi.yaml) | What an HLSS backend must implement |
| [admin-api.md](admin-api.md) | Admin workflow: HLSS types, instances, devices, assignments, firmware releases |
| [protocol_extension.md](protocol_extension.md) | Button-label strips and press feedback |
| [firmware-ota.md](firmware-ota.md) | Firmware update over the air: trust model, channels, device flow, API, runbooks (ship / pull / revert), troubleshooting |
| [deployment.md](deployment.md) | Production topology, configuration, deploy + migration procedure, rollback, backups, pinned dependencies, logs, testing, current production state |

Device side (firmware repo, `hello_eink`): `docs/OTA.md` for the update
client, `docs/INTERFACE_DESIGN.md` for screens and buttons.
