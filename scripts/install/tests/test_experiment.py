"""Exercise the Raspberry Pi desktop prompts and shortcut setup in isolation."""

from datetime import date
import io
from contextlib import redirect_stdout
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import spi_desktop
import spi_docs
import spi_experiment as experiment
import spi_launcher


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.today = date(2026, 12, 17)

    def select(self, *answers):
        with patch('builtins.input', side_effect=answers), redirect_stdout(io.StringIO()) as output:
            path = experiment.select(self.home, spi_launcher.working_directory, self.today)
            return path, output.getvalue()

    def test_create_and_reuse_unicode_name(self):
        self.assertFalse((self.home/'data').exists())
        path, output = self.select('', '  Ääni   HQ   kamera  ', '', '')
        self.assertEqual(path, self.home/'data/2026-12-17-Ääni-HQ-kamera')
        self.assertIn(path.name, output)
        self.assertTrue(path.is_dir())
        self.assertEqual(self.select('', 'Ääni HQ kamera', '')[0], path)
        (path/'measurement.png').touch()
        self.assertEqual(self.select('', 'Ääni HQ kamera', '1')[0], path)
        numbered, _ = self.select('', 'Ääni HQ kamera', '3', '')
        self.assertEqual(numbered.name, path.name + '-02')
        self.assertEqual(self.select('', 'Ääni HQ kamera', '3', '')[0].name, path.name + '-03')
        self.assertTrue((path/'measurement.png').is_file())

    def test_empty_invalid_edit_cancel_and_external_directory(self):
        path, output = self.select('1', '', '../bad', 'bad\\name', 'original', '2', 'final', '', '')
        self.assertEqual(path.name, '2026-12-17-final')
        self.assertEqual(output.count('valid filename characters'), 3)
        self.assertEqual(output.count('Date prefix: 2026-12-17-'), 5)
        external = self.home/'existing outside data'
        external.mkdir()
        self.assertEqual(self.select('2', str(external))[0], external)
        self.assertIsNone(self.select('1', 'Cancel this name', '0')[0])
        self.assertFalse((self.home/'data/2026-12-17-Cancel-this-name').exists())
        self.assertIsNone(self.select('0')[0])

    def test_numbered_collision_is_rechecked_after_confirmation(self):
        path, _ = self.select('1', 'repeat', '', '')
        (path/'keep').write_text('measurements')
        competing = path.with_name(path.name + '-02')
        answers = iter(('1', 'repeat', '3', '', '3', ''))

        def respond(prompt):
            value = next(answers)
            if prompt.startswith('Create this directory') and not competing.exists():
                competing.mkdir()
                (competing/'keep').touch()
            return value

        with patch('builtins.input', side_effect=respond), redirect_stdout(io.StringIO()):
            result = experiment.select(self.home, spi_launcher.working_directory, self.today)
        self.assertEqual(result.name, path.name + '-03')
        self.assertTrue((competing/'keep').exists())

    def test_shortcuts_use_xdg_directory_and_preserve_foreign_files(self):
        if os.getuid() == 0:
            self.skipTest('the staged shortcut fixture requires an ordinary user')
        target = self.home/'test installation'
        desktop = self.home/'Oma Työpöytä'
        pdf = self.home/'guide.pdf'
        pdf.write_bytes(b'%PDF-fixture')
        desktop.mkdir()
        foreign = desktop/'other.desktop'
        foreign.write_text('existing')

        def command(args, **kwargs):
            if args[0] == 'xdg-user-dir':
                return str(desktop) + '\n'
            return 'spi 1.2.7\n' if args[1] == '--version' else str(pdf) + '\n'

        with patch.object(spi_desktop.subprocess, 'check_output', side_effect=command), redirect_stdout(io.StringIO()):
            self.assertEqual(spi_desktop.user_shortcuts(target), 0)
            shortcuts = {p: p.stat().st_ino for p in desktop.glob('scientific-*.desktop')}
            self.assertEqual(len(shortcuts), 3)
            self.assertEqual(spi_desktop.user_shortcuts(target), 0)
            self.assertEqual(shortcuts, {p: p.stat().st_ino for p in shortcuts})
            for path in shortcuts:
                self.assertTrue(os.access(path, os.X_OK))
                self.assertIn('Exec="' + str(target) + '/bin/spi', path.read_text())
            file = desktop/'scientific-imaging.desktop'
            file.write_text('foreign shortcut')
            self.assertEqual(spi_desktop.user_shortcuts(target), 1)
            self.assertEqual(file.read_text(), 'foreign shortcut')
            self.assertEqual(foreign.read_text(), 'existing')

    def test_pdf_open_uses_a_reader_for_the_gimp_association(self):
        path = self.home/'Example guide.pdf'
        commands = {'xdg-mime': '/usr/bin/xdg-mime', 'evince': '/usr/bin/evince', 'xdg-open': '/usr/bin/xdg-open'}
        with (patch.object(spi_docs.shutil, 'which', side_effect=commands.get),
              patch.object(spi_docs.subprocess, 'run') as execute,
              patch.object(spi_docs.subprocess, 'Popen') as launch):
            execute.return_value = subprocess.CompletedProcess([], 0, stdout='gimp.desktop\n')
            launch.return_value.wait.return_value = 0
            spi_docs.open_pdf(path)
            self.assertEqual(launch.call_args.args[0], ['/usr/bin/evince', str(path)])
            launch.reset_mock()
            execute.return_value.stdout = 'org.gnome.Evince.desktop\n'
            spi_docs.open_pdf(path)
            self.assertEqual(execute.call_args.args[0], ['/usr/bin/xdg-open', str(path)])
            launch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
