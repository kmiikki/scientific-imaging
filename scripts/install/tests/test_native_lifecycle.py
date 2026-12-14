"""Camera-free regression checks for private builds and native publication."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

INSTALL = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('apps', INSTALL/'sci_apps.py')
apps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(apps)


class NativeLifecycle(unittest.TestCase):
    def setUp(self):
        old_mask = os.umask(0o022)
        self.addCleanup(os.umask, old_mask)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.target = self.root/'installed'
        self.source = self.root/'source'
        self.source.mkdir()
        (self.source/'license.txt').write_text('test license')
        self.args = argparse.Namespace(target=self.target, action='install', plan=False, rebuild=False, repair=False)
        self.command = self.target/'bin-rpi/cam-preview'
        self.abi = {'libcamera.so.0.6': 'fixture version 1'}

    def fixture_compile(self, source, final, work):
        build = work/'build'
        (build/'apps').mkdir(parents=True)
        (build/'apps/cam-preview').write_text(final.name)
        return build

    def step(self, action, **flags):
        self.args.action = action
        self.args.rebuild = flags.get('rebuild', False)
        self.args.plan = flags.get('plan', False)
        self.args.repair = flags.get('repair', False)
        with patch.object(apps, 'native_build', return_value=(self.source, '1.0.fixture')), \
             patch.object(apps, 'native_smoke', return_value=self.abi.copy()), \
             patch.object(apps, 'native_capacity'), \
             patch.object(apps, 'native_compile', side_effect=self.fixture_compile):
            return apps.native_component(self.args, 'rpi')

    def profile(self):
        return apps.owned(self.target, 'cam-preview')

    def assert_only_active(self):
        releases = list((self.target/'lib').glob('cam-preview-*'))
        self.assertEqual(releases, [apps.release_path(self.target, self.profile())])
        self.assertEqual(releases[0]/'apps/cam-preview', self.command.resolve(strict=True))
        self.assertFalse(apps.native_journal(self.target).exists())
        self.assertFalse(list((self.target/'lib').glob('.spi-preview-*')))
        self.assertFalse(list(Path('/dev/shm').glob(apps.native_work_prefix(self.target)+'*')))

    def test_install_update_rebuild_repair_and_remove(self):
        self.assertEqual(self.step('diagnose'), 'OPTIONAL NOT INSTALLED')
        self.assertEqual(self.step('install', plan=True), 'READY')
        self.assertFalse(self.target.exists())
        self.assertEqual(self.step('install'), 'INSTALLED')
        self.assertEqual(self.step('diagnose'), 'PASS')
        self.assertEqual(self.step('update'), 'KEEP')
        self.assert_only_active()
        first = self.profile()['version']
        self.assertEqual(self.step('update', rebuild=True), 'UPDATED')
        self.assertNotEqual(self.profile()['version'], first)
        self.assert_only_active()
        self.assertEqual(self.step('update'), 'KEEP')
        self.assertEqual(self.step('update', rebuild=True), 'UPDATED')
        self.assert_only_active()
        self.command.unlink()
        self.assertEqual(self.step('install', repair=True, plan=True), 'READY')
        self.assertFalse(self.command.exists())
        self.assertEqual(self.step('install', repair=True), 'REPAIRED')
        self.assert_only_active()
        marker = self.target/'calibration.json'
        marker.write_text('operator')
        self.assertEqual(self.step('remove', plan=True), 'READY')
        self.assertTrue(self.command.is_symlink())
        self.assertEqual(self.step('remove'), 'REMOVED')
        self.assertEqual(self.step('remove'), 'ABSENT')
        self.assertEqual(marker.read_text(), 'operator')
        self.assertEqual(self.step('install'), 'INSTALLED')
        self.assert_only_active()

    def test_changed_libcamera_and_rebuild_without_new_source_id(self):
        self.step('install')
        self.abi['libcamera.so.0.6'] = 'fixture version 2'
        with self.assertRaisesRegex(apps.NativeRebuildRequired, 'libcamera'):
            self.step('diagnose')
        self.assertEqual(self.step('update'), 'UPDATED')
        self.assertEqual(self.step('diagnose'), 'PASS')
        self.assert_only_active()

    def test_killed_publish_recovers_before_or_after_receipt_commit(self):
        self.step('install')
        old = self.profile()
        new = dict(old, version='candidate')
        import shutil
        shutil.copytree(apps.release_path(self.target, old), apps.release_path(self.target, new))
        apps.native_transaction(self.target, old, new)
        self.command.unlink()
        self.command.symlink_to('../lib/cam-preview-candidate/apps/cam-preview')
        with self.assertRaisesRegex(ValueError, 'interrupted'):
            self.step('diagnose')
        apps.native_recover(self.target, apply=True)
        self.assert_only_active()
        self.assertEqual(old, self.profile())
        shutil.copytree(apps.release_path(self.target, old), apps.release_path(self.target, new))
        apps.native_transaction(self.target, old, new)
        apps.save(self.target, new)
        apps.native_recover(self.target, apply=True)
        self.assertEqual(new, self.profile())
        self.assert_only_active()

    def test_killed_remove_recovers_and_protects_foreign_additions(self):
        self.step('install')
        profile = self.profile()
        runtime = apps.release_path(self.target, profile)
        marker = runtime/'operator-data'
        marker.write_text('preserve')
        apps.native_transaction(self.target, profile, None)
        apps.statefile(self.target,'cam-preview').unlink()
        with self.assertRaisesRegex(ValueError, 'file list'):
            self.step('remove')
        self.assertEqual(marker.read_text(), 'preserve')
        marker.unlink()
        self.assertEqual(self.step('remove'), 'ABSENT')
        self.assertFalse(apps.native_journal(self.target).exists())
        self.assertFalse(runtime.exists())

    def test_unknown_scratch_contents_are_retained_on_retry(self):
        self.step('install')
        work = self.target/'lib'/(apps.native_work_prefix(self.target)+'orphan')
        work.mkdir(mode=0o700)
        (work/'.spi-native-workspace').write_text(str(self.target))
        (work/'expected.o').write_bytes(b'generated')
        apps.native_stamp(work)
        marker = work/'operator-data'
        marker.write_text('preserve')
        with self.assertRaisesRegex(ValueError, 'unverified files'):
            self.step('update')
        self.assertEqual(marker.read_text(),'preserve')
        marker.unlink()
        self.step('update')
        self.assertFalse(work.exists())
        self.assert_only_active()

    def test_root_build_subprocesses_drop_user_group_and_use_private_source(self):
        work = self.root/'work'
        work.mkdir()
        ident = dict(user=65534, group=65534, extra_groups=[])
        with patch.object(apps, 'native_build_identity', return_value=ident), \
             patch.object(os, 'chown'), patch.object(apps, 'stream_build') as run:
            apps.native_compile(self.source, self.root/'prefix', work)
        self.assertEqual(len(run.call_args_list), 2)
        for call in run.call_args_list:
            for key, value in ident.items():
                self.assertEqual(call.kwargs[key], value)
            self.assertEqual(call.kwargs['env']['PATH'], '/usr/bin:/bin')
            self.assertNotIn('PYTHONPATH', call.kwargs['env'])
        self.assertEqual((work/'source/license.txt').read_text(), 'test license')

    def test_loader_probe_records_camera_abi_checks_plugins_and_drops_root(self):
        runtime = self.root/'runtime'
        (runtime/'apps').mkdir(parents=True)
        local = runtime/'librpicam_app.so.1'
        local.write_bytes(b'fixture')
        camera = self.root/'libcamera.so.0.6'
        camera.write_bytes(b'library')
        mapped = f'librpicam_app.so.1 => {local} (0xff)\nlibcamera.so.0.6 => {camera} (0xfe)\n'
        output = 'rpicam-apps build: v1.12.0\nrpicam-apps capabilites: egl:1 qt:0 drm:1\nlibcamera build: x\ncam-preview version: ' + apps.catalog()['cam-preview']['version']
        def run(argv, **kwargs):
            self.assertEqual(kwargs['user'], 65534)
            self.assertEqual(kwargs['extra_groups'], [])
            self.assertNotIn('LD_PRELOAD', kwargs['env'])
            return subprocess.CompletedProcess(argv, 0, mapped if argv[0] == '/usr/bin/ldd' else '', output)
        with patch.object(apps, 'native_build_identity', return_value=dict(user=65534, group=65534, extra_groups=[])), \
             patch.dict(os.environ, {'LD_PRELOAD': '/foreign'}), patch.object(subprocess, 'run', side_effect=run):
            self.assertEqual(apps.native_smoke(runtime), {'libcamera.so.0.6': hashlib.sha256(b'library').hexdigest()})

    def test_tree_refuses_foreign_symlink_on_recovery(self):
        self.step('install')
        old = self.profile()
        new = dict(old, version='foreign')
        marker = self.root/'foreign-directory'
        marker.mkdir()
        (marker/'sample.tif').write_text('preserve')
        apps.release_path(self.target, new).symlink_to(marker, target_is_directory=True)
        apps.native_transaction(self.target, old, new)
        with self.assertRaises((OSError, ValueError)):
            apps.native_recover(self.target, apply=True)
        self.assertEqual((marker/'sample.tif').read_text(), 'preserve')


if __name__ == '__main__':
    unittest.main()
