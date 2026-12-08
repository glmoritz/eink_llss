"""
Firmware update (OTA) routes.

Device side (Bearer device access token):
  GET /devices/{device_id}/firmware?current=X[&reverted=Y]
      Reports the running version (and a version MCUboot just reverted out
      of) and answers whether an update is offered.
  GET /devices/{device_id}/firmware/{version}/data?offset=N&length=M
      One slice of the signed image. The device downloads in slices so a
      dropped connection costs one slice, not the whole image.

Admin side (under /admin, protected by the reverse proxy like the rest):
  POST  /admin/firmware                         upload a signed image
  GET   /admin/firmware                         list releases
  PATCH /admin/firmware/{version}               activate/deactivate, move channel
  POST  /admin/devices/{device_id}/update-channel
  POST  /admin/devices/{device_id}/clear-ota-revert

Safety model: the image is an MCUboot image signed offline. MCUboot checks the
signature before it swaps the image in and rolls back an image that does not
confirm itself, so this service only has to deliver bytes; it cannot make a
device run code that was not signed with the product key.

The version is read from the image header, never typed in, and must equal the
string the device reports (APP_VERSION_STRING, "M.m.r"). If those two ever
disagreed the device would look permanently out of date and be offered the
same image forever, which is why uploads with a non-zero build number are
refused: the device does not report it.
"""

import hashlib
import logging
import os
import re
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db
from db_models import Device, FirmwareRelease
from dependencies import get_current_device

logger = logging.getLogger(__name__)

device_router = APIRouter(prefix="/devices", tags=["Firmware"])
admin_router = APIRouter(prefix="/admin", tags=["Firmware admin"])

CHANNELS = ("stable", "beta", "none")
RELEASE_CHANNELS = ("stable", "beta")
# Which release channels a device on a given update channel takes, newest wins.
CHANNEL_SOURCES = {
    "stable": ("stable",),
    "beta": ("beta", "stable"),
}

MAX_SLICE = 64 * 1024
VERSION_RE = re.compile(r"^\d{1,3}\.\d{1,3}\.\d{1,5}$")

# MCUboot image header (bootutil/image.h), little endian:
# magic u32, load_addr u32, hdr_size u16, protect_tlv_size u16, img_size u32,
# flags u32, version {major u8, minor u8, revision u16, build_num u32}.
IMAGE_MAGIC = 0x96F3B83D
IMAGE_HEADER = struct.Struct("<IIHHIIBBHI")


def _firmware_dir() -> Path:
    return Path(os.getenv("FIRMWARE_DIR", "/data/firmware"))


# =========================================================================
# Models
# =========================================================================


class FirmwareOffer(BaseModel):
    update: bool
    version: Optional[str] = None
    size: Optional[int] = None
    sha256: Optional[str] = None


class FirmwareReleaseOut(BaseModel):
    version: str
    channel: str
    size: int
    sha256: str
    notes: Optional[str] = None
    is_active: bool
    created_at: Optional[datetime] = None


class FirmwareReleaseUpdate(BaseModel):
    is_active: Optional[bool] = None
    channel: Optional[str] = None


class UpdateChannelBody(BaseModel):
    channel: str


# =========================================================================
# Helpers
# =========================================================================


def parse_mcuboot_header(data: bytes) -> str:
    """Validate an MCUboot image and return its version as "M.m.r".

    Raises ValueError with a human-readable reason.
    """
    if len(data) < IMAGE_HEADER.size:
        raise ValueError("file is too small to be an MCUboot image")
    (
        magic,
        _load_addr,
        hdr_size,
        _protect_tlv_size,
        img_size,
        _flags,
        major,
        minor,
        revision,
        build_num,
    ) = IMAGE_HEADER.unpack_from(data)
    if magic != IMAGE_MAGIC:
        raise ValueError(
            "not an MCUboot image (bad magic); upload zephyr.signed.bin, "
            "not zephyr.bin"
        )
    if hdr_size + img_size > len(data):
        raise ValueError("image is truncated (header + body longer than the file)")
    if len(data) == hdr_size + img_size:
        raise ValueError("image has no TLV area: it is not signed")
    if build_num != 0:
        raise ValueError(
            f"image build number is {build_num}; devices report M.m.r only, so a "
            "non-zero build number would make them look permanently outdated. "
            "Bump PATCHLEVEL in VERSION instead of VERSION_TWEAK."
        )
    return f"{major}.{minor}.{revision}"


def _release_for_channel(db: Session, channel: str) -> Optional[FirmwareRelease]:
    sources = CHANNEL_SOURCES.get(channel)
    if not sources:
        return None
    return (
        db.query(FirmwareRelease)
        .filter(
            FirmwareRelease.is_active.is_(True),
            FirmwareRelease.channel.in_(sources),
        )
        .order_by(FirmwareRelease.id.desc())
        .first()
    )


def _authorized_device(db: Session, device_id: str, token_device_id: str) -> Device:
    # A device may only ask about, and download for, itself.
    if device_id != token_device_id:
        raise HTTPException(status_code=403, detail="Token is for another device")
    device = db.query(Device).filter(Device.device_id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    return device


# =========================================================================
# Device endpoints
# =========================================================================


@device_router.get(
    "/{device_id}/firmware",
    response_model=FirmwareOffer,
    # The device JSON parser takes absent fields, not nulls.
    response_model_exclude_none=True,
)
async def check_firmware(
    device_id: str,
    current: str = Query(..., max_length=50),
    reverted: Optional[str] = Query(None, max_length=50),
    token_device_id: str = Depends(get_current_device),
    db: Session = Depends(get_db),
) -> FirmwareOffer:
    """Report the running firmware; get the update this device should take."""
    device = _authorized_device(db, device_id, token_device_id)

    if device.firmware_version != current:
        logger.info(
            "device %s firmware %s -> %s", device_id, device.firmware_version, current
        )
    device.firmware_version = current  # type: ignore[assignment]
    device.firmware_reported_at = datetime.now(timezone.utc)  # type: ignore[assignment]
    if reverted:
        logger.warning(
            "device %s reverted out of firmware %s (now running %s)",
            device_id,
            reverted,
            current,
        )
        device.ota_reverted_version = reverted  # type: ignore[assignment]
    db.commit()

    release = _release_for_channel(db, str(device.update_channel))
    if release is None or release.version == current:
        return FirmwareOffer(update=False)
    if release.version == device.ota_reverted_version:
        # It already failed on this device. Hold until an admin clears it.
        return FirmwareOffer(update=False)

    return FirmwareOffer(
        update=True,
        version=str(release.version),
        size=int(release.size),  # type: ignore[arg-type]
        sha256=str(release.sha256),
    )


@device_router.get("/{device_id}/firmware/{version}/data")
async def download_firmware_slice(
    device_id: str,
    version: str,
    offset: int = Query(0, ge=0),
    length: int = Query(MAX_SLICE, ge=1, le=MAX_SLICE),
    token_device_id: str = Depends(get_current_device),
    db: Session = Depends(get_db),
) -> Response:
    """Return bytes [offset, offset+length) of a release image."""
    _authorized_device(db, device_id, token_device_id)

    release = (
        db.query(FirmwareRelease)
        .filter(
            FirmwareRelease.version == version,
            FirmwareRelease.is_active.is_(True),
        )
        .first()
    )
    if release is None:
        raise HTTPException(status_code=404, detail="No such active release")
    if offset >= release.size:
        raise HTTPException(status_code=416, detail="Offset past end of image")

    path = _firmware_dir() / str(release.file_name)
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read(min(length, int(release.size) - offset))
    except OSError:
        logger.exception("firmware file missing for release %s", version)
        raise HTTPException(status_code=500, detail="Release file unavailable")

    return Response(content=data, media_type="application/octet-stream")


# =========================================================================
# Admin endpoints
# =========================================================================


@admin_router.post("/firmware", response_model=FirmwareReleaseOut, status_code=201)
async def upload_firmware(
    file: UploadFile = File(..., description="zephyr.signed.bin"),
    channel: str = Form("stable"),
    notes: Optional[str] = Form(None),
    db: Session = Depends(get_db),
) -> FirmwareReleaseOut:
    """Upload a signed MCUboot image. The version comes from its header."""
    if channel not in RELEASE_CHANNELS:
        raise HTTPException(status_code=422, detail=f"channel must be one of {RELEASE_CHANNELS}")

    data = await file.read()
    try:
        version = parse_mcuboot_header(data)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    if db.query(FirmwareRelease).filter(FirmwareRelease.version == version).first():
        raise HTTPException(
            status_code=409,
            detail=f"Release {version} already exists; bump the version",
        )

    sha256 = hashlib.sha256(data).hexdigest()
    file_name = f"hello_eink-{version}-{sha256[:12]}.signed.bin"
    fw_dir = _firmware_dir()
    fw_dir.mkdir(parents=True, exist_ok=True)
    tmp = fw_dir / (file_name + ".part")
    tmp.write_bytes(data)
    tmp.replace(fw_dir / file_name)

    release = FirmwareRelease(
        version=version,
        channel=channel,
        size=len(data),
        sha256=sha256,
        file_name=file_name,
        notes=notes,
        is_active=True,
    )
    db.add(release)
    db.commit()
    db.refresh(release)
    logger.info("firmware %s uploaded to channel %s (%d bytes)", version, channel, len(data))
    return FirmwareReleaseOut(**release.to_dict())


@admin_router.get("/firmware", response_model=List[FirmwareReleaseOut])
async def list_firmware(db: Session = Depends(get_db)) -> List[FirmwareReleaseOut]:
    releases = db.query(FirmwareRelease).order_by(FirmwareRelease.id.desc()).all()
    return [FirmwareReleaseOut(**r.to_dict()) for r in releases]


@admin_router.patch("/firmware/{version}", response_model=FirmwareReleaseOut)
async def update_firmware(
    version: str,
    body: FirmwareReleaseUpdate,
    db: Session = Depends(get_db),
) -> FirmwareReleaseOut:
    """Deactivate a bad release (devices then get the previous one) or move it."""
    release = db.query(FirmwareRelease).filter(FirmwareRelease.version == version).first()
    if release is None:
        raise HTTPException(status_code=404, detail="No such release")
    if body.channel is not None:
        if body.channel not in RELEASE_CHANNELS:
            raise HTTPException(status_code=422, detail=f"channel must be one of {RELEASE_CHANNELS}")
        release.channel = body.channel  # type: ignore[assignment]
    if body.is_active is not None:
        release.is_active = body.is_active  # type: ignore[assignment]
    db.commit()
    db.refresh(release)
    return FirmwareReleaseOut(**release.to_dict())


@admin_router.post("/devices/{device_id}/update-channel")
async def set_update_channel(
    device_id: str,
    body: UpdateChannelBody,
    db: Session = Depends(get_db),
) -> dict:
    if body.channel not in CHANNELS:
        raise HTTPException(status_code=422, detail=f"channel must be one of {CHANNELS}")
    device = db.query(Device).filter(Device.device_id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    device.update_channel = body.channel  # type: ignore[assignment]
    db.commit()
    return {"device_id": device_id, "update_channel": body.channel}


@admin_router.post("/devices/{device_id}/clear-ota-revert")
async def clear_ota_revert(device_id: str, db: Session = Depends(get_db)) -> dict:
    """Allow a version this device once reverted out of to be offered again."""
    device = db.query(Device).filter(Device.device_id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    previous = device.ota_reverted_version
    device.ota_reverted_version = None  # type: ignore[assignment]
    db.commit()
    return {"device_id": device_id, "cleared": previous}
