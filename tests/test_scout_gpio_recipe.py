"""The GPIO recipe normalizes SDK metadata without replacing or erasing an SDK owner's file."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


RECIPE = Path(__file__).resolve().parents[1] / 'firmware/quartermaster-node/build-scout-gpio-flow.sh'


def recipe(tmp_path, *, version='ESP-IDF v5.5.5', existing=None, mode='ok'):
    if os.name != 'posix' or shutil.which('sh') is None:
        pytest.skip('POSIX shell required')
    root, sdk = tmp_path / 'project', tmp_path / 'sdk'
    folder = root / 'firmware/quartermaster-node'
    folder.mkdir(parents=True)
    (root / 'tools').mkdir()
    sdk.mkdir()
    if existing is not None:
        (sdk / 'version.txt').write_bytes(existing)
    script = folder / RECIPE.name
    shutil.copyfile(RECIPE, script)
    # The compiler is substituted; each invocation records what the real IDF version.txt reader sees.
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    fake = bin_dir / 'idf.py'
    fake.write_text('#!' + sys.executable + '\n' + '''
import json, os, pathlib, sys
sdk = pathlib.Path(os.environ['IDF_PATH'])
if sys.argv[1:] == ['--version']:
    print(os.environ['TEST_IDF_VERSION'])
    raise SystemExit(0)
with pathlib.Path(os.environ['TEST_CALLS']).open('a') as log:
    log.write(json.dumps({'args':sys.argv[1:], 'version':(sdk/'version.txt').read_text()}) + '\\n')
if sys.argv[-1] == 'build':
    mode = os.environ['TEST_MODE']
    if mode == 'fail':
        raise SystemExit(7)
    if mode == 'modify':
        (sdk/'version.txt').write_text('foreign change\\n')
    if mode == 'replace':
        (sdk/'version.txt').unlink()
        (sdk/'version.txt').write_text('foreign replacement\\n')
    if mode == 'symlink':
        (sdk/'version.txt').unlink()
        (sdk/'foreign.txt').write_text('keep me\\n')
        (sdk/'version.txt').symlink_to(sdk/'foreign.txt')
''')
    fake.chmod(0o755)
    (bin_dir / 'python').symlink_to(sys.executable)
    (root / 'tools/check_scout_gpio_build.py').write_text('print("compiled isolation check called")\n')
    calls = tmp_path / 'calls.jsonl'
    env = dict(os.environ, IDF_PATH=str(sdk), TEST_IDF_VERSION=version, TEST_MODE=mode, TEST_CALLS=str(calls),
               PATH=str(bin_dir) + os.pathsep + os.environ['PATH'])
    return script, sdk, calls, env


@pytest.mark.parametrize('existing', [None, b'5.5.5\n', b'5.5.5\r\n'])
@pytest.mark.parametrize('mode', ['ok', 'fail'])
def test_gpio_recipe_uses_numeric_sdk_metadata_and_cleans_up(tmp_path, existing, mode):
    script, sdk, calls, env = recipe(tmp_path, existing=existing, mode=mode)
    before = (sdk / 'version.txt').stat() if existing is not None else None
    result = subprocess.run(['sh', str(script)], env=env, capture_output=True, text=True)
    assert result.returncode == (0 if mode == 'ok' else 7), result.stderr
    observed = [json.loads(line) for line in calls.read_text().splitlines()]
    assert len(observed) == (3 if mode == 'ok' else 2)
    assert all(item['version'] == '5.5.5\n' for item in observed)
    if existing is None:
        assert not (sdk / 'version.txt').exists()
    else:
        assert (sdk / 'version.txt').read_bytes() == existing
        assert (sdk / 'version.txt').stat().st_ino == before.st_ino
        assert (sdk / 'version.txt').stat().st_mtime_ns == before.st_mtime_ns
    assert not list(sdk.glob('.quartermaster-scout-version.*'))


@pytest.mark.parametrize('version,existing', [('ESP-IDF v5.5.6', None), ('ESP-IDF v5.5.5-dirty', None),
                                             ('ESP-IDF v5.5.5', b'foreign\n'),
                                             ('ESP-IDF v5.5.5', b'v5.5.5\n')])
def test_wrong_sdk_or_existing_foreign_version_is_refused_without_changes(tmp_path, version, existing):
    script, sdk, calls, env = recipe(tmp_path, version=version, existing=existing)
    result = subprocess.run(['sh', str(script)], env=env, capture_output=True, text=True)
    assert result.returncode and not calls.exists()
    assert (sdk / 'version.txt').read_bytes() == existing if existing is not None else not (sdk / 'version.txt').exists()
    assert not list(sdk.glob('.quartermaster-scout-version.*'))


def test_existing_version_symlink_is_never_followed_for_a_write(tmp_path):
    script, sdk, calls, env = recipe(tmp_path)
    (sdk / 'foreign.txt').write_bytes(b'5.5.5\n')
    (sdk / 'version.txt').symlink_to(sdk / 'foreign.txt')
    result = subprocess.run(['sh', str(script)], env=env, capture_output=True, text=True)
    assert result.returncode and not calls.exists()
    assert (sdk / 'version.txt').is_symlink() and (sdk / 'foreign.txt').read_bytes() == b'5.5.5\n'


@pytest.mark.parametrize('mode', ['modify', 'replace', 'symlink'])
def test_cleanup_preserves_a_file_changed_or_replaced_during_build(tmp_path, mode):
    script, sdk, _, env = recipe(tmp_path, mode=mode)
    result = subprocess.run(['sh', str(script)], env=env, capture_output=True, text=True)
    assert result.returncode and 'leaving it untouched' in result.stderr
    path = sdk / 'version.txt'
    if mode == 'modify':
        assert path.read_bytes() == b'foreign change\n'
    elif mode == 'replace':
        assert path.read_bytes() == b'foreign replacement\n'
    else:
        assert path.is_symlink() and path.read_bytes() == b'keep me\n'
    assert not list(sdk.glob('.quartermaster-scout-version.*'))
