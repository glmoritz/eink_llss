"""Positional key contract: wire names, and instance switching on a long
press of the apps' ◀ / ▶ keys (BTN_12 / BTN_13)."""

from types import SimpleNamespace

import pytest

from app.models import SWITCH_NEXT, SWITCH_PREV, ButtonType
from app.routers import devices


@pytest.mark.parametrize("name", ["BTN_9", "BTN_10", "ENTER", "ESC", "HL_LEFT", "HL_RIGHT"])
def test_only_app_positions_are_accepted(name):
    with pytest.raises(ValueError):
        ButtonType(name)


def test_switch_keys_are_prev_next():
    assert (SWITCH_PREV, SWITCH_NEXT) == (ButtonType.BTN_12, ButtonType.BTN_13)


class _Query:
    """Just enough of a SQLAlchemy query for _handle_screen_switch."""

    def __init__(self, rows):
        self.rows = rows

    def filter(self, *_):
        return self

    def order_by(self, *_):
        return self

    def all(self):
        return self.rows


class _Db:
    def __init__(self, instance_ids):
        self.maps = [SimpleNamespace(instance_id=i) for i in instance_ids]

    def query(self, _model):
        return _Query(self.maps)


@pytest.mark.parametrize(
    "button,start,expected",
    [
        (SWITCH_NEXT, "b", "c"),
        (SWITCH_NEXT, "c", "a"),
        (SWITCH_PREV, "a", "c"),
        (SWITCH_PREV, "b", "a"),
    ],
)
async def test_long_press_prev_next_cycles_instances(monkeypatch, button, start, expected):
    async def fake_check(_db, _device, instance_id):
        return f"frame-{instance_id}"

    monkeypatch.setattr(devices, "_check_hlss_for_new_frame", fake_check)
    device = SimpleNamespace(device_id="d1", active_instance_id=start, current_frame_id=None)
    await devices._handle_screen_switch(_Db(["a", "b", "c"]), device, button)
    assert device.active_instance_id == expected
    assert device.current_frame_id == f"frame-{expected}"
