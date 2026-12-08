"""End-to-end check of the firmware OTA endpoints against a running LLSS.

NOT a pytest module (the file name keeps pytest from collecting it): it needs
a live LLSS and Postgres, and it writes devices and releases into that
database. **Never point it at production.** Use a throwaway Postgres, see
docs/deployment.md ("Testing the OTA API").

Run it inside the LLSS image, which has httpx and the app's auth module for
minting device access tokens (same SECRET_KEY as the server under test):

    python tests/integration/firmware_ota_check.py http://<llss>:<port>

Images are synthetic MCUboot images: LLSS only checks the header (magic,
sizes, TLV area present, build number), never the signature, so a few KiB of
random body behind a real header exercises exactly the code a real
zephyr.signed.bin does. Device ids and versions are random per run, so it
can be re-run against the same database.
"""

import hashlib
import os
import random
import struct
import sys
import uuid

import httpx

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "app"))
sys.path.insert(0, "/app")  # inside the LLSS image
from auth import create_access_token  # noqa: E402

BASE = sys.argv[1].rstrip("/") + "/api"
c = httpx.Client(timeout=30)
fails = 0

IMAGE_MAGIC = 0x96F3B83D
HDR_SIZE = 32


def image(version, build=0, signed=True, body_size=40000):
    """A minimal MCUboot image: 32-byte header, body, optional TLV area."""
    major, minor, rev = (int(x) for x in version.split("."))
    body = os.urandom(body_size)
    hdr = struct.pack(
        "<IIHHIIBBHI", IMAGE_MAGIC, 0, HDR_SIZE, 0, len(body), 0,
        major, minor, rev, build,
    )
    hdr += b"\0" * (HDR_SIZE - len(hdr))
    tlv = (b"\x07\x69" + struct.pack("<H", 68) + os.urandom(68)) if signed else b""
    return hdr + body + tlv


def check(cond, what):
    global fails
    print(("PASS " if cond else "FAIL ") + what)
    if not cond:
        fails += 1


def reg():
    r = c.post(f"{BASE}/auth/devices/register", json={
        "hardware_id": "ota_check_" + uuid.uuid4().hex[:10],
        "firmware_version": "0.1.0",
        "display": {"width": 800, "height": 480, "bit_depth": 1, "partial_refresh": True}})
    assert r.status_code in (200, 201), r.text
    dev = r.json()["device_id"]
    assert c.post(f"{BASE}/admin/devices/{dev}/authorize").status_code == 200
    return dev, {"Authorization": "Bearer " + create_access_token(dev)}


def upload(data, channel="stable"):
    return c.post(f"{BASE}/admin/firmware",
                  files={"file": ("zephyr.signed.bin", data)},
                  data={"channel": channel})


def offer(dev, h, **params):
    params.setdefault("current", "0.1.0")
    return c.get(f"{BASE}/devices/{dev}/firmware", params=params, headers=h)


# Versions unique to this run.
m = random.randint(100, 250)
V1, V2, V3 = f"9.{m}.1", f"9.{m}.2", f"9.{m}.3"

dev, h = reg()
dev_b, h_b = reg()

# New devices default to stable.
check(c.get(f"{BASE}/admin/devices/{dev}").json()["update_channel"] == "stable",
      "new device defaults to the stable channel")

# Upload validation.
r = upload(b"\x00" * 64)
check(r.status_code == 422 and "magic" in r.text, "non-MCUboot file rejected (bad magic)")
check(upload(image(V1, signed=False)).status_code == 422, "unsigned image rejected")
r = upload(image(V1, build=5))
check(r.status_code == 422 and "build number" in r.text, "non-zero build number rejected")
check(upload(image(V1)[:1000]).status_code == 422, "truncated image rejected")
img1 = image(V1)
r = upload(img1)
check(r.status_code == 201 and r.json()["version"] == V1, f"{V1} uploaded, version read from header")
check(upload(image(V1)).status_code == 409, "duplicate version -> 409")
check(upload(image(V3), channel="bogus").status_code == 422, "bad release channel rejected")

# Offer: fields omitted, never null (the device's JSON parser rejects null).
r = offer(dev, h, current=V1)
check(r.status_code == 200 and r.json() == {"update": False}, "no-update answer is exactly {update:false}")
o = offer(dev, h).json()
check(o.get("update") is True and o.get("version") == V1, f"0.1.0 device offered {V1}")
check(None not in o.values(), "offer has no null fields")
check(o["size"] == len(img1) and o["sha256"] == hashlib.sha256(img1).hexdigest(),
      "offered size and sha256 match the uploaded file")

# Sliced download reassembles to the uploaded file.
data = b""
while len(data) < o["size"]:
    r = c.get(f"{BASE}/devices/{dev}/firmware/{V1}/data",
              params={"offset": len(data), "length": 16384}, headers=h)
    assert r.status_code == 200, r.text
    data += r.content
check(hashlib.sha256(data).hexdigest() == o["sha256"], f"sliced download of {len(data)} B matches sha256")
r = c.get(f"{BASE}/devices/{dev}/firmware/{V1}/data", params={"offset": o["size"]}, headers=h)
check(r.status_code == 416, "offset past end -> 416")
r = c.get(f"{BASE}/devices/{dev}/firmware/{V1}/data", params={"length": 70000}, headers=h)
check(r.status_code == 422, "slice over 64 KiB refused")
r = c.get(f"{BASE}/devices/{dev}/firmware/0.0.0/data", headers=h)
check(r.status_code == 404, "unknown version -> 404")

# A device may only ask about, and download for, itself.
check(offer(dev, h_b).status_code == 403, "other device's token -> 403 (check)")
r = c.get(f"{BASE}/devices/{dev}/firmware/{V1}/data", headers=h_b)
check(r.status_code == 403, "other device's token -> 403 (download)")
check(c.get(f"{BASE}/devices/{dev}/firmware", params={"current": "0.1.0"}).status_code in (401, 403),
      "no token -> refused")

# Up to date after install; the reported version is recorded.
check(offer(dev, h, current=V1).json()["update"] is False, f"device on {V1} -> no update")
check(c.get(f"{BASE}/admin/devices/{dev}").json()["firmware_version"] == V1, "reported version recorded")

# Revert: booted back to 0.1.0 out of V1 -> never offered again until cleared.
check(offer(dev, h, reverted=V1).json()["update"] is False, "reverted version not re-offered")
check(c.get(f"{BASE}/admin/devices/{dev}").json()["ota_reverted_version"] == V1, "revert recorded on device")
check(offer(dev, h).json()["update"] is False, "still blocked on the next ordinary check")
r = c.post(f"{BASE}/admin/devices/{dev}/clear-ota-revert")
check(r.json().get("cleared") == V1, "clear-ota-revert reports what it cleared")
check(offer(dev, h).json()["update"] is True, "offered again after admin clears the revert")

# Rollback by deactivation: newest active release wins, so pulling V2
# makes V1 the offer again.
img2 = image(V2)
check(upload(img2).status_code == 201, f"{V2} uploaded")
check(offer(dev, h).json().get("version") == V2, f"newest release {V2} offered")
c.patch(f"{BASE}/admin/firmware/{V2}", json={"is_active": False})
check(offer(dev, h).json().get("version") == V1, f"after pulling {V2}, {V1} is offered again")
check(offer(dev, h, current=V2).json().get("version") == V1,
      f"device running pulled {V2} is offered {V1} (rollback as an ordinary update)")
r = c.get(f"{BASE}/devices/{dev}/firmware/{V2}/data", headers=h)
check(r.status_code == 404, "deactivated release not downloadable (device aborts)")

# Channel none -> never offered.
c.post(f"{BASE}/admin/devices/{dev}/update-channel", json={"channel": "none"})
check(offer(dev, h).json()["update"] is False, "channel none -> no update")
check(c.post(f"{BASE}/admin/devices/{dev}/update-channel", json={"channel": "bogus"}).status_code == 422,
      "bad device channel rejected")

# Beta: a beta release reaches beta devices only.
check(upload(image(V3), channel="beta").status_code == 201, f"{V3} uploaded to beta")
check(offer(dev_b, h_b).json().get("version") != V3, "stable device ignores beta release")
c.post(f"{BASE}/admin/devices/{dev_b}/update-channel", json={"channel": "beta"})
check(offer(dev_b, h_b).json().get("version") == V3, "beta device gets beta release")
c.patch(f"{BASE}/admin/firmware/{V3}", json={"channel": "stable"})
c.post(f"{BASE}/admin/devices/{dev_b}/update-channel", json={"channel": "stable"})
check(offer(dev_b, h_b).json().get("version") == V3, "promoted release reaches stable devices")

# Leave nothing active behind from this run.
for v in (V1, V3):
    c.patch(f"{BASE}/admin/firmware/{v}", json={"is_active": False})

print("\n%d failure(s)" % fails)
sys.exit(1 if fails else 0)
