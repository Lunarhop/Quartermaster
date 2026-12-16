"""Keep the experimental numeric codec off libc's large formatting stack."""

from pathlib import Path
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "firmware/quartermaster-node/main/scout_flow"


def test_flow_numeric_formatter_matches_canonical_values_and_bounds(tmp_path):
    compiler = shutil.which("g++") or shutil.which("clang++")
    if not compiler:
        pytest.skip("A native C++ compiler is required")
    binary = tmp_path / "flow-numbers"
    subprocess.run([compiler, "-std=c++11", "-Wall", "-Wextra", "-Werror", "-Wpedantic",
                    "-fno-exceptions", "-fno-rtti", "-fsanitize=address,undefined", "-I", str(CORE),
                    str(ROOT / "tests/fixtures/scout_flow/test_numbers.cpp"), "-o", str(binary)],
                   check=True, capture_output=True, text=True)
    result = subprocess.run([str(binary)], check=True, capture_output=True, text=True, timeout=30)
    assert "matches libc and output boundaries" in result.stdout


def test_flow_codec_has_no_runtime_printf_dependency(tmp_path):
    compiler, symbols = shutil.which("g++"), shutil.which("nm")
    if not compiler or not symbols:
        pytest.skip("A native C++ compiler and symbol reader are required")
    binary = tmp_path / "compact.o"
    subprocess.run([compiler, "-std=c++11", "-Os", "-c", str(CORE / "compact.cpp"), "-o", str(binary)],
                   check=True, capture_output=True, text=True)
    result = subprocess.run([symbols, "-u", str(binary)], check=True, capture_output=True, text=True)
    assert re.search(r"(?:printf|format|to_chars)", result.stdout) is None, result.stdout
