"""Run the experimental bounded protocol core without a UART or physical device."""

from pathlib import Path
import shutil
import subprocess

import pytest


def test_poll_protocol_and_c_abi_under_sanitizers(tmp_path):
    compiler = shutil.which("g++") or shutil.which("clang++")
    if not compiler:
        pytest.skip("A native C++ compiler is required for the experimental transport checks")
    root = Path(__file__).resolve().parents[1]
    source = root / "firmware/quartermaster-node/main"
    fixture = root / "tests/fixtures/scout_poll/test_transport.cpp"
    binary = tmp_path / "scout-poll-test"
    subprocess.run([compiler, "-std=c++11", "-Wall", "-Wextra", "-Werror", "-Wpedantic",
                    "-fno-exceptions", "-fno-rtti", "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                    "-I", str(source), str(source / "poll_transport.cpp"), str(source / "scout_poll.cpp"),
                    str(fixture), "-o", str(binary)], check=True, capture_output=True, text=True)
    subprocess.run([str(binary)], check=True, capture_output=True, text=True, timeout=30)
