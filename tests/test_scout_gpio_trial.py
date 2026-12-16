"""Temporary-filesystem tests for trial staging; never connects to a host."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import scout_gpio_trial as trial




class TrialBootTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.paths = trial.HostPaths(Path(self.temp.name) / "host")
        self.source = Path(self.temp.name) / "source"
        self.source.mkdir()
        self.paths.state_root.mkdir(parents=True, mode=0o700)
        self.receipt = self.paths.state_root / "scout-gpio-trial"
        self.manifest_path = self.source / "manifest.json"
        self.config = ("\n".join(trial.CONFIG_PROFILE) + "\n").encode()
        self.put(self.paths.boot / "config.txt", self.config)
        self.put(self.paths.boot / "overlays/cardputerzero-v5-overlay.dtbo",
                 b"test M5 overlay")
        self.put(self.paths.boot / "overlays/rpi-fw-uart.dtbo", b"test firmware UART overlay")
        self.put(self.paths.at("/proc/device-tree/model"), trial.EXPECTED_MODEL + b"\0")
        self.put(self.paths.at("/sys/class/leds/ext_usb_gpio_fun/brightness"), b"1\n")
        self.paths.at("/dev").mkdir()
        self.overlay = b"\xd0\x0d\xfe\xed" + b"\0" * 36
        self.put(self.source / trial.OVERLAY_NAME, self.overlay)
        self.manifest = {"schema": 1, "baseline_config_profile_sha256": trial.EXPECTED_CONFIG,
                         "m5_overlay_sha256": trial.EXPECTED_M5,
                         "firmware_uart_overlay_sha256": trial.EXPECTED_FW_UART,
                         "reservation_overlay_sha256": trial.sha(self.overlay)}
        self.put(self.paths.at("/proc/sys/kernel/osrelease"), trial.EXPECTED_KERNEL.encode() + b"\n")
        for name, data in (("EXPECTED_M5", b"test M5 overlay"), ("EXPECTED_FW_UART", b"test firmware UART overlay")):
            patcher = patch.object(trial, name, trial.sha(data))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.manifest["m5_overlay_sha256"] = trial.EXPECTED_M5
        self.manifest["firmware_uart_overlay_sha256"] = trial.EXPECTED_FW_UART
        self.save_manifest()

    @staticmethod
    def put(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def save_manifest(self):
        self.manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")

    def inputs(self):
        return trial.checked_inputs(self.paths, self.source, self.manifest_path, self.receipt)

    def stage(self):
        return trial.stage(self.paths, self.source, self.manifest_path, self.receipt)

    def read_receipt(self):
        return json.loads((self.receipt / trial.RECEIPT_NAME).read_text())

    def snapshot_boot(self):
        return {path.relative_to(self.paths.boot).as_posix(): path.read_bytes()
                for path in self.paths.boot.rglob("*") if path.is_file()}

    def assert_no_trial_files(self):
        self.assertFalse((self.paths.boot / "tryboot.txt").exists())
        self.assertFalse((self.paths.boot / "overlays" / trial.OVERLAY_NAME).exists())
        self.assertFalse(list(self.paths.boot.rglob("*.pending")))

    def test_default_check_has_no_writes(self):
        before = self.snapshot_boot()
        output = io.StringIO()
        with patch.object(trial, "HostPaths", return_value=self.paths), patch.object(trial, "require_root"), redirect_stdout(output):
            self.assertEqual(trial.main(["--source-folder", str(self.source), "--receipt-dir", str(self.receipt)]), 0)
        self.assertEqual(json.loads(output.getvalue())["action"], "check")
        self.assertEqual(self.snapshot_boot(), before)
        self.assertFalse(self.receipt.exists())

    def test_stage_creates_exact_overlay_and_tryboot_preserving_normal_config(self):
        before = self.snapshot_boot()
        result = self.stage()
        after = self.snapshot_boot()
        for name, data in before.items():
            self.assertEqual(after[name], data)
        self.assertEqual(set(after) - set(before), {"overlays/" + trial.OVERLAY_NAME, "tryboot.txt"})
        self.assertEqual(after["tryboot.txt"], self.config + trial.SUFFIX)
        self.assertEqual(after["overlays/" + trial.OVERLAY_NAME], self.overlay)
        self.assertFalse(result["reboot_performed"])
        self.assertFalse(result["live_overlay_applied"])
        self.assertFalse(result["uart_opened"])
        self.assertEqual(self.read_receipt()["state"], "staged-awaiting-separate-tryboot")
        if os.name != "nt":
            self.assertEqual(self.receipt.stat().st_mode & 0o777, 0o700)

    def test_rejects_each_changed_pinned_input(self):
        targets = [self.paths.boot / "config.txt", self.paths.boot / "overlays/cardputerzero-v5-overlay.dtbo",
                   self.paths.boot / "overlays/rpi-fw-uart.dtbo", self.source / trial.OVERLAY_NAME]
        for target in targets:
            with self.subTest(target=target.name):
                original = target.read_bytes()
                target.write_bytes(original + b"changed")
                with self.assertRaises(trial.TrialError):
                    self.inputs()
                target.write_bytes(original)
        self.assertFalse(self.receipt.exists())

    def test_rejects_manifest_pin_change_extra_key_and_missing_key(self):
        for name in ("baseline_config_profile_sha256", "m5_overlay_sha256", "firmware_uart_overlay_sha256"):
            candidate = dict(self.manifest, **{name: "0" * 64})
            with self.subTest(name=name), self.assertRaises(trial.TrialError):
                trial.validate_manifest(candidate)
        with self.assertRaises(trial.TrialError):
            trial.validate_manifest(dict(self.manifest, unreviewed=True))
        candidate = dict(self.manifest)
        candidate.pop("reservation_overlay_sha256")
        with self.assertRaises(trial.TrialError):
            trial.validate_manifest(candidate)

    def test_rejects_duplicate_manifest_json_key(self):
        self.manifest_path.write_text('{"schema":1,"schema":1}', encoding="utf-8")
        with self.assertRaisesRegex(trial.TrialError, "Duplicate JSON key"):
            self.inputs()

    def test_rejects_other_host_or_absent_board_control(self):
        model = self.paths.at("/proc/device-tree/model")
        model.write_bytes(b"Raspberry Pi 5\0")
        with self.assertRaisesRegex(trial.TrialError, "not the reviewed"):
            self.inputs()
        model.write_bytes(trial.EXPECTED_MODEL + b"\0")
        self.paths.at("/sys/class/leds/ext_usb_gpio_fun/brightness").unlink()
        with self.assertRaisesRegex(trial.TrialError, "control is absent"):
            self.inputs()

    def test_kernel_outside_tested_profile_is_rejected_before_writes(self):
        self.paths.at("/proc/sys/kernel/osrelease").write_text("6.99-untested\n")
        before = self.snapshot_boot()
        with self.assertRaisesRegex(trial.TrialError, "Kernel is outside"):
            self.stage()
        self.assertEqual(self.snapshot_boot(), before)
        self.assertFalse(self.receipt.exists())

    def test_configuration_comments_are_preserved_but_directive_changes_are_rejected(self):
        original = b"# Local comment\n" + self.config
        (self.paths.boot / "config.txt").write_bytes(original)
        self.stage()
        self.assertEqual((self.paths.boot / "config.txt").read_bytes(), original)
        self.assertEqual((self.paths.boot / "tryboot.txt").read_bytes(), original + trial.SUFFIX)
        trial.remove(self.paths, self.receipt)
        self.assertEqual((self.paths.boot / "config.txt").read_bytes(), original)
        for change in (self.config + b"force_turbo=1\n", self.config.replace(b"audio=off", b"audio=on")):
            with self.subTest(change=change), self.assertRaises(trial.TrialError):
                trial.validate_config(change)

    @unittest.skipIf(os.name == "nt", "POSIX ownership and mode checks")
    def test_world_writable_receipt_parent_is_rejected(self):
        os.chmod(self.paths.state_root, 0o777)
        with self.assertRaisesRegex(trial.TrialError, "not writable by others"):
            self.inputs()
        self.assertFalse(self.receipt.exists())

    @unittest.skipIf(os.name == "nt", "POSIX ownership and mode checks")
    def test_receipt_parent_owned_by_someone_else_is_rejected(self):
        with patch.object(trial.os, "geteuid", return_value=os.geteuid() + 1):
            with self.assertRaisesRegex(trial.TrialError, "owned by the invoking user"):
                self.inputs()
        self.assertFalse(self.receipt.exists())

    def test_rejects_preexisting_autoboot_tryboot_overlay_and_uart(self):
        for target in (self.paths.boot / "autoboot.txt", self.paths.boot / "tryboot.txt",
                       self.paths.boot / "overlays" / trial.OVERLAY_NAME, self.paths.at("/dev/ttyRFU0")):
            with self.subTest(target=target.name):
                target.write_bytes(b"existing")
                with self.assertRaises(trial.TrialError):
                    self.stage()
                self.assertEqual(target.read_bytes(), b"existing")
                target.unlink()
        self.assertFalse(self.receipt.exists())

    def test_rejects_existing_receipt_directory(self):
        self.receipt.mkdir()
        self.put(self.receipt / "keep.txt", b"keep")
        with self.assertRaisesRegex(trial.TrialError, "already exists"):
            self.stage()
        self.assertEqual((self.receipt / "keep.txt").read_bytes(), b"keep")
        self.assert_no_trial_files()

    def test_rejects_receipts_outside_state_root(self):
        with self.assertRaisesRegex(trial.TrialError, "under /var/lib/quartermaster"):
            trial.checked_inputs(self.paths, self.source, self.manifest_path, Path(self.temp.name) / "receipt")

    def test_rejects_app_and_capture_processes(self):
        process = self.paths.at("/proc/999999/cmdline")
        commands = [b"python3\0-m\0quartermaster\0", b"python3\0-m\0quartermaster.ui.app\0",
                    b"python3\0/usr/share/APPLaunch/apps/quartermaster/quartermaster/__main__.py\0",
                    b"/usr/sbin/tcpdump\0-w\0capture.pcap\0", b"/usr/bin/dump1090-fa\0"]
        for command in commands:
            with self.subTest(command=command):
                self.put(process, command)
                with self.assertRaisesRegex(trial.TrialError, "processes are active"):
                    self.inputs()
        process.write_bytes(b"/usr/sbin/gpsd\0-N\0")
        self.inputs()

    def test_rollback_removes_only_this_attempt_after_second_publish_failure(self):
        original_publish = trial.publish_new

        def fail_tryboot(path, data, callback):
            if path.name == "tryboot.txt":
                raise OSError("simulated write failure")
            return original_publish(path, data, callback)

        before = self.snapshot_boot()
        with patch.object(trial, "publish_new", side_effect=fail_tryboot), self.assertRaises(OSError):
            self.stage()
        self.assertEqual(self.snapshot_boot(), before)
        self.assert_no_trial_files()
        self.assertEqual(self.read_receipt()["state"], "failed-rolled-back")

    def test_racing_foreign_tryboot_is_never_overwritten_or_removed(self):
        original_publish = trial.publish_new

        def race(path, data, callback):
            if path.name == "tryboot.txt":
                path.write_bytes(b"foreign trial")
            return original_publish(path, data, callback)

        with patch.object(trial, "publish_new", side_effect=race), self.assertRaises(OSError):
            self.stage()
        self.assertEqual((self.paths.boot / "tryboot.txt").read_bytes(), b"foreign trial")
        self.assertFalse((self.paths.boot / "overlays" / trial.OVERLAY_NAME).exists())
        self.assertEqual((self.paths.boot / "config.txt").read_bytes(), self.config)

    def test_failure_after_rename_tracks_and_rolls_back_owned_file(self):
        original_sync = trial.sync_directory
        failed = False

        def fail_once(path):
            nonlocal failed
            if path == self.paths.boot / "overlays" and not failed:
                failed = True
                raise OSError("simulated directory fsync failure")
            return original_sync(path)

        with patch.object(trial, "sync_directory", side_effect=fail_once), self.assertRaises(OSError):
            self.stage()
        self.assert_no_trial_files()
        self.assertEqual((self.paths.boot / "config.txt").read_bytes(), self.config)

    def test_does_not_restore_or_overwrite_independently_changed_normal_config(self):
        original_publish = trial.publish_new

        def change_normal(path, data, callback):
            result = original_publish(path, data, callback)
            if path.name == trial.OVERLAY_NAME:
                (self.paths.boot / "config.txt").write_bytes(b"independent change")
            return result

        with patch.object(trial, "publish_new", side_effect=change_normal), self.assertRaisesRegex(trial.TrialError, "changed during staging"):
            self.stage()
        self.assertEqual((self.paths.boot / "config.txt").read_bytes(), b"independent change")
        self.assert_no_trial_files()

    def test_remove_exact_owned_files_preserves_every_original_boot_file(self):
        before = self.snapshot_boot()
        self.stage()
        result = trial.remove(self.paths, self.receipt)
        self.assertEqual(result["removed_files"], ["tryboot.txt", "overlays/" + trial.OVERLAY_NAME])
        self.assertEqual(self.snapshot_boot(), before)
        self.assertEqual(self.read_receipt()["state"], "removed")
        self.assertEqual(trial.remove(self.paths, self.receipt)["removed_files"], [])

    def test_cleanup_never_modifies_independently_changed_normal_config(self):
        self.stage()
        (self.paths.boot / "config.txt").write_bytes(b"new independently reviewed config")
        trial.remove(self.paths, self.receipt)
        self.assertEqual((self.paths.boot / "config.txt").read_bytes(), b"new independently reviewed config")
        self.assert_no_trial_files()

    def test_cleanup_changed_owned_file_refuses_before_removing_anything(self):
        self.stage()
        (self.paths.boot / "overlays" / trial.OVERLAY_NAME).write_bytes(b"changed by another actor")
        before = self.snapshot_boot()
        with self.assertRaisesRegex(trial.TrialError, "no files removed"):
            trial.remove(self.paths, self.receipt)
        self.assertEqual(self.snapshot_boot(), before)

    def test_cleanup_rejects_receipt_targeting_normal_config(self):
        self.stage()
        receipt = self.read_receipt()
        receipt["created_files"][0]["relative_path"] = "config.txt"
        trial.write_receipt(self.receipt, receipt)
        before = self.snapshot_boot()
        with self.assertRaisesRegex(trial.TrialError, "unexpected or duplicate"):
            trial.remove(self.paths, self.receipt)
        self.assertEqual(self.snapshot_boot(), before)

    def test_cleanup_refuses_unrecorded_trial_after_interrupted_journal_update(self):
        self.stage()
        receipt = self.read_receipt()
        receipt["created_files"] = receipt["created_files"][:1]
        trial.write_receipt(self.receipt, receipt)
        before = self.snapshot_boot()
        with self.assertRaisesRegex(trial.TrialError, "Unrecorded trial file"):
            trial.remove(self.paths, self.receipt)
        self.assertEqual(self.snapshot_boot(), before)

    def test_atomic_publish_never_replaces_existing_file(self):
        target = self.paths.boot / "tryboot.txt"
        target.write_bytes(b"already exists")
        recorded = []
        with self.assertRaises(OSError):
            trial.publish_new(target, b"new", lambda *entry: recorded.append(entry))
        self.assertEqual(target.read_bytes(), b"already exists")
        self.assertEqual(recorded, [])
        self.assertFalse(list(self.paths.boot.glob("*.pending")))


if __name__ == "__main__":
    unittest.main()
