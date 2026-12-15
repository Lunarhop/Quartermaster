"""Scout hub reconnects retain the host's log format and GPS placement rules."""

import copy

import pytest

from quartermaster.nodes import esp32
from quartermaster.radio import planner
from quartermaster.system import hardware
from tests.test_core import FIX
from tests.test_nodes import AIR1, HUB, ONE, drive, hub_rig, rows_of


@pytest.fixture(autouse=True)
def release_fake_ports():
    yield
    hardware._held.clear()
    hardware._marks.clear()


def test_scout_hub_reconnect_preserves_remote_records_and_host_coordinates(tmp_path):
    rig = hub_rig(tmp_path, airs=(AIR1,))
    rig.hub.board, rig.hub.firmware = "scout-c5", "1.3.0-scout.2"
    rig.manager.scan()
    settings = copy.deepcopy(rig.manager.entries())
    wardrive = drive(rig, tmp_path)
    wardrive.start()
    try:
        rig.settle(4)
        assert rig.manager.hub()["ready"] and HUB not in rig.manager.plans
        first_channel = planner.share_of(rig.manager.plans[AIR1])[0][1]
        assert rig.airs[AIR1].wifi("aa:bb:cc:00:00:a1", b"Before reconnect", channel=first_channel)
        rig.settle()
        rig.hub.unplug()
        rig.settle()
        assert rig.manager.in_use() == [ONE]
        assert planner.share_of(rig.manager.plans[ONE]) == planner.channels("US")
        rig.hub.replug()
        rig.clock.advance(esp32.NODE_RETRY_SECONDS)
        rig.manager.scan()
        rig.settle(6)
        assert rig.manager.hub()["ready"] and rig.hub.role == "hub"
        assert rig.manager.node(HUB)["board"] == "scout-c5" and HUB not in rig.manager.plans
        second_channel = planner.share_of(rig.manager.plans[AIR1])[0][1]
        assert rig.airs[AIR1].wifi("aa:bb:cc:00:00:a2", b"After reconnect", channel=second_channel)
        rig.settle()
        assert rig.manager.entries() == settings
    finally:
        wardrive.stop()
        rig.settle(3)
    for address in ("aa:bb:cc:00:00:a1", "aa:bb:cc:00:00:a2"):
        rows = rows_of(wardrive.log_path, address)
        assert rows and all(float(row[7]) == pytest.approx(FIX["latitude"]) and
                            float(row[8]) == pytest.approx(FIX["longitude"]) for row in rows)
    assert not rig.hub.running and not rig.airs[AIR1].running
