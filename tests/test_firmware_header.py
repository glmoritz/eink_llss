"""
Unit tests for MCUboot image header validation (routers/firmware.py).

No database needed: parse_mcuboot_header is a pure function. The API as a
whole is covered by tests/integration/firmware_ota_check.py.
"""

import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from routers.firmware import IMAGE_MAGIC, parse_mcuboot_header  # noqa: E402

HDR_SIZE = 32


def _image(major=1, minor=2, rev=3, build=0, magic=IMAGE_MAGIC, body=1000, tlv=72):
    hdr = struct.pack("<IIHHIIBBHI", magic, 0, HDR_SIZE, 0, body, 0, major, minor, rev, build)
    hdr += b"\0" * (HDR_SIZE - len(hdr))
    return hdr + b"\xaa" * body + b"\x07" * tlv


def test_version_comes_from_header():
    assert parse_mcuboot_header(_image(0, 3, 12)) == "0.3.12"


def test_revision_is_16_bit():
    assert parse_mcuboot_header(_image(1, 0, 65535)) == "1.0.65535"


@pytest.mark.parametrize(
    "data, reason",
    [
        (b"\x3d\xb8", "too small"),
        (_image(magic=0x12345678), "bad magic"),
        (_image()[: HDR_SIZE + 10], "truncated"),
        (_image(tlv=0), "not signed"),
        (_image(build=7), "build number"),
    ],
)
def test_rejected(data, reason):
    with pytest.raises(ValueError, match=reason):
        parse_mcuboot_header(data)
