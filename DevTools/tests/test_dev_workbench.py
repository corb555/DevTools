"""Headless regression coverage for the workbench's independent operations."""
from pathlib import Path
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from chatgpt_update import DeploymentEngine, digest, HISTORY_DIR
from dev_workbench import run_documentation, workspace_projects
from git_publish import PublishContext, PublishError, load_configuration, prepare_publish, commit, push


class WorkbenchTests(unittest.TestCase):
    """Test real disposable projects without importing Qt."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'Example'
        self.project.mkdir()
        self.zipdir = self.root / 'chatgpt'
        self.zipdir.mkdir()
        self.history = self.zipdir / HISTORY_DIR

    def context(self):
        return PublishContext(self.project, self.history, log=lambda _: None)

    def configure(self):
        path = self.project / 'pyproject.toml'
        path.write_text('[tool.publish.jobs]\nUsage = "printf U >> generated.txt"\n'
                        'Technical = "printf T >> generated.txt"\n'
                        'Help = "printf H >> generated.txt"\n', encoding='utf-8')
        return path

    def test_missing_target_reports_matching_source_without_redirecting(self):
        nested = self.project / 'nested'
        nested.mkdir()
        candidate = nested / 'source.py'
        candidate.write_bytes(b'old')
        archive = self.zipdir / 'missing.zip'
        manifest = {'repository': 'Example', 'title': 'Test', 'description': 'Test',
                    'files': {'source.py': {'action': 'replace', 'source_sha256': digest(b'old')}}}
        with zipfile.ZipFile(archive, 'w') as bundle:
            bundle.writestr('deployment.json', json.dumps(manifest))
            bundle.writestr('Example/source.py', b'new')
        plan = DeploymentEngine(self.root).preview(archive)
        self.assertFalse(plan.valid)
        diagnostic = plan.diagnostics[0]
        self.assertEqual(diagnostic.code, 'REPLACE_TARGET_MISSING')
        self.assertEqual(diagnostic.details['expected_destination'], str(self.project / 'source.py'))
        self.assertTrue(diagnostic.details['candidates'][0]['matches_expected'])
        self.assertIn(str(candidate), plan.report())
        self.assertEqual(candidate.read_bytes(), b'old')
        self.assertFalse((self.project / 'source.py').exists())
        (self.project / 'source.py').write_bytes(b'different')
        plan = DeploymentEngine(self.root).preview(archive)
        diagnostic = plan.diagnostics[0]
        self.assertEqual(diagnostic.code, 'SOURCE_HASH_MISMATCH')
        self.assertEqual(diagnostic.details['actual_sha256'], digest(b'different'))
        self.assertEqual(diagnostic.details['size_bytes'], len(b'different'))
        self.assertIn('modified_at', diagnostic.details)

    def test_selected_jobs_follow_configuration_order(self):
        self.configure()
        context = self.context()
        load_configuration(context)
        run_documentation(context, ['Technical', 'Usage'], context.config_hash)
        self.assertEqual((self.project / 'generated.txt').read_text(), 'UT')
        self.assertEqual(list(context.jobs), ['Usage', 'Technical'])

    def test_stale_configuration_blocks_jobs(self):
        path = self.configure()
        context = self.context()
        load_configuration(context)
        path.write_text(path.read_text() + '\n# changed\n')
        with self.assertRaises(PublishError) as exc:
            run_documentation(context, ['Usage'], context.config_hash)
        self.assertEqual(exc.exception.code, 'PLAN_CHANGED')
        self.assertFalse((self.project / 'generated.txt').exists())

    def test_absent_help_or_configuration_is_allowed(self):
        context = self.context()
        load_configuration(context)
        self.assertEqual(context.jobs, {})
        (self.project / 'pyproject.toml').write_text('[tool.publish.jobs]\nUsage = "printf U"\nTechnical = "printf T"\n')
        load_configuration(context)
        self.assertEqual(list(context.jobs), ['Usage', 'Technical'])
        self.assertEqual(workspace_projects(self.root), [self.project])

    def test_failed_job_stops_remaining_jobs(self):
        (self.project / 'pyproject.toml').write_text('[tool.publish.jobs]\nFirst = "exit 2"\nSecond = "touch unwanted"\n')
        context = self.context()
        load_configuration(context)
        with self.assertRaises(PublishError) as exc:
            run_documentation(context, ['First', 'Second'], context.config_hash)
        self.assertEqual(exc.exception.code, 'JOB_FAILED')
        self.assertFalse((self.project / 'unwanted').exists())

    @unittest.skipUnless(shutil.which('git'), 'Git is required')
    def test_deploy_review_commit_push_without_running_documentation(self):
        def git_cmd(*args, cwd=None):
            return subprocess.run(['git', *args], cwd=cwd or self.project,
                                  check=True, capture_output=True, text=True).stdout.strip()

        git_cmd('init', '-b', 'main')
        git_cmd('config', 'user.name', 'Workbench Test')
        git_cmd('config', 'user.email', 'test@example.invalid')
        (self.project / '.gitignore').write_text('__pycache__/\n')
        (self.project / 'source.py').write_bytes(b'old\n')
        self.configure()
        git_cmd('add', '.')
        git_cmd('commit', '-m', 'Initial')
        remote = self.root / 'remote.git'
        git_cmd('init', '--bare', str(remote), cwd=self.root)
        git_cmd('remote', 'add', 'origin', str(remote))
        git_cmd('push', '-u', 'origin', 'main')
        archive = self.zipdir / 'update.zip'
        manifest = {'repository': self.project.name, 'title': 'Update source',
                    'description': 'Test deployment', 'files': {'source.py': {
                        'action': 'replace', 'source_sha256': digest(b'old\n')}}}
        with zipfile.ZipFile(archive, 'w') as bundle:
            bundle.writestr('deployment.json', json.dumps(manifest))
            bundle.writestr('Example/source.py', b'new\n')
        engine = DeploymentEngine(self.root)
        result = engine.deploy(engine.preview(archive))
        self.assertTrue(result.valid, result.report())
        self.assertFalse(archive.exists())
        self.assertEqual(HISTORY_DIR, '.history')
        self.assertTrue(Path(result.history_path).is_relative_to(self.history))
        self.assertFalse((self.zipdir / 'history').exists())
        self.assertEqual((self.project / 'source.py').read_bytes(), b'new\n')
        context = self.context()
        prepare_publish(context)
        self.assertTrue(context.prepared)
        self.assertFalse((self.project / 'generated.txt').exists())
        self.assertIn('source.py', context.attribution)
        commit(context, {change.path for change in context.changes}, context.message)
        push(context, expected_commit=context.committed, expected_branch=context.branch)
        self.assertEqual(git_cmd('rev-parse', 'HEAD'), git_cmd('rev-parse', 'refs/heads/main', cwd=remote))
        self.assertFalse((self.project / 'generated.txt').exists())

    @unittest.skipUnless(shutil.which('git'), 'Git is required')
    def test_git_preparation_requires_gitignore(self):
        subprocess.run(['git', 'init', str(self.project)], check=True, capture_output=True)
        with self.assertRaises(PublishError) as exc:
            prepare_publish(self.context())
        self.assertEqual(exc.exception.code, 'MISSING_GITIGNORE')


if __name__ == '__main__':
    unittest.main()
