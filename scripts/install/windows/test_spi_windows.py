"""Camera-free Windows installer lifecycle and data protection regressions."""
import contextlib
import io
import json
import os
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import spi_windows as spi


class Lifecycle(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name)
        self.root = self.base / "install folder"
        self.source = self.base / "source"
        self.app = "csv2json.py"
        self.catalog = spi.catalog(spi.SOURCE)
        template = spi.source_map(spi.SOURCE, {self.app: self.catalog[self.app]})
        for name in template:
            dest = self.source / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes((spi.SOURCE / name).read_bytes())
        self.rel = self.catalog[self.app]["path"]
        self.file = self.root / "runtime" / self.rel

    def call(self, action, **kw):
        with contextlib.redirect_stdout(io.StringIO()) as log:
            rc = spi.perform(action, self.root, self.source, **kw)
        self.assertEqual(rc, 0)
        return log.getvalue()

    def install(self):
        self.call("install", requested=[self.app])

    def test_update_app_versions_and_blocked_transaction_summary(self):
        self.install()
        catalog = self.source / spi.MANAGEMENT[0]
        original = catalog.read_text()
        rows = json.loads(original)
        next(row for row in rows if row["name"] == self.app)["version"] = "9.0.0"
        catalog.write_text(json.dumps(rows))
        plan = self.call("update", dry=True)
        self.assertRegex(plan, rf"{self.app}\s+{self.catalog[self.app]['version']}\s+9\.0\.0\s+Upgrade")
        installed = self.root / "runtime" / spi.RECEIPT
        before = installed.read_bytes()

        def unavailable(_):
            raise ValueError("missing dependency")

        with (contextlib.redirect_stdout(io.StringIO()) as terminal,
              self.assertRaisesRegex(ValueError, "missing dependency")):
            spi.perform("update", self.root, self.source, probe=unavailable)
        self.assertEqual(installed.read_bytes(), before)
        self.assertIn("Blocked: 1", terminal.getvalue())
        self.assertIn("Errors: 1", terminal.getvalue())
        self.assertIn("Updated: 1", self.call("update"))
        catalog.write_text(original)
        self.assertIn("Downgrade", self.call("update", dry=True))

    def test_lifecycle_changed_payload_and_ownership(self):
        self.assertIn("Install Plan", self.call("plan", requested=[self.app]))
        self.assertFalse(self.root.exists())
        self.install()
        data = self.root / "custom camera.json"
        data.write_text("user data")
        repeated = self.call("install")
        self.assertIn("Unchanged: 1", repeated)
        self.assertNotIn(self.app, repeated)
        self.assertIn("installed", self.call("list"))
        self.assertIn("PASS", self.call("diagnose"))
        self.assertIn("Reinstalled: 1", self.call("reinstall"))
        obsolete = "shared/usb-tools/camera_tests_10/obsolete_helper.py"
        (self.source / obsolete).write_text("# old support")
        self.assertIn("Payload update", self.call("update"))
        self.assertTrue((self.root / "runtime" / obsolete).exists())
        (self.source / obsolete).unlink()
        (self.source / self.rel).write_text("print('new')\n")
        self.call("update")
        self.assertEqual(self.file.read_text(), "print('new')\n")
        self.assertFalse((self.root / "runtime" / obsolete).exists())
        self.assertIn("Unchanged: 1", self.call("update"))
        verbose = self.call("update", verbose=True, dry=True)
        self.assertIn(f"KEEP {self.app}", verbose)
        self.assertIn("Target payload SHA-256:", verbose)
        self.assertEqual(set(p.name for p in self.root.iterdir()), {"runtime", data.name})
        self.call("remove", dry=True)
        self.assertTrue(self.file.is_file())
        self.call("remove")
        self.assertEqual(list(self.root.iterdir()), [data])
        self.assertEqual(data.read_text(), "user data")

    def test_update_prunes_retired_command_and_payload(self):
        import json
        second = "compare_awb.py"
        rel = self.catalog[second]["path"]
        path = self.source / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((spi.SOURCE / rel).read_bytes())
        self.call("install", requested=[self.app, second])
        config = self.source / spi.MANAGEMENT[1]
        rows = json.loads(config.read_text())
        del rows[second]
        config.write_text(json.dumps(rows))
        self.call("update")
        self.assertFalse((self.root / "runtime" / rel).exists())
        self.assertNotIn(second, self.call("list"))
        self.call("diagnose")

    def test_update_and_reinstall_after_last_command_is_retired(self):
        name = "rgbxy-d.py"
        relative = "apps/analysis/color/" + name
        win_catalog = self.source / spi.MANAGEMENT[1]
        app_catalog = self.source / spi.MANAGEMENT[0]
        old_apps = json.loads(app_catalog.read_text())
        row = {"name": name, "path": relative, "python": []}
        app_catalog.write_text(json.dumps(old_apps + [row]))
        script = self.source / relative
        script.parent.mkdir(exist_ok=True, parents=True)
        script.write_text("# historical receipt fixture")
        for notice in ("rpi-camera-MIT.txt", "pchip-onset-analysis-MIT.txt"):
            (script.parent / notice).write_bytes((spi.SOURCE / Path(relative).parent / notice).read_bytes())
        wanted = json.loads(win_catalog.read_text())
        wanted.pop(name, None)
        self.root.mkdir()
        data = self.root / "experiment.csv"
        data.write_text("1,42")
        for action in ("update", "reinstall"):
            win_catalog.write_text(json.dumps({**wanted, name: {}}))
            self.call("install", requested=[name])
            win_catalog.write_text(json.dumps(wanted))
            installed = self.root / "runtime" / relative
            keep = self.root / "runtime" / "foreign.txt"
            keep.write_text("user data")
            with self.assertRaisesRegex(ValueError, "Unmanaged"):
                self.call(action)
            self.assertEqual(keep.read_text(), "user data")
            keep.unlink()
            self.assertIn("PLAN REMOVE", self.call(action, dry=True))
            self.assertTrue(installed.is_file())
            self.assertIn("Retired commands", self.call(action, requested=[name]))
            self.assertEqual(set(self.root.iterdir()), {data})
            self.assertEqual(data.read_text(), "1,42")

    def test_missing_repair_and_modified_or_unmanaged_refusal(self):
        self.install()
        self.file.unlink()
        with self.assertRaises(ValueError):
            self.call("diagnose")
        self.assertIn("Repaired: 1", self.call("reinstall"))
        initial = self.file.read_bytes()
        for file in [self.file, self.file.parent / "my-config.json"]:
            file.write_text("owned by user")
            for action in ("update", "remove", "reinstall"):
                with self.assertRaises(ValueError):
                    self.call(action)
            self.assertEqual(file.read_text(), "owned by user")
            if file == self.file:
                self.file.write_bytes(initial)
            else:
                file.unlink()

    def test_prerequisite_failure_is_read_only(self):
        def fail(entries):
            raise ValueError("missing external tool")
        with self.assertRaisesRegex(ValueError, "missing external tool"):
            self.call("install", requested=[self.app], probe=fail)
        self.assertFalse(self.root.exists())

    def test_interrupted_switch_and_remove_retry(self):
        self.install()
        current = self.root / "runtime"
        current.rename(self.root / ".spi-previous")
        with self.assertRaisesRegex(ValueError, "Incomplete transaction"):
            self.call("diagnose")
        self.call("update")
        self.assertTrue(self.file.is_file())
        current.rename(self.root / ".spi-removed")
        (self.root / ".spi-removed" / self.rel).unlink()
        self.call("remove")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_changed_source_during_staging_rolls_back(self):
        self.install()
        initial = self.file.read_bytes()
        fn = spi.stage_payload
        def fail(source, stage, record):
            fn(source, stage, record)
            raise OSError("simulated write error")
        with patch.object(spi, "stage_payload", side_effect=fail):
            with self.assertRaisesRegex(OSError, "simulated write error"):
                self.call("reinstall")
        self.assertEqual(self.file.read_bytes(), initial)
        self.assertEqual([p.name for p in self.root.iterdir()], ["runtime"])

    def test_publish_rename_failure_restores_previous(self):
        self.install()
        rename = Path.rename
        def inject(path, to):
            if path.name == ".spi-next":
                raise PermissionError("simulated publication failure")
            return rename(path, to)
        with patch.object(Path, "rename", inject):
            with self.assertRaisesRegex(PermissionError, "publication failure"):
                self.call("reinstall")
        self.call("diagnose")
        self.assertEqual([p.name for p in self.root.iterdir()], ["runtime"])

    def test_live_leases_prevent_mutation(self):
        self.install()
        with spi.runtime_lease(self.root / "runtime", shared=True):
            with spi.runtime_lease(self.root / "runtime", shared=True):
                with self.assertRaises(OSError):
                    self.call("remove")
        self.call("remove")

    def test_installed_run_uses_selected_interpreter_and_preserves_cwd(self):
        (self.source / self.rel).write_text("import os, sys\nfrom pathlib import Path\n"
                        "Path(sys.argv[1]).write_text(sys.executable+'\\n'+os.getcwd())\n")
        self.install()
        out = self.base / "data with spaces"
        self.call("run", command=[self.app, str(out)])
        self.assertEqual(out.read_text().splitlines(), [spi.sys.executable, os.getcwd()])

    def test_menu_uses_installed_commands_and_returns_child_status(self):
        (self.source / self.rel).write_text("import json, os, sys\n"
                        "from pathlib import Path\n"
                        "Path('args.json').write_text(json.dumps([sys.executable, *sys.argv[1:]]))\n"
                        "raise SystemExit(4)\n")
        self.install()
        with patch.object(spi, "inspect", side_effect=AssertionError("menu must not hash runtime")):
            entries = spi.menu_applications(self.root)
        self.assertEqual(set(entries), {self.app})
        self.assertEqual(entries[self.app]["command"], [spi.sys.executable, "-B", str(self.file)])
        cwd = self.base / "data folder"
        cwd.mkdir()
        args = ["--name", "a file with spaces.png", "& literal"]
        self.assertEqual(spi.perform("run", self.root, self.source, command=[self.app, *args], cwd=cwd), 4)
        self.assertEqual(json.loads((cwd / "args.json").read_text()), [spi.sys.executable, *args])
        self.assertNotEqual(Path.cwd(), cwd)

    def test_write_permission_check_precedes_prerequisites(self):
        with patch.object(spi.tempfile, "TemporaryFile", side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(PermissionError, "Write access required"):
                self.call("install", requested=[self.app], probe=self.fail)
            self.call("plan", requested=[self.app])
        self.assertFalse(self.root.exists())

    def test_bulk_update_adds_offline_manuals_and_removal_cleans_them(self):
        overrides_path = self.source / spi.MANAGEMENT[1]
        overrides = json.loads(overrides_path.read_text(encoding="utf-8"))
        overrides_path.write_text(json.dumps({self.app: overrides[self.app]}), encoding="utf-8")
        self.call("install")
        entry = self.catalog["spi-docs"]
        for asset in (entry["path"], *entry["payload_files"], *entry["extra_payload_files"]):
            if asset == spi.MANAGEMENT[0]:
                continue
            dest = self.source / asset
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.suffix == ".pdf":
                dest.write_bytes(b"%PDF-1.7\nSynthetic offline manual fixture\n")
            else:
                dest.write_bytes((spi.SOURCE / asset).read_bytes())
        updated = {name: overrides[name] for name in (self.app, "spi-docs")}
        overrides_path.write_text(json.dumps(updated), encoding="utf-8")
        with patch.object(spi.desktop, "sync_windows") as shortcuts:
            self.call("update", dry=True)
            shortcuts.assert_not_called()
            self.call("update")
            shortcuts.assert_called_once_with(self.root, install=True)
            with patch.dict(os.environ, {"SSH_CONNECTION": "synthetic test"}):
                for name in ("manual", "color"):
                    folder = self.root / "runtime"
                    receipt = spi.read_receipt(folder, self.root)
                    command = spi.installed_command(folder, receipt, "spi-docs")
                    output = subprocess.check_output([*command, name], text=True)
                    file = Path(output.strip())
                    self.assertTrue(file.is_relative_to(self.root))
                    self.assertTrue(file.is_file())
                    self.assertIn(spi.launcher.VERSION, file.name)
            self.call("remove")
            shortcuts.assert_called_with(self.root, install=False)
        self.assertFalse((self.root / "runtime/docs/manuals").exists())

    def test_reparse_refusal(self):
        self.install()
        outside = self.base / "user"
        outside.mkdir()
        data = outside / "recording"
        data.write_text("measurement")
        link = self.file.parent / "foreign"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("Symbolic link creation is unavailable for this account")
        with self.assertRaisesRegex(ValueError, "Redirected"):
            self.call("remove")
        self.assertEqual(data.read_text(), "measurement")

    def test_catalog_rejects_platform_mismatch(self):
        with self.assertRaisesRegex(ValueError, "unsupported Windows"):
            self.call("plan", requested=["camera-rpi.py"])
        self.assertFalse(self.root.exists())


if __name__ == "__main__":
    unittest.main()
