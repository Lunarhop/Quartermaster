import hashlib
import json
import os
import random
import struct
import sys

import pytest

from quartermaster.nodes import flasher
from quartermaster.nodes.flasher import Flasher, FlashError
from tests.fakes import Rom as BaseRom

APP, NVS, OTADATA, TABLE = 0x20000, 0x9000, 0xF000, 0x8000


class Rom(BaseRom):
    """The shared ROM fake plus the documented C5 watchdog reboot, without changing other test suites."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.register_writes, self.watchdog_at = [], None

    def _command(self, op, data, chk):
        super()._command(op, data, chk)
        if op == flasher.WRITE_REG:
            address, value, mask = struct.unpack_from("<III", data)
            self.register_writes.append((address, value, mask))
            if op not in self.refuse and self.chip_id == 23 and address == 0x600B1C00 and value == 0xD0000102:
                self.watchdog_at = self.now + 0.5

    def sleep(self, seconds):
        super().sleep(seconds)
        if self.watchdog_at is not None and self.now >= self.watchdog_at:
            self.in_rom, self.booted, self.watchdog_at = self.held, not self.held, None


def firmware(seed=1, size=0x30000, chip_id=flasher.C5_ID, version="1.0.0"):
    rnd = random.Random(seed)
    image = bytearray(b"\xff" * size)
    image[0x2000:0x6000] = rnd.randbytes(0x4000)
    image[TABLE:TABLE + 0xC00] = bytes(range(256)) * 12
    image[APP:] = rnd.randbytes(0x8000) + b"\x00" * (size - APP - 0x8000)
    boot = 0x2000 if chip_id == flasher.C5_ID else 0
    for offset in (boot, APP):
        image[offset:offset + 24] = b"\0" * 24
        image[offset:offset + 2] = b"\xe9\x01"
        struct.pack_into("<H", image, offset + 12, chip_id)
    struct.pack_into("<I", image, APP + 28, 256)
    image[APP + 32:APP + 288] = b"\0" * 256
    struct.pack_into("<I", image, APP + 32, 0xABCD5432)
    image[APP + 48:APP + 48 + len(version)] = version.encode()
    image[APP + 80:APP + 97] = b"quartermaster-node"
    return bytes(image)


def manifest(folder, merged, app=None):
    app = merged[APP:] if app is None else app
    (folder / "merged.bin").write_bytes(merged)
    (folder / "app.bin").write_bytes(app)
    data = {"version": "1.0.0", "partition_table_offset": TABLE,
            "partition_offsets": {"nvs": NVS, "otadata": OTADATA, "ota_0": APP},
            "merged": {"file": "merged.bin", "offset": 0, "sha256": hashlib.sha256(merged).hexdigest(),
                       "size": len(merged)},
            "app": {"file": "app.bin", "offset": APP, "sha256": hashlib.sha256(app).hexdigest(), "size": len(app)}}
    path = folder / "quartermaster-node.json"
    path.write_text(json.dumps(data))
    return path


def flasher_for(rom, **kwargs):
    return Flasher("/dev/ttyACM0", lambda: rom, rom.clock, rom.sleep, **kwargs)


def connected(rom, native_usb=True):
    board = flasher_for(rom)
    board.connect(native_usb)
    return board


def refusal(rom, native_usb=True):
    with pytest.raises(FlashError) as caught:
        connected(rom, native_usb)
    return str(caught.value)


def lines(events):
    """The line changes and waits after the port was opened."""
    start = events.index(next(event for event in events if event[0] == "open")) + 2
    return [event for event in events[start:] if event[0] in ("dtr", "rts", "wait")]


CLASSIC = [("dtr", False), ("rts", True), ("wait", 0.1), ("dtr", True), ("rts", False), ("wait", 0.05),
           ("dtr", False)]
USB = [("rts", False), ("dtr", False), ("wait", 0.1), ("dtr", True), ("rts", False), ("wait", 0.1),
       ("rts", True), ("dtr", False), ("rts", True), ("wait", 0.1), ("dtr", False), ("rts", False)]


@pytest.mark.parametrize("native", [False, True])
def test_a_first_install_writes_the_whole_image_compressed_and_starts_it(tmp_path, native):
    merged, rom, seen = firmware(), Rom(), []
    with flasher_for(rom) as board:
        board.connect(native)
        board.install(manifest(tmp_path, merged), "first", lambda done, total: seen.append((done, total)))
    assert bytes(rom.flash[:len(merged)]) == merged
    assert 0x11 in rom.commands and 0x03 not in rom.commands
    assert seen[-1] == (len(merged), len(merged)) and len(seen) > 1
    assert [done for done, _ in seen] == sorted(done for done, _ in seen)
    assert rom.booted and not rom.is_open


@pytest.mark.parametrize("native", [False, True])
def test_scout_transport_is_enforced_by_the_flasher_itself(native):
    rom = Rom()
    board = connected(rom, native_usb=native)
    if not native:
        with pytest.raises(FlashError, match=flasher.SCOUT_USB):
            board.install(flasher.SCOUT_MANIFEST)
        assert 0x11 not in rom.commands and 0x03 not in rom.commands
        return
    board.install(flasher.SCOUT_MANIFEST)
    _, piece = flasher.load(flasher.SCOUT_MANIFEST)
    merged, _ = piece("merged")
    assert bytes(rom.flash[:len(merged)]) == merged
    assert rom.booted and not rom.is_open


def test_a_failed_reset_after_a_verified_write_calls_for_a_manual_reset(tmp_path, monkeypatch):
    image, rom = firmware(), Rom()
    board = connected(rom)
    resets = []
    original_reset = board.hard_reset
    original_write = board._write_reg

    def reset():
        resets.append(True)
        return original_reset()

    def fail_reset(address, *args):
        if address == 0x600B1C18:
            raise FlashError(flasher.LOST)
        return original_write(address, *args)

    monkeypatch.setattr(board, "_write_reg", fail_reset)
    monkeypatch.setattr(board, "hard_reset", reset)
    with pytest.raises(flasher.RestartNeeded, match="Firmware verified"):
        with board:
            board.install(manifest(tmp_path, image), "first")
    assert bytes(rom.flash[:len(image)]) == image
    assert 0x13 in rom.commands and not rom.is_open
    assert resets == [True] and not rom.booted


@pytest.mark.parametrize("native", [False, True])
def test_an_update_writes_only_the_app_selects_ota_0_and_keeps_the_settings(tmp_path, native):
    merged, rom = firmware(), Rom()
    rom.flash[:len(merged)] = merged
    rom.flash[NVS:NVS + 6] = b"wigle!"
    rom.flash[OTADATA:OTADATA + 32] = b"\x01" * 32
    before = bytes(rom.flash)
    package = firmware(seed=2)
    app = package[APP:]
    seen = []
    with flasher_for(rom) as board:
        board.connect(native)
        board.install(manifest(tmp_path, package, app), "update", lambda done, total: seen.append((done, total)))
    assert bytes(rom.flash[APP:APP + len(app)]) == app
    assert bytes(rom.flash[OTADATA:OTADATA + 0x2000]) == b"\xff" * 0x2000
    assert rom.flash[:OTADATA] == before[:OTADATA] and rom.flash[NVS:NVS + 6] == b"wigle!"
    assert rom.flash[OTADATA + 0x2000:APP] == before[OTADATA + 0x2000:APP]
    assert seen[-1] == (len(app) + 0x2000,) * 2 and rom.booted
    assert [offset for _, offset in rom.begins] == [APP, OTADATA]


def test_an_update_whose_app_would_leave_ota_0_is_refused(tmp_path):
    merged = firmware()
    for change in ({"ota_0": APP + 0x1000}, {"ota_1": APP + 0x4000}):
        rom = Rom()
        rom.flash[:len(merged)] = merged
        path = manifest(tmp_path, merged)
        data = json.loads(path.read_text())
        data["partition_offsets"].update(change)
        path.write_text(json.dumps(data))
        with pytest.raises(FlashError) as caught:
            connected(rom).install(path, "update")
        assert str(caught.value) == flasher.DAMAGED and not rom.begins
    data.update(partition_table_offset=len(merged) - 0x400, partition_offsets={"otadata": OTADATA, "ota_0": APP})
    path.write_text(json.dumps(data))
    with pytest.raises(FlashError, match="damaged"):
        connected(Rom()).install(path, "update")


def test_an_update_is_refused_on_a_board_set_up_another_way(tmp_path):
    merged, rom = firmware(), Rom()
    rom.flash[:len(merged)] = merged
    rom.flash[TABLE] ^= 1
    board = connected(rom)
    with pytest.raises(FlashError, match="Use a first install"):
        board.install(manifest(tmp_path, merged), "update")
    assert 0x10 not in rom.commands and 0x02 not in rom.commands


def test_preflight_refusals_reset_the_unchanged_firmware_after_entering_the_loader(tmp_path):
    merged, rom = firmware(), Rom()
    rom.flash[:len(merged)] = merged
    rom.flash[TABLE] ^= 1
    with pytest.raises(FlashError, match="Use a first install"):
        with flasher_for(rom) as board:
            board.connect(True)
            board.install(manifest(tmp_path, merged), "update")
    assert rom.booted and not rom.is_open
    rom = Rom(chip_id=5, revision=(0, 4))
    rom.regs[0x600080F4] = 1
    with pytest.raises(FlashError, match="no node firmware for the ESP32-C3"):
        with flasher_for(rom) as board:
            board.connect(True)
            board.install(manifest(tmp_path, merged), "first")
    assert rom.booted and not rom.is_open and rom.regs[0x600080F4] == 0
    rom = Rom(revision=(2, 0))
    with pytest.raises(FlashError, match="newer revision"):
        with flasher_for(rom) as board:
            board.connect(True)
    assert rom.booted and not rom.is_open
    rom = Rom(enters=())
    with pytest.raises(FlashError):
        with flasher_for(rom) as board:
            board.connect(True)
    assert not board.loader and not rom.is_open


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("failure", ["begin_ack", "data", "progress", "hash"])
def test_failed_flash_attempts_close_without_booting_unverified_firmware(monkeypatch, native, compressed, failure):
    image, rom = firmware(), Rom()
    rom.flash[:len(image)] = b"\x55" * len(image)
    board = connected(rom, native_usb=native)
    board.deflate = compressed
    original_command = board._command
    resets = []
    original_reset = board.hard_reset

    def reset():
        resets.append(True)
        return original_reset()

    def command(op, *args, **kwargs):
        answer = original_command(op, *args, **kwargs)
        if failure == "begin_ack" and op in (flasher.FLASH_BEGIN, flasher.DEFL_BEGIN) or \
                failure == "data" and op in (flasher.FLASH_DATA, flasher.DEFL_DATA):
            # The ROM already accepted the erase/write, but its acknowledgement was lost.
            raise flasher.Silent()
        return answer

    def progress(done, total):
        if failure == "progress":
            raise RuntimeError("progress interrupted")

    if failure == "hash":
        rom.garble = 2 if compressed else 1
    monkeypatch.setattr(board, "_command", command)
    monkeypatch.setattr(board, "hard_reset", reset)
    error = RuntimeError if failure == "progress" else FlashError
    message = "progress interrupted" if failure == "progress" else \
        flasher.MISMATCH if failure == "hash" else flasher.LOST
    with pytest.raises(error, match=message):
        with board:
            board.write(image, 0, progress)
    assert rom.begins and bytes(rom.flash[:len(image)]) != b"\x55" * len(image)
    assert resets == [] and rom.in_rom and not rom.booted
    assert board.port is None and not rom.is_open


@pytest.mark.parametrize("native", [False, True])
def test_update_failure_in_ota_metadata_does_not_boot_the_verified_first_part(tmp_path, monkeypatch, native):
    old, new, rom = firmware(), firmware(seed=2), Rom()
    rom.flash[:len(old)] = old
    rom.flash[NVS:NVS + 8] = b"settings"
    rom.flash[OTADATA:OTADATA + flasher.OTADATA_SIZE] = b"\x01" * flasher.OTADATA_SIZE
    board = connected(rom, native_usb=native)
    original_command = board._command

    def command(op, data, *args, **kwargs):
        answer = original_command(op, data, *args, **kwargs)
        if op in (flasher.FLASH_BEGIN, flasher.DEFL_BEGIN) and struct.unpack_from("<I", data, 12)[0] == OTADATA:
            raise flasher.Silent()
        return answer

    monkeypatch.setattr(board, "_command", command)
    with pytest.raises(FlashError, match=flasher.LOST):
        with board:
            board.install(manifest(tmp_path, new), "update")
    assert [offset for _, offset in rom.begins] == [APP, OTADATA]
    assert bytes(rom.flash[APP:len(new)]) == new[APP:]
    assert rom.flash[NVS:NVS + 8] == b"settings"
    assert rom.commands.count(flasher.FLASH_MD5) == 2  # Layout, then application; no verified OTA metadata.
    assert rom.in_rom and not rom.booted and not rom.is_open and board.port is None


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("fallback", ["unsupported", "hash"])
def test_install_fallback_still_verifies_and_restarts_in_a_context(tmp_path, native, fallback):
    image = firmware()
    rom = Rom(deflate=fallback != "unsupported", garble=1 if fallback == "hash" else 0)
    with flasher_for(rom) as board:
        board.connect(native)
        board.install(manifest(tmp_path, image))
    assert flasher.FLASH_DATA in rom.commands and bytes(rom.flash[:len(image)]) == image
    assert rom.booted and not rom.is_open and board.port is None


def test_damaged_firmware_is_never_written(tmp_path):
    merged, rom = firmware(), Rom()
    path = manifest(tmp_path, merged)
    (tmp_path / "merged.bin").write_bytes(merged[:-1] + b"\x01")
    board = connected(rom)
    with pytest.raises(FlashError) as caught:
        board.install(path, "first")
    assert str(caught.value) == flasher.DAMAGED and 0x10 not in rom.commands
    with pytest.raises(FlashError, match="damaged"):
        board.install(tmp_path / "missing.json", "first")


@pytest.mark.parametrize("mode", ["first", "update"])
@pytest.mark.parametrize("offset,data", [
    (0x2000, b"\x00"),
    (0x2001, b"\x00"),
    (0x200C, struct.pack("<H", flasher.C3_ID)),
    (APP + 12, struct.pack("<H", flasher.C6_ID)),
    (APP + 28, struct.pack("<I", 255)),
    (APP + 32, b"\x00"),
    (APP + 48, b"2.0.0"),
    (APP + 80, b"unrelated-project"),
])
def test_correct_hashes_do_not_allow_wrong_image_identity(tmp_path, mode, offset, data):
    image = bytearray(firmware())
    image[offset:offset + len(data)] = data
    path = manifest(tmp_path, image)
    rom = Rom()
    rom.flash[:len(image)] = image
    with pytest.raises(FlashError, match="damaged"):
        connected(rom).install(path, mode)
    assert not rom.begins


@pytest.mark.parametrize("mode", ["first", "update"])
@pytest.mark.parametrize("profile,image_version,declared_version", [
    ("scout", "1.0.0", "1.0.0-scout.1"),
    ("scout", "1.0.0", "1.0.0"),
    ("standard", "1.0.0-scout.1", "1.0.0"),
    ("standard", "1.0.0-scout.1", "1.0.0-scout.1"),
])
def test_generic_and_scout_images_cannot_be_relabelled(tmp_path, mode, profile, image_version, declared_version):
    image = firmware(version=image_version)
    path = manifest(tmp_path, image)
    data = json.loads(path.read_text())
    data.update(profile=profile, version=declared_version)
    if profile == "scout":
        data.update(board="scout-c5", transport="native-usb")
    path.write_text(json.dumps(data))
    rom = Rom()
    rom.flash[:len(image)] = image
    with pytest.raises(FlashError, match="damaged"):
        connected(rom).install(path, mode)
    assert not rom.begins


@pytest.mark.parametrize("mode", ["first", "update"])
def test_separately_hashed_app_must_match_the_merged_app_even_with_the_same_version(tmp_path, mode):
    merged, app = firmware(), firmware(seed=2)[APP:]
    assert merged[APP + 32:APP + 288] == app[32:288]
    assert merged[APP:] != app
    path = manifest(tmp_path, merged, app)
    _, piece = flasher.load(path)
    assert piece("merged")[0] == merged
    assert piece("app")[0] == app
    rom = Rom()
    rom.flash[:len(merged)] = merged
    with pytest.raises(FlashError, match="damaged"):
        connected(rom).install(path, mode)
    assert not rom.begins


@pytest.mark.parametrize("change", [
    {"profile": "unknown"},
    {"board": "c5"},
    {"transport": "uart"},
    {"chips": {"esp32c5": {"profile": "standard"}}},
    {"chips": {"esp32c5": None}},
    {"chips": {"esp32c5": {}, "esp32c3": {}}},
])
def test_invalid_or_conflicting_scout_manifest_metadata_is_refused(tmp_path, change):
    data = {"profile": "scout", "board": "scout-c5", "transport": "native-usb", "chips": {"esp32c5": {}}}
    data.update(change)
    path = tmp_path / "quartermaster-node.json"
    path.write_text(json.dumps(data))
    with pytest.raises(FlashError, match="damaged"):
        flasher.load(path)


@pytest.mark.parametrize("change", [{"slice": "app"}, {"offset": -4096}, {"size": 0}])
def test_invalid_firmware_piece_ranges_and_cycles_fail_cleanly(tmp_path, change):
    path = manifest(tmp_path, firmware())
    data = json.loads(path.read_text())
    data["app"].update(change)
    path.write_text(json.dumps(data))
    _, piece = flasher.load(path)
    with pytest.raises(FlashError, match="damaged"):
        piece("app")


def test_a_compressed_write_of_a_part_block_announces_whole_blocks():
    image, rom = firmware()[:5000], Rom()
    connected(rom).write(image, 0x10000)
    assert bytes(rom.flash[0x10000:0x10000 + len(image)]) == image and 0x11 in rom.commands


def test_a_rom_without_compressed_writes_gets_plain_blocks():
    image, rom = firmware()[:5000], Rom(deflate=False)
    board = connected(rom)
    board.write(image, 0x10000)
    assert bytes(rom.flash[0x10000:0x10000 + len(image)]) == image
    assert 0x03 in rom.commands and 0x11 not in rom.commands
    assert not board.deflate


def test_a_corrupt_block_is_sent_again():
    image, rom = firmware(), Rom()
    board = connected(rom)
    rom.corrupt = 2
    board.write(image, 0)
    assert bytes(rom.flash[:len(image)]) == image


def test_a_block_that_stays_corrupt_fails_in_plain_words():
    rom = Rom()
    board = connected(rom)
    rom.corrupt = 3
    with pytest.raises(FlashError) as caught:
        board.write(firmware(), 0)
    assert str(caught.value) == flasher.FAILED


def test_a_bad_compressed_write_is_written_again_plainly_and_a_bad_plain_one_fails():
    image, rom, seen = firmware(), Rom(), []
    board = connected(rom)
    rom.garble = 1
    board.write(image, 0, lambda done, total: seen.append(done))
    assert bytes(rom.flash[:len(image)]) == image and 0x03 in rom.commands
    restarts = [i for i in range(1, len(seen)) if seen[i] < seen[i - 1]]
    assert len(restarts) == 1 and seen[restarts[0] - 1] == seen[-1] == len(image)
    rom.garble = 2
    with pytest.raises(FlashError) as caught:
        board.write(image, 0)
    assert str(caught.value) == flasher.MISMATCH


def test_a_board_that_stops_answering_mid_write_says_so():
    rom = Rom()
    board = connected(rom)
    rom.answers = 20
    with pytest.raises(FlashError) as caught:
        board.write(firmware(), 0)
    assert str(caught.value) == flasher.LOST


def test_other_chips_are_refused():
    assert refusal(Rom(chip_id=2)) == "This is not an ESP32-C5, C3, C6 or S3."
    assert refusal(Rom(chip_id=None, magic=0x00F01D83)) == "This is not an ESP32-C5, C3, C6 or S3."
    assert connected(Rom(chip_id=None)).flash_size == 4 << 20
    assert connected(Rom(chip_id=None, magic=0x2CE0806F, revision=(0, 1))).chip.key == "esp32c6"


@pytest.mark.parametrize("chip_id, key, spi, good, early, newer", [
    (5, "esp32c3", 0x60002000, (0, 4), (0, 2), (2, 0)),
    (13, "esp32c6", 0x60003000, (0, 1), None, (1, 0)),
    (9, "esp32s3", 0x60002000, (0, 2), None, (1, 0)),
])
def test_the_c3_c6_and_s3_are_flashed_with_their_own_registers(tmp_path, chip_id, key, spi, good, early, newer):
    rom = Rom(chip_id=chip_id, crystal=(40, 40), revision=good)
    board = connected(rom, native_usb=False)
    assert board.chip.key == key and board.revision == good and board.flash_size == 4 << 20
    assert rom.attached and rom.regs[spi + 0x18] == 0x80000064
    assert rom.asked_baud == 460800
    name = board.chip.name
    if early:
        assert refusal(Rom(chip_id=chip_id, crystal=(40, 40), revision=early)) == \
            "This %s is an early sample (revision %d.%d) and cannot run the node firmware." % ((name,) + early)
    assert refusal(Rom(chip_id=chip_id, crystal=(40, 40), revision=newer)) == \
        "This %s is a newer revision (%d.%d) than the node firmware knows. Update Quartermaster." % ((name,) + newer)
    assert refusal(Rom(chip_id=chip_id, crystal=(40, 40), revision=good, secure=True)) == flasher.LOCKED % name
    merged = firmware(chip_id=chip_id)
    path = manifest(tmp_path, merged)
    with pytest.raises(FlashError) as caught:
        board.install(path, "first")
    assert str(caught.value) == flasher.NO_BUILD % name
    data = json.loads(path.read_text())
    data = {"version": "1.2.0", "chips": {"esp32c5": data, key: dict(data, app={
        "slice": "merged", "offset": APP, "size": len(merged) - APP,
        "sha256": hashlib.sha256(merged[APP:]).hexdigest()})}}
    path.write_text(json.dumps(data))
    rom = Rom(chip_id=chip_id, crystal=(40, 40), revision=good)
    rom.flash[:len(merged)] = merged
    connected(rom).install(path, "update")
    assert rom.booted and [offset for _, offset in rom.begins] == [APP, OTADATA]


def test_the_watchdogs_of_the_c3_and_s3_are_calmed_through_their_rtc_registers():
    for chip_id, (config0, protect, swd, swd_protect) in ((5, (0x90, 0xA8, 0xAC, 0xB0)),
                                                         (9, (0x98, 0xB0, 0xB4, 0xB8))):
        rom = Rom(chip_id=chip_id, revision=(0, 4))
        rom.regs[0x60008000 + config0] = 0xC0000000
        board = connected(rom)
        assert rom.regs[0x60008000 + config0] == 0 and rom.regs[0x60008000 + swd] & 1 << 31
        assert rom.regs[0x60008000 + protect] == 0 and rom.regs[0x60008000 + swd_protect] == 0
        force = 0x600080F4 if chip_id == 5 else 0x6000812C
        rom.regs[force] = 1
        board.hard_reset()
        assert rom.regs[force] == 0 and rom.booted


def test_early_samples_small_flash_and_locked_boards_are_refused():
    assert refusal(Rom(revision=(0, 1))) == \
        "This ESP32-C5 is an early sample (revision 0.1) and cannot run the node firmware."
    assert refusal(Rom(flash_mb=2)) == "This board has 2 MB of flash. A node needs 4 MB or more."
    assert refusal(Rom(secure=True)) == flasher.LOCKED % "ESP32-C5"
    board = connected(Rom(revision=(1, 2), flash_mb=8))
    assert board.revision == (1, 2) and board.flash_size == 8 << 20


class SecurityRom(Rom):
    """ROM security response, without changing the shared fake's default unsecured behavior."""

    def __init__(self, flags=0, crypt_count=0, **kwargs):
        super().__init__(**kwargs)
        self.security_flags, self.crypt_count = flags, crypt_count

    def _command(self, op, data, chk):
        if op == flasher.SECURITY_INFO:
            self._answer(op, data=struct.pack("<IB7BII", self.security_flags, self.crypt_count,
                                             *[0] * 7, self.chip_id, 3))
        else:
            super()._command(op, data, chk)


SECURITY_CHIPS = [(23, (1, 2)), (5, (0, 4)), (13, (0, 1)), (9, (0, 2))]


@pytest.mark.parametrize("chip_id,revision", SECURITY_CHIPS)
@pytest.mark.parametrize("flags,count,error", [(1, 0, flasher.SECURE_BOOT), (4, 0, flasher.LOCKED),
                                               (5, 7, flasher.LOCKED), (0, 1, flasher.ENCRYPTED),
                                               (0, 7, flasher.ENCRYPTED)])
def test_protected_chips_are_refused_before_flash_preparation_or_writes(chip_id, revision, flags, count, error):
    rom = SecurityRom(flags, count, chip_id=chip_id, revision=revision)
    board = flasher_for(rom)
    with pytest.raises(FlashError) as caught:
        board.connect(True)
    assert str(caught.value) == error % flasher.CHIPS[chip_id].name
    assert not rom.attached and not rom.begins and flasher.WRITE_REG not in rom.commands
    # Catching the connect error must not leave a writable board object behind.
    with pytest.raises(FlashError, match=flasher.SECURITY_UNKNOWN):
        board.write(b"\x00" * 16, 0)
    assert not rom.begins and flasher.FLASH_DATA not in rom.commands and flasher.DEFL_DATA not in rom.commands
    board.close()


@pytest.mark.parametrize("chip_id,revision", SECURITY_CHIPS)
@pytest.mark.parametrize("count", [0, 3, 5, 6])
def test_unencrypted_chips_with_even_crypt_count_remain_writable(chip_id, revision, count):
    # Nonzero crypt count does not necessarily mean encryption. Unrelated policy/JTAG flags are not boot enable.
    rom = SecurityRom(flags=(1 << 1) | (1 << 6) | (1 << 7), crypt_count=count,
                      chip_id=chip_id, revision=revision)
    board = connected(rom)
    board.write(b"\x01" * 16, 0)
    assert board.security_checked and rom.flash[:16] == b"\x01" * 16
    board.close()


@pytest.mark.parametrize("magic,base,secure_bit,crypt_shift", [(0x1101406F, 0x600B4800, 25, 16),
                                                            (0x2CE0806F, 0x600B0800, 20, 18)])
@pytest.mark.parametrize("secure,count", [(True, 0), (False, 1), (False, 7), (False, 3)])
def test_magic_identity_fallback_still_checks_security_efuses(magic, base, secure_bit, crypt_shift, secure, count):
    rom = Rom(chip_id=None, magic=magic)
    rom.regs[base + 0x38] = int(secure) << secure_bit
    rom.regs[base + 0x34] = count << crypt_shift
    board = flasher_for(rom)
    if secure or count in (1, 7):
        with pytest.raises(FlashError) as caught:
            board.connect(True)
        error = flasher.SECURE_BOOT if secure else flasher.ENCRYPTED
        assert str(caught.value) == error % board.chip.name
        assert not rom.begins and flasher.WRITE_REG not in rom.commands
    else:
        board.connect(True)
        board.write(b"\x02" * 16, 0)
        assert board.security_checked and rom.flash[:16] == b"\x02" * 16
    board.close()


@pytest.mark.parametrize("error", [flasher.Refused(flasher.INVALID), flasher.Silent(), FlashError(flasher.LOST)])
def test_unreadable_fallback_security_state_fails_closed(monkeypatch, error):
    rom = Rom(chip_id=None)
    board = flasher_for(rom)
    read = board._read

    def unreadable(address):
        if address == 0x600B4800 + 0x38:
            raise error
        return read(address)

    monkeypatch.setattr(board, "_read", unreadable)
    with pytest.raises(FlashError, match=flasher.SECURITY_UNKNOWN):
        board.connect(True)
    assert not board.security_checked and not rom.attached and not rom.begins
    board.close()


def test_reopening_a_port_requires_a_fresh_security_check():
    rom = Rom()
    board = connected(rom)
    assert board.security_checked
    board.close()
    board.open()
    with pytest.raises(FlashError, match=flasher.SECURITY_UNKNOWN):
        board.write(b"\x00" * 16, 0)
    assert not rom.begins
    board.connect(True)
    board.write(b"\x03" * 16, 0)
    assert rom.flash[:16] == b"\x03" * 16
    board.close()


def test_a_flash_chip_that_does_not_answer_is_said_so():
    rom = Rom()
    rom.jedec = 0xFFFFFF
    assert refusal(rom) == "The flash chip of this board did not answer."


def test_a_board_that_does_not_answer_asks_for_boot_to_be_held():
    rom = Rom(enters=())
    assert refusal(rom) == "No ESP32 answered. Hold BOOT, plug the board in again, and retry."
    assert not rom.commands
    assert connected(Rom(enters=(), held=True)).flash_size == 4 << 20


def test_a_running_node_is_asked_for_its_rom_loader_before_any_reset():
    rom = Rom(enters=(), node=True)
    connected(rom, native_usb=False)
    assert rom.in_rom and lines(rom.events)[:1] == [("wait", 0.05)]
    assert rom.asked_baud == 460800 * 40 // 48


def test_a_board_slow_to_sync_or_to_wake_from_a_reset_is_given_its_time():
    assert connected(Rom(deaf=4)).flash_size
    rom = Rom(enters=("usb",), misses=1)
    connected(rom, native_usb=True)
    assert lines(rom.events)[:2 * len(USB)] == USB * 2
    rom = Rom(enters=("classic",), en_delay=0.5)
    connected(rom, native_usb=False)
    slow = CLASSIC[:5] + [("wait", 0.55)] + CLASSIC[6:]
    assert lines(rom.events)[:2 * len(CLASSIC)] == CLASSIC + slow


def test_opening_the_port_never_shows_the_board_rts_alone():
    rom = Rom()
    flasher_for(rom).open()
    assert rom.events == [("dtr", True), ("rts", False), ("open", True, False), ("dtr", False)]
    assert rom.glitches == 0 and not rom.dtr and not rom.rts
    assert rom.port == "/dev/ttyACM0" and rom.baudrate == 115200 and rom.exclusive and not rom.in_rom


def test_the_usb_serial_jtag_reset_comes_first_on_a_native_port():
    rom = Rom()
    connected(rom, native_usb=True)
    assert lines(rom.events)[:len(USB) + 1] == USB + [("wait", 0.05)]


def test_the_classic_reset_comes_first_on_a_uart_bridge_and_the_other_follows():
    rom = Rom(enters=("usb",))
    connected(rom, native_usb=False)
    events = lines(rom.events)
    assert events[:len(CLASSIC)] == CLASSIC
    assert events[len(CLASSIC):len(CLASSIC) + 7] == CLASSIC[:5] + [("wait", 0.55), ("dtr", False)]
    assert events[2 * len(CLASSIC):3 * len(CLASSIC) - 2] == USB[:len(CLASSIC) - 2]
    assert rom.in_rom and 0x0F not in rom.commands


def test_a_uart_bridge_is_sped_up_for_the_crystal_the_rom_expects():
    rom = Rom(crystal=(48, 40))
    connected(rom, native_usb=False)
    assert rom.asked_baud == 460800 * 40 // 48 and rom.baudrate == 460800
    rom = Rom(crystal=(48, 48))
    connected(rom, native_usb=False)
    assert rom.asked_baud == 460800 and 0x0F in rom.commands


def test_the_watchdogs_are_calmed_on_every_port_and_a_native_one_keeps_its_speed():
    for native_usb in (True, False):
        rom = Rom()
        rom.regs[0x600B1C00] = 0xC0000000
        connected(rom, native_usb=native_usb)
        assert (0x0F in rom.commands) is not native_usb
        assert rom.regs[0x600B1C00] == 0 and rom.regs[0x600B1C1C] & 1 << 18
        assert rom.regs[0x600B1C18] == 0 and rom.regs[0x600B1C20] == 0


@pytest.mark.parametrize("chip_id,revision", [(23, (1, 2)), (5, (0, 4)), (13, (0, 1)), (9, (0, 2))])
@pytest.mark.parametrize("native_usb", [False, True])
def test_other_chips_and_uart_bridges_keep_their_original_reset(chip_id, revision, native_usb):
    if chip_id == 23 and native_usb:
        return
    rom = Rom(chip_id=chip_id, revision=revision, crystal=(40, 40))
    board = connected(rom, native_usb=native_usb)
    del rom.events[:]
    del rom.register_writes[:]
    board.hard_reset()
    hold = 0.2 if native_usb else 0.1
    tail = [("wait", 0.2)] if native_usb else []
    assert rom.events == [("dtr", False), ("rts", True), ("wait", hold), ("rts", False)] + tail + [("close",)]
    expected = [(flasher.CHIPS[chip_id].force, 0, 1)] if chip_id in (5, 9) else []
    assert rom.register_writes == expected
    assert rom.booted and board.port is None
    board.hard_reset()


def test_native_c5_uses_the_supported_full_system_watchdog_reset():
    rom = Rom(revision=(1, 2))
    board = connected(rom)
    del rom.events[:]
    del rom.register_writes[:]
    before = bytes(rom.flash)
    board.hard_reset()
    assert rom.register_writes == [(0x600B1C18, 0x50D83AA1, 0xFFFFFFFF),
                                   (0x600B1C04, 2000, 0xFFFFFFFF),
                                   (0x600B1C00, 0xD0000102, 0xFFFFFFFF),
                                   (0x600B1C18, 0, 0xFFFFFFFF)]
    assert rom.events == [("wait", 0.5), ("close",)]
    assert bytes(rom.flash) == before and not rom.begins
    assert rom.regs[0x600B1C18] == 0 and rom.booted
    assert board.port is None and not board.ready and not board.security_checked


@pytest.mark.parametrize("error", [flasher.Silent(), FlashError(flasher.LOST)])
def test_native_c5_accepts_usb_disappearing_only_after_watchdog_arming(monkeypatch, error):
    rom = Rom()
    board = connected(rom)
    original_write = board._write_reg
    calls = []

    def dropped_lock(address, value, *args):
        calls.append((address, value))
        if address == 0x600B1C18 and value == 0:
            raise error
        return original_write(address, value, *args)

    monkeypatch.setattr(board, "_write_reg", dropped_lock)
    board.hard_reset()
    assert calls[-2:] == [(0x600B1C00, 0xD0000102), (0x600B1C18, 0)]
    assert rom.booted and board.port is None


@pytest.mark.parametrize("step", [0, 1, 2])
@pytest.mark.parametrize("error", [flasher.Silent(), FlashError(flasher.LOST), flasher.Refused(flasher.INVALID)])
def test_native_c5_pre_arm_failures_are_errors_and_attempt_to_relock(monkeypatch, step, error):
    rom = Rom()
    board = connected(rom)
    original_write = board._write_reg
    calls = []

    def fail_at_step(address, value, *args):
        calls.append((address, value))
        if len(calls) - 1 == step:
            raise error
        return original_write(address, value, *args)

    monkeypatch.setattr(board, "_write_reg", fail_at_step)
    with pytest.raises(FlashError):
        board.hard_reset()
    assert calls[-1] == (0x600B1C18, 0)
    assert rom.regs[0x600B1C18] == 0 and not rom.booted
    assert board.port is None and not board.ready and not board.security_checked


def test_native_c5_explicit_lock_refusal_is_not_treated_as_usb_disconnect(monkeypatch):
    rom = Rom()
    board = connected(rom)
    original_write = board._write_reg

    def refused_lock(address, value, *args):
        if address == 0x600B1C18 and value == 0:
            raise flasher.Refused(flasher.INVALID)
        return original_write(address, value, *args)

    monkeypatch.setattr(board, "_write_reg", refused_lock)
    with pytest.raises(FlashError, match=flasher.UNREADY):
        board.hard_reset()
    assert board.port is None


@pytest.mark.parametrize("condition", ["security", "connection"])
def test_native_c5_watchdog_reset_requires_security_and_completed_connection(condition):
    rom = Rom()
    board = connected(rom)
    if condition == "security":
        board.security_checked = False
    else:
        board.ready = False
    del rom.register_writes[:]
    board.hard_reset()
    assert not rom.register_writes
    assert rom.booted and board.port is None


def test_failed_connect_does_not_leave_a_native_c5_ready_for_watchdog_reset():
    rom = Rom(refuse=(flasher.SPI_ATTACH,))
    board = flasher_for(rom)
    with pytest.raises(FlashError, match=flasher.UNREADY):
        board.connect(True)
    assert board.security_checked and not board.ready
    del rom.register_writes[:]
    board.hard_reset()
    assert not rom.register_writes and rom.booted and board.port is None


def test_the_flash_is_read_only_through_the_spi_registers_as_the_rom_needs():
    assert refusal(Rom(busy=99)) == flasher.NO_FLASH
    assert connected(Rom(busy=5)).flash_size == 4 << 20
    rom = connected(Rom()).port
    assert rom.attached and rom.params == 4 << 20 and rom.regs[0x60003018] == 0x80000064


def test_failures_while_getting_ready_or_used_wrongly_are_plain_words(monkeypatch):
    assert refusal(Rom(refuse=(0x0D,))) == flasher.UNREADY
    assert refusal(Rom(revision=(2, 0))) == \
        "This ESP32-C5 is a newer revision (2.0) than the node firmware knows. Update Quartermaster."
    board = connected(Rom())
    with pytest.raises(FlashError, match="does not fit"):
        board.write(b"\x01" * 0x2000, (4 << 20) - 0x1000)
    board.hard_reset()
    with pytest.raises(FlashError) as caught:
        board.write(b"\x01", 0)
    assert str(caught.value) == flasher.LOST
    with pytest.raises(FlashError, match="stopped answering"):
        board.install(flasher.MANIFEST)
    monkeypatch.setitem(sys.modules, "serial", None)
    with pytest.raises(FlashError) as caught:
        Flasher("/dev/ttyACM0").open()
    assert str(caught.value) == flasher.NO_SERIAL


def test_the_bundled_node_firmware_matches_its_manifest():
    if not os.path.exists(flasher.MANIFEST):
        pytest.skip("no node firmware bundled")
    with open(flasher.MANIFEST, encoding="utf-8") as f:
        chips = flasher.manifest_chips(json.load(f))
    assert sorted(chips) == ["esp32c3", "esp32c5", "esp32c6", "esp32s3"]
    for chip in chips:
        manifest, piece = flasher.load(flasher.MANIFEST, chip)
        flasher.checked_images(manifest, piece, chip)
        assert manifest["bootloader_offset"] == (0x2000 if chip == "esp32c5" else 0)
        for name in ("merged", "app"):
            data, offset = piece(name)
            assert offset == manifest[name]["offset"] and len(data) == manifest[name]["size"]
        assert piece("merged")[0][manifest["app"]["offset"]:] == piece("app")[0]
