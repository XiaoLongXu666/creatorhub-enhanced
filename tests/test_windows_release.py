"""Release wiring checks; no network, credentials, or real publication."""
from pathlib import Path
import os
import re
import subprocess
import sys
import unittest
import configparser

import yaml

ROOT = Path(__file__).resolve().parents[1]


class WindowsReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.load(
            (ROOT / '.github/workflows/windows-installer.yml').read_text(encoding='utf-8'),
            Loader=yaml.BaseLoader,
        )
        cls.jobs = cls.workflow['jobs']

    def test_triggers_and_permissions(self):
        self.assertEqual(set(self.workflow['on']), {'workflow_dispatch'})
        self.assertEqual(self.workflow['permissions'], {'contents': 'read'})
        self.assertNotIn('release', self.jobs)
        self.assertEqual(self.jobs['acceptance']['needs'], ['preflight', 'windows'])
        self.assertEqual(self.workflow['concurrency']['cancel-in-progress'], 'false')

    def test_version_validation(self):
        step = next(s for s in self.jobs['windows']['steps'] if s.get('id') == 'version')
        pattern = re.search("-cnotmatch '([^']+)'", step['run']).group(1)
        for value in ('0.3.0', '1.2.3.4', '0.10.0'):
            self.assertRegex(value, pattern)
        for value in ('', 'v0.3.0', '1.2', '1.2.3-rc1', '../1.2.3', '1.2.3;echo bad'):
            self.assertIsNone(re.fullmatch(pattern, value))
        self.assertIn('GITHUB_OUTPUT', step['run'])

    def test_chinese_notes_are_validated_before_build_and_used_for_release(self):
        from desktop.release import release_notes
        steps = self.jobs['windows']['steps']
        names = [s.get('name', s.get('uses')) for s in steps]
        self.assertLess(names.index('Prepare Chinese release notes'), names.index('Build desktop renderer'))
        notes = next(s for s in steps if s.get('name') == 'Prepare Chinese release notes')
        self.assertIn('--notes-output dist/installer/RELEASE_NOTES.md', notes['run'])
        self.assertIn('Test release helper', names)
        self.assertIn('每天最多一次', release_notes(ROOT, '0.2.0'))

    def test_initial_version_defaults_are_consistent(self):
        version = '0.2.5'
        self.assertEqual(self.workflow['on']['workflow_dispatch']['inputs']['version']['default'], version)
        builder = (ROOT / 'desktop/build_windows.py').read_text(encoding='utf-8')
        installer = (ROOT / 'desktop/installer.iss').read_text(encoding='utf-8')
        self.assertIn(f'parser.add_argument("--version", default="{version}")', builder)
        self.assertIn(f'#define AppVersion "{version}"', installer)

    def test_windows_build_preserves_chinese_output_in_redirected_subprocesses(self):
        environment = {**os.environ, 'PYTHONIOENCODING': 'cp1252', 'PYTHONUTF8': '0'}
        environment.update(self.jobs['windows'].get('env', {}))
        self.assertEqual(environment['PYTHONUTF8'], '1')
        self.assertEqual(environment['PYTHONIOENCODING'], 'utf-8')
        # 模拟英文构建机的管道输出，验证中文日志和子进程 UTF-8 模式。
        result = subprocess.run([sys.executable, '-c',
                                 'import sys; print("中文发布说明"); print(sys.flags.utf8_mode)'],
                                env=environment, capture_output=True, check=True, timeout=15)
        self.assertEqual(result.stdout.decode('utf-8').splitlines(), ['中文发布说明', '1'])

    def test_build_order_and_checksums(self):
        steps = self.jobs['windows']['steps']
        names = [s.get('name', s.get('uses')) for s in steps]
        self.assertLess(names.index('Test database upgrades and large follow lists'),
                        names.index('Package Python, application and offline guide'))
        self.assertLess(names.index('Smoke-test frozen resources and service lifecycle'), names.index('Compile installer'))
        self.assertLess(names.index('Download verified WebView2 offline runtime'), names.index('Compile installer'))
        compile_step = next(s for s in steps if s.get('name') == 'Compile installer')
        self.assertIn('desktop/offline_bundle.py', compile_step['run'])
        self.assertIn('desktop/check_installer_language.py --compiler', compile_step['run'])
        upload = next(s for s in steps if s.get('with', {}).get('name') == 'CreatorHub-Windows-Candidate')
        download = next(s for s in self.jobs['acceptance']['steps'] if s.get('uses', '').startswith('actions/download-artifact@'))
        self.assertEqual(upload['with']['name'], download['with']['name'])

    def test_monitor_changes_reach_the_frozen_client(self):
        steps = self.jobs['windows']['steps']
        names = [s.get('name', s.get('uses')) for s in steps]
        render = next(s for s in steps if s.get('name') == 'Build desktop renderer')['run']
        self.assertLess(render.index('npm ci'), render.index('npm run build:ui'))
        self.assertLess(render.index('npm run build:ui'), render.index('npm run build:desktop'))
        self.assertIn('if ($LASTEXITCODE -ne 0)', render.split('npm run build:ui')[1])
        self.assertLess(names.index('Build desktop renderer'), names.index('Package Python, application and offline guide'))
        self.assertLess(names.index('Smoke-test frozen resources and service lifecycle'),
                        names.index('Test monitor API and frontend contracts'))
        self.assertLess(names.index('Compile installer'), names.index('Test monitor API and frontend contracts'))
        upload_index = next(i for i, step in enumerate(steps)
                            if step.get('with', {}).get('name') == 'CreatorHub-Windows-Candidate')
        self.assertLess(names.index('Test monitor API and frontend contracts'), upload_index)
        dependencies = next(s for s in steps if s.get('name') == 'Install build dependencies')['run']
        self.assertIn(' pytest ', dependencies)
        checks = next(s for s in steps if s.get('name') == 'Test monitor API and frontend contracts')['run']
        for test in ('test_monitor_accounts.py', 'test_monitor_intervals.py', 'test_engine_settings.py', 'test_web_optimizations.py'):
            self.assertIn(test, checks)
        smoke = (ROOT / 'desktop/smoke_windows.py').read_text(encoding='utf-8')
        for asset in ('app.js', 'engine-settings.js', 'workbench.js', 'workbench.css'):
            self.assertIn(f'"{asset}"', smoke)
        self.assertIn('assert data ==', smoke)

    def test_no_release_or_cloud_publication_from_ci(self):
        workflow = (ROOT / '.github/workflows/windows-installer.yml').read_text()
        for forbidden in ('gh release', 'contents: write', '/api/admin/', 'upload-link'):
            self.assertNotIn(forbidden, workflow)
        steps = self.jobs['acceptance']['steps']
        self.assertTrue(any('test_installer_offline.ps1' in step.get('run', '') for step in steps))

    def test_renderer_hook_preserves_real_vendor_loader_lookup(self):
        import runpy
        import shutil
        import tempfile
        from unittest.mock import patch
        from webview import util

        # Stage the actual wheel resources selected by our hook, then run the
        # vendor's lookup against that tree (no dummy DLLs or simulated paths).
        resources = runpy.run_path(str(ROOT / 'desktop/hooks/hook-webview.py'))['datas']
        with tempfile.TemporaryDirectory() as directory:
            stage = Path(directory)
            for source, destination in resources:
                folder = stage / destination
                folder.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, folder)
            with patch.object(util, '__file__', str(stage / 'webview/util.py')):
                for rid in ('win-arm64', 'win-x64', 'win-x86'):
                    loader = Path(util.interop_dll_path(rid)) / 'WebView2Loader.dll'
                    self.assertTrue(loader.is_file(), rid)
                    self.assertEqual(loader.read_bytes()[:2], b'MZ')
                for dll in ('Microsoft.Web.WebView2.Core.dll', 'Microsoft.Web.WebView2.WinForms.dll',
                            'WebBrowserInterop.dll'):
                    self.assertTrue(Path(util.interop_dll_path(dll)).is_file(), dll)
            self.assertEqual({p.relative_to(stage / 'webview/lib').as_posix()
                              for p in (stage / 'webview/lib').rglob('*.dll')}, {
                'Microsoft.Web.WebView2.Core.dll', 'Microsoft.Web.WebView2.WinForms.dll',
                'WebBrowserInterop.x64.dll',
                *(f'runtimes/{rid}/native/WebView2Loader.dll'
                  for rid in ('win-arm64', 'win-x64', 'win-x86')),
            })

    def test_build_smoke_isolated_but_installation_acceptance_uses_installed_files(self):
        import tempfile
        from desktop.smoke_windows import stage_executable

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'release'
            source.mkdir()
            executable = source / 'CreatorHub.exe'
            executable.write_bytes(b'fixture executable')
            browser = source / '_internal/browsers/chromium-42'
            browser.mkdir(parents=True)
            (browser / 'chrome.exe').write_bytes(b'fixture browser')
            copied = stage_executable(executable, root / 'smoke', isolate=True)
            self.assertEqual(copied.read_bytes(), executable.read_bytes())
            copied_browser = copied.parent / browser.relative_to(source)
            self.assertEqual((copied_browser / 'chrome.exe').read_bytes(), b'fixture browser')
            (copied_browser / 'debug.log').write_text('test runtime log')
            self.assertFalse((browser / 'debug.log').exists())
            # The independent install/reinstall check must run the actual install.
            self.assertEqual(stage_executable(executable, root / 'acceptance'), executable.resolve())
        build_smoke = next(step for step in self.jobs['windows']['steps']
                           if step.get('name') == 'Smoke-test frozen resources and service lifecycle')['run']
        self.assertIn('--isolate-bundle', build_smoke)
        self.assertIn('desktop/bundle_report.py', build_smoke)
        self.assertNotIn('--isolate-bundle', (ROOT / 'desktop/test_installer_offline.ps1').read_text())

    def test_real_native_preflight_gates_full_build_without_skipping_release_checks(self):
        preflight = yaml.load((ROOT / '.github/workflows/windows-preflight.yml').read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(set(preflight['on']), {'workflow_dispatch', 'workflow_call'})
        self.assertEqual(preflight['permissions'], {'contents': 'read'})
        self.assertEqual(self.jobs['preflight']['uses'], './.github/workflows/windows-preflight.yml')
        self.assertEqual(self.jobs['windows']['needs'], 'preflight')
        self.assertEqual(self.workflow['on']['workflow_dispatch']['inputs']['mode']['default'], 'installer')
        self.assertIn("inputs.mode != 'preflight'", self.jobs['windows']['if'])
        self.assertEqual(self.jobs['acceptance']['needs'], ['preflight', 'windows'])
        steps = preflight['jobs']['analysis']['steps']
        commands = '\n'.join(step.get('run', '') for step in steps)
        self.assertIn('desktop/build_windows.py --version $env:APP_VERSION --analysis-only', commands)
        self.assertIn('tests/test_windows_runtime_policy.py', commands)
        self.assertIn('-c desktop/constraints-windows.txt', commands)
        self.assertNotIn('prepare_webview2', commands)
        self.assertNotIn('ISCC', commands)
        upload = next(step for step in steps if step.get('uses', '').startswith('actions/upload-artifact@'))
        self.assertEqual(upload['if'], 'always()')
        self.assertIn('artifacts/windows-build-diagnostics/', upload['with']['path'])

    def test_candidate_reuse_requires_a_successful_unchanged_build(self):
        acceptance = self.jobs['acceptance']
        self.assertEqual(acceptance['permissions'], {'contents': 'read', 'actions': 'read'})
        self.assertIn("needs.preflight.result == 'success'", acceptance['if'])
        steps = acceptance['steps']
        resolve = next(s for s in steps if s.get('id') == 'candidate')['run']
        for condition in ("$_.conclusion -eq 'success'", '$run.head_repository.full_name',
                          '$run.head_branch', '$run.path'):
            self.assertIn(condition, resolve)
        validate = next(s for s in steps if s.get('name') == 'Verify candidate source and version')['run']
        self.assertIn('git diff --name-only', validate)
        self.assertIn('$manifest.source_commit -ne $env:SOURCE_COMMIT', validate)
        self.assertIn('$manifest.version -ne $env:EXPECTED_VERSION', validate)
        allowed = re.search(r'\$harnessOnly = @\(([^\n]+)\)', validate).group(1)
        self.assertNotIn('app/', allowed)
        self.assertNotIn('installer.iss', allowed)
        self.assertNotIn('build_windows.py', allowed)

    def test_offline_acceptance_restores_network_before_artifact_upload(self):
        steps = self.jobs['acceptance']['steps']
        restore = next(i for i, s in enumerate(steps) if s.get('name') == 'Restore runner network even after cancellation')
        self.assertEqual(steps[restore]['if'], 'always()')
        self.assertIn('-RestoreNetwork', steps[restore]['run'])
        for i, step in enumerate(steps):
            if step.get('uses', '').startswith('actions/upload-artifact@'):
                self.assertLess(restore, i)
        script = (ROOT / 'desktop/test_installer_offline.ps1').read_text()
        self.assertIn("$env:RUNNER_ENVIRONMENT -ne 'github-hosted'", script)
        self.assertIn('-DefaultOutboundAction Block', script)
        self.assertIn('$allowed | Disable-NetFirewallRule', script)
        self.assertIn('Assert-OfflinePolicy', script)
        self.assertIn("'Runner.Listener','Runner.Worker'", script)

    def test_analysis_only_uses_identical_spec_and_audit_before_omitting_executable(self):
        # Evaluate the real generated spec template for both modes. This catches
        # escaping errors on Windows paths without pretending to run PyInstaller.
        import ast
        from pathlib import PureWindowsPath
        from types import SimpleNamespace
        tree = ast.parse((ROOT / 'desktop/build_windows.py').read_text())
        template = next(node.args[0] for node in ast.walk(tree)
                        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name) and node.func.value.id == 'spec'
                        and node.func.attr == 'write_text')
        prefix = PureWindowsPath('D:/构建 空间/creatorhub')
        specifications = []
        for analysis_only in (False, True):
            context = {'ROOT': prefix, 'staging': prefix / 'build/windows',
                       'reports': prefix / 'artifacts/windows-build-diagnostics',
                       'resource_file': prefix / 'build/windows/release-resources.json',
                       'args': SimpleNamespace(analysis_only=analysis_only)}
            spec = eval(compile(ast.Expression(template), '<spec-template>', 'eval'), context)
            compile(spec, 'CreatorHub.spec', 'exec')
            specifications.append(spec.split('if not ', 1)[0])
            self.assertIn('audit_analysis(a, root, inputs', spec)
            self.assertIn("'desktop/launcher.py'", spec)
        self.assertEqual(*specifications)

    def test_complete_subprocess_output_is_retained_on_failure(self):
        import tempfile
        from desktop.build_windows import run_logged
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / 'pyinstaller.log'
            with self.assertRaises(subprocess.CalledProcessError):
                run_logged([sys.executable, '-c', 'import sys; print("collected DLL"); sys.exit(7)'], log)
            self.assertIn('collected DLL', log.read_text())

    def test_runtime_is_verified_and_required(self):
        script = (ROOT / 'desktop/prepare_webview2.ps1').read_text(encoding='utf-8')
        installer = (ROOT / 'desktop/installer.iss').read_text(encoding='utf-8')
        self.assertIn('Get-AuthenticodeSignature', script)
        self.assertIn('Microsoft Corporation', script)
        self.assertIn("$signature.Status -ne 'Valid'", script)
        self.assertIn('webview2-fixed.public.json', script)
        self.assertIn('SHA256', script)
        self.assertIn('msedge_renderer.dll', script)
        self.assertIn('System32\\expand.exe', script)
        self.assertNotIn('MicrosoftEdgeWebView2RuntimeInstaller', installer)
        self.assertIn('icacls.exe', installer)
        self.assertIn('*S-1-15-2-2:(OI)(CI)(RX)', installer)
        self.assertIn('*S-1-15-2-1:(OI)(CI)(RX)', installer)
        self.assertIn('{app}\\_internal\\webview2', installer)
        self.assertIn('RaiseException', installer)
        smoke = (ROOT / 'desktop/webview_smoke.py').read_text()
        self.assertIn('BrowserProcessId', smoke)
        self.assertIn('process.MainModule.FileName', smoke)

    def test_user_download_entries(self):
        for name in ('README.md', 'desktop/README.md', 'guide/index.html'):
            self.assertIn('https://github.com/3441293738/creatorhub/releases/latest',
                          (ROOT / name).read_text(encoding='utf-8'))

    def test_independent_updater_is_packaged_and_smoke_tested(self):
        builder = (ROOT / 'desktop/build_windows.py').read_text(encoding='utf-8')
        self.assertIn('"--onefile"', builder)
        self.assertIn('"CreatorHubUpdater"', builder)
        self.assertIn('(helper, "desktop/CreatorHubUpdater.exe")', builder)
        self.assertIn('"--self-test"', builder)
        steps = self.jobs['windows']['steps']
        smoke = next(step for step in steps if step.get('name') == 'Test frozen updater handoff with disposable fixtures')
        self.assertIn('CreatorHub/_internal/desktop/CreatorHubUpdater.exe', smoke['run'])

    def test_installer_requires_audited_file_manifest(self):
        installer = (ROOT / 'desktop/installer.iss').read_text(encoding='utf-8')
        self.assertIn('#ifndef AppFilesManifest', installer)
        self.assertIn('#include AppFilesManifest', installer)
        self.assertNotIn('recursesubdirs', installer)
        self.assertIn('MergeDuplicateFiles=yes', installer)

    def test_failure_diagnostics_survive_size_check(self):
        steps = self.jobs['windows']['steps']
        reporter = next(s for s in steps if s.get('name') == 'Record component sizes and failure diagnostics')
        uploader = next(s for s in steps if s.get('with', {}).get('name') == 'CreatorHub-Windows-Build-Diagnostics')
        self.assertEqual(reporter['if'], 'always()')
        self.assertEqual(uploader['if'], 'always()')
        self.assertIn('bundle_report.py', reporter['run'])
        self.assertIn('artifacts/windows-build-diagnostics/', uploader['with']['path'])

    def test_installer_defaults_to_vendored_simplified_chinese(self):
        installer = (ROOT / 'desktop/installer.iss').read_text(encoding='utf-8')
        languages = installer.split('[Languages]', 1)[1].split('[LangOptions]', 1)[0]
        self.assertIn('Name: "chinesesimplified"; MessagesFile: "languages\\ChineseSimplified.isl"', languages)
        self.assertEqual(len(re.findall(r'^Name:', languages, re.M)), 1)
        self.assertIn('ShowLanguageDialog=no', installer)
        self.assertIn('UsePreviousLanguage=no', installer)
        self.assertIn('AppVerName=CreatorHub v{#AppVersion}', installer)
        self.assertNotIn('compiler:Languages', languages)
        self.assertNotIn('Default.isl', languages)
        self.assertIn('DialogFontName=Microsoft YaHei UI', installer)

    def test_chinese_messages_cover_wizard_buttons_errors_and_uninstall(self):
        messages = configparser.ConfigParser(interpolation=None)
        messages.optionxform = str
        messages.read(ROOT / 'desktop/languages/ChineseSimplified.isl', encoding='utf-8-sig')
        self.assertEqual(messages['LangOptions']['LanguageID'], '$0804')
        for key in ('SetupWindowTitle', 'ButtonNext', 'ButtonBack', 'ButtonCancel', 'ButtonInstall',
                    'ButtonFinish', 'ButtonWizardBrowse', 'WizardSelectDir', 'SelectDirDesc',
                    'SelectDirBrowseLabel', 'DiskSpaceMBLabel', 'WizardSelectTasks', 'WizardReady',
                    'WizardPreparing', 'WizardInstalling', 'FinishedHeadingLabel',
                    'ConfirmUninstall', 'UninstallStatusLabel', 'SetupFileCorrupt'):
            with self.subTest(key=key):
                self.assertRegex(messages['Messages'][key], r'[\u4e00-\u9fff]')
        self.assertIn('[name]', messages['Messages']['SelectDirDesc'])
        self.assertIn('[mb]', messages['Messages']['DiskSpaceMBLabel'])
        self.assertIn('%1', messages['Messages']['SetupWindowTitle'])

    def test_custom_installer_messages_and_translation_license_are_wired(self):
        installer = (ROOT / 'desktop/installer.iss').read_text(encoding='utf-8')
        for key in ('WebView2PermissionsFailed', 'UninstallKeepData'):
            self.assertIn(f"CustomMessage('{key}')", installer)
            value = re.search(rf'^{key}=(.+)$', installer, re.M).group(1)
            self.assertRegex(value, r'[\u4e00-\u9fff]')
        self.assertIn('Description: "{cm:CreateDesktopIcon}"', installer)
        self.assertIn('Description: "{cm:LaunchCreatorHub}"', installer)
        self.assertNotIn('Description: "Create a desktop shortcut"', installer)
        self.assertNotIn('Description: "Launch CreatorHub"', installer)
        license_path = ROOT / 'desktop/languages/ChineseSimplified-LICENSE.txt'
        self.assertIn('MIT License', license_path.read_text(encoding='utf-8'))
        from desktop.bundle_policy import repository_resources
        self.assertIn((license_path, 'desktop/licenses/ChineseSimplified-LICENSE.txt'),
                      repository_resources(ROOT))


if __name__ == '__main__':
    unittest.main()
