"""The GPIO recipe normalizes SDK metadata without replacing or erasing an SDK owner's file."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


RECIPE = Path(__file__).resolve().parents[1] / 'firmware/quartermaster-node/build-scout-gpio-flow.sh'


def recipe(tmp_path, *, version='ESP-IDF v5.5.5', existing=None, mode='ok', cmake='4.0.3'):
    if os.name != 'posix' or shutil.which('sh') is None:
        pytest.skip('POSIX shell required')
    root, sdk = tmp_path / 'project', tmp_path / 'sdk'
    folder = root / 'firmware/quartermaster-node'
    folder.mkdir(parents=True)
    (root / 'tools').mkdir()
    sdk.mkdir()
    (sdk / 'components').mkdir()
    if existing is not None:
        (sdk / 'version.txt').write_bytes(existing)
    script = folder / RECIPE.name
    shutil.copyfile(RECIPE, script)
    # The compiler is substituted; each invocation records what the real IDF version.txt reader sees.
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    fake = bin_dir / 'idf.py'
    fake.write_text('#!' + sys.executable + '\n' + '''
import hashlib, json, os, pathlib, sys
sdk = pathlib.Path(os.environ['IDF_PATH'])
if sys.argv[1:] == ['--version']:
    print(os.environ['TEST_IDF_VERSION'])
    raise SystemExit(0)
with pathlib.Path(os.environ['TEST_CALLS']).open('a') as log:
    component = sdk/'components/__pio_env'
    assert os.environ['IDF_COMPONENT_MANAGER'] == '0'
    assert hashlib.sha256((component/'CMakeLists.txt').read_bytes()).hexdigest() == 'ee3278f8d2ad14e9e3114a733fb8dfa5e817e4a24a534f2a3edd6d5a0624671b'
    assert all((component/name).read_bytes() == b'' for name in ['__dummy.c','__dummy.cpp','__dummy.S'])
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
    if mode == 'compat_modify':
        (component/'CMakeLists.txt').write_text('foreign change\\n')
    if mode == 'compat_replace':
        component.unlink()
        component.mkdir()
        (component/'foreign.txt').write_text('keep me\\n')
''')
    fake.chmod(0o755)
    fake_cmake = bin_dir / 'cmake'
    fake_cmake.write_text('#!/bin/sh\nprintf "%s\\n" "cmake version ' + cmake + '"\n')
    fake_cmake.chmod(0o755)
    (bin_dir / 'python').symlink_to(sys.executable)
    (root / 'tools/check_scout_gpio_build.py').write_text('print("compiled isolation check called")\n')
    calls = tmp_path / 'calls.jsonl'
    env = dict(os.environ, IDF_PATH=str(sdk), TEST_IDF_VERSION=version, TEST_MODE=mode, TEST_CALLS=str(calls),
               PATH=str(bin_dir) + os.pathsep + os.environ['PATH'])
    return script, sdk, calls, env


def test_gpio_recipe_rejects_another_cmake_before_changing_sdk(tmp_path):
    script, sdk, calls, env = recipe(tmp_path, cmake='3.30.2')
    result = subprocess.run(['sh', str(script)], env=env, capture_output=True, text=True)
    assert result.returncode and 'CMake 4.0.3' in result.stderr
    assert not calls.exists() and not (sdk / 'version.txt').exists()
    assert not list(sdk.glob('.quartermaster-scout-version.*'))



@pytest.mark.parametrize('destination', ['component', 'version'])
def test_concurrent_directory_creator_is_not_used_as_a_link_container(tmp_path, destination):
    script, sdk, calls, env = recipe(tmp_path)
    path = sdk / ('components/__pio_env' if destination == 'component' else 'version.txt')
    real_ln = shutil.which('ln')
    fake_ln = tmp_path / 'bin/ln'
    fake_ln.write_text('#!' + sys.executable + '\n' + """
import os, pathlib, sys
target = pathlib.Path(sys.argv[-1])
if str(target) == os.environ['TEST_RACE_PATH']:
    target.mkdir()
    (target/'foreign.txt').write_bytes(b'keep me')
os.execv(os.environ['TEST_REAL_LN'], [os.environ['TEST_REAL_LN'], *sys.argv[1:]])
""")
    fake_ln.chmod(0o755)
    env.update(TEST_RACE_PATH=str(path), TEST_REAL_LN=real_ln)
    result = subprocess.run(['sh', str(script)], env=env, capture_output=True, text=True)
    assert result.returncode and not calls.exists()
    assert path.is_dir() and not path.is_symlink()
    assert {p.name: p.read_bytes() for p in path.iterdir()} == {'foreign.txt': b'keep me'}
    assert not list(sdk.glob('.quartermaster-scout-version.*'))


def existing_component(sdk):
    component = sdk / 'components/__pio_env'
    component.mkdir()
    (component / 'CMakeLists.txt').write_bytes(
        b'# Warning! Do not delete this auto-generated file.\r\n'
        b'file(GLOB component_sources *.c* *.S)\r\n'
        b'idf_component_register(SRCS ${component_sources})\r\n')
    for name in ['__dummy.c', '__dummy.cpp', '__dummy.S']:
        (component / name).write_bytes(b'')
    return component


@pytest.mark.parametrize('mode', ['ok', 'fail'])
def test_existing_exact_compatibility_component_is_preserved(tmp_path, mode):
    script, sdk, calls, env = recipe(tmp_path, mode=mode)
    component = existing_component(sdk)
    before = {p.name: (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns) for p in component.iterdir()}
    result = subprocess.run(['sh', str(script)], env=env, capture_output=True, text=True)
    assert result.returncode == (0 if mode == 'ok' else 7), result.stderr
    assert calls.exists() and component.is_dir() and not component.is_symlink()
    assert {p.name: (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns) for p in component.iterdir()} == before
    assert not list(sdk.glob('.quartermaster-scout-version.*'))


@pytest.mark.parametrize('change', ['content', 'extra', 'symlink'])
def test_foreign_compatibility_component_is_refused_without_writes(tmp_path, change):
    script, sdk, calls, env = recipe(tmp_path)
    component = existing_component(sdk)
    if change == 'content':
        (component / 'CMakeLists.txt').write_bytes(b'foreign')
    elif change == 'extra':
        (component / 'foreign.txt').write_bytes(b'keep')
    else:
        component.rename(sdk / 'foreign-component')
        component.symlink_to(sdk / 'foreign-component')
    before = {p.name: p.read_bytes() for p in component.iterdir()}
    result = subprocess.run(['sh', str(script)], env=env, capture_output=True, text=True)
    assert result.returncode and 'leaving it untouched' in result.stderr and not calls.exists()
    assert {p.name: p.read_bytes() for p in component.iterdir()} == before
    assert component.is_symlink() is (change == 'symlink')
    assert not list(sdk.glob('.quartermaster-scout-version.*'))


@pytest.mark.parametrize('mode', ['compat_modify', 'compat_replace'])
def test_changed_temporary_component_is_preserved_and_fails_cleanup(tmp_path, mode):
    script, sdk, calls, env = recipe(tmp_path, mode=mode)
    result = subprocess.run(['sh', str(script)], env=env, capture_output=True, text=True)
    assert result.returncode and 'component changed' in result.stderr
    component = sdk / 'components/__pio_env'
    if mode == 'compat_modify':
        assert (component / 'CMakeLists.txt').read_bytes() == b'foreign change\n'
    else:
        assert (component / 'foreign.txt').read_bytes() == b'keep me\n'
    assert not (sdk / 'version.txt').exists()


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
    assert not (sdk / 'components/__pio_env').exists()
    assert not list(sdk.glob('.quartermaster-scout-version.*'))

@pytest.mark.parametrize('install_fails', [False, True])
def test_gpio_ci_uses_the_reviewed_cmake_before_the_build(tmp_path, install_fails):
    if os.name != 'posix' or shutil.which('sh') is None:
        pytest.skip('POSIX shell required')
    import textwrap
    workflow = (RECIPE.parents[2] / '.github/workflows/firmware.yml').read_text()
    job = workflow.split('  scout-gpio:\n', 1)[1].split('\n  scout:\n', 1)[0]
    command = textwrap.dedent(job.split('          command: |\n', 1)[1].split('\n      - name:', 1)[0])
    old_bin, reviewed_bin = tmp_path / 'bin', tmp_path / 'reviewed'
    old_bin.mkdir()
    reviewed_bin.mkdir()
    calls, built = tmp_path / 'calls.jsonl', tmp_path / 'built'
    fake_python = old_bin / 'python'
    fake_python.write_text('#!' + sys.executable + '\n' + """
import json, os, pathlib, sys
with pathlib.Path(os.environ['TEST_CALLS']).open('a') as log:
    log.write(json.dumps(sys.argv[1:]) + '\\n')
if sys.argv[1:3] == ['-m', 'pip']:
    raise SystemExit(int(os.environ['TEST_INSTALL_FAIL']))
if sys.argv[1:] == ['-c', 'import cmake; print(cmake.CMAKE_BIN_DIR)']:
    print(os.environ['TEST_CMAKE_BIN'])
else:
    raise SystemExit(98)
""")
    fake_python.chmod(0o755)
    for path, version in [(old_bin, '3.30.2'), (reviewed_bin, '4.0.3')]:
        executable = path / 'cmake'
        executable.write_text('#!/bin/sh\nprintf "%s\\n" "cmake version ' + version + '"\n')
        executable.chmod(0o755)
    (tmp_path / 'build-scout-gpio-flow.sh').write_text(
        '#!/bin/sh\nset -eu\n[ "$(cmake --version)" = "cmake version 4.0.3" ]\n'
        'printf "%s\\n" built > "$TEST_BUILT"\n')
    env = dict(os.environ, PATH=str(old_bin) + os.pathsep + os.environ['PATH'],
               TEST_CALLS=str(calls), TEST_CMAKE_BIN=str(reviewed_bin), TEST_BUILT=str(built),
               TEST_INSTALL_FAIL='7' if install_fails else '0')
    # The pinned Espressif action inserts command inside a single-quoted shell argument.
    wrapped = "sh -c '" + command + "'"
    result = subprocess.run(['sh', '-c', wrapped], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == (7 if install_fails else 0), result.stderr
    observed = [json.loads(line) for line in calls.read_text().splitlines()]
    assert observed[0] == ['-m', 'pip', 'install', '--disable-pip-version-check', '--no-deps',
                           '--only-binary=:all:', 'cmake==4.0.3']
    assert built.exists() is not install_fails
    if not install_fails:
        assert 'cmake version 4.0.3' in result.stdout
        assert 'cmake version 3.30.2' not in result.stdout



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
