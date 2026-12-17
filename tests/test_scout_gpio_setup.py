"""Offline filesystem tests for the opt-in persistent Scout setup.

All paths point into a temporary root. Linux tests exercise the real renameat2
implementation. The boot setup utility and its filesystem tests require Linux.
No test opens hardware, changes a real boot file, or invokes a reboot.
"""
from contextlib import redirect_stdout
import errno
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import scout_gpio_setup as setup

trial = setup.trial


@unittest.skipUnless(sys.platform == "linux", "Linux-only boot helper and filesystem semantics")
class PersistentScoutSetupTests(unittest.TestCase):
    def setUp(self):
        # Model a protected host tree independently of the test runner's umask.
        previous_umask = os.umask(0o022)
        self.addCleanup(os.umask, previous_umask)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.paths = setup.Paths(Path(self.temp.name) / "host")
        self.source = self.paths.at("/usr/share/APPLaunch/apps/quartermaster/tools/scout_gpio_trial")
        self.original = ("# User comment kept byte-for-byte\r\n" +
                         "\r\n".join(trial.CONFIG_PROFILE) + "\r\n").encode()
        self.put(self.paths.config, self.original)
        self.m5, self.fw = b"M5 fixture", b"firmware UART fixture"
        self.put(self.paths.boot / "overlays/cardputerzero-v5-overlay.dtbo", self.m5)
        self.put(self.paths.boot / "overlays/rpi-fw-uart.dtbo", self.fw)
        self.put(self.paths.at("/proc/device-tree/model"), trial.EXPECTED_MODEL + b"\0")
        self.put(self.paths.at("/proc/sys/kernel/osrelease"), trial.EXPECTED_KERNEL.encode() + b"\n")
        self.put(self.paths.at("/sys/class/leds/ext_usb_gpio_fun/brightness"), b"0\n")
        self.paths.at("/dev").mkdir()
        self.paths.at("/etc").mkdir()
        self.paths.at("/var/lib").mkdir(parents=True)
        self.overlay = b"\xd0\x0d\xfe\xed" + b"\0" * 36
        self.put(self.source / trial.OVERLAY_NAME, self.overlay)
        for target, name, value in ((trial, "EXPECTED_M5", setup.sha(self.m5)),
                                    (trial, "EXPECTED_FW_UART", setup.sha(self.fw)),
                                    (setup, "RESERVATION_SHA", setup.sha(self.overlay))):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.manifest = {"schema": 1, "baseline_config_profile_sha256": trial.EXPECTED_CONFIG,
                         "m5_overlay_sha256": trial.EXPECTED_M5,
                         "firmware_uart_overlay_sha256": trial.EXPECTED_FW_UART,
                         "reservation_overlay_sha256": setup.RESERVATION_SHA}
        self.put(self.source / "manifest.json", setup.encoded(self.manifest))

    @staticmethod
    def put(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if os.name != "nt":
            path.chmod(0o644)

    def enable(self):
        return setup.enable(self.paths, self.source)

    def receipt(self):
        return json.loads((self.paths.state / "receipt.json").read_text())

    def snapshot(self):
        return {str(path.relative_to(self.paths.root)): (path.read_bytes() if path.is_file() else None,
                                                        stat.S_IMODE(path.stat().st_mode))
                for path in self.paths.root.rglob("*")}

    def assert_restored(self):
        self.assertEqual(self.paths.config.read_bytes(), self.original)
        self.assertFalse(self.paths.marker.exists())
        self.assertFalse(self.paths.overlay.exists())

    def test_default_cli_check_does_not_create_state_or_modify_files(self):
        before = self.snapshot()
        output = io.StringIO()
        script = self.source.parent / "scout_gpio_setup.py"
        with patch.object(setup, "Paths", return_value=self.paths), \
                patch.object(trial, "require_root"), patch.object(setup, "__file__", str(script)), \
                redirect_stdout(output):
            self.assertEqual(setup.main([]), 0)
        self.assertEqual(json.loads(output.getvalue())["action"], "check")
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.paths.state.exists())
        self.assertFalse(self.paths.marker.parent.exists())

    def test_enable_then_disable_restores_exact_bytes_and_keeps_private_backup(self):
        before = self.snapshot()
        response = self.enable()
        self.assertEqual(self.paths.config.read_bytes(), self.original + trial.SUFFIX)
        self.assertEqual(self.paths.overlay.read_bytes(), self.overlay)
        self.assertEqual(json.loads(self.paths.marker.read_text()), setup.MARKER)
        receipt = self.receipt()
        backup = self.paths.state / ("config.original." + receipt["transaction"])
        self.assertEqual(backup.read_bytes(), self.original)
        self.assertEqual(receipt["state"], "enabled")
        self.assertTrue(response["reboot_required"])
        for key in ("reboot_performed", "serial_opened", "power_changed", "live_overlay_applied"):
            self.assertFalse(response[key])
        setup.disable(self.paths)
        self.assert_restored()
        self.assertEqual(backup.read_bytes(), self.original)
        self.assertEqual(self.receipt()["state"], "disabled")
        after = self.snapshot()
        for path, data in before.items():
            self.assertEqual(after[path], data, path)

    def test_enabled_check_and_repeated_enable_do_not_rewrite_setup(self):
        self.enable()
        before = self.snapshot()
        checked = setup.check(self.paths, self.source)
        self.assertTrue(checked["configured_for_next_boot"])
        self.assertEqual(self.enable()["action"], "already-enabled")
        self.assertEqual(self.snapshot(), before)

    def test_reenable_after_disable_keeps_both_backups_and_archives_receipt(self):
        self.enable()
        first = self.receipt()["transaction"]
        setup.disable(self.paths)
        self.enable()
        second = self.receipt()["transaction"]
        self.assertNotEqual(first, second)
        self.assertEqual((self.paths.state / ("config.original." + first)).read_bytes(), self.original)
        self.assertEqual((self.paths.state / ("config.original." + second)).read_bytes(), self.original)
        self.assertEqual(json.loads((self.paths.state / ("receipt." + first + ".json")).read_text())["state"], "disabled")

    def test_disable_without_setup_is_read_only(self):
        before = self.snapshot()
        self.assertEqual(setup.disable(self.paths)["action"], "already-disabled")
        self.assertEqual(self.snapshot(), before)

    def test_lock_only_check_validates_content_and_permissions_without_writes(self):
        with setup.locked(self.paths):
            pass
        lock = self.paths.state / "lock"
        original = lock.read_bytes()
        self.assertFalse(setup.check(self.paths, self.source)["configured_for_next_boot"])
        for data, mode in ((b"unrelated lock", 0o600), (original, 0o644)):
            with self.subTest(data=data, mode=mode):
                lock.write_bytes(data)
                lock.chmod(mode)
                before = self.snapshot()
                for operation in (lambda: setup.check(self.paths, self.source),
                                  lambda: setup.disable(self.paths)):
                    with self.assertRaises(setup.SetupError):
                        operation()
                    self.assertEqual(self.snapshot(), before)
        lock.write_bytes(original)
        lock.chmod(0o600)

    def test_lock_only_check_refuses_symlink_without_following(self):
        with setup.locked(self.paths):
            pass
        lock = self.paths.state / "lock"
        foreign = self.paths.at("/etc/unrelated.lock")
        lock.rename(foreign)
        lock.symlink_to(foreign)
        before = self.snapshot()
        with self.assertRaisesRegex(setup.SetupError, "Symbolic-link"):
            setup.check(self.paths, self.source)
        self.assertEqual(self.snapshot(), before)

    def test_modified_hardware_profile_is_rejected_without_changes(self):
        targets = [(self.paths.at("/proc/device-tree/model"), b"Raspberry Pi Zero 2 W\0"),
                   (self.paths.at("/proc/sys/kernel/osrelease"), b"unreviewed-kernel"),
                   (self.paths.boot / "overlays/cardputerzero-v5-overlay.dtbo", b"different"),
                   (self.paths.boot / "overlays/rpi-fw-uart.dtbo", b"different"),
                   (self.source / trial.OVERLAY_NAME, b"different"),
                   (self.paths.config, self.original + b"force_turbo=1\n")]
        for target, changed in targets:
            with self.subTest(path=target.name):
                old = target.read_bytes()
                target.write_bytes(changed)
                before = self.snapshot()
                with self.assertRaises(setup.SetupError):
                    self.enable()
                self.assertEqual(self.snapshot(), before)
                target.write_bytes(old)

    def test_manifest_cannot_redefine_reservation_overlay(self):
        self.manifest["reservation_overlay_sha256"] = "a" * 64
        (self.source / "manifest.json").write_bytes(setup.encoded(self.manifest))
        before = self.snapshot()
        with self.assertRaisesRegex(setup.SetupError, "outside the reviewed profile"):
            self.enable()
        self.assertEqual(self.snapshot(), before)

    def test_enabled_check_revalidates_vendor_overlays(self):
        self.enable()
        (self.paths.boot / "overlays/rpi-fw-uart.dtbo").write_bytes(b"changed")
        before = self.snapshot()
        with self.assertRaisesRegex(setup.SetupError, "Installed overlay differs"):
            setup.check(self.paths, self.source)
        self.assertEqual(self.snapshot(), before)

    def test_existing_trial_or_unowned_scout_files_are_preserved(self):
        targets = (self.paths.boot / "autoboot.txt", self.paths.boot / "tryboot.txt",
                   self.paths.overlay, self.paths.marker, self.paths.at("/dev/ttyRFU0"))
        for target in targets:
            with self.subTest(path=target.name):
                self.put(target, b"owned by someone else")
                before = self.snapshot()
                with self.assertRaises(setup.SetupError):
                    self.enable()
                self.assertEqual(self.snapshot(), before)
                target.unlink()

    def test_active_normal_app_private_test_and_recorders_block_changes(self):
        process = self.paths.at("/proc/999999/cmdline")
        commands = (b"python3\0-m\0quartermaster\0", b"python3\0/tmp/launch_flow_preview.py\0",
                    b"/usr/sbin/tcpdump\0", b"/usr/bin/dump1090-fa\0")
        for command in commands:
            with self.subTest(command=command):
                self.put(process, command)
                before = self.snapshot()
                with self.assertRaisesRegex(setup.SetupError, "active"):
                    self.enable()
                self.assertEqual(self.snapshot(), before)

    def test_gpio_port_owner_blocks_disable_without_opening_serial(self):
        self.enable()
        port = self.paths.at("/dev/ttyRFU0")
        descriptor = self.paths.at("/proc/999999/fd/7")
        self.put(port, b"")
        self.put(descriptor, b"")
        self.put(self.paths.at("/proc/999999/cmdline"), b"python3\0idle-status.py\0")
        real_stat = Path.stat

        def pretend_serial(path, *args, **kwargs):
            if path in (port, descriptor):
                return SimpleNamespace(st_mode=stat.S_IFCHR | 0o660, st_rdev=42)
            return real_stat(path, *args, **kwargs)

        with patch.object(Path, "stat", pretend_serial):
            with self.assertRaisesRegex(setup.SetupError, "serial port is in use"):
                setup.disable(self.paths)
        self.assertEqual(self.receipt()["state"], "enabled")
        self.assertTrue(self.paths.marker.exists())

    def test_marker_publish_failure_rolls_back_config_and_overlay(self):
        original_publish = setup.publish

        def fail_marker(paths, path, data, mode, created=lambda: None):
            if path == self.paths.marker:
                raise OSError("simulated marker write failure")
            return original_publish(paths, path, data, mode, created)

        with patch.object(setup, "publish", side_effect=fail_marker), self.assertRaises(OSError):
            self.enable()
        self.assert_restored()
        self.assertEqual(self.receipt()["state"], "rolled-back")

    def test_directory_sync_failure_after_overlay_publication_rolls_back(self):
        original_sync = trial.sync_directory
        failed = False

        def fail_once(path):
            nonlocal failed
            if path == self.paths.overlay.parent and not failed:
                failed = True
                raise OSError("simulated directory sync failure")
            return original_sync(path)

        with patch.object(trial, "sync_directory", side_effect=fail_once), self.assertRaises(OSError):
            self.enable()
        self.assert_restored()
        self.assertEqual(self.receipt()["state"], "rolled-back")

    def test_unavailable_atomic_exchange_leaves_original_config(self):
        with patch.object(setup, "exchange_names", side_effect=OSError(errno.EINVAL, "unsupported")), \
                self.assertRaises(OSError):
            self.enable()
        self.assert_restored()
        # The first durable intent remains usable even if receipt exchange also
        # failed. A subsequent supported --disable can finish cleanup.
        setup.disable(self.paths)
        self.assertEqual(self.receipt()["state"], "disabled")

    def test_failed_initial_receipt_write_keeps_boot_intact_and_can_retry(self):
        original_publish = setup.publish

        def fail_receipt(paths, path, data, mode, created=lambda: None):
            if path == self.paths.state / "receipt.json":
                raise OSError("simulated receipt write failure")
            return original_publish(paths, path, data, mode, created)

        with patch.object(setup, "publish", side_effect=fail_receipt), self.assertRaises(OSError):
            self.enable()
        self.assert_restored()
        self.assertEqual({path.name for path in self.paths.state.iterdir()}, {"lock"})
        self.enable()
        self.assertEqual(self.receipt()["state"], "enabled")

    def test_config_edit_before_exchange_is_preserved_for_review(self):
        original_replace = setup.replace_exact
        edited = self.original + b"# concurrent editor\n"

        def race(paths, path, expected, desired, mode, committed=lambda: None):
            if path == self.paths.config:
                path.write_bytes(edited)
            return original_replace(paths, path, expected, desired, mode, committed)

        with patch.object(setup, "replace_exact", side_effect=race), \
                self.assertRaisesRegex(setup.SetupError, "retained for review"):
            self.enable()
        self.assertEqual(self.paths.config.read_bytes(), edited)
        self.assertFalse(self.paths.marker.exists())
        self.assertTrue(self.paths.overlay.exists())
        self.assertEqual(self.receipt()["state"], "recovery-required")

    def test_edit_in_exchange_window_is_restored_without_discarding_editor_bytes(self):
        original_exchange = setup.exchange_names
        edited = self.original + b"# landed between validation and rename\n"
        raced = False

        def race(first, second):
            nonlocal raced
            if second == self.paths.config and not raced:
                raced = True
                second.write_bytes(edited)
            return original_exchange(first, second)

        with patch.object(setup, "exchange_names", side_effect=race), self.assertRaises(setup.SetupError):
            self.enable()
        self.assertEqual(self.paths.config.read_bytes(), edited)
        self.assertFalse(self.paths.marker.exists())
        self.assertEqual(self.receipt()["state"], "recovery-required")

    def test_disable_refuses_all_changes_if_any_owned_target_was_edited(self):
        self.enable()
        for target in (self.paths.config, self.paths.overlay, self.paths.marker):
            with self.subTest(target=target.name):
                saved = target.read_bytes()
                target.write_bytes(saved + b"edited")
                before = self.snapshot()
                with self.assertRaises(setup.SetupError):
                    setup.disable(self.paths)
                self.assertEqual(self.snapshot(), before)
                target.write_bytes(saved)

    def test_disable_interrupted_after_marker_removal_can_resume(self):
        self.enable()
        original_replace = setup.replace_exact

        def fail_config(paths, path, expected, desired, mode, committed=lambda: None):
            if path == self.paths.config:
                raise OSError("simulated interruption")
            return original_replace(paths, path, expected, desired, mode, committed)

        with patch.object(setup, "replace_exact", side_effect=fail_config), self.assertRaises(OSError):
            setup.disable(self.paths)
        self.assertFalse(self.paths.marker.exists())
        self.assertTrue(self.paths.overlay.exists())
        self.assertEqual(self.receipt()["state"], "disabling")
        setup.disable(self.paths)
        self.assert_restored()

    def test_backup_change_blocks_restoration(self):
        self.enable()
        backup = self.paths.state / ("config.original." + self.receipt()["transaction"])
        backup.write_bytes(self.original + b"# edited backup\n")
        before = self.snapshot()
        with self.assertRaisesRegex(setup.SetupError, "backup or receipt"):
            setup.disable(self.paths)
        self.assertEqual(self.snapshot(), before)

    def test_malformed_receipt_fields_fail_closed(self):
        self.enable()
        path = self.paths.state / "receipt.json"
        saved = path.read_bytes()
        for key, value in (("transaction", "../config.txt"), ("state", []), ("schema", True),
                           ("config_mode", 0o666), ("overlay_sha256", "a" * 64), ("unexpected", 1)):
            with self.subTest(key=key):
                changed = json.loads(saved)
                changed[key] = value
                path.write_bytes(setup.encoded(changed))
                before = self.snapshot()
                with self.assertRaises(setup.SetupError):
                    setup.disable(self.paths)
                self.assertEqual(self.snapshot(), before)
        path.write_bytes(saved)

    def test_duplicate_receipt_key_fails_closed(self):
        self.enable()
        path = self.paths.state / "receipt.json"
        raw = path.read_bytes().replace(b'"schema": 1,', b'"schema": 1, "schema": 1,')
        path.write_bytes(raw)
        before = self.snapshot()
        with self.assertRaisesRegex(setup.SetupError, "Duplicate JSON key"):
            setup.disable(self.paths)
        self.assertEqual(self.snapshot(), before)

    def test_no_replace_publication_preserves_racing_foreign_file(self):
        path = self.paths.boot / "foreign.txt"
        real_rename = trial.rename_without_replace

        def race(source, target):
            target.write_bytes(b"foreign bytes")
            return real_rename(source, target)

        with patch.object(trial, "rename_without_replace", side_effect=race), self.assertRaises(OSError):
            setup.publish(self.paths, path, b"new bytes", 0o644)
        self.assertEqual(path.read_bytes(), b"foreign bytes")

    def test_exclusive_temporary_collision_never_deletes_existing_file(self):
        value = SimpleNamespace(hex="0" * 32)
        target = self.paths.boot / "fixture.txt"
        pending = self.paths.boot / (".fixture.txt." + value.hex + ".pending")
        self.put(pending, b"preexisting bytes")
        with patch.object(setup.uuid, "uuid4", return_value=value), self.assertRaises(FileExistsError):
            setup.publish(self.paths, target, b"new bytes", 0o644)
        self.assertEqual(pending.read_bytes(), b"preexisting bytes")
        self.assertFalse(target.exists())

    @unittest.skipIf(os.name == "nt", "POSIX symbolic links and ownership")
    def test_symlink_config_and_source_are_refused_without_following(self):
        for target in (self.paths.config, self.source / "manifest.json"):
            with self.subTest(path=target.name):
                saved = target.with_name(target.name + ".real")
                target.rename(saved)
                target.symlink_to(saved)
                before = saved.read_bytes()
                with self.assertRaisesRegex(setup.SetupError, "Symbolic-link"):
                    self.enable()
                self.assertEqual(saved.read_bytes(), before)
                target.unlink()
                saved.rename(target)
        self.assertFalse(self.paths.state.exists())

    @unittest.skipIf(os.name == "nt", "POSIX symbolic links and ownership")
    def test_symlink_state_parent_and_dangling_marker_are_refused(self):
        foreign = self.paths.at("/var/lib/foreign")
        foreign.mkdir()
        self.paths.state_root.symlink_to(foreign, target_is_directory=True)
        with self.assertRaisesRegex(setup.SetupError, "Symbolic-link"):
            self.enable()
        self.assertEqual(list(foreign.iterdir()), [])
        self.paths.state_root.unlink()
        self.paths.marker.parent.mkdir()
        self.paths.marker.symlink_to(self.paths.at("/does-not-exist"))
        with self.assertRaises(setup.SetupError):
            self.enable()
        self.assertTrue(self.paths.marker.is_symlink())

    @unittest.skipIf(os.name == "nt", "POSIX hard links")
    def test_hard_linked_config_is_refused(self):
        alias = self.paths.boot / "config-alias.txt"
        os.link(self.paths.config, alias)
        before = self.snapshot()
        with self.assertRaisesRegex(setup.SetupError, "Hard-linked"):
            self.enable()
        self.assertEqual(self.snapshot(), before)

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_group_writable_config_and_parent_are_refused(self):
        for path in (self.paths.config, self.paths.boot, self.source):
            with self.subTest(path=path.name):
                old = path.stat().st_mode
                path.chmod(stat.S_IMODE(old) | 0o020)
                before = self.snapshot()
                with self.assertRaisesRegex(setup.SetupError, "not writable"):
                    self.enable()
                self.assertEqual(self.snapshot(), before)
                path.chmod(stat.S_IMODE(old))

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_private_and_public_permission_contract(self):
        self.enable()
        expected = [(self.paths.state, 0o700), (self.paths.marker.parent, 0o755),
                    (self.paths.marker, 0o644), (self.paths.state / "receipt.json", 0o600),
                    (self.paths.state / "lock", 0o600)]
        expected += [(path, 0o600) for path in self.paths.state.glob("config.original.*")]
        for path, mode in expected:
            with self.subTest(path=path.name):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
                self.assertEqual(path.stat().st_uid, os.geteuid())
        self.paths.marker.chmod(0o600)
        before = self.snapshot()
        with self.assertRaisesRegex(setup.SetupError, "permissions"):
            setup.disable(self.paths)
        self.assertEqual(self.snapshot(), before)

    def test_permission_validator_rejects_wrong_owner_or_writable_mode(self):
        for uid, mode in ((1000, 0o644), (0, 0o664), (0, 0o646)):
            with self.subTest(uid=uid, mode=mode), self.assertRaises(setup.SetupError):
                setup._permissions(SimpleNamespace(st_uid=uid, st_mode=stat.S_IFREG | mode), uid=0)

    @unittest.skipIf(os.name == "nt", "Linux flock")
    def test_second_setup_operation_cannot_acquire_lock(self):
        with setup.locked(self.paths):
            with self.assertRaisesRegex(setup.SetupError, "Another Scout setup"):
                with setup.locked(self.paths):
                    self.fail("A second writer obtained the setup lock")

    @unittest.skipIf(os.name == "nt", "Real Linux renameat2 exchange")
    def test_actual_exchange_swaps_complete_files(self):
        first, second = self.paths.boot / "first.txt", self.paths.boot / "second.txt"
        first.write_bytes(b"first contents")
        second.write_bytes(b"second contents")
        setup.exchange_names(first, second)
        self.assertEqual(first.read_bytes(), b"second contents")
        self.assertEqual(second.read_bytes(), b"first contents")


if __name__ == "__main__":
    unittest.main()
