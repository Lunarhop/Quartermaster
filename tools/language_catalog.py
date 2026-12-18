#!/usr/bin/env python3
"""Extract explicit interface messages and check separately shipped JSON packs."""

import argparse
import ast
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from quartermaster.system import language


def sources():
    messages, plurals = set(), {}
    for path in sorted((ROOT / "quartermaster").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", "")
            if name == "ui_message" and node.args and isinstance(node.args[0], ast.Constant):
                messages.add(node.args[0].value)
            if name == "count_message" and len(node.args) >= 3:
                one, many = node.args[1:3]
                if isinstance(one, ast.Constant) and isinstance(many, ast.Constant):
                    plurals[one.value] = {"one": one.value, "other": many.value}
            if getattr(node.func, "attr", name) == "plural" and len(node.args) == 2:
                noun = node.args[1]
                if isinstance(noun, ast.Call) and getattr(noun.func, "id", "") == "ui_message":
                    noun = noun.args[0]
                if isinstance(noun, ast.Constant) and isinstance(noun.value, str):
                    one = "%d " + noun.value
                    plurals[one] = {"one": one, "other": one + "s"}
    return {key: key for key in sorted(messages)}, dict(sorted(plurals.items()))


def extract():
    messages, plurals = sources()
    data = {"schema": 1, "language": "en", "native_name": "English", "review_status": "source",
            "messages": messages, "plurals": plurals}
    language.PACKS.mkdir(parents=True, exist_ok=True)
    (language.PACKS / "en.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return data


def check():
    messages, plurals = sources()
    failed = []
    for code in language.CODES:
        try:
            data = language.read_pack(code)
            missing = set(messages) - set(data["messages"])
            extra = set(data["messages"]) - set(messages)
            missing_plural = set(plurals) - set(data.get("plurals", {}))
            if missing or extra or missing_plural:
                failed.append("%s: %d missing, %d obsolete, %d missing plurals" %
                              (code, len(missing), len(extra), len(missing_plural)))
            print("%s: %d messages; %d plural groups; %s" %
                  (code, len(data["messages"]), len(data.get("plurals", {})), data.get("review_status", "draft")))
        except language.PackError as exc:
            failed.append("%s: %s" % (code, exc))
    if failed:
        raise SystemExit("\n".join(failed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extract", action="store_true")
    args = parser.parse_args()
    if args.extract:
        data = extract()
        print("Extracted %d messages and %d plural groups" % (len(data["messages"]), len(data["plurals"])))
    else:
        check()
