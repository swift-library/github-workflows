import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_organization import ROOT, load_script
release = load_script('release', 'verify-release.py')


class ReleaseTests(unittest.TestCase):
    def test_invalid_tag_cli_reports_rejection(self):
        for bad_tag in ('fixture-invalid-tag', 'v1.2.3', '01.2.3'):
            with self.subTest(bad_tag=bad_tag):
                result = subprocess.run([
                    sys.executable, str(ROOT / 'scripts/verify-release.py'),
                    '--root', str(ROOT / 'fixtures/release-build'), '--repository', 'example/package',
                    '--tag', bad_tag, '--accepted-commit', 'a' * 40,
                    '--scratch', str(ROOT / '.build/release-tests'),
                ], capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(result.stderr.splitlines()[-1], 'ValueError: Expected a bare SemVer release tag')

    def test_invalid_tag_or_commit_rejects_before_remote_operations(self):
        for tag, commit in [('1.2.3', 'short'), ('v1.2.3', 'a' * 40), ('fixture-invalid-tag', 'a' * 40)]:
            with patch.object(release, 'api') as api, self.assertRaises(ValueError):
                release.authenticate(ROOT, 'example/package', tag, commit, ROOT / '.build/release-tests')
            api.assert_not_called()

    def test_github_tag_identity_checks_peeled_commit_and_declaration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.github').mkdir()
            (root / '.github/release.json').write_text(json.dumps({'repository': 'example/package'}))
            good = {'object': {'type': 'commit', 'sha': 'a' * 40}}
            with patch.object(release.subprocess, 'check_output', side_effect=['a' * 40, 'tag', 'a' * 40, 'c' * 40]), \
                    patch.object(release, 'api', return_value=good):
                release.authenticate(root, 'example/package', '1.2.3', 'a' * 40, root / 'scratch')
            bad = {'object': {'type': 'commit', 'sha': 'b' * 40}}
            with patch.object(release.subprocess, 'check_output', side_effect=['a' * 40, 'tag', 'a' * 40, 'c' * 40]), \
                    patch.object(release, 'api', return_value=bad), self.assertRaises(ValueError):
                release.authenticate(root, 'example/package', '1.2.3', 'a' * 40, root / 'scratch')

    def test_release_dependencies_reject_branch_revision_and_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Non-Swift repository passes.
            release.check_release_dependencies(root)
            # Versioned dependencies and commented examples pass.
            (root / 'Package.swift').write_text(
                '// .package(url: "https://github.com/org/a", branch: "master")\n'
                '/* .package(path: "../local") */\n'
                'let package = Package(name: "Demo", dependencies: [\n'
                '  .package(url: "https://github.com/swift-library/swift-semver", .upToNextMinor(from: "0.1.0")),\n'
                '  .package(url: "https://github.com/apple/swift-system", "1.8.1"..<"1.9.0"),\n'
                '])\n',
                encoding='utf-8',
            )
            release.check_release_dependencies(root)
            for snippet, kind in [
                ('.package(url: "https://github.com/swift-library/swift-semver", branch: "master")', 'branch'),
                ('.package(url: "https://github.com/swift-library/swift-semver", revision: "abcdef123456")', 'revision'),
                ('.package(path: "../swift-semver")', 'path'),
            ]:
                with self.subTest(kind=kind):
                    (root / 'Package.swift').write_text(
                        f'let package = Package(name: "Demo", dependencies: [{snippet}])\n',
                        encoding='utf-8',
                    )
                    with self.assertRaisesRegex(ValueError, f'{kind}-based dependencies'):
                        release.check_release_dependencies(root)


class PublicationTests(unittest.TestCase):
    def exercise(self, existing=None):
        output = ROOT / '.build/publication-tests'
        output.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=output)
        self.addCleanup(temporary.cleanup)
        scratch = Path(temporary.name)
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            if '--require-clean' in command:
                (scratch / 'notes.md').write_text('Shipped behavior.\n')
                return subprocess.CompletedProcess(command, 0)
            if command[:3] == ['gh', 'release', 'view']:
                return subprocess.CompletedProcess(command, 1 if existing is None else 0,
                                                   stdout=json.dumps(existing))
            return subprocess.CompletedProcess(command, 0)

        argv = ['verify-release.py', '--root', str(ROOT), '--repository', 'example/package',
                '--tag', '1.2.3', '--accepted-commit', 'a' * 40, '--scratch', str(scratch), '--publish']
        with patch.object(release, 'authenticate') as authenticate, patch.object(release.os.sys, 'argv', argv), patch.object(release.subprocess, 'run', side_effect=run):
            release.main()
        authenticate.assert_called_once()
        return calls

    def test_publication_uses_validated_notes_and_no_assets(self):
        calls = self.exercise()
        self.assertIn('--tag', calls[0])
        self.assertIn('--require-clean', calls[0])
        create = calls[-1]
        self.assertEqual(create[:3], ['gh', 'release', 'create'])
        self.assertIn('--verify-tag', create)
        self.assertIn('--notes-file', create)
        self.assertFalse(any('upload' in command for command in calls))

    def test_existing_release_notes_and_assets_are_immutable(self):
        good = {'body': 'Shipped behavior.', 'assets': [], 'isDraft': False}
        self.assertEqual(len(self.exercise(good)), 2)
        calls = self.exercise({**good, 'isDraft': True})
        self.assertEqual(calls[-1][:3], ['gh', 'release', 'edit'])
        for changed in ({'body': 'Different.'}, {'assets': [{'name': 'unexpected'}]}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.exercise({**good, **changed})
