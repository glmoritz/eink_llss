"""
Firmware OTA: releases + per-device update state

Revision ID: 007_firmware_ota
Revises: 006_full_refresh
Create Date: 2026-12-08

Adds firmware_releases (signed MCUboot images devices can be updated to)
and three device columns: update_channel ("stable" | "beta" | "none"),
ota_reverted_version (last version the device booted back out of, never
offered to it again until cleared) and firmware_reported_at.

Existing devices get update_channel = "none": they are the bench units that
predate OTA, running USB-flashed builds. Opt them in explicitly. Devices
registered from now on default to "stable" (server default too, so the
pre-OTA code can still insert devices after this migration).
"""

from alembic import op
import sqlalchemy as sa


revision = "007_firmware_ota"
down_revision = "006_full_refresh"
branch_labels = None
depends_on = None

SCHEMA = "eink_llss"


def upgrade() -> None:
    # The app runs Base.metadata.create_all() at startup, which creates this
    # (new) table but never adds the device columns below. If the new code was
    # started before this migration ran, the table is already there.
    if sa.inspect(op.get_bind()).has_table("firmware_releases", schema=SCHEMA):
        _add_device_columns()
        return

    op.create_table(
        "firmware_releases",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("version", sa.String(50), nullable=False),
        sa.Column(
            "channel", sa.String(20), nullable=False, server_default="stable"
        ),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("file_name", sa.String(200), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_firmware_releases_version",
        "firmware_releases",
        ["version"],
        unique=True,
        schema=SCHEMA,
    )
    op.create_index(
        "ix_firmware_releases_channel",
        "firmware_releases",
        ["channel"],
        schema=SCHEMA,
    )

    _add_device_columns()


def _add_device_columns() -> None:
    # Existing rows -> "none"; the ORM default ("stable") applies to new rows.
    op.add_column(
        "devices",
        sa.Column(
            "update_channel", sa.String(20), nullable=False, server_default="none"
        ),
        schema=SCHEMA,
    )
    # From now on rows inserted without a value (including by the pre-OTA
    # code, should it ever be rolled back to) get "stable".
    op.alter_column(
        "devices", "update_channel", server_default="stable", schema=SCHEMA
    )
    op.add_column(
        "devices",
        sa.Column("ota_reverted_version", sa.String(50), nullable=True),
        schema=SCHEMA,
    )
    op.add_column(
        "devices",
        sa.Column("firmware_reported_at", sa.DateTime(timezone=True), nullable=True),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("devices", "firmware_reported_at", schema=SCHEMA)
    op.drop_column("devices", "ota_reverted_version", schema=SCHEMA)
    op.drop_column("devices", "update_channel", schema=SCHEMA)
    op.drop_index(
        "ix_firmware_releases_channel", table_name="firmware_releases", schema=SCHEMA
    )
    op.drop_index(
        "ix_firmware_releases_version", table_name="firmware_releases", schema=SCHEMA
    )
    op.drop_table("firmware_releases", schema=SCHEMA)
