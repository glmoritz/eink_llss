"""
SQLAlchemy ORM models for LLSS database.
"""

from datetime import datetime, timezone
from enum import Enum as PyEnum

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
)
from sqlalchemy.orm import relationship

from database import Base, SCHEMA


class DeviceAuthStatus(PyEnum):
    """Device authorization status."""

    PENDING = "pending"  # Waiting for admin approval
    AUTHORIZED = "authorized"  # Approved and can get tokens
    REJECTED = "rejected"  # Rejected by admin
    REVOKED = "revoked"  # Was authorized but access revoked


class HLSSType(Base):
    """
    Registry of available HLSS backends.

    Each HLSS type represents a specific application backend (e.g., lichess, homeassistant).
    Admins register HLSS types before creating instances of that type.
    """

    __tablename__ = "hlss_types"
    __table_args__ = {"schema": SCHEMA}

    id = Column(Integer, primary_key=True, index=True)
    type_id = Column(String(50), unique=True, nullable=False, index=True)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    base_url = Column(
        String(500), nullable=False
    )  # e.g., https://lichess-hlss.example/api
    auth_token = Column(
        String(255), nullable=True
    )  # Token LLSS uses to authenticate with HLSS

    # Display defaults (can be overridden by device capabilities)
    default_width = Column(Integer, nullable=True)
    default_height = Column(Integer, nullable=True)
    default_bit_depth = Column(Integer, nullable=True)

    # Status
    is_active = Column(Boolean, default=True, nullable=False)

    # Timestamps
    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    # Relationships
    instances = relationship("Instance", back_populates="hlss_type")

    def to_dict(self) -> dict:
        """Convert to dictionary for API responses."""
        return {
            "type_id": self.type_id,
            "name": self.name,
            "description": self.description,
            "base_url": self.base_url,
            "default_width": self.default_width,
            "default_height": self.default_height,
            "default_bit_depth": self.default_bit_depth,
            "is_active": self.is_active,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Device(Base):
    """Physical e-Ink device (ESP32-based)."""

    __tablename__ = "devices"
    __table_args__ = {"schema": SCHEMA}

    id = Column(Integer, primary_key=True, index=True)
    device_id = Column(String(50), unique=True, nullable=False, index=True)
    hardware_id = Column(String(100), unique=True, nullable=False, index=True)
    device_secret = Column(String(64), nullable=False)  # Secret for initial auth
    firmware_version = Column(String(50), nullable=False)

    # Authorization status
    auth_status = Column(
        String(20),
        nullable=False,
        default=DeviceAuthStatus.PENDING.value,
        index=True,
    )
    authorized_at = Column(DateTime(timezone=True), nullable=True)
    authorized_by = Column(String(100), nullable=True)  # Admin who authorized

    # Current refresh token JTI (for revocation)
    current_refresh_jti = Column(String(64), nullable=True)

    # Display capabilities
    display_width = Column(Integer, nullable=False)
    display_height = Column(Integer, nullable=False)
    display_bit_depth = Column(Integer, nullable=False, default=4)
    display_partial_refresh = Column(Boolean, nullable=False, default=False)

    # Current state
    current_frame_id = Column(String(50), nullable=True)
    active_instance_id = Column(String(50), nullable=True)

    # Timestamps
    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    last_seen_at = Column(DateTime(timezone=True), nullable=True)

    # Firmware update (OTA). See routers/firmware.py.
    # update_channel: "stable" | "beta" | "none". "none" = never offered an
    # update (bench/dev units running USB-flashed builds).
    update_channel = Column(String(20), nullable=False, default="stable")
    # Last version this device reported booting back out of (MCUboot revert).
    # Never offered again to this device until an admin clears it.
    ota_reverted_version = Column(String(50), nullable=True)
    firmware_reported_at = Column(DateTime(timezone=True), nullable=True)

    def to_dict(self) -> dict:
        """Convert to dictionary for API responses."""
        return {
            "device_id": self.device_id,
            "hardware_id": self.hardware_id,
            "firmware_version": self.firmware_version,
            "auth_status": self.auth_status,
            "display": {
                "width": self.display_width,
                "height": self.display_height,
                "bit_depth": self.display_bit_depth,
                "partial_refresh": self.display_partial_refresh,
            },
            "current_frame_id": self.current_frame_id,
            "active_instance_id": self.active_instance_id,
        }


class Instance(Base):
    """HLSS instance managed by LLSS."""

    __tablename__ = "instances"
    __table_args__ = {"schema": SCHEMA}

    id = Column(Integer, primary_key=True, index=True)
    instance_id = Column(String(50), unique=True, nullable=False, index=True)
    name = Column(String(255), nullable=False)
    type = Column(String(100), nullable=False)
    access_token = Column(Text, nullable=True)

    # HLSS type reference (optional for backwards compatibility)
    hlss_type_id = Column(
        String(50),
        ForeignKey(f"{SCHEMA}.hlss_types.type_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # HLSS initialization state
    hlss_initialized = Column(Boolean, default=False, nullable=False)
    hlss_ready = Column(Boolean, default=False, nullable=False)
    needs_configuration = Column(Boolean, default=False, nullable=False)
    configuration_url = Column(String(500), nullable=True)

    # Display configuration (copied from device or HLSS type defaults)
    display_width = Column(Integer, nullable=True)
    display_height = Column(Integer, nullable=True)
    display_bit_depth = Column(Integer, nullable=True)

    # Timestamps
    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    initialized_at = Column(DateTime(timezone=True), nullable=True)

    # Relationships
    frames = relationship("Frame", back_populates="instance")
    hlss_type = relationship("HLSSType", back_populates="instances")

    def to_dict(self) -> dict:
        """Convert to dictionary for API responses."""
        return {
            "instance_id": self.instance_id,
            "name": self.name,
            "type": self.type,
            "hlss_type_id": self.hlss_type_id,
            "hlss_initialized": self.hlss_initialized,
            "hlss_ready": self.hlss_ready,
            "needs_configuration": self.needs_configuration,
            "configuration_url": self.configuration_url,
            "display": (
                {
                    "width": self.display_width,
                    "height": self.display_height,
                    "bit_depth": self.display_bit_depth,
                }
                if self.display_width
                else None
            ),
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "initialized_at": (
                self.initialized_at.isoformat() if self.initialized_at else None
            ),
        }


class Frame(Base):
    """Rendered frame data."""

    __tablename__ = "frames"
    __table_args__ = {"schema": SCHEMA}

    id = Column(Integer, primary_key=True, index=True)
    frame_id = Column(String(50), unique=True, nullable=False, index=True)
    instance_id = Column(
        String(50),
        ForeignKey(f"{SCHEMA}.instances.instance_id", ondelete="SET NULL"),
        nullable=True,
    )

    # Frame data
    data = Column(LargeBinary, nullable=False)
    hash = Column(String(64), nullable=False)

    # Metadata
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)

    # Optional content-addressed pressed-state strips associated with this
    # frame. Each id is the SHA256 (truncated to 32 hex chars) of the strip
    # bytes — same value the device sees in DeviceStateResponse and used to
    # fetch from GET /devices/{id}/strips/{strip_id}. Multiple frames can
    # reference the same strip id (visually identical buttons across frames).
    top_strip_id = Column(String(32), nullable=True, index=True)
    bottom_strip_id = Column(String(32), nullable=True, index=True)

    # Bit S set = slot S is pressable on this frame. Independent of the
    # strip image so the device can skip press feedback on a disabled slot
    # (avoids the "press an empty slot, get a black square" bug); also lets
    # HLSS reuse the same strip across frames where the rendered buttons
    # are identical but their enabled set differs. NULL when HLSS did not
    # send a mask (device falls back to an all-white-slot heuristic).
    top_enabled_mask = Column(Integer, nullable=True)
    bottom_enabled_mask = Column(Integer, nullable=True)

    # Server-side hint: when True, device drives a full e-ink refresh
    # (UI_CTX_SWITCH) on this frame instead of partial. HLSS sets this
    # for view-mode toggles and frames where the board changed — both
    # paths produce a lot of ghosting on partial refresh.
    full_refresh = Column(Boolean, nullable=False, server_default="false")

    # Timestamps
    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

    # Relationships
    instance = relationship("Instance", back_populates="frames")


class Strip(Base):
    """Content-addressed pressed-state button strip.

    HLSS uploads `top_pressed` / `bottom_pressed` PNG parts with each frame.
    LLSS computes their content hash (SHA256 truncated to 32 hex chars), keeps
    one row per unique strip, and serves it back to the device on
    GET /devices/{device_id}/strips/{strip_id}. The device caches strips by
    id and only fetches an id it has not seen before.
    """

    __tablename__ = "strips"
    __table_args__ = {"schema": SCHEMA}

    strip_id = Column(String(32), primary_key=True)
    data = Column(LargeBinary, nullable=False)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class DeviceInstanceMap(Base):
    """Mapping between devices and instances."""

    __tablename__ = "device_instance_map"
    __table_args__ = {"schema": SCHEMA}

    id = Column(Integer, primary_key=True, index=True)
    device_id = Column(
        String(50),
        ForeignKey(f"{SCHEMA}.devices.device_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    instance_id = Column(
        String(50),
        ForeignKey(f"{SCHEMA}.instances.instance_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # Timestamps
    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class InputEvent(Base):
    """Input events for logging/debugging."""

    __tablename__ = "input_events"
    __table_args__ = {"schema": SCHEMA}

    id = Column(Integer, primary_key=True, index=True)
    device_id = Column(
        String(50),
        ForeignKey(f"{SCHEMA}.devices.device_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    instance_id = Column(String(50), nullable=True)

    # Event data
    button = Column(String(20), nullable=False)
    event_type = Column(String(20), nullable=False)
    event_timestamp = Column(DateTime(timezone=True), nullable=False)

    # Timestamps
    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True
    )
    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True
    )


class FirmwareRelease(Base):
    """A signed MCUboot application image that devices can be updated to.

    The file is stored on disk (FIRMWARE_DIR); the row carries what the
    device needs to fetch and check it. The newest active release of a
    channel is that channel's target.
    """

    __tablename__ = "firmware_releases"
    __table_args__ = {"schema": SCHEMA}

    id = Column(Integer, primary_key=True, index=True)
    version = Column(String(50), unique=True, nullable=False, index=True)
    channel = Column(String(20), nullable=False, default="stable", index=True)
    size = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    file_name = Column(String(200), nullable=False)
    notes = Column(Text, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "channel": self.channel,
            "size": self.size,
            "sha256": self.sha256,
            "notes": self.notes,
            "is_active": self.is_active,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
