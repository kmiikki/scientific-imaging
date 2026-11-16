"""Camera-free Bash step and release contract tests on the development host."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

INSTALL = Path(__file__).resolve().parents[1]


class AppTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir='/tmp')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root/'source/app'
        self.src.mkdir(parents=True)
        self.target = self.root/'sci'
        self.entry = self.src/'entry.py'
        self.entry.write_text('#!/usr/bin/env python3\nimport sys\nprint("demo 1" if "--version" in sys.argv else sys.executable)\n')
        self.helper = self.src/'private.py'
        self.helper.write_text('VALUE = 1\n')
        self.profile = self.root/'demo.json'
        self.data = dict(name='demo',version='1',category='bin',source='app',entry='entry.py',
                         environment='system',interpreter='/usr/bin/python3',dependencies=['json'],
                         import_root='modules',verify_imports=[],version_output='demo 1',
                         files={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (self.entry,self.helper)})
        self.link = self.target/'bin/demo'
        self.env=dict(os.environ, PATH='/usr/bin:/bin',HOME=str(self.root),CONDA_PREFIX='')
        self.env.pop('PYTHONPATH',None)

    def step(self,*args,ok=True,verify=False):
        self.profile.write_text(json.dumps(self.data))
        cmd='verify_sci_apps.sh' if verify else 'install_sci_apps.sh'
        result=subprocess.run(['bash',str(INSTALL/cmd),'--source',str(self.src.parent),
                               '--target',str(self.target),'--profile',str(self.profile),*args],
                               input='',capture_output=True,text=True,env=self.env)
        self.assertEqual(result.returncode==0,ok,result.stdout+result.stderr)
        return result

    def install(self):
        return self.step('--approve','demo')

    def test_plan_and_refusal(self):
        self.step('--plan')
        self.step(ok=False)
        self.step('--approve','different',ok=False)
        self.assertFalse(self.target.exists())

    def test_layout_and_reinstall(self):
        old=self.entry.read_bytes()
        self.install()
        self.assertEqual({p.name for p in self.target.iterdir()},{'bin','lib','bin-rpi'})
        self.assertTrue(all(p.stat().st_mode & 0o777 == 0o755 for p in self.target.iterdir()))
        self.assertEqual(self.link.read_bytes().partition(b'\n')[2],old.partition(b'\n')[2])
        self.assertEqual(self.entry.read_bytes(),old)
        self.assertEqual(subprocess.check_output([self.link]).strip(),b'/usr/bin/python3')
        body=self.target/'lib/demo-1/private.py'
        self.assertEqual(body.read_bytes(),self.helper.read_bytes())
        before={p:p.lstat().st_ctime_ns for p in self.target.rglob('*')}
        self.assertIn('KEEP',self.install().stdout)
        self.step(verify=True)
        self.assertEqual(before,{p:p.lstat().st_ctime_ns for p in before})

    def test_portable(self):
        self.data.update(environment='portable',interpreter='/usr/bin/env python3')
        self.install()
        self.assertEqual(self.link.read_bytes(),self.entry.read_bytes())

    def test_missing_dependency(self):
        self.data['dependencies']=['imaginary_module_for_test']
        self.step('--approve','demo',ok=False)
        self.assertFalse(self.target.exists())

    def test_missing_source(self):
        self.helper.unlink()
        self.step('--approve','demo',ok=False)
        self.assertFalse(self.target.exists())

    def test_invalid_profile(self):
        self.data['entry']='../escape'
        self.step('--approve','demo',ok=False)
        self.assertFalse(self.target.exists())

    def test_changed_helper(self):
        self.install()
        (self.target/'lib/demo-1/private.py').write_text('changed')
        self.step(verify=True,ok=False)
        self.step('--remove','--approve','demo',ok=False)
        self.assertTrue(self.link.exists())

    def test_foreign_command(self):
        self.link.parent.mkdir(parents=True)
        self.link.write_text('older install')
        self.step('--approve','demo',ok=False)
        self.assertEqual(self.link.read_text(),'older install')

    def test_stage_failure(self):
        self.data['version_output']='wrong'
        self.step('--approve','demo',ok=False)
        self.assertFalse(self.target.exists())

    def test_interrupted_publish_rolls_back(self):
        fault=self.root/'commands'
        fault.mkdir()
        mv=fault/'mv'
        mv.write_text('#!/bin/sh\n/bin/mv "$@" || exit 1\nkill -TERM "$PPID"\n')
        mv.chmod(0o755)
        self.env['PATH']=str(fault)+':'+self.env['PATH']
        self.step('--approve','demo',ok=False)
        self.assertFalse(self.target.exists())
        self.assertTrue(self.entry.read_bytes().startswith(b'#!/usr/bin/env python3'))

    def test_missing_environment(self):
        if Path('/opt/rpi/bin/python3').exists():
            self.skipTest('this fixture requires a machine without the rpi prefix')
        self.data.update(environment='rpi',interpreter='/opt/rpi/bin/python3')
        self.step('--approve','demo',ok=False)
        self.assertFalse(self.target.exists())

    def test_remove_and_reinstall(self):
        self.install()
        self.step('--remove','--approve','demo')
        self.assertFalse(self.link.is_symlink())
        self.assertEqual(list((self.target/'lib').iterdir()),[])
        self.install()

    def test_symlink_and_wrong_interpreter(self):
        self.target.symlink_to(self.src)
        self.step('--approve','demo',ok=False)
        self.target.unlink()
        self.data['interpreter']='/opt/conda/bin/python'
        self.step('--approve','demo',ok=False)

    def test_write_permission(self):
        if os.geteuid()==0:
            self.skipTest('requires unprivileged account')
        self.target.mkdir(mode=0o555)
        self.addCleanup(self.target.chmod,0o755)
        self.step('--approve','demo',ok=False)
        self.assertEqual(list(self.target.iterdir()),[])


if __name__=='__main__':unittest.main()
