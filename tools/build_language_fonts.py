#!/usr/bin/env python3
"""Build the small, reproducible multilingual UI font from pinned Noto sources.

Requires fonttools (build time only). Source URLs and SHA256 values are in
quartermaster/assets/fonts/language-font-sources.json. Original files belong in
the supplied --sources directory; this script does not access the network.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import tempfile

from fontTools import __version__ as fonttools_version
from fontTools import subset
from fontTools.merge import Merger
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

ROOT = Path(__file__).resolve().parent.parent
FONT_DIR = ROOT / "quartermaster" / "assets" / "fonts"
NATIVE_NAMES = "简体中文繁體中文（台灣）（香港）臺العربيةفارسیहिन्दीবাংলা"
# A small stable witness for the three locl forms, retained even if UI wording changes.
REGIONAL_PROBES = "骨直令"
SCRIPT_RANGES = {
    "NotoSans": ((0x20, 0x24F), (0x300, 0x36F), (0x2000, 0x206F), (0x20A0, 0x20CF),
                 (0x2100, 0x22FF), (0x2500, 0x25FF)),
    "NotoSansArabic": ((0x600, 0x6FF), (0x750, 0x77F), (0x870, 0x8FF),
                       (0xFB50, 0xFDFF), (0xFE70, 0xFEFF)),
    "NotoSansDevanagari": ((0x900, 0x97F), (0x1CD0, 0x1CFF), (0xA8E0, 0xA8FF)),
    "NotoSansBengali": ((0x980, 0x9FF),),
}


def ranges(points):
    result = []
    for point in sorted(points):
        if result and result[-1][1] + 1 == point:
            result[-1][1] = point
        else:
            result.append([point, point])
    return result


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def cjk(point):
    return (0x2E80 <= point <= 0x9FFF or 0xF900 <= point <= 0xFAFF
            or 0xFE30 <= point <= 0xFE4F or 0xFF00 <= point <= 0xFFEF
            or 0x20000 <= point <= 0x323AF)


def subset_font(font, points):
    options = subset.Options()
    options.layout_features = ["*"]
    options.layout_scripts = ["*"]
    options.name_IDs = ["*"]
    options.name_legacy = True
    options.name_languages = ["*"]
    options.recalc_timestamp = False
    cutter = subset.Subsetter(options=options)
    cutter.populate(unicodes=points)
    cutter.subset(font)
    # The renderer is horizontal. These unrelated tables have no merge rule.
    for tag in ("BASE", "STAT", "DSIG", "vhea", "vmtx", "VORG", "MATH"):
        if tag in font:
            del font[tag]
    return font


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--catalogs", type=Path, default=ROOT / "quartermaster" / "assets" / "languages")
    parser.add_argument("--output", type=Path, default=FONT_DIR)
    args = parser.parse_args()
    manifest = json.loads((FONT_DIR / "language-font-sources.json").read_text(encoding="utf-8"))
    for filename, source in manifest.items():
        data = (args.sources / filename).read_bytes()
        if sha256(data).hexdigest() != source["sha256"]:
            raise SystemExit("Source SHA256 mismatch: " + filename)
    text = NATIVE_NAMES + REGIONAL_PROBES
    catalogs = sorted(args.catalogs.glob("*.json"))
    if not catalogs:
        raise SystemExit("No language catalogs found")
    for path in catalogs:
        text += "".join(strings(json.loads(path.read_text(encoding="utf-8"))))
    han = {ord(char) for char in text if cjk(ord(char))}
    required = {ord(char) for char in text if char.isprintable()}
    args.output.mkdir(parents=True, exist_ok=True)
    result = {"fonttools": fonttools_version, "cjk_codepoints": sorted(han), "fonts": {}}
    with tempfile.TemporaryDirectory() as directory:
        temporary = Path(directory)
        for weight, value in (("Regular", 400), ("Bold", 700)):
            inputs, copyrights, covered, timestamps = [], set(), set(), []
            for family, spans in SCRIPT_RANGES.items():
                face = TTFont(args.sources / (family + "-" + weight + ".ttf"), recalcTimestamp=False)
                timestamps.append((face["head"].created, face["head"].modified))
                copyrights.update(row.toUnicode() for row in face["name"].names if row.nameID == 0)
                points = (set(face.getBestCmap()) if family == "NotoSans" else
                          {cp for low, high in spans for cp in range(low, high + 1)})
                subset_font(face, points)
                covered.update(face.getBestCmap())
                dest = temporary / (family + ".ttf")
                face.save(dest)
                inputs.append(str(dest))
            face = TTFont(args.sources / "NotoSansCJKsc-VF.ttf", recalcTimestamp=False)
            timestamps.append((face["head"].created, face["head"].modified))
            copyrights.update(row.toUnicode() for row in face["name"].names if row.nameID == 0)
            extra = required.difference(covered).intersection(face.getBestCmap())
            selected = han | extra
            missing = han.difference(face.getBestCmap())
            if missing:
                raise SystemExit("CJK source lacks catalog characters: " + repr(sorted(missing)))
            subset_font(face, selected)
            face = instantiateVariableFont(face, {"wght": value}, inplace=True)
            dest = temporary / "CJK.ttf"
            face.save(dest)
            inputs.append(str(dest))
            merged = Merger().merge(inputs)
            # Merger sets these to wall-clock time even with recalcTimestamp off.
            merged["head"].created = min(created for created, _ in timestamps)
            merged["head"].modified = max(modified for _, modified in timestamps)
            missing = required.difference(merged.getBestCmap())
            if missing:
                raise SystemExit("Fonts lack catalog characters: " + repr(sorted(missing)))
            # Stable horizontal UI metrics; outlines and shaping data are unchanged.
            merged["hhea"].ascent, merged["hhea"].descent, merged["hhea"].lineGap = 969, -241, 0
            merged["OS/2"].sTypoAscender, merged["OS/2"].sTypoDescender = 969, -241
            merged["OS/2"].sTypoLineGap = 0
            merged["OS/2"].usWeightClass = value
            family = "Quartermaster UI"
            names = {0: "\n".join(sorted(copyrights)), 1: family, 2: weight,
                     3: "QuartermasterUI-" + weight + "-1.0", 4: family + " " + weight,
                     6: "QuartermasterUI-" + weight, 16: family, 17: weight,
                     13: "This Font Software is licensed under the SIL Open Font License, Version 1.1.",
                     14: "https://openfontlicense.org/"}
            for row in merged["name"].names:
                if row.nameID in names:
                    row.string = names[row.nameID]
            for name_id, name in names.items():
                merged["name"].setName(name, name_id, 3, 1, 0x409)
            merged.recalcTimestamp = False
            path = args.output / ("QuartermasterUI-" + weight + ".ttf")
            merged.save(path)
            result["fonts"][path.name] = {
                "sha256": sha256(path.read_bytes()).hexdigest(), "bytes": path.stat().st_size,
                "coverage": ranges(merged.getBestCmap()),
            }
            print(path.name, path.stat().st_size, "bytes;", len(merged.getBestCmap()), "codepoints")
    (args.output / "language-fonts.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                                                     encoding="utf-8")


if __name__ == "__main__":
    main()
