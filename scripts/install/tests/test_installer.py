"""Small camera-free lifecycle/failure checks; all fixtures are disposable."""
import argparse
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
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
        temp=tempfile.TemporaryDirectory(dir='/tmp');self.addCleanup(temp.cleanup)
        self.root=Path(temp.name);self.source=self.root/'source';self.source.mkdir()
        self.target=self.root/'sci'
        self.a=argparse.Namespace(action='install',target=self.target,plan=False)
        self.version='1'
        self.entries={'demo':dict(path='app/entry.py',rpi=False)}

    def build(self,*args):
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
            m.python_component(self.a,'demo',self.entries,'ubuntu',None)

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
        self.assertIn('demo-2',os.readlink(link));self.python_step('remove')
        self.assertEqual(marker.read_text(),'keep');self.assertFalse(link.is_symlink())

    def test_modified_payload_refuses_removal(self):
        self.python_step('install');(self.target/'bin/demo').write_text('user change')
        with self.assertRaises(Exception):self.python_step('remove')
        self.assertTrue((self.target/'bin/demo').is_symlink())

    def test_failed_python_update_restores_previous_release(self):
        self.python_step('install');self.version='2';engine=m.engine
        def fault(profile,source,target,action,work):
            if action=='install' and profile['version']=='2':raise ValueError('injected install failure')
            return engine(profile,source,target,action,work)
        with patch.object(m,'engine',side_effect=fault),self.assertRaises(ValueError):self.python_step('update')
        self.assertIn('demo-1',os.readlink(self.target/'bin/demo'))
        self.assertEqual(m.owned(self.target,'demo')['version'],'1')

    def test_optional_failure_keeps_binary_and_continues(self):
        entry=self.native_fixture();before=entry.read_bytes()
        calls=[]
        args=['sci_apps.py','update','--target',str(self.target),'--app','cam-preview','--app','demo']
        entries=dict(self.entries,**{'cam-preview':dict(rpi=True,native=True)})
        with patch.object(sys,'argv',args),patch.object(m,'ROOT',self.source),patch.object(m,'system',return_value='rpi'),patch.object(m,'catalog',return_value=entries),patch.object(m,'native_build',side_effect=ValueError('compiler failed')),patch.object(m,'python_component',side_effect=lambda *a:calls.append('demo')):
            self.assertEqual(m.main(),2)
        self.assertEqual(calls,['demo']);self.assertEqual(entry.read_bytes(),before)
        self.assertEqual(m.native_tree(self.target,m.owned(self.target,'cam-preview')),entry.parent.parent)
        error=self.target/'lib/.sci-apps-v1/cam-preview-last-error.json'
        self.assertIn('compiler failed',error.read_text())
        self.a.action='diagnose'
        with patch.object(m,'native_smoke'),patch.object(m,'native_build'),self.assertRaisesRegex(ValueError,'working binary retained'):
            m.native_component(self.a,'rpi')

    def test_complete_and_total_failure_statuses(self):
        args=['sci_apps.py','install','--target',str(self.target),'--app','cam-preview']
        with patch.object(sys,'argv',args),patch.object(m,'system',return_value='rpi'),patch.object(m,'native_component') as native:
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
            with self.subTest(fail_save=fail_save),patch.object(m,'native_build',return_value=(self.source,'2')),patch.object(m.subprocess,'run',side_effect=compile_fixture),patch.object(m.tempfile,'TemporaryDirectory',side_effect=temp),patch.object(m,'native_smoke',side_effect=None if fail_save else [None,ValueError('loader failure')]),patch.object(m,'save',side_effect=OSError('registry failure') if fail_save else m.save):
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

    def test_plan_and_overlap(self):
        self.a.plan=True
        with patch.object(m,'native_build',return_value=(self.source,'2')):m.native_component(self.a,'rpi')
        self.assertFalse(self.target.exists())
        args=['sci_apps.py','install','--target',str(m.ROOT/'unsafe'),'--app','cam-preview','--plan']
        with patch.object(sys,'argv',args),patch.object(m,'system',return_value='rpi'),self.assertRaisesRegex(ValueError,'overlapping'):
            m.main()


if __name__=='__main__':unittest.main()
