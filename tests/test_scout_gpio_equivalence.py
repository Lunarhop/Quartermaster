"""The GPIO build gate permits diagnostic ELF identity changes, never runtime changes."""

import copy
import hashlib
import json
import lzma
from pathlib import Path
import struct
import zlib

import pytest

from tools import check_scout_gpio_equivalence as gate


VERSION = "1.3.2-scout-gpio-exp.3"
NAME = "quartermaster-node-" + VERSION + "-esp32c5.bin"
ROOT = Path(__file__).resolve().parents[1]
CONFIG = "CONFIG_QM_SCOUT_GPIO=y\n# CONFIG_UNUSED is not set\n"


def sample_elf(*, debug=False):
    definitions = [
        ("", 0, 0, 0, b"", 0, 0),
        (".text", 1, 6, 0x42000020, b"\x13\0\0\0" * 4, 4, 0),
        (".bss", 8, 3, 0x40800000, bytes(32), 4, 0),
        (".debug_info", 1, 0, 0, b"info changed" if debug else b"info", 1, 0),
        (".debug_line", 1, 0, 0, b"line changed" if debug else b"line", 1, 0),
        (".debug_line_str", 1, 48, 0, b"new/tool/path\0" if debug else b"path\0", 1, 1),
        (".debug_loc", 1, 0, 0, b"locations changed" if debug else b"loc", 1, 0),
        (".debug_str", 1, 48, 0, b"same strings\0", 1, 1),
        (".riscv.attributes", 0x70000003, 0, 0, b"attributes", 1, 0),
        (".shstrtab", 3, 0, 0, b"", 1, 0),
    ]
    names, offsets = b"\0", {"": 0}
    for name, *_ in definitions[1:]:
        offsets[name] = len(names)
        names += name.encode() + b"\0"
    definitions[-1] = (".shstrtab", 3, 0, 0, names, 1, 0)
    result = bytearray(160)
    entries, positions = [], {}
    for name, kind, flags, address, data, align, entsize in definitions:
        if not name:
            entries.append((0,) * 10)
            continue
        while len(result) % max(align, 1):
            result.append(0)
        start = len(result)
        if kind != 8:
            result.extend(data)
        if name == ".text":
            result.extend(bytes(64))  # A real PT_LOAD can include zero-filled alignment gaps.
        entries.append((offsets[name], kind, flags, address, start, len(data), 0, 0, align, entsize))
        positions[name] = start
    while len(result) % 4:
        result.append(0)
    shoff = len(result)
    for entry in entries:
        result.extend(struct.pack("<IIIIIIIIII", *entry))
    ident = b"\x7fELF\x01\x01\x01" + bytes(9)
    struct.pack_into("<16sHHIIIIIHHHHHH", result, 0, ident, 2, 243, 1, 0x42000020,
                     52, shoff, 1, 52, 32, 3, 40, len(entries), len(entries) - 1)
    programs = [
        (1, positions[".text"], 0x42000020, 0x42000020, 80, 80, 5, 16),
        (1, positions[".bss"], 0x40800000, 0x40800000, 0, 32, 6, 4),
        (0x70000003, positions[".riscv.attributes"], 0, 0, len(b"attributes"), 0, 4, 1),
    ]
    for n, program in enumerate(programs):
        struct.pack_into("<IIIIIIII", result, 52 + n * 32, *program)
    return bytes(result)


def section_field(raw, name, slot, value):
    result = bytearray(raw)
    header = struct.unpack_from("<16sHHIIIIIHHHHHH", result)
    parsed = gate.elf(raw)
    for index, key in enumerate(parsed["sections"]):
        if key == name:
            struct.pack_into("<I", result, header[6] + index * 40 + slot * 4, value)
            return bytes(result)
    raise AssertionError(name)


def esp_image(payloads):
    result = bytearray(24)
    result[0], result[1], result[23] = 0xE9, len(payloads), 1
    checksum = 0xEF
    for address, data in payloads:
        result.extend(struct.pack("<II", address, len(data)))
        result.extend(data)
        for value in data:
            checksum ^= value
    result.extend(bytes((15 - len(result)) % 16))
    result.append(checksum)
    result.extend(hashlib.sha256(result).digest())
    return bytes(result)


def merged_image(elf_data, *, code=b"\x13\0\0\0" * 4):
    desc = bytearray(256)
    struct.pack_into("<I", desc, 0, 0xABCD5432)
    desc[16:16 + len(VERSION)] = VERSION.encode()
    desc[144:176] = hashlib.sha256(elf_data).digest()
    app = esp_image([(0x420D0020, bytes(desc) + code)])
    boot = esp_image([(0x40840000, bytes(32))])
    prefix = bytearray(b"\xff" * 0x20000)
    prefix[0x2000:0x2000 + len(boot)] = boot
    return bytes(prefix) + app


def write_package(folder, data, *, edit=None):
    folder.mkdir(exist_ok=True)
    manifest = json.loads((ROOT / "quartermaster/assets/node/scout/gpio/quartermaster-node.json").read_text())
    manifest = copy.deepcopy(manifest)
    image = manifest["chips"]["esp32c5"]
    image["merged"].update(file=NAME, size=len(data), sha256=gate.sha(data))
    image["app"].update(size=len(data) - 0x20000, sha256=gate.sha(data[0x20000:]))
    if edit:
        edit(manifest)
    (folder / NAME).write_bytes(data)
    (folder / "quartermaster-node.json").write_text(json.dumps(manifest, sort_keys=True))


@pytest.fixture
def builds(tmp_path, monkeypatch):
    original_elf, rebuilt_elf = sample_elf(), sample_elf(debug=True)
    original = merged_image(original_elf)
    reference, candidate = tmp_path / "reference", tmp_path / "candidate"
    write_package(reference, original)
    write_package(candidate, merged_image(rebuilt_elf))
    monkeypatch.setattr(gate, "REFERENCE_ELF_SHA256", gate.sha(original_elf))
    monkeypatch.setattr(gate, "REFERENCE_IMAGE_SHA256", gate.sha(original))
    monkeypatch.setattr(gate, "REFERENCE_MANIFEST_SHA256",
                        gate.json_digest(json.loads((reference / "quartermaster-node.json").read_text())))
    monkeypatch.setattr(gate, "REFERENCE_CONFIG_SHA256", gate.config_digest(CONFIG))
    return reference, candidate, original_elf, rebuilt_elf


def check(builds, *, elf_data=None, config=CONFIG):
    reference, candidate, old, new = builds
    return gate.compare_build(reference, candidate, old, new if elf_data is None else elf_data, config)


def test_equivalence_is_labeled_and_all_four_debug_changes_are_named(builds):
    result = check(builds)
    assert result["runtime_equivalent"] is True
    assert result["exact_match"] is False and result["elf_exact_match"] is False
    assert result["allowed_different_elf_sections"] == sorted(gate.DEBUG_SECTIONS)


def test_exact_build_is_labeled_separately(builds):
    _, candidate, old, _ = builds
    write_package(candidate, merged_image(old))
    result = check(builds, elf_data=old)
    assert result["exact_match"] is True and result["elf_exact_match"] is True
    assert result["allowed_different_elf_sections"] == []


@pytest.mark.parametrize("change", ["instruction", "other_debug", "bss", "entry", "load_extent",
                                    "duplicate_name", "allocated_debug", "unknown_padding", "section_order",
                                    "debug_load_gap"])
def test_elf_changes_outside_the_exact_debug_allowlist_fail(builds, change):
    _, candidate, _, current = builds
    parsed = gate.elf(current)
    if change in ("instruction", "other_debug"):
        name = ".text" if change == "instruction" else ".debug_str"
        data = bytearray(current)
        data[parsed["sections"][name]["entry"][4]] ^= 1
        current = bytes(data)
    elif change == "bss":
        current = section_field(current, ".bss", 5, 64)
    elif change == "duplicate_name":
        current = section_field(current, ".debug_info", 0, parsed["sections"][".text"]["entry"][0])
    elif change == "allocated_debug":
        current = section_field(current, ".debug_info", 2, 2)
    else:
        data = bytearray(current)
        if change == "entry":
            struct.pack_into("<I", data, 24, 0x42000024)
        elif change == "load_extent":
            struct.pack_into("<I", data, 52 + 32 + 20, 64)
        elif change == "section_order":
            start = struct.unpack_from("<I", data, 32)[0] + 40
            first, second = bytes(data[start:start + 40]), bytes(data[start + 40:start + 80])
            data[start:start + 80] = second + first
        elif change == "debug_load_gap":
            section = parsed["sections"][".debug_line_str"]
            old_start, size = section["entry"][4:6]
            target = parsed["sections"][".text"]["entry"][4] + 16
            data[old_start:old_start + size] = bytes(size)
            data[target:target + size] = section["data"]
            index = list(parsed["sections"]).index(".debug_line_str")
            shoff = struct.unpack_from("<I", data, 32)[0]
            struct.pack_into("<I", data, shoff + index * 40 + 16, target)
        else:
            data[148] = 1
        current = bytes(data)
    write_package(candidate, merged_image(current))
    with pytest.raises(gate.InvalidBuild):
        check(builds, elf_data=current)


def test_truncated_elf_is_refused(builds):
    _, candidate, _, current = builds
    current = current[:-5]
    write_package(candidate, merged_image(current))
    with pytest.raises(gate.InvalidBuild):
        check(builds, elf_data=current)


@pytest.mark.parametrize("change", ["instruction", "partition", "header"])
def test_changed_image_bytes_fail_even_with_fresh_valid_integrity(builds, change):
    _, candidate, _, current = builds
    data = bytearray(merged_image(current, code=(b"\x93\0\0\0" * 4 if change == "instruction"
                                               else b"\x13\0\0\0" * 4)))
    if change == "partition":
        data[0x8000] ^= 1
    elif change == "header":
        data[0x20000 + 2] ^= 1
        data[-32:] = hashlib.sha256(data[0x20000:-32]).digest()
    write_package(candidate, bytes(data))
    with pytest.raises(gate.InvalidBuild, match="Runtime or partition"):
        check(builds)


@pytest.mark.parametrize("part", ["checksum", "digest", "boot"])
def test_corrupt_integrity_is_refused_even_with_updated_manifest_hashes(builds, part):
    _, candidate, _, current = builds
    data = bytearray(merged_image(current))
    data[-33 if part == "checksum" else -1 if part == "digest" else 0x2000 + 32] ^= 1
    write_package(candidate, bytes(data))
    with pytest.raises(gate.InvalidBuild, match="checksum|SHA-256"):
        check(builds)


def test_candidate_descriptor_must_bind_its_actual_elf(builds):
    _, candidate, old, _ = builds
    write_package(candidate, merged_image(old))
    with pytest.raises(gate.InvalidBuild, match="Candidate image does not bind"):
        check(builds)


@pytest.mark.parametrize("config", [CONFIG + "CONFIG_QM_SCOUT_GPIO=y\n",
                                     CONFIG + "# CONFIG_UNUSED is not set\n",
                                     CONFIG.replace("=y", "=n"),
                                     CONFIG + "CONFIG_UNUSED_NEW=n\n"])
def test_duplicate_or_changed_effective_configuration_fails(builds, config):
    with pytest.raises(gate.InvalidBuild, match="configuration"):
        check(builds, config=config)


def test_configuration_comments_and_order_do_not_change_effective_digest():
    assert gate.config_digest(CONFIG) == gate.config_digest(
        "# public build comment\n# CONFIG_UNUSED is not set\nCONFIG_QM_SCOUT_GPIO=y\n")


def test_duplicate_manifest_keys_are_refused(builds):
    _, candidate, _, _ = builds
    path = candidate / "quartermaster-node.json"
    text = path.read_text()
    path.write_text('{"profile":"scout-gpio",' + text[1:])
    with pytest.raises(gate.InvalidBuild, match="Duplicate manifest"):
        check(builds)


def test_changed_non_identity_manifest_value_is_refused(builds):
    _, candidate, _, current = builds
    write_package(candidate, merged_image(current), edit=lambda doc: doc.update(extra="unexpected"))
    with pytest.raises(gate.InvalidBuild, match="Non-identity manifest"):
        check(builds)


def test_reference_manifest_mutation_is_refused_even_when_candidate_matches(builds):
    reference, candidate, old, current = builds
    for folder, data in [(reference, merged_image(old)), (candidate, merged_image(current))]:
        write_package(folder, data, edit=lambda doc: doc.update(extra="unreviewed"))
    with pytest.raises(gate.InvalidBuild, match="Reference manifest identity"):
        check(builds)


def test_excessive_xz_dictionary_is_refused_before_decompression(tmp_path):
    packed = bytearray(lzma.compress(b"small"))
    assert packed[12:16] == bytes([2, 0, 0x21, 1])
    packed[16] = 40  # Maximum LZMA2 dictionary request; no large allocation is needed to construct it.
    struct.pack_into("<I", packed, 20, zlib.crc32(packed[12:20]))
    path = tmp_path / "large-dictionary.xz"
    path.write_bytes(packed)
    with pytest.raises(lzma.LZMAError, match="Memory usage limit"):
        gate.reference_elf(path)


def test_trailing_application_bytes_are_refused(builds):
    _, candidate, _, current = builds
    write_package(candidate, merged_image(current) + bytes(16))
    with pytest.raises(gate.InvalidBuild, match="Application image manifest"):
        check(builds)


@pytest.mark.parametrize("kind", ["overlap", "truncated", "zero_segment", "extra_trailing"])
def test_esp_image_structure_is_fail_closed(kind):
    data = esp_image([(0x42000000, bytes(16)), (0x42000000 if kind == "overlap" else 0x42000100, bytes(16))])
    if kind == "truncated":
        data = data[:-10]
    elif kind == "zero_segment":
        data = bytearray(data)
        struct.pack_into("<I", data, 28, 0)
    elif kind == "extra_trailing":
        # The parser reports the exact end; manifest_image must reject trailing data.
        image = gate.esp_image(data + bytes(16), 0, len(data) + 16)
        assert image["end"] == len(data)
        return
    with pytest.raises(gate.InvalidBuild):
        gate.esp_image(data, 0, len(data))


def test_reference_elf_is_pinned_and_matches_the_hardware_tested_descriptor():
    path = ROOT / "firmware/quartermaster-node/reference/scout-gpio-exp.3.elf.xz"
    data = gate.reference_elf(path)
    assert gate.sha(data) == gate.REFERENCE_ELF_SHA256
    _, image, _, descriptor, _ = gate.manifest_image(ROOT / "quartermaster/assets/node/scout/gpio")
    assert gate.sha(image) == gate.REFERENCE_IMAGE_SHA256
    assert image[descriptor + 144:descriptor + 176] == hashlib.sha256(data).digest()
    assert gate.compare_elf(data, data) == []

