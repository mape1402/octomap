"""Keep samples, benchmarks and every restored TFM in the audit verdict."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('octomap_audit', Path(__file__).parents[1] / 'audit.py')
AUDIT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AUDIT)


class CompleteAuditTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.paths = ['src/Core/Core.csproj', 'benchmarks/Bench/Bench.csproj', 'tests/Tests/Tests.csproj']
        for path in self.paths:
            project = self.root / path
            project.parent.mkdir(parents=True)
            project.write_text('<Project />')
            (project.parent / 'obj').mkdir()
            self.assets(path, ['net8.0', 'net9.0', 'net10.0'] if path.startswith('src/') else ['net8.0'])
        self.solution(self.paths)
        root_patch = patch.object(AUDIT, 'ROOT', self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        tracked = '\0'.join(self.paths).encode() + b'\0'
        git_patch = patch.object(AUDIT.subprocess, 'check_output', return_value=tracked)
        git_patch.start()
        self.addCleanup(git_patch.stop)

    def solution(self, paths):
        lines = ['Project("{type}") = "Fixture", "' + path.replace('/', '\\') + '", "{id}"' for path in paths]
        (self.root / 'OctoMap.sln').write_text('\n'.join(lines))

    def assets(self, relative, frameworks, identity=None):
        project = (self.root / relative).resolve()
        (project.parent / 'obj/project.assets.json').write_text(json.dumps({
            'project': {'restore': {'projectPath': str(identity or project), 'originalTargetFrameworks': frameworks}}}))

    @staticmethod
    def report(scope):
        return {'version': 1, 'projects': [{'path': path, 'frameworks': [
            {'framework': target} for target in sorted(targets)]} for path, targets in scope.items()]}

    def test_clean_filtered_report_requires_complete_paired_inventory(self):
        scope = AUDIT.restored_projects()
        filtered = self.report(scope)
        for project in filtered['projects']:
            project.pop('frameworks')
        self.assertEqual({'projects': 3, 'frameworks': 5, 'vulnerabilities': 0},
                         AUDIT.qualify_reports(filtered, self.report(scope), scope))

    def test_benchmark_cannot_disappear_or_repeat_in_the_solution(self):
        for paths in (self.paths[:1] + self.paths[2:], self.paths + [self.paths[1]]):
            with self.subTest(paths=paths):
                self.solution(paths)
                with self.assertRaisesRegex(ValueError, 'every tracked source project'):
                    AUDIT.restored_projects()

    def test_missing_or_misidentified_benchmark_assets_fail(self):
        self.assets(self.paths[1], ['net8.0'], self.root / self.paths[0])
        with self.assertRaisesRegex(ValueError, 'identity differs'):
            AUDIT.restored_projects()
        (self.root / self.paths[1]).parent.joinpath('obj/project.assets.json').unlink()
        with self.assertRaises(FileNotFoundError):
            AUDIT.restored_projects()

    def test_empty_or_duplicate_restored_frameworks_fail(self):
        for frameworks in ([], ['net8.0', 'net8.0']):
            with self.subTest(frameworks=frameworks):
                self.assets(self.paths[1], frameworks)
                with self.assertRaisesRegex(ValueError, 'unique restored frameworks'):
                    AUDIT.restored_projects()

    def test_missing_projects_or_frameworks_cannot_make_an_audit_clean(self):
        scope = AUDIT.restored_projects()
        inventory = self.report(scope)
        for defect in ('project', 'framework', 'duplicate'):
            with self.subTest(defect=defect):
                report = copy.deepcopy(inventory)
                if defect == 'project':
                    report['projects'].pop()
                elif defect == 'framework':
                    report['projects'][0]['frameworks'].pop()
                else:
                    report['projects'].append(copy.deepcopy(report['projects'][0]))
                with self.assertRaises(ValueError):
                    AUDIT.qualify_reports(report, inventory, scope)

    def test_benchmark_transitive_findings_block_qualification(self):
        scope = AUDIT.restored_projects()
        filtered = self.report(scope)
        filtered['projects'][1]['frameworks'][0]['transitivePackages'] = [
            {'id': 'Vulnerable.Dependency', 'vulnerabilities': [{'severity': 'High'}]}]
        with self.assertRaisesRegex(ValueError, 'vulnerabilities block'):
            AUDIT.qualify_reports(filtered, self.report(scope), scope)

    def test_service_failures_and_malformed_reports_cannot_look_clean(self):
        scope = AUDIT.restored_projects()
        for report in ({'version': 1, 'projects': [], 'errors': ['offline']},
                       {'version': 1, 'projects': [], 'serviceErrors': 'offline'},
                       {'version': 1, 'projects': []}):
            with self.subTest(report=report):
                with self.assertRaises(ValueError):
                    AUDIT.qualify_reports(report, self.report(scope), scope)


if __name__ == '__main__':
    unittest.main()
