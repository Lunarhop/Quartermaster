"""Run the opt-in v2 bounded codec/core with native memory sanitizers."""

from pathlib import Path
import shutil
import subprocess

import pytest


def test_experimental_v2_core_rejects_malformed_frames_without_memory_errors(tmp_path):
    compiler = shutil.which("g++") or shutil.which("clang++")
    if not compiler:
        pytest.skip("A native C++ compiler is required")
    root = Path(__file__).resolve().parents[1]
    core = root / "firmware/quartermaster-node/main/scout_flow"
    fixture = root / "tests/fixtures/scout_flow/test_core.cpp"
    binary = tmp_path / "scout-flow-core"
    sources = [core / name for name in ("compact.cpp", "wire.cpp", "engine.cpp", "scout_poll_v2.cpp")]
    subprocess.run([compiler, "-std=c++11", "-Wall", "-Wextra", "-Werror", "-Wpedantic",
                    "-fno-exceptions", "-fno-rtti", "-fsanitize=address,undefined", "-I", str(core),
                    str(fixture), *map(str, sources), "-o", str(binary)],
                   check=True, capture_output=True, text=True)
    result = subprocess.run([str(binary)], check=True, capture_output=True, text=True, timeout=30)
    assert "30000 malformed cases" in result.stdout
