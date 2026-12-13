import json
from pathlib import Path
import re

from quartermaster.alerts import tones
from quartermaster.nodes import esp32, flasher
from quartermaster.system import config, powerguard

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "docs" / "guide"
IMAGE = r"quartermaster-node-[\w.-]+\.bin"
NOTICES = (ROOT / "quartermaster" / "assets" / "node-firmware-notices.txt", ROOT / "docs" / "flasher" / "notices.txt")


def read(path):
    return path.read_text(encoding="utf-8")


def words(path):
    return " ".join(read(path).split())


def test_the_node_pages_give_the_node_limits_of_this_version():
    readme, guide = read(ROOT / "README.md"), read(GUIDE / "nodes.md")
    assert "Up to %d nodes can be used at once, in any mix of chips: up to %d plugged in and up to %d wireless." % (
        config.MAX_TOTAL, config.MAX_NODES, config.MAX_WIRELESS) in readme
    assert "up to **%d nodes** in all, in any mix of chips: up to **%d on USB**, and up to **%d wireless nodes**" % (
        config.MAX_TOTAL, config.MAX_NODES, config.MAX_WIRELESS) in guide
    for page in (readme, guide):
        more = re.findall(r"\b[Uu]p to (\d+) more\b", page)
        assert more and set(more) == {str(config.MAX_WIRELESS)}, more


def test_the_docs_count_every_tone():
    pages = [ROOT / "README.md", ROOT / "app-builder.json"] + sorted(GUIDE.glob("*.md"))
    claims = re.findall(r"There are (\d+) tones|one of (\d+) tones|own tone, out of (\d+)", " ".join(map(words, pages)))
    assert len(claims) >= 5 and {n for claim in claims for n in claim if n} == {str(len(tones.ORDER) - 1)}, claims


def test_the_guide_quotes_the_flasher_and_node_messages_as_the_screen_shows_them():
    guide = read(GUIDE / "nodes.md")
    any_chip = [text.replace("%s", "ESP32-...").replace("%d.%d", "...")
                for text in (flasher.EARLY, flasher.NEWER, flasher.LOCKED)]
    for message in [flasher.NO_ANSWER, flasher.NOT_C5, esp32.FULL, esp32.FULL_USB, esp32.FULL_WIRELESS] + any_chip:
        assert message in guide, message
    assert "ESP32-C5 answered" not in guide and "This ESP32-C5 is" not in guide


def test_every_node_image_the_docs_name_is_in_the_flasher_folder():
    named = set()
    for page in (ROOT / "README.md", GUIDE / "nodes.md", ROOT / "firmware" / "README.md"):
        text = read(page)
        named |= set(re.findall(IMAGE, text))
        for chip, image in re.findall(r"esptool\.py --chip (\w+) write_flash 0x0 (%s)" % IMAGE, text):
            assert image.endswith("-%s.bin" % chip), image
    assert named
    for name in sorted(named):
        assert (ROOT / "docs" / "flasher" / name).is_file(), name


def test_the_guide_and_readme_name_every_node_chip():
    for page in ("README.md", "docs/guide/nodes.md", "docs/guide/settings.md", "docs/guide/README.md"):
        named = re.search(r"ESP32-C5, C3, C6 (and|or) S3", read(ROOT / page)) is not None
        assert named, page


def test_what_holds_for_every_node_chip_is_not_said_of_the_esp32_c5_alone():
    typical, peak = powerguard.ESTIMATES["node"]
    row = "| ESP32 node | %d mA | %d mA |" % (typical, peak)
    for page in (ROOT / "README.md", GUIDE / "power.md"):
        listed = row in read(page)
        assert listed, page.name
    for page in [ROOT / "README.md"] + sorted((ROOT / "docs").glob("*.md")) + sorted(GUIDE.glob("*.md")):
        text = read(page)
        for phrase in ("ESP32-C5 board", "ESP32-C5 node", "ESP32-C5's own USB port", "ESP32-C5 scanners"):
            assert phrase not in text, (page.name, phrase)


def test_the_node_firmware_notices_give_the_license_of_quartermaster():
    gpl = read(ROOT / "LICENSE")
    assert "GNU GENERAL PUBLIC LICENSE" in gpl and "Version 3, 29 June 2007" in gpl
    assert json.loads(read(ROOT / "app-builder.json"))["store"]["license"] == "GPL-3.0-only"
    for path in NOTICES:
        notices = words(path)
        assert "under the MIT License, like the rest" not in notices, path.name
        assert "The Quartermaster Node sources themselves are under the GNU General Public License version 3 only, " \
            "like the rest of Quartermaster." in notices, path.name


def test_the_node_firmware_notices_carry_the_mit_notice_of_the_dual_band_wardriver():
    assert "written from the Dual Band Wardriver's MIT-licensed sources" in words(ROOT / "firmware" / "README.md")
    for path in NOTICES:
        notices = words(path)
        assert "Copyright (c) 2025 Just Call Me Koko. MIT License." in notices, path.name
        assert "The MIT License of FreeRTOS and of the ESP32 Dual Band Wardriver:" in notices, path.name


def test_the_store_description_names_every_node_chip_and_the_node_limit():
    text = json.loads(read(ROOT / "app-builder.json"))["store"]["description"]
    assert "ESP32-C5, C3, C6 and S3" in text and "up to %d" % config.MAX_TOTAL in text
    assert "Add ESP32-C5 boards" not in text
    for feature in ("relay", "Dual Band Wardriver", "Piglet", "Biscuit"):
        assert feature in text, feature


def test_the_readme_settings_table_lists_every_setting():
    readme = read(ROOT / "README.md")
    table = readme[readme.index("\n## Settings\n"):readme.index("\n## Logs\n")]
    rows = [line.split("|")[2].strip() for line in table.splitlines() if line.startswith("|") and line.count("|") > 3]
    for _, items in config.SECTIONS:
        for _, label, _, _ in items:
            assert any(row == label or row.startswith(label + " (") for row in rows), label
    for _, label, _, _ in config.NODE_SETTINGS:
        assert label not in rows, label


def test_the_readme_links_every_page_of_the_user_guide():
    readme = read(ROOT / "README.md")
    links = readme[readme.index("\n## User guide\n"):readme.index("\n## Install\n")]
    for page in sorted(GUIDE.glob("*.md")):
        assert page.name == "README.md" or "](docs/guide/%s)" % page.name in links, page.name


def test_the_docs_say_the_radio_helper_sends_only_the_messages_of_the_node_modes():
    readme, deep = read(ROOT / "README.md"), read(GUIDE / "deep-scan.md")
    assert "cannot change the country or send frames" not in readme
    assert "no way to change the country or to send frames" not in deep
    sends = ("The only frames it sends are the messages of [Biscuit node](%sbiscuit.md) and [JCMK node](%sjcmk.md) "
             "mode to the Biscuit or the Dual Band Wardriver, on 2.4 GHz channel 6, while one of those modes runs.")
    assert sends % ("docs/guide/", "docs/guide/") in readme
    assert sends % ("", "") in deep
