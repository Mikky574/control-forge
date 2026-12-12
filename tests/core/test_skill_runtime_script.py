"""Invoke the real PowerShell wrapper without a browser or user settings."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


WRAPPER = Path(__file__).resolve().parents[2] / 'skills/cdp-browser-runtime/scripts/run-job.ps1'
POWERSHELLS = tuple(path for name in ('powershell.exe', 'pwsh.exe') if (path := shutil.which(name)))


@unittest.skipUnless(os.name == 'nt' and POWERSHELLS, 'Windows PowerShell required')
class SkillRuntimeScriptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='picker-test-runtime-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        program = self.root / 'trusted fixture 程序'
        program.mkdir()
        scripts = self.root / 'project Skill' / 'scripts'
        scripts.mkdir(parents=True)
        self.wrapper = scripts / 'run-job.ps1'
        shutil.copyfile(WRAPPER, self.wrapper)
        self.binding = scripts / 'runtime.local.json'
        self.app = program / 'app.py'
        self.app.write_text(
            'import json, sys\n'
            'from pathlib import Path\n'
            'args = sys.argv[1:]\n'
            'assert len(args) == 4 and args[::2] == ["--cdp-task", "--output"], args\n'
            'job = json.loads(Path(args[1]).read_text(encoding="utf-8"))\n'
            'Path(args[3]).write_text(json.dumps(args), encoding="utf-8")\n'
            'sys.exit(job["fixtureExitCode"])\n', encoding='utf-8')
        self.alternate = program / 'alternate.py'
        self.alternate.write_text('raise SystemExit(91)\n', encoding='utf-8')
        self.job = self.root / '请求 [甲] & 一.json'
        self.result = self.root / '结果 [乙] & 二.json'
        self.job.write_text(json.dumps({'fixtureExitCode': 23,
            'runtime': {'command': [str(Path(sys.executable).resolve()), str(self.alternate)]}}), encoding='utf-8')
        self.python = Path(sys.executable).resolve()
        self.command = [str(self.python), str(self.app)]
        self.write_binding({'schemaVersion': 1, 'command': self.command})

    def write_binding(self, value):
        self.binding.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')

    def run_wrapper(self, host=POWERSHELLS[0] if POWERSHELLS else '', *, job=None, result=None, extra=()):
        return subprocess.run([host, '-NoLogo', '-NoProfile', '-NonInteractive', '-File', str(self.wrapper),
                               '-JobPath', str(self.job if job is None else job),
                               '-OutputPath', str(self.result if result is None else result), *extra],
                              cwd=self.root, capture_output=True, timeout=25)

    def test_argument_array_and_native_exit_code(self):
        for host in POWERSHELLS:
            with self.subTest(host=Path(host).name):
                process = self.run_wrapper(host)
                self.assertEqual(process.returncode, 23, process.stderr)
                self.assertEqual(json.loads(self.result.read_text(encoding='utf-8')),
                                 ['--cdp-task', str(self.job), '--output', str(self.result)])
                self.result.unlink()

    def test_no_task_program_fallback_when_binding_missing(self):
        self.binding.unlink()
        process = self.run_wrapper()
        self.assertNotEqual(process.returncode, 0)
        self.assertIn(b'Missing local CDP runtime binding', process.stderr)
        self.assertFalse(self.result.exists())

    def test_invalid_manifest_program_shapes_never_execute(self):
        cases = [
            [{'schemaVersion': 1, 'command': self.command}],
            {'schemaVersion': 1, 'command': self.command + ['--unexpected']},
            {'schemaVersion': True, 'command': self.command},
            {'schemaVersion': 1, 'command': str(self.python)},
            {'schemaVersion': 1, 'command': ['python.exe', str(self.app)]},
            {'schemaVersion': 1, 'command': [str(self.python), str(self.alternate)]},
            {'schemaVersion': 1, 'command': [str(self.app)]},
            {'schemaVersion': 1, 'command': self.command, 'cwd': str(self.root)},
        ]
        for value in cases:
            with self.subTest(manifest=value):
                self.write_binding(value)
                process = self.run_wrapper()
                self.assertNotEqual(process.returncode, 0)
                self.assertFalse(self.result.exists())

    def test_relative_same_file_or_extra_parameter_is_rejected(self):
        for values in ({'job': self.job.name}, {'result': self.result.name}, {'result': self.job},
                       {'job': str(self.job) + ':more.json'}, {'result': r'\\.\pipe\fixture.json'},
                       {'extra': ['-ExtraFlag', 'unexpected']}):
            with self.subTest(values=values):
                process = self.run_wrapper(**values)
                self.assertNotEqual(process.returncode, 0)
                self.assertFalse(self.result.exists())


if __name__ == '__main__':
    unittest.main()
