"""Mesh recording keeps known RF path evidence through saving and upload conversion."""

import pytest

from quartermaster.lora import mesh, sx1262
from tests.fakes import FIX, Gps, meshcore_advert, meshtastic_packet, position
from tests.test_lora import WardriftMesh, receipt
from tests.test_uploads import Site, uploader


NOW = 1795000000
KEY = "ab" * 32


def advert(hops):
    return {"network": "meshcore", "node": KEY[:16], "public_key": KEY,
            "position": (35.0, -80.0), "hops": hops, "role": "REPEATER"}


@pytest.mark.parametrize("known_hops", [8, 9, 63])
@pytest.mark.parametrize("known_first", [False, True])
def test_unknown_path_never_displaces_a_known_meshcore_path(tmp_path, known_hops, known_first):
    store = mesh.Mesh()
    known = (advert(known_hops), -110, -5, NOW, (34.0, -79.0, 3.0))
    unknown = (advert(None), -40, 10, NOW + 1, (34.1, -79.1, 3.0))
    for packet in (known, unknown) if known_first else (unknown, known):
        store.hear(*packet)

    node = store.nodes[("meshcore", KEY[:16])]
    assert node.best == node.near == node.far == (-110.0, -5.0, known_hops, 34.0, -79.0, 3.0, NOW)

    path = tmp_path / "quartermaster_20261118-000000.mesh.json.gz"
    mesh.save_journal(mesh.journal_path(path), store, path.name, NOW + 2)
    assert mesh.recover(tmp_path) == [path]
    data = mesh.load(path)
    assert data["nodes"][0]["hops"] == known_hops
    assert mesh.wdgwars_records(data)[0]["path_hops"] == known_hops
    assert mesh.wardrift_nodes(data, NOW + 2)[0]["hops"] == known_hops


def test_mesh_uploads_do_not_replace_missing_advertised_position_with_receiver_position(tmp_path):
    store = mesh.Mesh()
    packet = advert(0)
    packet.pop("position")
    store.hear(packet, -90, 4, NOW, (34.0, -79.0, 3.0))
    path = tmp_path / "quartermaster_20261118-000000.mesh.json.gz"
    assert mesh.write(path, store, NOW + 1)
    data = mesh.load(path)
    assert data["nodes"][0]["closest"]["lat"] == 34.0
    assert mesh.wdgwars_records(data) == []
    wire = mesh.wardrift_nodes(data, NOW + 1)
    assert len(wire) == 1 and "lat" not in wire[0] and "lon" not in wire[0]


def test_mesh_export_filters_invalid_identity_and_time_but_wardrift_allows_missing_position():
    store = mesh.Mesh()
    store.hear(advert(0), -90, 4, NOW, (34.0, -79.0, 3.0))
    positioned = store.document(NOW)["nodes"][0]
    no_position = dict(positioned)
    del no_position["reported"]
    no_time = dict(positioned, first_seen=0, last_seen=0)
    data = {"nodes": [positioned, no_position, no_time, {"network": "lorawan"}, None]}

    assert len(mesh.wdgwars_records(data)) == 1
    nodes = mesh.wardrift_nodes(data, NOW)
    assert len(nodes) == 2 and nodes[0]["lat"] == 35.0
    assert "lat" not in nodes[1] and "lon" not in nodes[1]


@pytest.mark.parametrize("position", [(0, 0), (91, -80), (35, 181), (float("nan"), -80), (35, None)])
def test_invalid_advertised_position_never_reaches_either_service(position):
    store = mesh.Mesh()
    store.hear(advert(0), -90, 4, NOW)
    document = store.document(NOW)
    document["nodes"][0]["reported"] = {"lat": position[0], "lon": position[1], "time": NOW}
    assert mesh.wdgwars_records(document) == []
    nodes = mesh.wardrift_nodes(document, NOW)
    assert len(nodes) == 1 and "lat" not in nodes[0] and "lon" not in nodes[0]


def test_decoded_public_mesh_nodes_save_and_upload_without_a_wifi_log(tmp_path):
    pytest.importorskip("cryptography")
    logs = tmp_path / "logs"
    logs.mkdir()
    listener = mesh.Listener(logs, Gps(FIX), None, sx1262.plan("US"), clock=lambda: NOW,
                             epoch=lambda fix: NOW)
    listener.prepare(NOW)
    listener.index = 0
    listener._heard(meshtastic_packet(0x1A2B3C4D, 3, position(35.0, -80.0)), -90, 4, True)
    listener.index = 1
    frame, key = meshcore_advert(name="Test relay", lat=36.0, lon=-81.0)
    listener._heard(frame, -95, 2, True)
    listener._heard(b"\0" * 20, -80, 5, True)
    assert listener.packets == 3 and listener.count == 2
    path = listener.finish()
    assert path is not None and path.is_file() and not list(logs.glob("*.wigle.csv"))
    assert {node["node_id"] for node in mesh.load(path)["nodes"]} == {"1a2b3c4d", key[:16]}

    site = Site()
    try:
        site.replies[("POST", "/api/upload")] = (200, {"ok": True, "meshcore_imported": 2})
        WardriftMesh(site, lambda request: (200, receipt(request, reports_accepted=2)))
        up = uploader(tmp_path, site)
        up.run_pass()
        assert [request["path"] for request in site.requests] == ["/api/upload", "/v1/ingest/mesh"]
        assert up.marks(path.name) == {"wigle": "none", "wdgwars": "done", "wardrift": "done"}
        reopened = uploader(tmp_path, site)
        reopened.run_pass()
        assert len(site.requests) == 2
        assert reopened.marks(path.name) == up.marks(path.name)
        assert path.is_file()
    finally:
        site.close()
