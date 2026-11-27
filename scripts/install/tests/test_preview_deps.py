"""Package safety regressions. No test here invokes privileged package operations."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import preview_deps as deps


TR = '0123456789abcdef0123456789abcdef'
OWNER = {'version':'1.0', 'transaction':TR, 'stamp':[1,2,3,4]}


def package(name, *, deps=(), provides=(), protected=False, arch='arm64'):
    return dict(name=name, arch=arch, version='1.0', status='ii ', deps=set(deps),
                provides=set(provides), protected=protected)


class PackageSafety(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)/'private'/'state.json'
        for attr, value in [('STATE', self.state), ('distro',lambda: None),
                            ('state_guard',lambda: 'snapshot'), ('stamp',lambda p: [1,2,3,4])]:
            self.enterContext(patch.object(deps,attr,value))

    def test_install_refuses_extra_changes_or_unknown_solver_output(self):
        for action in ['Remv libcamera0', 'Purg libtiff6',
                       'Inst meson [0.9] (1.0 Repo [all])', 'Conf earlier (1.0 Repo [all])',
                       'Inst meson:i386 (1.0 Repo [i386])']:
            with self.subTest(action=action), patch.object(deps,'output',return_value=action):
                with self.assertRaises(ValueError):
                    deps.install_set(['meson'],{})

    def test_install_plan_journals_nothing(self):
        with (patch.object(deps,'installed',return_value={}),
              patch.object(deps,'missing',return_value=['meson']),
              patch.object(deps,'output',return_value='Inst meson (1.0 Repo [all])\nConf meson (1.0 Repo [all])'),
              patch.object(deps,'privileged',side_effect=AssertionError)):
            self.assertEqual(deps.ensure(plan=True)['install'],['meson'])
        self.assertFalse(self.state.parent.exists())

    def test_first_selection_captures_preexisting_even_without_an_install(self):
        old = {'x:arm64':package('x')}
        with (patch.object(deps,'installed',return_value=old), patch.object(deps,'missing',return_value=[]),
              patch.object(deps,'privileged',side_effect=AssertionError)):
            self.assertEqual(deps.ensure()['install'],[])
            self.assertEqual(deps.load_state()['baseline'],['x'])
            before = self.state.stat().st_mtime_ns
            self.assertEqual(deps.ensure()['install'],[])
            self.assertEqual(self.state.stat().st_mtime_ns,before)

    def test_no_candidate_reports_refresh_on_plan_and_refreshes_on_apply(self):
        def run(planned):
            with (patch.object(deps,'installed',return_value={}), patch.object(deps,'missing',return_value=['meson']),
                  patch.object(deps,'install_set',side_effect=[ValueError('Unable to locate package meson'),{}]),
                  patch.object(deps,'privileged') as mutate):
                result = deps.ensure(plan=planned)
                if planned:
                    self.assertTrue(result['index_refresh_required'])
                    self.assertFalse(self.state.exists())
                    mutate.assert_not_called()
                else:
                    mutate.assert_called_once_with(['/usr/bin/apt-get','update','--error-on=any'])
        run(True)
        run(False)

    def test_interrupted_apt_grants_no_removal_right(self):
        with (patch.object(deps,'installed',return_value={}), patch.object(deps,'missing',return_value=['meson']),
              patch.object(deps,'install_set',return_value={'meson':'1.0'}),
              patch.object(deps,'privileged',side_effect=OSError('interrupted'))):
            with self.assertRaisesRegex(OSError,'interrupted'):
                deps.ensure()
        state=deps.load_state()
        row=state['added']['meson']
        self.assertIsNone(row['stamp'])
        names,_=deps.removal_set(state, {'meson:arm64':package('meson')}, set(), {row['transaction']:{'meson':'1.0'}})
        self.assertEqual(names,[])

    def test_only_attributed_unshared_build_dependencies_are_removable(self):
        names=['meson','protected-dev','old-dev','manual-dev','changed-dev','foreign-dev',
               'virtual-dev','indirect-dev','unconfirmed-dev','libcamera0.6']
        db={n:package(n) for n in names}
        db['protected-dev']['protected']=True
        db['changed-dev']['version']='2.0'
        db['virtual-dev']['provides']={'abstract-sdk'}
        db['virtual-dev']['deps']={'indirect-dev'}
        db['consumer:i386']=package('consumer',arch='i386',deps=['foreign-dev','abstract-sdk'])
        receipt={k:OWNER for k in names}
        history={TR:dict.fromkeys(names,'1.0')}
        del history[TR]['unconfirmed-dev']
        candidates, keep=deps.removal_set(dict(baseline=['old-dev'],added=receipt), db, {'manual-dev'}, history)
        self.assertEqual(candidates,['meson'])
        self.assertEqual(set(keep),set(names)-{'meson'})

    def test_history_uses_completed_transaction_and_rejects_newer_reinstall(self):
        log=(f'Start-Date: example\nCommandline: /usr/bin/apt-get -o SPi::PreviewTransaction={TR} '
             'install -- meson\nInstall: meson:arm64 (1.0, automatic)\nEnd-Date: example\n')
        self.assertEqual(deps.parse_history(log)[TR], {'meson':'1.0'})
        self.assertFalse(deps.parse_history(log.split('End-Date:')[0]))
        self.assertFalse(deps.parse_history(log.replace('End-Date:', 'Error: example\nEnd-Date:')))
        log+='\nStart-Date: later\nCommandline: apt install meson --reinstall\nReinstall: meson:arm64 (1.0)\nEnd-Date: later\n'
        self.assertEqual(deps.parse_history(log)[TR],{})

    def test_cleanup_requires_approval_and_rejects_changed_plan(self):
        report=deps.result(remove=['meson'])
        with (patch.object(deps,'clean_plan',return_value=('digest',{},report)),
              patch.object(deps,'privileged',side_effect=AssertionError)):
            self.assertEqual(deps.cleanup(plan=True),report)
            with self.assertRaisesRegex(ValueError,'--approve-remove-build-deps'):
                deps.cleanup()
            self.assertFalse(self.state.parent.exists())
        with (patch.object(deps,'clean_plan',side_effect=[('digest',{},report),('new',{},report)]),
              patch.object(deps,'privileged',side_effect=AssertionError)):
            with self.assertRaisesRegex(ValueError,'changed'):
                deps.cleanup(approved=True)

    def test_unrecognised_ledger_fails_closed(self):
        self.state.parent.mkdir()
        self.state.write_text(json.dumps({'schema':0}))
        self.state.chmod(0o600)
        with self.assertRaisesRegex(ValueError,'ledger'):
            deps.cleanup(approved=True)

    def test_missing_ownership_keep_noop(self):
        with patch.object(deps,'privileged',side_effect=AssertionError):
            self.assertEqual(deps.cleanup(approved=True)['remove'],[])
        self.assertFalse(self.state.parent.exists())


if __name__ == '__main__':
    unittest.main()
