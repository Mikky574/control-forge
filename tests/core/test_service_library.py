from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from control_forge import service_library as library
from control_forge.service_library import ServiceLibraryError, list_services, publish_service


class ServiceLibraryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='picker-service-library-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'Library'
        self.count = 0

    def candidate(self, *, runtime='python', service_id='fictional-search', version='1.0.0', extra=None):
        self.count += 1
        directory = self.base / f'candidate-{self.count}'
        directory.mkdir()
        entry = 'server.py' if runtime == 'python' else 'server.mjs'
        requirements = 'requirements.txt' if runtime == 'python' else 'package.json'
        files = {entry: 'raise RuntimeError("must never execute")\n' if runtime == 'python' else 'throw Error("must never execute");\n',
                 requirements: '# fictional\n' if runtime == 'python' else '{"name":"fictional","version":"1.0.0"}\n',
                 'skill/SKILL.md': '# Fictional local capability\nUse the existing HTTP API.\n',
                 'shared/helper.py': 'VALUE = "fictional"\n'}
        files.update(extra or {})
        for name, text in files.items():
            path = directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        manifest = {'schemaVersion': 1, 'id': service_id, 'version': version, 'runtime': runtime,
                    'entrypoint': entry, 'skill': 'skill/SKILL.md', 'requirements': requirements,
                    'baseUrl': 'http://127.0.0.1:18764', 'healthPath': '/health', 'files': list(files)}
        path = directory / 'service.json'
        path.write_text(json.dumps(manifest), encoding='utf-8')
        return path, manifest

    def write(self, path, value):
        path.write_text(json.dumps(value), encoding='utf-8')

    def assert_rejected(self, path, code):
        with self.assertRaises(ServiceLibraryError) as caught:
            publish_service(path, root=self.root)
        self.assertEqual(caught.exception.code, code)

    def test_publish_copies_only_explicit_files_and_returns_absolute_reusable_positions(self):
        candidate, manifest = self.candidate()
        (candidate.parent / '.env').write_text('FAKE=not-published', encoding='utf-8')
        (candidate.parent / 'unused.py').write_text('not published', encoding='utf-8')
        reply = publish_service(candidate, root=self.root)
        self.assertTrue(reply['ok'])
        self.assertFalse(reply['reused'])
        service = reply['service']
        directory = Path(service['directory'])
        self.assertEqual(directory, self.root / 'services' / manifest['id'] / manifest['version'])
        self.assertEqual({f.relative_to(directory).as_posix() for f in directory.rglob('*') if f.is_file()}, set(manifest['files']) | {'service.json'})
        for key in ('directory', 'manifest', 'entrypoint', 'skill', 'requirements'):
            self.assertTrue(Path(service[key]).is_absolute())
        stored = json.loads(Path(service['manifest']).read_text(encoding='utf-8'))
        self.assertEqual(stored['integrity']['algorithm'], 'sha256')
        self.assertEqual(set(stored['integrity']['files']), set(manifest['files']))
        self.assertEqual(list_services(root=self.root)['services'], [service])
        self.assertEqual(list(self.root.rglob('.staging-*')), [])

    def test_node_cjs_mjs_and_js_are_inert_supported_entries(self):
        for suffix in ('.mjs', '.cjs', '.js'):
            candidate, manifest = self.candidate(runtime='node', service_id='node-' + suffix[1:])
            old = candidate.parent / manifest['entrypoint']
            name = 'server' + suffix
            old.rename(candidate.parent / name)
            manifest['files'][manifest['files'].index(manifest['entrypoint'])] = name
            manifest['entrypoint'] = name
            self.write(candidate, manifest)
            self.assertEqual(publish_service(candidate, root=self.root)['service']['runtime'], 'node')

    def test_same_version_same_bytes_reuses_even_if_candidate_file_order_changes(self):
        candidate, manifest = self.candidate()
        first = publish_service(candidate, root=self.root)
        before = (self.root / 'registry.json').read_bytes()
        manifest['files'].reverse(); self.write(candidate, manifest)
        second = publish_service(candidate, root=self.root)
        self.assertTrue(second['reused'])
        self.assertEqual(second['service'], first['service'])
        self.assertEqual((self.root / 'registry.json').read_bytes(), before)
        # A generated service manifest is reusable too; claimed hashes are not trusted.
        self.assertTrue(publish_service(first['service']['manifest'], root=self.root)['reused'])

    def test_different_source_or_metadata_same_version_is_rejected_without_touching_old(self):
        candidate, manifest = self.candidate()
        first = publish_service(candidate, root=self.root)
        code = Path(first['service']['entrypoint']).read_bytes()
        registry = (self.root / 'registry.json').read_bytes()
        (candidate.parent / manifest['entrypoint']).write_text('CHANGED = True\n', encoding='utf-8')
        self.assert_rejected(candidate, 'version-conflict')
        self.assertEqual(Path(first['service']['entrypoint']).read_bytes(), code)
        self.assertEqual((self.root / 'registry.json').read_bytes(), registry)

    def test_tampered_published_file_is_not_silently_repaired(self):
        candidate, _ = self.candidate()
        first = publish_service(candidate, root=self.root)
        destination = Path(first['service']['entrypoint'])
        destination.write_text('external change', encoding='utf-8')
        self.assert_rejected(candidate, 'version-conflict')
        self.assertEqual(destination.read_text(encoding='utf-8'), 'external change')

    def test_new_version_and_other_services_preserve_existing_artifacts(self):
        first, _ = self.candidate()
        second, _ = self.candidate(version='1.1.0')
        other, _ = self.candidate(service_id='another-service')
        old = publish_service(first, root=self.root)['service']
        before = Path(old['manifest']).read_bytes()
        publish_service(second, root=self.root); publish_service(other, root=self.root)
        self.assertEqual(len(list_services(root=self.root)['services']), 3)
        self.assertEqual(Path(old['manifest']).read_bytes(), before)

    def test_relative_root_is_rejected_and_default_does_not_depend_on_cwd(self):
        with self.assertRaises(ServiceLibraryError) as caught:
            list_services(root='relative/library')
        self.assertEqual(caught.exception.code, 'invalid-root')
        with patch.object(Path, 'home', return_value=self.base / 'home'):
            self.assertEqual(library.default_library_root(), self.base / 'home/Documents/CDP-Service-Library')
            self.assertEqual(list_services()['root'], str(self.base / 'home/Documents/CDP-Service-Library'))
        self.assertFalse(self.root.exists())

    def test_empty_list_is_read_only_and_bad_registry_is_not_overwritten(self):
        self.assertEqual(list_services(root=self.root)['services'], [])
        self.assertFalse(self.root.exists())
        self.root.mkdir()
        registry = self.root / 'registry.json'
        registry.write_text('invalid original', encoding='utf-8')
        candidate, _ = self.candidate()
        self.assert_rejected(candidate, 'invalid-registry')
        self.assertEqual(registry.read_text(encoding='utf-8'), 'invalid original')
        self.assertFalse((self.root / 'services').exists())

    def test_missing_mandatory_file_and_runtime_mismatch(self):
        for change in ({'files': ['server.py']}, {'runtime': 'node'}, {'runtime': ['python']},
                       {'schemaVersion': True}, {'baseUrl': 'http://user:pass@127.0.0.1:18764'},
                       {'baseUrl': 'https://example.test:443'}, {'baseUrl': 'http://127.0.0.1:18764/?token=fake'}):
            candidate, manifest = self.candidate()
            manifest.update(change); self.write(candidate, manifest)
            self.assert_rejected(candidate, 'invalid-manifest')

    def test_unsafe_relative_paths_and_sensitive_or_binary_files_are_rejected(self):
        cases = [('../escape.py', 'unsafe-path'), ('/absolute.py', 'unsafe-path'),
                 ('C:/absolute.py', 'unsafe-path'), ('skill\\file.py', 'unsafe-path'),
                 ('CON.py', 'unsafe-path'), ('foo.py:secret', 'unsafe-path'),
                 ('profile/data.json', 'sensitive-path'), ('evidence/result.json', 'sensitive-path'),
                 ('.env', 'sensitive-path'), ('credentials.json', 'sensitive-path'),
                 ('payload.exe', 'unsupported-file'), ('service.json', 'invalid-manifest')]
        for name, code in cases:
            with self.subTest(name=name):
                candidate, manifest = self.candidate()
                manifest['files'].append(name); self.write(candidate, manifest)
                self.assert_rejected(candidate, code)
        candidate, manifest = self.candidate()
        (candidate.parent / 'binary.txt').write_bytes(b'not\0text')
        manifest['files'].append('binary.txt'); self.write(candidate, manifest)
        self.assert_rejected(candidate, 'unsupported-file')

    def test_directories_are_never_copied_recursively(self):
        candidate, manifest = self.candidate()
        (candidate.parent / 'directory.py').mkdir()
        manifest['files'].append('directory.py'); self.write(candidate, manifest)
        self.assert_rejected(candidate, 'unsafe-path')

    def test_duplicate_case_paths_and_json_keys_are_rejected(self):
        candidate, manifest = self.candidate()
        manifest['files'].append('SERVER.PY'); self.write(candidate, manifest)
        self.assert_rejected(candidate, 'invalid-manifest')
        candidate.write_text('{"schemaVersion":1,"schemaVersion":1}', encoding='utf-8')
        self.assert_rejected(candidate, 'invalid-manifest')

    def test_source_symlink_and_destination_symlink_are_rejected(self):
        candidate, manifest = self.candidate()
        external = self.base / 'outside.py'; external.write_text('outside', encoding='utf-8')
        link = candidate.parent / 'link.py'
        try:
            link.symlink_to(external)
        except OSError:
            self.skipTest('This Windows account cannot create symbolic links')
        manifest['files'].append('link.py'); self.write(candidate, manifest)
        self.assert_rejected(candidate, 'unsafe-path')
        manifest['files'].remove('link.py'); self.write(candidate, manifest)
        self.root.mkdir()
        (self.root / 'services').symlink_to(candidate.parent, target_is_directory=True)
        self.assert_rejected(candidate, 'unsafe-path')
        self.assertEqual(external.read_text(encoding='utf-8'), 'outside')

    def test_concurrent_publishes_use_real_os_lock_and_preserve_all_registry_entries(self):
        candidates = [self.candidate(version=f'1.0.{i}')[0] for i in range(5)]
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda candidate: publish_service(candidate, root=self.root), candidates))
        self.assertTrue(all(item['ok'] for item in results))
        self.assertEqual(len(list_services(root=self.root)['services']), 5)
        self.assertEqual(list(self.root.rglob('.staging-*')), [])

    @unittest.skipUnless(os.name == 'nt', 'Windows NTFS junction behavior')
    def test_real_windows_junctions_are_rejected_without_administrator_symlink_permission(self):
        import _winapi
        candidate, manifest = self.candidate()
        external = self.base / 'other-files'; external.mkdir()
        original = external / 'outside.py'; original.write_text('preserve', encoding='utf-8')
        junction = candidate.parent / 'linked'
        _winapi.CreateJunction(str(external), str(junction))
        try:
            manifest['files'].append('linked/outside.py'); self.write(candidate, manifest)
            self.assert_rejected(candidate, 'unsafe-path')
            self.assertEqual(original.read_text(encoding='utf-8'), 'preserve')
        finally:
            junction.rmdir()  # Remove the junction itself, never its target.
        manifest['files'].remove('linked/outside.py'); self.write(candidate, manifest)
        self.root.mkdir()
        junction = self.root / 'services'
        _winapi.CreateJunction(str(external), str(junction))
        try:
            self.assert_rejected(candidate, 'unsafe-path')
            self.assertEqual(original.read_text(encoding='utf-8'), 'preserve')
        finally:
            junction.rmdir()

    def test_registry_failure_rolls_back_only_the_new_version(self):
        candidate, _ = self.candidate()
        old = publish_service(candidate, root=self.root)
        before = (self.root / 'registry.json').read_bytes()
        second, _ = self.candidate(version='2.0.0')
        with patch.object(library, '_atomic_registry', side_effect=OSError('fixture write failed')):
            self.assert_rejected(second, 'library-io-error')
        self.assertEqual((self.root / 'registry.json').read_bytes(), before)
        self.assertTrue(Path(old['service']['entrypoint']).is_file())
        self.assertFalse((self.root / 'services/fictional-search/2.0.0').exists())
        self.assertEqual(list(self.root.rglob('.staging-*')), [])

    def test_cli_output_supports_pythonw_and_returns_failures_without_running_code(self):
        candidate, _ = self.candidate()
        output = self.base / 'published.json'
        with patch.object(library.sys, 'stdout', None):
            status = library.main(['publish', '--candidate', str(candidate), '--root', str(self.root), '--output', str(output)])
        self.assertEqual(status, 0)
        self.assertTrue(json.loads(output.read_text(encoding='utf-8'))['ok'])
        bad, manifest = self.candidate(); manifest['runtime'] = 'invalid'; self.write(bad, manifest)
        output = self.base / 'failed.json'
        with patch.object(library.sys, 'stdout', None):
            status = library.main(['publish', '--candidate', str(bad), '--root', str(self.root), '--output', str(output)])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(output.read_text(encoding='utf-8'))['error']['code'], 'invalid-manifest')

    def test_cli_refuses_existing_or_library_output_before_publishing(self):
        candidate, _ = self.candidate()
        output = self.base / 'existing.json'; output.write_text('preserve', encoding='utf-8')
        for target, code in ((output, 'output-exists'), (self.root / 'registry.json', 'invalid-output')):
            with redirect_stdout(io.StringIO()) as stdout:
                status = library.main(['publish', '--candidate', str(candidate), '--root', str(self.root), '--output', str(target)])
            self.assertEqual(status, 2)
            self.assertEqual(json.loads(stdout.getvalue())['error']['code'], code)
            self.assertFalse(self.root.exists())
        self.assertEqual(output.read_text(encoding='utf-8'), 'preserve')

    def test_invalid_root_failure_can_be_read_without_console(self):
        output = self.base / 'invalid-root.json'
        with patch.object(library.sys, 'stdout', None):
            status = library.main(['list', '--root', 'relative/path', '--output', str(output)])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(output.read_text(encoding='utf-8'))['error']['code'], 'invalid-root')


if __name__ == '__main__':
    unittest.main()
