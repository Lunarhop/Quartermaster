"""The live node total counts confirmed scanning nodes, not saved identities."""

import pytest

from quartermaster.ui import gfx, screens
from tests.test_nodes import ONE, TWO, node_cfg, two_nodes
from tests.test_scout_factory_integration import Source, make
from tests.test_ui import make_app, press


@pytest.fixture
def running_nodes(tmp_path):
    rig = two_nodes(tmp_path, node_cfg(ONE, TWO, ble=True))
    owner = object()
    rig.manager.scan()
    assert rig.manager.active_count(owner) == 0
    rig.manager.attach(owner, lambda *args: None)
    assert rig.manager.active_count(owner) == 0, "sending START is not a running acknowledgement"
    rig.settle(3)
    assert rig.manager.active_count(owner) == 2
    yield rig, owner
    rig.manager.detach(owner)
    rig.manager.stop()


def test_active_count_requires_the_recording_owner_and_a_current_running_plan(running_nodes):
    rig, owner = running_nodes
    manager = rig.manager
    assert manager.active_count(None) == manager.active_count(object()) == 0
    link = manager.links[ONE]
    before = dict(link.status)
    link.status = dict(before, plan=before["plan"] - 1)
    assert manager.active_count(owner) == 1
    link.status = dict(before, state="idle")
    assert manager.active_count(owner) == 1
    link.status = before
    assert manager.active_count(owner) == 2
    manager.detach(owner)
    assert manager.active_count(owner) == 0


@pytest.mark.parametrize("problem", ["closed", "quarantine", "updating", "refused", "hub", "no_scan"])
def test_inactive_or_unsafe_entries_do_not_inflate_the_count(running_nodes, problem):
    rig, owner = running_nodes
    manager, link = rig.manager, rig.manager.links[ONE]
    plan = manager.plans[ONE]
    if problem == "closed":
        link.closed = True
    elif problem == "quarantine":
        manager.identity_errors[ONE] = "Identity changed"
    elif problem == "updating":
        manager.lent[link.real] = ONE
    elif problem == "refused":
        manager.refused[ONE] = plan.version
    elif problem == "hub":
        manager._entry(ONE)["hub"] = True
    else:
        manager.plans[ONE] = plan._replace(ghz2=1, ghz5=1, ble=False)
    assert manager.active_count(owner) == 1
    link.closed = False


def test_disconnected_nodes_and_duplicate_member_routes_are_not_counted(running_nodes, monkeypatch):
    rig, owner = running_nodes
    members = rig.manager._members
    monkeypatch.setattr(rig.manager, "_members", lambda: members() + members())
    assert rig.manager.active_count(owner) == 2
    rig.devices["ttyUSB1"].unplug()
    rig.settle()
    assert rig.manager.active_count(owner) == 1


def test_a_confirmed_bluetooth_only_node_is_still_a_scanner(running_nodes):
    rig, owner = running_nodes
    plan = rig.manager.plans[ONE]
    rig.manager.plans[ONE] = plan._replace(ghz2=1, ghz5=1, ble=True)
    assert rig.manager.active_count(owner) == 2


def test_wardrive_count_adds_scout_only_while_its_attached_scanner_is_running(tmp_path):
    source = Source()
    drive = make("drive", tmp_path, source)
    assert drive.active_nodes() == 0
    drive.start()
    assert drive.status()["active_nodes"] == 1
    original = source.status
    for state in ("blocked", "starting", "closing", "error", "idle"):
        source.status = lambda state=state: dict(original(), state=state)
        assert drive.active_nodes() == 0
    source.status = original
    drive.stop()
    assert drive.active_nodes() == 0


@pytest.mark.parametrize("count", [0, 1, 8])
@pytest.mark.parametrize("bands", [{"2.4": 123, "5": 456, "6": 789},
                                  {"2.4": 1234567, "5": 2345678, "6": 3456789}])
def test_live_node_counter_fits_on_the_right_without_losing_band_counts(tmp_path, monkeypatch, count, bands):
    app = make_app(tmp_path)
    press(app, "W")
    original = app.drive.status
    monkeypatch.setattr(app.drive, "status", lambda: dict(original(), active_nodes=count, bands=bands,
                       watch={"alerts": 123, "urgent": False, "speaker": True},
                       deep={"monitor": {"interface": "qmmon0"}, "counts": {"flock": 12},
                             "listeners": [{"interface": "qmmon0"}, {"interface": "qmmon1"}]}))
    texts, pills = {}, []
    put, pill = gfx.Canvas.put, gfx.Canvas.pill

    def record(canvas, xy, text, f, fill=gfx.TEXT, anchor="la"):
        texts[text] = (xy, xy[0] - canvas.text_width(text, f) if anchor == "ra" else xy[0], anchor)
        return put(canvas, xy, text, f, fill, anchor)

    def record_pill(canvas, x, y, text, *args, **kwargs):
        width = pill(canvas, x, y, text, *args, **kwargs)
        pills.append((text, x, x + width, y))
        return width

    monkeypatch.setattr(gfx.Canvas, "put", record)
    monkeypatch.setattr(gfx.Canvas, "pill", record_pill)
    app.compose()
    label = "Nodes %d" % count
    assert texts[label][0] == (gfx.W - 4, screens.TOP + 46) and texts[label][2] == "ra"
    assert all("%s GHz %d" % (band, bands[band]) in texts for band in ("2.4", "5", "6"))
    assert all(right <= texts[label][1] - 8 for _, _, right, y in pills if y == screens.TOP + 45)
    assert all(left >= 0 and right < gfx.W for _, left, right, _ in pills)
    app.shutdown()
