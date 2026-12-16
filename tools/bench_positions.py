#!/usr/bin/env python3
"""Offline GPS placement benchmark. Measures lookup CPU work, not radio scan speed or networks collected."""

import json
from pathlib import Path
import random
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from quartermaster.logbook.positions import FixIndex  # noqa: E402


def benchmark(fixes, observations=2000, repeats=7):
    rnd = random.Random(53)
    history = [(1700000000 + n / 10.0, {"sample": n}) for n in range(fixes)]
    wanted = [history[0][0] + rnd.random() * fixes / 10.0 for _ in range(observations)]

    def reference():
        return [min(((abs(epoch - when), fix) for epoch, fix in history), key=lambda item: item[0])
                for when in wanted]

    def indexed():
        lookup = FixIndex(history)
        return [lookup.nearest(when) for when in wanted]

    assert reference() == indexed()
    durations = {"reference": [], "indexed": []}
    for iteration in range(repeats):
        order = (("reference", reference), ("indexed", indexed))
        for name, method in order if iteration % 2 else reversed(order):
            began = time.process_time()
            method()
            durations[name].append(time.process_time() - began)
    old, new = (statistics.median(durations[name]) for name in ("reference", "indexed"))
    return {"fixes": fixes, "observations": observations, "identical": True,
            "reference_seconds": round(old, 6), "indexed_seconds": round(new, 6),
            "lookup_speedup": round(old / new, 2)}


if __name__ == "__main__":
    print(json.dumps({"scope": "Synthetic GPS lookup CPU time; index construction included; no radio measurements",
                      "results": [benchmark(fixes) for fixes in (25, 440)]}, indent=2))
