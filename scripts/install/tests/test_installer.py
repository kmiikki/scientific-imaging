"""Small camera-free lifecycle/failure checks; all fixtures are disposable."""
import argparse
import contextlib
import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

INSTALL=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('apps_installer',INSTALL/'sci_apps.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)


class InstallerTests(unittest.TestCase):
    def setUp(self):
        mask=os.umask(0o022);self.addCleanup(os.umask,mask)
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name);self.source=self.root/'source';self.source.mkdir()
        scratch = patch.object(m, 'work_directory', return_value=self.root)
        scratch.start()
        self.addCleanup(scratch.stop)
        self.target=self.root/'sci'
        self.a=argparse.Namespace(action='install',target=self.target,plan=False)
        self.version='1'
        # These camera-free installer fixtures never change the host package manager.
        provision = patch.object(m.preview_deps, 'ensure', return_value={'install': []})
        self.provision = provision.start()
        self.addCleanup(provision.stop)
        self.entries={'demo':dict(path='app/entry.py',rpi=False)}

    def build(self,*args,**kwargs):
        work=args[-1];src=work/'payload';src.mkdir()
        data=b'#!/usr/bin/env python3\nprint("demo")\n'
        (src/'entry.py').write_bytes(data)
        p=dict(name='demo',version=self.version,category='bin',source='payload',entry='entry.py',
               environment='system',interpreter='/usr/bin/python3',dependencies=['json'],
               import_root='modules',verify_imports=[],version_output=None,
               files={'entry.py':hashlib.sha256(data).hexdigest()})
        return p,work

    def python_step(self,action):
        self.a.action=action
        with patch.object(m,'build',self.build),patch.object(m,'ROOT',self.source):
            return m.python_component(self.a,'demo',self.entries,'ubuntu',None)

    def native_fixture(self):
        runtime=self.target/'lib/cam-preview-1';(runtime/'apps').mkdir(parents=True)
        entry=runtime/'apps/cam-preview';entry.write_bytes(b'old working binary');entry.chmod(0o755)
        (self.target/'bin-rpi').mkdir();(self.target/'bin-rpi/cam-preview').symlink_to('../lib/cam-preview-1/apps/cam-preview')
        profile=dict(name='cam-preview',kind='native',version='1',category='bin-rpi',
                     files={'apps/cam-preview':hashlib.sha256(entry.read_bytes()).hexdigest()})
        m.save(self.target,profile)
        return entry

    def test_python_lifecycle(self):
        self.python_step('install');link=self.target/'bin/demo';before=link.stat().st_ino
        self.python_step('install');self.assertEqual(before,link.stat().st_ino)
        self.python_step('diagnose')
        marker=self.target/'lib/foreign.txt';marker.write_text('keep')
        self.version='2';self.python_step('update')
        self.assertEqual([r.name for r in (self.target/'lib').glob('demo-*')], ['demo-2'])
        self.assertEqual(self.python_step('install'), 'KEEP')
        self.assertIn('demo-2',os.readlink(link));self.python_step('remove')
        self.assertFalse(list((self.target/'lib').glob('demo-*')))
        self.assertIsNone(m.owned(self.target, 'demo'))
        self.assertEqual(marker.read_text(),'keep');self.assertFalse(link.is_symlink())

    def test_changed_payload_with_same_app_version(self):
        self.python_step('install')
        original_build = self.build
        def revised_build(*args, **kwargs):
            profile, work = original_build(*args, **kwargs)
            helper = work/'payload'/'defaults.txt'
            helper.write_bytes(b'new application defaults')
            profile['files'][helper.name] = hashlib.sha256(helper.read_bytes()).hexdigest()
            return profile, work
        with patch.object(self, 'build', revised_build):
            with self.assertRaisesRegex(ValueError, 'use update'):
                self.python_step('install')
            self.assertEqual(self.python_step('update'), 'UPDATED')
            self.assertEqual(self.python_step('update'), 'KEEP')
        self.assertEqual((self.target/'lib/demo-1/defaults.txt').read_text(), 'new application defaults')
        self.assertEqual(self.python_step('remove'), 'REMOVED')

    def test_update_output_separates_versions_from_payload_ids(self):
        self.entries['demo']['version'] = '2.1.0'
        self.python_step('install')
        self.a.app = ['demo']
        self.a.all = False
        self.a.category = None
        self.a.science_root = None
        self.a.repair = False
        self.a.action = 'update'
        self.version = 'new-payload-id'

        def display(plan, verbose=False):
            with (patch.object(m, 'build', self.build), patch.object(m, 'ROOT', self.source),
                  patch.object(m, 'dependencies', return_value=[]),
                  contextlib.redirect_stdout(io.StringIO()) as terminal):
                report, status = m.run(self.a, self.entries, 'rpi', plan=plan)
                self.assertEqual(status, 0)
                m.display(report, verbose=verbose)
            return terminal.getvalue(), report['applications'][0]

        normal, row = display(True)
        self.assertRegex(normal, r'demo\s+2\.1\.0\s+2\.1\.0\s+Payload update')
        self.assertNotIn('new-payload-id', normal)
        self.assertEqual(row['status'], 'READY')
        detailed, _ = display(True, verbose=True)
        self.assertIn('Target payload: new-payload-id', detailed)
        self.assertIn('Interpreter:', detailed)
        self.entries['demo']['version'] = '2.0.9'
        plan, _ = display(True)
        self.assertRegex(plan, r'demo\s+2\.1\.0\s+2\.0\.9\s+Downgrade')
        result, row = display(False)
        self.assertRegex(result, r'demo\s+2\.1\.0\s+2\.0\.9\s+Downgrade')
        self.assertEqual(row['installed_version'], 'new-payload-id')
        repeat, _ = display(True)
        self.assertIn('Unchanged: 1', repeat)
        self.assertNotIn('demo', repeat)

    def test_legacy_version_comes_from_validated_installed_source(self):
        def build(*args, **kwargs):
            profile, work = self.build(*args, **kwargs)
            script = work / 'payload/entry.py'
            script.write_bytes(b'#!/usr/bin/env python3\nVERSION = "1.1.1"\nraise SystemExit(25)\n')
            profile['files']['entry.py'] = hashlib.sha256(script.read_bytes()).hexdigest()
            return profile, work

        with patch.object(m, 'build', build), patch.object(m, 'ROOT', self.source):
            self.assertEqual(m.python_component(self.a, 'demo', self.entries, 'ubuntu', None), 'INSTALLED')
        (self.source / 'entry.py').write_bytes(b'#!/usr/bin/env python3\nVERSION = "1.1.2"\n')
        receipt = m.owned(self.target, 'demo', record=True)
        with patch.object(m, 'ROOT', self.source):
            self.assertEqual(m.application_version(receipt, dict(path='entry.py', version='1.1.2')), '1.1.1')

    def test_extra_user_file_blocks_update_and_removal(self):
        self.python_step('install')
        data = self.target/'lib/demo-1/observations.csv'
        data.write_text('measurement')
        self.version = '2'
        for action in ('update', 'remove'):
            with self.assertRaisesRegex(ValueError, 'installed file list differs'):
                self.python_step(action)
            self.assertEqual(data.read_text(), 'measurement')
            self.assertTrue((self.target/'bin/demo').is_symlink())
            self.assertEqual(m.owned(self.target, 'demo')['version'], '1')

    def test_modified_payload_refuses_removal(self):
        self.python_step('install');(self.target/'bin/demo').write_text('user change')
        with self.assertRaises(Exception):self.python_step('remove')
        self.assertTrue((self.target/'bin/demo').is_symlink())

    def test_failed_python_update_restores_previous_release(self):
        self.python_step('install')
        self.version = '2'
        with patch.object(m, 'stage_python', side_effect=ValueError('injected install failure')):
            with self.assertRaisesRegex(ValueError, 'injected'):
                self.python_step('update')
        self.assertIn('demo-1',os.readlink(self.target/'bin/demo'))
        self.assertEqual(m.owned(self.target,'demo')['version'],'1')

    def test_write_failures_and_interrupt_keep_previous_application(self):
        self.python_step('install')
        self.version = '2'
        write = m.transaction.write_json
        replace = os.replace
        fsync = os.fsync
        original_build = self.build

        def registry_error(path, *args, **kwargs):
            if path == m.statefile(self.target, 'demo'):
                raise OSError(errno.ENOSPC, 'registry full')
            return write(path, *args, **kwargs)

        def launcher_error(source, path):
            if path == self.target/'bin/demo':
                raise PermissionError('launcher replacement failed')
            return replace(source, path)

        def eject(*args, **kwargs):
            profile, work = original_build(*args, **kwargs)
            (work/'payload/entry.py').unlink()
            return profile, work

        def payload_write_error(fd):
            if os.readlink(f'/proc/self/fd/{fd}').endswith('.python-demo-transaction/payload/entry.py'):
                raise OSError(errno.ENOSPC, 'payload write failed')
            return fsync(fd)

        for fault, error in (
            (patch.object(self, 'build', side_effect=eject), FileNotFoundError),
            (patch.object(m.payload, 'contents', side_effect=OSError(errno.EIO, 'source read failed')), OSError),
            (patch.object(m.shutil, 'disk_usage', return_value=shutil._ntuple_diskusage(0, 0, 0)), OSError),
            (patch.object(m, 'stage_python', side_effect=KeyboardInterrupt), KeyboardInterrupt),
            (patch.object(os, 'fsync', side_effect=payload_write_error), OSError),
            (patch.object(m.transaction, 'write_json', side_effect=registry_error), OSError),
            (patch.object(os, 'replace', side_effect=launcher_error), PermissionError),
        ):
            with self.subTest(error=error.__name__), fault, self.assertRaises(error):
                self.python_step('update')
            self.assertIn('demo-1', os.readlink(self.target/'bin/demo'))
            self.assertEqual(m.owned(self.target, 'demo')['version'], '1')
            self.assertFalse(m.transaction.Transaction.path(self.target, 'demo').exists())
        self.assertEqual(self.python_step('update'), 'UPDATED')

    def test_killed_publication_recovers_at_each_durable_boundary(self):
        self.python_step('install')
        journal = m.transaction.Transaction(self.target, 'demo')
        for version, boundary in enumerate(('staging', 'payload', 'launcher', 'receipt'), 2):
            with self.subTest(boundary=boundary):
                self.version = str(version)
                real_stage, real_launcher, write = m.stage_python, m.transaction.Transaction._launcher, m.transaction.write_json

                def stop():
                    os.kill(os.getpid(), signal.SIGKILL)

                def stage(*args):
                    if boundary == 'staging':
                        payload = args[3]
                        payload.mkdir()
                        (payload/'entry.py').write_bytes(b'incomplete')
                        stop()
                    return real_stage(*args)

                def launcher(tx, data, **kwargs):
                    if boundary == 'payload':
                        stop()
                    real_launcher(tx, data, **kwargs)
                    if boundary == 'launcher':
                        stop()

                def publish(path, *args, **kwargs):
                    write(path, *args, **kwargs)
                    if boundary == 'receipt' and path == journal.registry:
                        stop()

                pid = os.fork()
                if pid == 0:
                    with (patch.object(m, 'stage_python', stage),
                          patch.object(m.transaction.Transaction, '_launcher', launcher),
                          patch.object(m.transaction, 'write_json', publish)):
                        self.python_step('update')
                    os._exit(10)
                _, status = os.waitpid(pid, 0)
                self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)
                self.assertTrue(journal.directory.exists())
                args = ['sci_apps.py', 'update', '--app', 'demo', '--target', str(self.target)]
                entries = {'demo': dict(self.entries['demo'], platforms=['rpi'], runtime='system')}
                with (patch.object(sys, 'argv', args), patch.object(m, 'catalog', return_value=entries),
                      patch.object(m, 'build', self.build), patch.object(m, 'system', return_value='rpi'),
                      contextlib.redirect_stdout(io.StringIO())):
                    self.assertEqual(m.main(), 0)
                    self.assertEqual(m.main(), 0)
                self.assertEqual(m.owned(self.target, 'demo')['version'], self.version)
                self.assertFalse(journal.directory.exists())
            self.assertEqual(self.python_step('diagnose'), 'PASS')

    def test_repair_rebuilds_missing_or_damaged_owned_payload(self):
        self.python_step('install')
        command = self.target/'bin/demo'
        runtime = command.resolve().parent
        self.a.repair = True
        command.unlink()
        shutil.rmtree(runtime)
        self.assertEqual(self.python_step('install'), 'REPAIRED')
        command.resolve().write_bytes(b'corrupted')
        self.assertEqual(self.python_step('install'), 'REPAIRED')
        self.assertEqual(self.python_step('install'), 'KEEP')
        command.unlink()
        command.symlink_to('/usr/bin/python3')
        with self.assertRaisesRegex(ValueError, 'symlink does not match'):
            self.python_step('install')
        self.assertEqual(os.readlink(command), '/usr/bin/python3')

    def test_scope_and_verified_snapshot_leave_unrelated_manifests_unchanged(self):
        names = ('filesampler.py', 'pitch.py', 'rgbinfo.py')
        entries = {name: m.catalog()[name] for name in names}
        for entry in entries.values():
            for path in m.paths_for(entry):
                dest = self.source/path
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(m.ROOT/path, dest)

        def snapshot():
            with (contextlib.ExitStack() as stack, patch.object(m, 'ROOT', self.source),
                  patch.object(m.payload, 'contents', wraps=m.payload.contents) as reads):
                operation = m.OperationWork(stack)
                result = [m.build(name, entries[name], 'rpi', None, self.root, operation=operation)[0]['version']
                          for name in names]
                paths = [call.args[1] for call in reads.call_args_list]
                self.assertEqual(len(paths), len(set(paths)))
                return result

        previous = snapshot()
        with (self.source/entries[names[0]]['path']).open('a') as source:
            source.write('\n# Simple patch\n')
        current = snapshot()
        self.assertEqual([a != b for a, b in zip(previous, current)], [True, False, False])
        helper = self.source/'shared/usb-tools/camera_tests_10/cli_input.py'
        with helper.open('a') as source:
            source.write('\n# Shared patch\n')
        self.assertEqual([a != b for a, b in zip(current, snapshot())], [True, True, False])

    def test_optional_failure_keeps_binary_and_continues(self):
        entry=self.native_fixture();before=entry.read_bytes()
        self.python_step('install')
        calls=[]
        args=['sci_apps.py','update','--target',str(self.target),'--app','cam-preview','--app','demo']
        entries=dict(self.entries,**{'cam-preview':dict(rpi=True,native=True)})
        with patch.object(sys,'argv',args),patch.object(m,'ROOT',self.source),patch.object(m,'system',return_value='rpi'),patch.object(m,'catalog',return_value=entries),patch.object(m,'native_build',side_effect=ValueError('compiler failed')),patch.object(m,'dependencies',return_value=[]),patch.object(m,'python_component',side_effect=lambda *a, **kw:calls.append('demo')):
            self.assertEqual(m.main(),2)
        self.assertEqual(calls,['demo', 'demo']);self.assertEqual(entry.read_bytes(),before)
        self.assertEqual(m.native_tree(self.target,m.owned(self.target,'cam-preview')),entry.parent.parent)
        error=self.target/'lib/.sci-apps-v1/cam-preview-last-error.json'
        self.assertIn('compiler failed',error.read_text())
        self.a.action='diagnose'
        with patch.object(m,'native_smoke'),patch.object(m,'native_build'),self.assertRaisesRegex(ValueError,'working binary retained'):
            m.native_component(self.a,'rpi')

    def test_complete_and_total_failure_statuses(self):
        args=['sci_apps.py','install','--target',str(self.target),'--app','cam-preview']
        with patch.object(sys,'argv',args),patch.object(m,'system',return_value='rpi'),patch.object(m,'dependencies',return_value=[]),patch.object(m,'native_component',return_value='INSTALLED') as native:
            self.assertEqual(m.main(),0)
            native.side_effect=ValueError('no compiler')
            self.assertEqual(m.main(),1)

    def test_native_remove_preserves_foreign_data(self):
        self.native_fixture();marker=self.target/'lib/foreign.txt';marker.write_text('keep')
        self.a.action='remove';m.native_component(self.a,'rpi')
        self.assertFalse((self.target/'bin-rpi/cam-preview').is_symlink())
        self.assertEqual(marker.read_text(),'keep')

    def test_native_publish_failure_restores_previous_command(self):
        entry=self.native_fixture();previous=entry.read_bytes()
        (self.source/'license.txt').write_text('fixture license')
        real_temp=tempfile.TemporaryDirectory
        def temp(*args,**kwargs):
            if kwargs.get('dir')=='/dev/shm':kwargs['dir']='/tmp'
            return real_temp(*args,**kwargs)
        def compile_fixture(args,**kwargs):
            if args[:2]==['meson','setup']:
                build=Path(args[2]);(build/'apps').mkdir(parents=True)
                (build/'apps/cam-preview').write_bytes(b'new fixture binary')
            return None
        self.a.action='update'
        for fail_save in (False,True):
            with self.subTest(fail_save=fail_save),patch.object(m,'native_build',return_value=(self.source,'2')),patch.object(m,'native_capacity'),patch.object(m,'stream_build',side_effect=compile_fixture),patch.object(m.tempfile,'TemporaryDirectory',side_effect=temp),patch.object(m,'native_smoke',return_value={},side_effect=None if fail_save else [{},ValueError('loader failure')]),patch.object(m,'save',side_effect=OSError('registry failure') if fail_save else m.save):
                with self.assertRaises((ValueError,OSError)):m.native_component(self.a,'rpi')
            self.assertEqual(entry.read_bytes(),previous)
            self.assertEqual((self.target/'bin-rpi/cam-preview').resolve(),entry)
            self.assertEqual(m.owned(self.target,'cam-preview')['version'],'1')
            self.assertFalse((self.target/'lib/cam-preview-2').exists())

    def test_native_executable_manifest_permissions(self):
        work=self.root/'work';work.mkdir()
        profile,_=self.build(None,work)
        source=work/'payload';helper=source/'helper';helper.write_bytes(b'native fixture')
        profile['files']['helper']=hashlib.sha256(helper.read_bytes()).hexdigest()
        profile['native_executables']=['helper']
        manifest=work/'profile.json';manifest.write_text(json.dumps(profile))
        self.assertEqual(m.payload.read_profile(manifest)['native_executables'],['helper'])
        installed=self.root/'runtime';shutil.copytree(source,installed)
        entry=installed/'entry.py';entry.write_bytes(entry.read_bytes().replace(b'#!/usr/bin/env python3',b'#!/usr/bin/python3',1));entry.chmod(0o755)
        (installed/'helper').chmod(0o755)
        m.payload.validate(profile,installed,installed=True)
        (installed/'helper').chmod(0o644)
        with self.assertRaisesRegex(ValueError,'permissions'):m.payload.validate(profile,installed,installed=True)
        profile['native_executables']=['../escape'];manifest.write_text(json.dumps(profile))
        with self.assertRaises(ValueError):m.payload.read_profile(manifest)

    def test_digest_reuse_checks_changes_with_preserved_mtime(self):
        work = self.root/'work'
        work.mkdir()
        profile, _ = self.build(None, work)
        installed = work/'payload'
        entry = installed/'entry.py'
        entry.write_bytes(entry.read_bytes().replace(b'#!/usr/bin/env python3',b'#!/usr/bin/python3',1))
        entry.chmod(0o755)
        shared = installed/'common.txt'
        shared.write_text('before')
        profile['files'][shared.name] = hashlib.sha256(shared.read_bytes()).hexdigest()
        before = shared.stat()
        verified = {}
        m.payload.validate(profile,installed,installed=True,verified=verified)
        shared.write_text('edited')
        os.utime(shared,ns=(before.st_atime_ns,before.st_mtime_ns))
        with self.assertRaisesRegex(ValueError,'checksum mismatch'):
            m.payload.validate(profile,installed,installed=True,verified=verified)

    def test_shared_file_reference_requires_matching_ordinary_file(self):
        source = self.root/'resource.txt'
        source.write_bytes(b'configuration')
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        destination = self.root/'staged.txt'
        alias = self.root/'alias.txt'
        alias.symlink_to(source)
        self.assertFalse(m.payload.link_shared(alias,destination,digest,self.root,os.geteuid()))
        self.assertFalse(m.payload.link_shared(source,destination,'0'*64,self.root,os.geteuid()))
        source.chmod(0o755)
        self.assertFalse(m.payload.link_shared(source,destination,digest,self.root,os.geteuid()))
        self.assertFalse(destination.exists())
        source.chmod(0o644)
        self.assertTrue(m.payload.link_shared(source,destination,digest,self.root,os.geteuid()))
        self.assertTrue(os.path.samefile(source,destination))

    def test_plan_and_overlap(self):
        self.a.plan=True
        with patch.object(m,'native_build',return_value=(self.source,'2')), patch.object(m,'native_capacity'):
            m.native_component(self.a,'rpi')
        self.assertFalse(self.target.exists())
        args=['sci_apps.py','install','--target',str(m.ROOT/'unsafe'),'--app','cam-preview','--plan']
        with patch.object(sys,'argv',args),patch.object(m,'system',return_value='rpi'),self.assertRaisesRegex(ValueError,'overlapping'):
            m.main()


    def test_missing_link_repair_preserves_payload_and_rejects_foreign_command(self):
        self.assertEqual(self.python_step('install'),'INSTALLED')
        profile = m.owned(self.target,'demo')
        command = self.target/'bin/demo'
        release = command.resolve()
        command.unlink()
        self.assertEqual(m.repair_link(self.target,profile,True),'READY')
        self.assertFalse(command.exists())
        self.assertEqual(m.repair_link(self.target,profile,False),'REPAIRED')
        self.assertEqual(command.resolve(),release)
        command.unlink()
        command.write_text('independent command')
        with self.assertRaisesRegex(ValueError,'missing or foreign'):
            m.repair_link(self.target,profile,False)
        self.assertEqual(command.read_text(),'independent command')

    def test_all_managed_diagnosis_update_and_approved_removal(self):
        self.python_step('install')
        unmanaged = self.target/'bin/other'
        unmanaged.write_text('keep')
        entries = dict(self.entries,other=dict(path='other.py',rpi=False))
        with (patch.object(m,'ROOT',self.source), patch.object(m,'system',return_value='rpi'),
              patch.object(m,'catalog',return_value=entries), patch.object(m,'dependencies',return_value=[]),
              patch.object(m,'build',self.build)):
            for action, options, expect in [
                ('diagnose',[],'PASS '),('update',[],'Unchanged: 1'),('remove',['--plan'],'READY ')
            ]:
                args = ['sci_apps.py',action,'--target',str(self.target),'--all',*options]
                report = io.StringIO()
                with patch.object(sys,'argv',args), contextlib.redirect_stdout(report):
                    self.assertEqual(m.main(),0)
                self.assertIn(expect,report.getvalue())
                self.assertNotIn('other',report.getvalue())
                self.assertTrue((self.target/'bin/demo').is_symlink())
            args = ['sci_apps.py','remove','--target',str(self.target),'--all']
            with patch.object(sys,'argv',args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                m.main()
            self.assertTrue((self.target/'bin/demo').is_symlink())
            with patch.object(sys,'argv',[*args,'--approve-all']), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(m.main(),0)
            self.assertFalse((self.target/'bin/demo').exists())
            self.assertEqual(unmanaged.read_text(),'keep')

    def test_update_explicit_unmanaged_does_not_install(self):
        args = ['sci_apps.py','update','--target',str(self.target),'--app','demo']
        with (patch.object(sys,'argv',args), patch.object(m,'system',return_value='rpi'),
              patch.object(m,'catalog',return_value=self.entries),
              patch.object(m,'python_component') as component, contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(m.main(),1)
        component.assert_not_called()
        self.assertFalse(self.target.exists())

    def test_ubuntu_update_reuses_recorded_science_root(self):
        self.python_step('install')
        root = self.root/'mamba'
        environment = root/'envs/science'
        (environment/'conda-meta').mkdir(parents=True)
        profile = m.owned(self.target,'demo')
        profile.update(environment='science',interpreter=str(environment/'bin/python3'))
        m.save(self.target,profile)
        args = ['sci_apps.py','update','--all','--target',str(self.target)]
        with (patch.object(sys,'argv',args), patch.object(m,'system',return_value='ubuntu'),
              patch.object(m,'catalog',return_value=self.entries), patch.object(m,'dependencies',return_value=[]),
              patch.object(m,'python_component',return_value='KEEP') as component,
              patch.object(m,'science_root') as discover, contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(m.main(),0)
        discover.assert_not_called()
        self.assertEqual(component.call_args.args[-1],root)

    def test_platform_detection_uses_os_and_board(self):
        release, model = self.root/'os-release', self.root/'model'
        release.write_text('ID=ubuntu\nVERSION_CODENAME=noble\n')
        self.assertEqual(m.system(release,model),'ubuntu')
        release.write_text('ID=debian\nVERSION_CODENAME="trixie"\n')
        model.write_bytes(b'Raspberry Pi 5 Model B\x00')
        self.assertEqual(m.system(release,model),'rpi')
        model.write_text('Different board')
        with self.assertRaisesRegex(ValueError,'supported hosts'):
            m.system(release,model)

    def test_catalog_platform_and_category_selection(self):
        entries = m.catalog()
        self.assertTrue(all((m.ROOT / entry['path']).exists() for entry in entries.values()))
        self.assertEqual(set(entries['cam-preview']['build_packages']),set(m.preview_deps.PACKAGES))
        expected = {
            'rpi': {'cam-preview','ct-hysteresis-usb.py','ct-settling-usb.py','ct-sweep-usb.py','vrecorder-usb.py'},
            'ubuntu': {name for name,e in entries.items() if e['rpi'] or e['platforms']==['windows']}
        }
        for platform, excluded in expected.items():
            a = argparse.Namespace(all=True,action='install',app=[],category=None,no_cam_preview=False)
            selected, records = m.selection(a,entries,platform)
            self.assertEqual(set(selected),set(entries)-excluded)
            self.assertEqual({row['name'] for row in records},excluded)
        self.assertNotIn('cam-preview',m.selection(a,entries,'rpi')[0])
        a.with_cam_preview = True
        self.assertIn('cam-preview',m.selection(a,entries,'rpi')[0])
        a.no_cam_preview = True
        self.assertNotIn('cam-preview',m.selection(a,entries,'rpi')[0])
        a.all, a.category = False, 'analysis'
        selected,_ = m.selection(a,entries,'rpi')
        self.assertIn('roi-camera-rpi.py',selected)
        self.assertIn('imgprof.py',selected)
        self.assertNotIn('video-retime.py',selected)
        self.assertEqual(m.runtime(entries['imgprof.py'],'rpi',None),('lab314','/opt/lab314/bin/python3'))
        self.assertEqual(m.runtime(entries['roi-camera-rpi.py'],'rpi',None),('rpi','/opt/rpi/bin/python3'))

    def test_native_plan_lists_unavailable_packages_without_writing(self):
        args = ['sci_apps.py','install','--app','cam-preview','--target',str(self.target),'--dry-run','--json']
        self.provision.return_value = {'requested': ['meson'], 'install': [], 'index_refresh_required': True}
        with (patch.object(sys,'argv',args), patch.object(m,'system',return_value='rpi'),
              patch.object(m,'native_capacity'), patch.object(m,'native_compile') as compile_native,
              contextlib.redirect_stdout(io.StringIO()) as out):
            self.assertEqual(m.main(),0)
        row = json.loads(out.getvalue())['applications'][0]
        self.assertEqual(row['status'],'READY')
        self.assertEqual(row['system_packages'],self.provision.return_value)
        self.provision.assert_called_once_with(plan=True)
        compile_native.assert_not_called()
        self.assertFalse(self.target.exists())

    def test_preview_diagnosis_and_removal_never_clean_packages(self):
        with (patch.object(m,'system',return_value='rpi'), patch.object(m.preview_deps,'cleanup') as clean,
              contextlib.redirect_stdout(io.StringIO()) as out):
            for action, options in [('diagnose',['--all']), ('remove',['--app','cam-preview']),
                                     ('remove',['--all','--approve-all'])]:
                with patch.object(sys,'argv',['sci_apps.py',action,'--target',str(self.target),*options]):
                    self.assertEqual(m.main(),0)
        self.assertIn('OPTIONAL NOT INSTALLED',out.getvalue())
        self.provision.assert_not_called()
        clean.assert_not_called()

    def test_cleanup_is_a_separate_pi_only_command(self):
        args = ['sci_apps.py','remove','--remove-build-deps']
        with (contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()),
              patch.object(m.preview_deps,'cleanup',return_value={'remove': [], 'retain': {}}) as clean):
            for platform, options in [('ubuntu',['--plan']), ('rpi',['--all','--approve-all'])]:
                with (patch.object(sys,'argv',[*args,*options]), patch.object(m,'system',return_value=platform),
                      self.assertRaises(SystemExit)):
                    m.main()
            clean.assert_not_called()
            with patch.object(sys,'argv',[*args,'--dry-run']), patch.object(m,'system',return_value='rpi'):
                self.assertEqual(m.main(),0)
            clean.assert_called_once_with(plan=True,approved=False)

    def test_machine_readable_plan_and_missing_interpreter(self):
        args = ['sci_apps.py','install','--target',str(self.target),'--app','roi-info.py','--plan','--json']
        with (patch.object(sys,'argv',args), patch.object(m,'system',return_value='ubuntu'),
              patch.object(m,'science_root',return_value=self.root/'missing'),
              contextlib.redirect_stdout(io.StringIO()) as out):
            self.assertEqual(m.main(),1)
        report = json.loads(out.getvalue())
        self.assertEqual(report['schema'],1)
        self.assertEqual(report['selected_count'],1)
        self.assertEqual(report['applications'][0]['status'],'MISSING DEPENDENCY')
        self.assertIn('does not contain',report['applications'][0]['dependencies'][0]['detail'])
        self.assertFalse(self.target.exists())

    def test_probe_distinguishes_missing_module_and_invalid_interpreter(self):
        checks = m.payload.python_checks('system','/usr/bin/python3',('json','__missing_sci_test__'),self.root)
        self.assertEqual([check[1] for check in checks],['available','available','missing'])
        fake = self.root/'bin/python3'
        fake.parent.mkdir()
        fake.symlink_to('/usr/bin/python3')
        checks = m.payload.python_checks('science',str(fake),(),self.root)
        self.assertEqual(checks[0][1],'incompatible')
        self.assertIn('runtime prefix',checks[0][2])

    def test_permissions_are_checked_before_interactive_planning(self):
        self.target.mkdir(mode=0o555)
        args = ['sci_apps.py', 'install', '--target', str(self.target)]
        with (patch.object(sys, 'argv', args), patch.object(m, 'system', return_value='rpi'),
              patch.object(sys.stdin, 'isatty', return_value=True),
              contextlib.redirect_stdout(io.StringIO()) as screen,
              patch.object(screen, 'isatty', return_value=True),
              patch('builtins.input', return_value='1'),
              patch.object(m.os, 'access', return_value=False),
              patch.object(m, 'run') as prepare):
            with self.assertRaisesRegex(PermissionError, r'Write access required.*--plan'):
                m.main()
        prepare.assert_not_called()
        self.assertEqual(list(self.target.iterdir()), [])

    def test_unprivileged_menu_can_list_and_prepare_a_read_only_plan(self):
        args = ['sci_apps.py', 'install', '--target', str(self.target)]
        report = object()
        with (patch.object(sys, 'argv', args), patch.object(m, 'system', return_value='rpi'),
              patch.object(sys.stdin, 'isatty', return_value=True),
              contextlib.redirect_stdout(io.StringIO()) as screen,
              patch.object(screen, 'isatty', return_value=True),
              patch('builtins.input', side_effect=['4', 'p', '1']),
              patch.object(m, 'require_write_access') as require_write,
              patch.object(m, 'run', return_value=(report, 0)) as run,
              patch.object(m, 'display') as display):
            self.assertEqual(m.main(), 0)
        require_write.assert_not_called()
        run.assert_called_once()
        self.assertTrue(run.call_args.kwargs['plan'])
        display.assert_called_once_with(report, verbose=False)
        self.assertIn('roiapps.py', screen.getvalue())
        self.assertFalse(self.target.exists())

    def test_system_python_launcher_lifecycle_and_platform_filtering(self):
        entries = m.catalog()
        self.a.app = ['spi']
        self.a.repair = False
        for action, expected in (('install', 'INSTALLED'), ('diagnose', 'PASS'), ('update', 'KEEP')):
            self.a.action = action
            self.assertEqual(m.python_component(self.a, 'spi', entries, 'ubuntu', None), expected)
        installed = self.target / 'bin/spi'
        self.assertEqual(subprocess.check_output([installed, '--version'], text=True).strip(),
                         'spi ' + entries['spi']['version'])
        runtime = m.release_path(self.target, m.owned(self.target, 'spi'))
        expected = {'spi', 'roi-info.py'}
        (self.target / 'bin/path-only').symlink_to('/usr/bin/true')
        for name in ('roi-info.py', 'camera-rpi.py'):
            self.python_step('install')
            profile = m.owned(self.target, 'demo')
            if name == 'camera-rpi.py':
                profile['category'] = 'bin-rpi'
            profile['name'] = name
            command = m.release_path(self.target, profile)
            m.release_path(self.target, m.owned(self.target, 'demo')).rename(command)
            folder = self.target / profile['category']
            folder.mkdir(exist_ok=True)
            (folder / name).symlink_to(f"../lib/{command.name}/entry.py")
            m.save(self.target, profile)
            (self.target / 'bin/demo').unlink()
            m.statefile(self.target, 'demo').unlink()
        with patch.object(m.launcher, 'HERE', runtime / 'scripts/install'):
            self.assertEqual(set(m.launcher.linux_applications(self.target, 'ubuntu')), expected)
            self.assertEqual(set(m.launcher.linux_applications(self.target, 'rpi')), expected | {'camera-rpi.py'})
            (self.target / 'bin/roi-info.py').unlink()
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(set(m.launcher.linux_applications(self.target, 'ubuntu')), {'spi'})
            self.assertIn('missing or foreign', stderr.getvalue())
        self.a.action = 'remove'
        self.assertEqual(m.python_component(self.a, 'spi', entries, 'ubuntu', None), 'REMOVED')
        self.assertFalse(installed.is_symlink())
        self.assertFalse(runtime.exists())

    def test_launcher_passes_literal_arguments_and_returns_to_menu(self):
        base = ['--input', 'data with spaces.png', ';echo only-an-argument', '--debug']
        entry = dict(m.catalog()['roi-info.py'], command=['/managed/bin/roi-info.py'], installed='id')
        parser = argparse.ArgumentParser()
        m.launcher.add_arguments(parser)
        options = parser.parse_args(['--cwd', str(self.root), 'run', 'roi-info.py', *base])
        calls = []

        def run(name, command, arguments, cwd):
            calls.append((name, command, arguments, cwd))
            return 7

        with (contextlib.redirect_stdout(io.StringIO()) as stdout,
              contextlib.redirect_stderr(io.StringIO()) as stderr):
            self.assertEqual(m.launcher.dispatch(options, lambda: {entry['name']: entry}, run), 7)
        self.assertEqual(calls, [('roi-info.py', [*entry['command'], *base], base, self.root)])
        self.assertIn('Launching in', stdout.getvalue())
        self.assertIn('exit status 7', stderr.getvalue())
        with (patch('builtins.input', side_effect=['s', 'ROI', '1', '--input "data with spaces.png"', '0']),
              contextlib.redirect_stdout(io.StringIO()) as stdout,
              contextlib.redirect_stderr(io.StringIO())):
            self.assertEqual(m.launcher.menu(lambda: {entry['name']: entry}, self.root, run), 0)
        self.assertEqual(calls[-1][2], base[:2])
        self.assertEqual(stdout.getvalue().count('Scientific Imaging |'), 2)
        self.assertNotEqual(Path.cwd(), self.root)

    def test_launcher_main_menu_adapts_to_terminal_width(self):
        entry = m.catalog()['roi-info.py']
        actions = ['a. All installed', 's. Search', 'w. Working directory',
                   'c. Change directory', '0. Exit']
        cwd = self.root / 'a measurement working directory' / 'another folder'
        for width, action_rows in ((32, 5), (48, 3), (80, 2), (120, 1)):
            with (self.subTest(width=width),
                  patch.object(m.launcher.shutil, 'get_terminal_size', return_value=os.terminal_size((width, 24))),
                  patch('builtins.input', return_value='0'), contextlib.redirect_stdout(io.StringIO()) as out):
                self.assertEqual(m.launcher.menu(lambda: {entry['name']: entry}, cwd, None), 0)
                lines = out.getvalue().splitlines()
                self.assertTrue(all(len(line) <= width for line in lines), lines)
                self.assertIn('3. ROI Tools (1)', lines)
                rows = lines[-action_rows:]
                self.assertEqual([action.strip() for row in rows for action in row.split('   ') if action.strip()],
                                 actions)
                self.assertTrue(all(row == row.rstrip() for row in rows))

    def test_bulk_update_installs_and_refreshes_offline_manuals(self):
        self.python_step('install')
        launcher_entries = {name: m.catalog()[name] for name in ('spi', 'spi-docs')}
        entries = {
            'demo': dict(self.entries['demo'], platforms=['ubuntu'], runtime='system'),
            **launcher_entries,
        }
        for entry in launcher_entries.values():
            for asset in m.paths_for(entry):
                dest = self.source / asset
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.suffix == '.pdf':
                    dest.write_bytes(b'%PDF-1.7\nSynthetic offline manual fixture\n')
                else:
                    shutil.copyfile(m.ROOT / asset, dest)
        original_build = m.build

        def build(name, entry, platform, root, work, *, operation=None):
            if name == 'demo':
                return self.build(name, entry, platform, root, work)
            return original_build(name, entry, platform, root, work, operation=operation)

        def call(action, *args, expected=0):
            command = ['sci_apps.py', action, '--target', str(self.target), *args]
            with (patch.object(sys, 'argv', command), contextlib.redirect_stdout(io.StringIO()) as out,
                  contextlib.redirect_stderr(io.StringIO())):
                self.assertEqual(m.main(), expected, out.getvalue())
            return out.getvalue()

        menu = self.root / 'desktop-applications'
        menu.mkdir(mode=0o755)
        exe = self.target / 'bin/spi-docs'
        foreign = menu / 'scientific-imaging-color-calibration.desktop'
        environment = dict(os.environ, SSH_CONNECTION="synthetic test")
        with (patch.object(m.desktop, 'LINUX_PREFIX', self.target), patch.object(m.desktop, 'LINUX_MENU', menu),
              patch.object(m, 'ROOT', self.source), patch.object(m, 'system', return_value='ubuntu'),
              patch.object(m, 'catalog', return_value=entries), patch.object(m, 'build', build)):
            call('update', '--all', '--plan')
            self.assertFalse(exe.exists())
            self.assertEqual(list(menu.iterdir()), [])
            self.assertRegex(call('update', '--all'), r'spi-docs\s+-\s+\S+\s+Install')
            self.assertEqual(subprocess.check_output([exe, '--version'], env=environment, text=True).strip(),
                             'spi-docs ' + m.SUITE_VERSION)
            for name in ('manual', 'color'):
                output = subprocess.check_output([exe, name], env=environment, text=True).strip()
                path = Path(output)
                self.assertTrue(path.is_relative_to(self.target))
                self.assertTrue(path.is_file())
                self.assertIn(m.SUITE_VERSION, path.name)
            self.assertEqual(len(list(menu.glob('*.desktop'))), 2)
            fake_bin = self.root / 'viewer'
            fake_bin.mkdir(mode=0o755)
            log = fake_bin / 'opened.txt'
            opener = fake_bin / 'xdg-open'
            opener.write_text('#!/bin/sh\nprintf "%s\\n" "$1" > "$SPI_TEST_OPENED"\n')
            opener.chmod(0o755)
            graphical = dict(os.environ, PATH=str(fake_bin), DISPLAY=':synthetic',
                             SPI_TEST_OPENED=str(log))
            for key in ('SSH_CONNECTION', 'SSH_CLIENT', 'SSH_TTY'):
                graphical.pop(key, None)
            self.assertEqual(subprocess.check_output([exe, 'color'], env=graphical, text=True), '')
            self.assertEqual(Path(log.read_text().strip()), path)
            help_text = subprocess.check_output([exe, '--help'], env=environment, text=True)
            self.assertIn('{manual,color}', help_text)
            old_release = m.release_path(self.target, m.owned(self.target, 'spi-docs'))
            for asset in entries['spi-docs']['payload_files']:
                if asset.endswith('.pdf'):
                    (self.source / asset).write_bytes(b'%PDF-1.7\nUpdated synthetic offline manual fixture\n')
            self.assertRegex(call('update', '--all'), r'spi-docs\s+\S+\s+\S+\s+Payload update')
            self.assertFalse(old_release.exists())
            self.assertEqual(len(list(menu.glob('*.desktop'))), 2)
            with patch.object(m, 'engine', side_effect=ValueError('payload removal refused')):
                self.assertIn('payload removal refused', call('remove', '--app', 'spi-docs', expected=1))
            self.assertTrue(exe.exists())
            self.assertEqual(len(list(menu.glob('*.desktop'))), 2)
            foreign.write_text('user-managed shortcut', encoding='utf-8')
            self.assertIn('REMOVED              spi-docs', call('remove', '--app', 'spi-docs'))
            self.assertFalse(exe.exists())
            self.assertEqual(list(menu.iterdir()), [foreign])
            self.assertEqual(foreign.read_text(encoding='utf-8'), 'user-managed shortcut')

    def test_interactive_shows_plan_and_cancels(self):
        args = ['sci_apps.py','install','--target',str(self.target)]
        with (patch.object(sys,'argv',args),patch.object(m,'system',return_value='rpi'),
              patch.object(sys.stdin,'isatty',return_value=True),
              contextlib.redirect_stdout(io.StringIO()) as screen,
              patch.object(screen,'isatty',return_value=True),
              patch('builtins.input',side_effect=['','n']) as answer,
              patch.object(m,'dependencies',return_value=[]),
              patch.object(m,'python_component',return_value='READY'),
              patch.object(m,'native_component',return_value='READY')):
            self.assertEqual(m.main(),0)
        self.assertIn('Install standard applications (recommended)',screen.getvalue())
        self.assertIn('To be installed:',screen.getvalue())
        self.assertIn('Apply this installation plan',answer.call_args.args[0])
        self.assertFalse(self.target.exists())

    def test_interactive_can_select_category_and_described_application(self):
        entries=m.catalog()
        a = argparse.Namespace(action='install',target=self.target,app=[],all=False,category=None)
        with patch('builtins.input',side_effect=['2','2']), contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(m.prompt(a,entries,'rpi'))
        self.assertEqual(a.category,'calibration')
        selection = str(list(entries).index('imgprof.py')+1)
        with (patch('builtins.input',side_effect=['3',selection]),
              contextlib.redirect_stdout(io.StringIO()) as screen):
            self.assertTrue(m.prompt(a,entries,'rpi'))
        self.assertEqual(a.app,['imgprof.py'])
        self.assertIn('Image profiles',screen.getvalue())
        self.assertIn('unsupported on this host',screen.getvalue())

    def test_interactive_maintenance_menus_and_bulk_removal_preview(self):
        self.python_step('install')
        for action, expected in [('update','READY'), ('diagnose','PASS'), ('remove','READY')]:
            with self.subTest(action=action):
                args = ['sci_apps.py',action,'--target',str(self.target)]
                answers = ['1'] if action == 'diagnose' else ['1','n']
                with (patch.object(sys,'argv',args), patch.object(m,'ROOT',self.source),
                      patch.object(m,'system',return_value='ubuntu'),
                      patch.object(m,'catalog',return_value=self.entries),
                      patch.object(m,'dependencies',return_value=[]),
                      patch.object(m,'python_component',return_value=expected) as component,
                      patch.object(sys.stdin,'isatty',return_value=True),
                      contextlib.redirect_stdout(io.StringIO()) as screen,
                      patch.object(screen,'isatty',return_value=True),
                      patch('builtins.input',side_effect=answers)):
                    self.assertEqual(m.main(),0)
                    self.assertEqual(component.call_args.args[0].plan,action != 'diagnose')
                self.assertIn(f'{action.capitalize()} all installed applications',screen.getvalue())
                self.assertIn('1 installed',screen.getvalue())
                self.assertIn('Elapsed time: ',screen.getvalue())
                self.assertNotIn('PENDING',screen.getvalue())
                self.assertTrue((self.target/'bin/demo').is_symlink())

    def test_menu_lists_names_only_on_request_and_returns(self):
        self.python_step('install')
        args = argparse.Namespace(action='update',target=self.target,app=[],all=False,category=None)
        with (patch('builtins.input',side_effect=['0']),
              contextlib.redirect_stdout(io.StringIO()) as screen):
            self.assertFalse(m.prompt(args,self.entries,'ubuntu'))
        self.assertNotIn('demo',screen.getvalue())
        with (patch('builtins.input',side_effect=['4','0']),
              contextlib.redirect_stdout(io.StringIO()) as screen):
            self.assertFalse(m.prompt(args,self.entries,'ubuntu'))
        self.assertIn('demo [installed]',screen.getvalue())

    def test_wrapper_requires_scope_when_noninteractive(self):
        for action in ('install','diagnose','update','remove'):
            with self.subTest(action=action):
                root_command = m.ROOT/(action+'.sh')
                result = subprocess.run([root_command,'--target',str(self.target)],cwd='/',
                                        stdin=subprocess.DEVNULL,capture_output=True,text=True)
                self.assertEqual(result.returncode,2,result.stderr)
                self.assertIn(f'argumentless {action} requires a terminal',result.stderr)
                version = subprocess.check_output([root_command,'--version'],cwd='/',text=True)
                self.assertIn(m.INSTALLER_VERSION, version)
        self.assertFalse(self.target.exists())

    def test_multiple_managed_apps_share_normal_entry_point(self):
        entries = dict(self.entries,other=dict(path='other.py',rpi=False))
        def build(name,*args,**kwargs):
            profile,source = self.build(name,*args)
            resource = source/'payload/common.txt'
            resource.write_text('a shared resource')
            profile['files'][resource.name] = hashlib.sha256(resource.read_bytes()).hexdigest()
            return dict(profile,name=name),source
        args = ['sci_apps.py','install','--target',str(self.target),'--all']
        with (patch.object(m,'ROOT',self.source), patch.object(m,'system',return_value='rpi'),
              patch.object(m,'catalog',return_value=entries), patch.object(m,'dependencies',return_value=[]),
              patch.object(m,'build',build), patch.object(sys,'argv',args),
              contextlib.redirect_stdout(io.StringIO()) as out):
            self.assertEqual(m.main(),0)
            self.assertEqual(m.main(),0)
        self.assertIn('Installed: 2',out.getvalue())
        self.assertIn('Unchanged: 2',out.getvalue())
        for name in entries:
            link=self.target/'bin'/name
            self.assertEqual(os.readlink(link),'../lib/'+name+'-1/entry.py')
            result=subprocess.check_output([link],cwd='/',text=True)
            self.assertEqual(result.strip(),'demo')
        first = self.target/'lib/demo-1/common.txt'
        other = self.target/'lib/other-1/common.txt'
        self.assertTrue(os.path.samefile(first, other))
        self.version = '2'
        with (patch.object(m,'ROOT',self.source), patch.object(m,'system',return_value='rpi'),
              patch.object(m,'catalog',return_value=entries), patch.object(m,'dependencies',return_value=[]),
              patch.object(m,'build',build),
              patch.object(sys,'argv',['sci_apps.py','update','--target',str(self.target),'--app','demo']),
              contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(m.main(),0)
        first = self.target/'lib/demo-2/common.txt'
        self.assertTrue(os.path.samefile(first, other))
        with (patch.object(m,'ROOT',self.source), patch.object(m,'system',return_value='rpi'),
              patch.object(m,'catalog',return_value=entries), patch.object(m,'dependencies',return_value=[]),
              patch.object(sys,'argv',['sci_apps.py','remove','--target',str(self.target),'--app','demo']),
              contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(m.main(),0)
        self.assertEqual(other.read_text(),'a shared resource')
        self.assertFalse(first.exists())
        self.assertEqual(other.stat().st_nlink,1)


if __name__=='__main__':unittest.main()
