"""Run the shipping binary in a copied directory with no developer Python path."""
from __future__ import annotations
import argparse
import ctypes
from ctypes import wintypes
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
APP = '沪上化学智研台'
RESTORED_TITLE = '独立恢复副本'


def verification_context(root, environment):
    """Keep local trials separate from release assets and label them with the real source."""
    output = Path(root).resolve() if root else ROOT
    sha = environment.get('SHCHEM_SOURCE_SHA') or environment.get('GITHUB_SHA')
    if not sha:
        sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    if not re.fullmatch('[a-fA-F0-9]{40}', sha):
        raise ValueError('Expected a full source commit')
    run = environment.get('GITHUB_RUN_ID') or None
    if not run and not root:
        raise ValueError('Use --output-root with a fresh directory for local verification')
    return output, sha, run


def build_metadata(version, sha, run):
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version):
        raise ValueError('Invalid desktop version')
    marker = '' if run else f'-local-{sha[:12]}'
    name = f'ShanghaiChem-{version}{marker}-Windows-x64'
    metadata = {'version': version, 'source_commit': sha, 'workflow_run': run, 'trial': True}
    return name, metadata


def _trial_environment(temp, sha):
    env = os.environ.copy()
    for key in ('PYTHONHOME', 'PYTHONPATH', 'PYTHONPYCACHEPREFIX', 'SHCHEM_WORKSPACE_ROOT',
                'QT_QPA_PLATFORM', 'QT_PLUGIN_PATH', 'QML2_IMPORT_PATH', 'QT_SCALE_FACTOR'):
        env.pop(key, None)
    system_root = env.get('SystemRoot') or env.get('SYSTEMROOT')
    if not system_root:
        raise RuntimeError('Windows system directory is unavailable')
    env['PATH'] = os.pathsep.join((str(Path(system_root) / 'System32'), system_root))
    env['GITHUB_SHA'] = sha
    for name, folder in (('LOCALAPPDATA', 'profile'), ('APPDATA', 'roaming'),
                         ('USERPROFILE', 'home'), ('TEMP', 'tmp')):
        path = temp / folder
        path.mkdir()
        env[name] = str(path)
    env['HOME'] = env['USERPROFILE']
    env['HOMEDRIVE'], env['HOMEPATH'] = os.path.splitdrive(env['USERPROFILE'])
    env['TMPDIR'] = env['TMP'] = env['TEMP']
    return env


def _restored_directory(probe, backup):
    root = probe.resolve() / 'backup-demo'
    name = (root / 'restored-directory.txt').read_text(encoding='utf-8').strip()
    if (not name or name in ('.', '..') or Path(name).name != name
            or name != backup['restored_profile'] or backup['restore_checked'] is not True):
        raise ValueError('Unexpected restored profile in package probe')
    restored = root / name
    if restored.resolve() != restored or not (restored / 'restored-profile.json').is_file():
        raise ValueError('Expected an independent restored profile inside backup-demo')
    return restored


class _Window(NamedTuple):
    hwnd: int
    title: str
    enabled: bool
    has_owner: bool
    tool_window: bool
    class_name: str

    def matches(self, restored):
        # The launcher's native error dialog also uses APP as its caption.
        return (self.enabled and not self.has_owner and not self.tool_window
                and self.class_name not in ('', '#32770') and self.title.startswith(APP)
                and (RESTORED_TITLE in self.title) == restored)


class _NativeWindows:
    """Bind pointer-sized Win32 arguments only for a real Windows trial."""

    def __init__(self):
        api = self.api = ctypes.WinDLL('user32', use_last_error=True)
        hwnd, uint = wintypes.HWND, wintypes.UINT
        self.callback = ctypes.WINFUNCTYPE(wintypes.BOOL, hwnd, wintypes.LPARAM)
        api.EnumWindows.argtypes = [self.callback, wintypes.LPARAM]
        api.GetWindowThreadProcessId.argtypes = [hwnd, ctypes.POINTER(wintypes.DWORD)]
        api.IsWindowVisible.argtypes = api.IsWindowEnabled.argtypes = [hwnd]
        api.GetWindow.argtypes = [hwnd, uint]
        api.GetWindow.restype = hwnd
        api.GetWindowLongW.argtypes = [hwnd, ctypes.c_int]
        api.GetWindowTextW.argtypes = api.GetClassNameW.argtypes = [hwnd, wintypes.LPWSTR, ctypes.c_int]
        message = [hwnd, uint, wintypes.WPARAM, wintypes.LPARAM]
        api.PostMessageW.argtypes = message
        api.SendMessageTimeoutW.argtypes = message + [uint, uint, ctypes.POINTER(ctypes.c_size_t)]
        api.SendMessageTimeoutW.restype = ctypes.c_ssize_t

    def belongs_to(self, hwnd, pid):
        owner = wintypes.DWORD()
        return bool(self.api.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))) and owner.value == pid

    def inspect(self, hwnd, pid):
        api = self.api
        if not self.belongs_to(hwnd, pid) or not api.IsWindowVisible(hwnd):
            return None
        title = ctypes.create_unicode_buffer(512)
        kind = ctypes.create_unicode_buffer(256)
        api.GetWindowTextW(hwnd, title, len(title))
        api.GetClassNameW(hwnd, kind, len(kind))
        has_owner = bool(api.GetWindow(hwnd, 4))  # GW_OWNER
        tool_window = bool(api.GetWindowLongW(hwnd, -20) & 0x80)  # GWL_EXSTYLE, WS_EX_TOOLWINDOW
        return _Window(hwnd, title.value, bool(api.IsWindowEnabled(hwnd)), has_owner, tool_window, kind.value)

    def visible(self, pid):
        handles = []

        @self.callback
        def visit(hwnd, _):
            handles.append(hwnd)
            return True

        if not self.api.EnumWindows(visit, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        return [window for hwnd in handles if (window := self.inspect(hwnd, pid))]

    def responsive(self, hwnd, timeout_ms):
        # A bounded WM_NULL round trip checks the GUI thread without changing focus.
        flags = 0x0002 | 0x0020  # SMTO_ABORTIFHUNG | SMTO_ERRORONEXIT
        result = ctypes.c_size_t()
        return bool(self.api.SendMessageTimeoutW(hwnd, 0, 0, 0, flags, timeout_ms, ctypes.byref(result)))

    def close(self, hwnd, pid):
        if not self.belongs_to(hwnd, pid):
            raise RuntimeError('Window owner changed before WM_CLOSE')
        if not self.api.PostMessageW(hwnd, 0x0010, 0, 0):  # WM_CLOSE
            raise ctypes.WinError(ctypes.get_last_error())


def _verify_native_launch(exe, temp, env, qa, *, restored=None):
    """Only close a stable, responsive workbench owned by this launch."""
    stage = 'restored' if restored is not None else 'normal'
    command = [str(exe)]
    if restored is not None:
        command.extend(['--personal-state', str(restored)])
    profile = Path(env['LOCALAPPDATA'])
    diagnostic = {'stage': stage, 'phase': 'launch'}
    process = None
    started = time.monotonic()
    try:
        windows = _NativeWindows()
        process = subprocess.Popen(command, cwd=temp, env=env)
        diagnostic.update(pid=process.pid, phase='startup')
        deadline = started + 45
        candidate, stable_since = None, started
        while time.monotonic() < deadline:
            code = process.poll()
            if code is not None:
                raise RuntimeError(f'{stage} executable exited before WM_CLOSE (code {code})')
            if (profile / 'ShanghaiChem/DesktopWorkbench/startup-error.log').is_file():
                raise RuntimeError(f'{stage} executable wrote startup error')
            visible = windows.visible(process.pid)
            diagnostic['windows'] = [window._asdict() for window in visible]
            matches = [window for window in visible if window.matches(restored is not None)]
            current = matches[0] if len(matches) == 1 else None
            now = time.monotonic()
            if current != candidate:
                candidate, stable_since = current, now
            elif current and now - stable_since >= 1 and now < deadline:
                timeout_ms = max(1, min(500, int((deadline - now) * 1000)))
                responsive = windows.responsive(current.hwnd, timeout_ms)
                diagnostic['last_probe'] = {'hwnd': current.hwnd, 'responsive': responsive}
                # The HWND can disappear or be reused while waiting for a response.
                if (responsive and windows.inspect(current.hwnd, process.pid) == current
                        and process.poll() is None and time.monotonic() < deadline):
                    diagnostic['phase'] = 'post-close'
                    windows.close(current.hwnd, process.pid)
                    break
                candidate = None
            time.sleep(max(0, min(.1, deadline - time.monotonic())))
        else:
            raise TimeoutError(f'{stage} native main window did not become ready within 45 seconds')
        diagnostic['phase'] = 'exit'
        code = process.wait(timeout=20)
        if code != 0:
            raise RuntimeError(f'{stage} executable exited with code {code}')
        if any(profile.rglob('startup-error.log')):
            raise RuntimeError(f'{stage} executable wrote startup error')
    except BaseException as exc:
        diagnostic.update(error=str(exc), elapsed_seconds=round(time.monotonic() - started, 3))
        try:
            if process is not None and process.poll() is None:
                process.kill()
                process.wait(timeout=5)
        finally:
            (qa / f'{stage}-native-failure.json').write_text(
                json.dumps(diagnostic, ensure_ascii=False, indent=2), encoding='utf-8')
            for file in profile.rglob('startup-error.log'):
                shutil.copyfile(file, qa / f'{stage}-startup-error.log')
        raise


# Report key, output directory, executable switch, report file, timeout (s).
WORKFLOWS = (
    ('scan_numbering', 'scan', 'scan-numbers', 'scan-probe.json', 240),
    ('explorer_performance', 'explorer', 'explorer', 'explorer-probe.json', 180),
    ('student_review', 'student-review', 'student-review', 'student-review-probe.json', 240),
    ('work_batch', 'work-batch', 'work-batch', 'work-batch-probe.json', 180),
    ('exam_analysis', 'exam', 'exam', 'exam-probe.json', 180),
    ('teaching_closure', 'closure', 'closure', 'closure-probe.json', 300),
    ('lesson_design', 'lesson-design', 'lesson-design', 'lesson-design-probe.json', 300),
    ('lesson_import', 'lesson-import', 'lesson-import', 'lesson-import-probe.json', 300),
)


def _verify_build(package, sha):
    """Never relabel a previous build with the current checkout's HEAD."""
    stamp = package / '_internal/workbench-source.json'
    if not stamp.is_file():
        raise ValueError('Missing build provenance. Build a clean checkout using desktop_build.ps1.')
    record = json.loads(stamp.read_text(encoding='utf-8-sig'))
    digest = hashlib.sha256((package / (APP + '.exe')).read_bytes()).hexdigest()
    if record.get('source_commit') != sha or record.get('executable_sha256') != digest:
        raise ValueError('The built executable does not match the requested source revision or SHA-256')
    return digest


def _verify_report(folder, report, build):
    """Check the actual child output before aggregating it into package evidence."""
    if (report.get('frozen') is not True or report.get('version') != build['version']
            or report.get('source_commit') != build['source_commit']):
        raise ValueError(f'Mismatched binary or revision in {folder.name}')
    if report.get('uncaught_errors') or any(report.get(field, 0) != 0 for field in (
        'network_requests', 'model_calls', 'review_transport_requests', 'import_model_calls',
    )):
        raise ValueError(f'Unexpected error or external request in {folder.name}')
    checks = report.get('checks')
    if checks is not None and (not checks or not all(value is True for value in checks.values())):
        raise ValueError(f'Incomplete checks in {folder.name}')
    if not report.get('screenshots'):
        raise ValueError(f'Missing screenshots in {folder.name}')
    seen = set()
    for record in report['screenshots']:
        name = record['file']
        path = folder / name
        if (name in seen or not name.endswith('.png') or Path(name).name != name
                or path.resolve().parent != folder.resolve()
                or hashlib.sha256(path.read_bytes()).hexdigest() != record['sha256']):
            raise ValueError(f'Invalid screenshot evidence in {folder.name}')
        seen.add(name)


def _verify_paper_pages(folder, report):
    """A valid screenshot hash alone does not demonstrate a complete A4 page."""
    from PIL import Image

    paper = report['paper_numbering']
    emitted = {entry['file']: entry['sha256'] for entry in report['screenshots']}
    for role in ('student', 'teacher'):
        pages = paper.get('full_pdf_pages', {}).get(role, [])
        if not pages or len(pages) != paper['actual_pdf_pages'][role]:
            raise ValueError(f'Missing {role} paper pages')
        for number, entry in enumerate(pages, 1):
            suffix = '' if number == 1 else f'-{number}'
            name = f'paper-renumbered-{role}{suffix}.png'
            if entry.get('file') != name or not emitted.get(name) or emitted[name] != entry.get('sha256'):
                raise ValueError(f'Unbound paper image: {name}')
            with Image.open(folder / name) as image:
                if image.format != 'PNG' or image.width < 1000 or abs(image.width / image.height - 210 / 297) >= .002:
                    raise ValueError(f'Incomplete A4 page: {name}')
                image.verify()


def _run_probe(exe, temp, env, qa, build, *, folder, flag, filename, timeout):
    # The backup demo must be outside the source tree for the restored CLI launch.
    target = (temp if flag == 'package' else qa) / folder
    print(f'Checking {flag} ...', flush=True)
    try:
        subprocess.run([str(exe), '--verify-' + flag, str(target)], cwd=temp, env=env,
                       timeout=timeout, check=True)
    finally:
        if target.parent == temp and target.is_dir():
            shutil.copytree(target, qa / folder)
        errors = list(Path(env['LOCALAPPDATA']).rglob('startup-error.log'))
        for error in errors:
            shutil.copyfile(error, qa / (folder + '-startup-error.log'))
    if errors:
        raise RuntimeError(f'{flag} wrote a startup error')
    report = json.loads((target / filename).read_text(encoding='utf-8'))
    _verify_report(target, report, build)
    if flag == 'scan-numbers':
        if (not all(report.get(key) for key in (
                'source_unchanged', 'two_audiences_exported', 'outside_regions_unchanged',
                'independent_paper_entry', 'ui_reorder_saved_new_binding'))
                or not all(report['pages'][role] > 0 for role in ('student', 'teacher'))):
            raise ValueError('Incomplete scan-numbering or PDF export checks')
    elif flag != 'package' and (not report.get('checks') or report.get('uncaught_errors') != []):
        raise ValueError(f'Missing check results for {flag}')
    return report


def _add_trial_files(package, build):
    DESKTOP_VERSION, sha = build['version'], build['source_commit']
    notices = package/'THIRD_PARTY_LICENSES'
    notices.mkdir(exist_ok=True)
    names = ('PySide6','PySide6_Essentials','PySide6_Addons','shiboken6','Pillow','python-docx',
             'python-pptx','pypdf','pypdfium2','jsonschema','lxml','attrs','referencing','rpds-py','XlsxWriter','typing_extensions')
    versions = []
    for name in names:
        dist = metadata.distribution(name)
        versions.append(dict(name=name, version=dist.version))
        for file in dist.files or ():
            if (file.name.lower().startswith(('license','copying','notice','copyright'))
                    and file.suffix.lower() not in ('.py','.pyc','.dll','.pyd')):
                source = Path(dist.locate_file(file))
                if source.is_file():
                    destination = notices/name/file.name
                    destination.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(source,destination)
    python_license = Path(sys.base_prefix)/'LICENSE.txt'
    if python_license.is_file(): shutil.copyfile(python_license,notices/'Python-LICENSE.txt')
    (package/'COMPONENTS.json').write_text(json.dumps(versions,indent=2),encoding='utf-8')
    fonts=[str(p.relative_to(package)) for p in package.rglob('*') if p.suffix.lower() in ('.ttf','.ttc','.otf','.woff','.woff2')]
    if fonts:
        raise ValueError('Do not redistribute system/font files: ' + str(fonts))
    (package/'使用前请读.txt').write_text(
        f'沪上化学智研台 · Windows x64 测试构建\n程序内版本号 {DESKTOP_VERSION}，源码提交 {sha}。\n'
        '请完整解压，保留 _internal 目录，双击“沪上化学智研台.exe”。无需另装 Python。\n'
        '本包包含教材速查索引，不附教材原书、个人草稿、学生资料或模型配置。\n'
        '原书阅读需要匹配版本的本地 PDF。真实试卷分页需要 LibreOffice 或 Microsoft Word。\n'
        '直接启动会沿用当前用户的本地工作台资料。请用设置中的本机检查确认路径。\n'
        '本包未签名。使用前请核对交付清单中的 SHA-256，保留系统防护。\n', encoding='utf-8')
    (package / 'BUILD.json').write_text(json.dumps(build, indent=2), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package', type=Path)
    parser.add_argument('--output-root', type=Path, help='Parent of package-qa and release-assets')
    parser.add_argument('--office-program', type=Path, help='Optional local LibreOffice program folder')
    args = parser.parse_args()
    package = args.package.resolve()
    if not (package / (APP + '.exe')).is_file() or not (package / '_internal').is_dir():
        raise ValueError('Expected a complete Windows desktop package')
    output, sha, run_id = verification_context(args.output_root, os.environ)
    if output.is_relative_to(package):
        raise ValueError('Verification output cannot be placed inside the package')
    if args.office_program and not (args.office_program / 'soffice.exe').is_file():
        raise ValueError('The selected Office directory must contain soffice.exe')
    sys.path.insert(0, str(ROOT))
    from integrations.deeptutor_shchem_v1.desktop_version import DESKTOP_VERSION
    archive_name, build = build_metadata(DESKTOP_VERSION, sha, run_id)
    qa = output / 'package-qa'
    release = output / 'release-assets'
    if (release / (archive_name + '.zip')).exists():
        raise FileExistsError('An archive with this name already exists')
    qa.mkdir(parents=True, exist_ok=args.output_root is None)
    with tempfile.TemporaryDirectory(prefix='shchem-detached-') as temporary:
        temp = Path(temporary)
        detached = temp / package.name
        shutil.copytree(package, detached)
        exe = detached / (APP + '.exe')
        executable_sha = _verify_build(detached, sha)
        _add_trial_files(detached, build)
        env = _trial_environment(temp, sha)
        print('Checking fresh Windows launch ...', flush=True)
        _verify_native_launch(exe, temp, env, qa)
        env['QT_QPA_PLATFORM'] = 'offscreen'
        if args.office_program:
            env['PATH'] += os.pathsep + str(args.office_program.resolve())
        report = _run_probe(exe, temp, env, qa, build, folder='probe', flag='package',
                            filename='package-probe.json', timeout=420)
        first_run = {
            'lanes': ['word_native', 'visual_native', 'unified'],
            'import_available': True, 'empty_counts_known': True,
        }
        desk = report['teacher_desk']
        paper = report['paper_numbering']
        _verify_paper_pages(qa / 'probe', report)
        if (not all(paper.get(key) is True for key in (
                'a4_exam_typography', 'aligned_native_choices', 'numbered_folios', 'separate_answer_booklet',
                'source_bytes_unchanged', 'reference_numbers_updated', 'reordered_student_and_teacher'))
                or not all(paper['actual_pdf_pages'][role] > 0 for role in ('student', 'teacher'))):
            raise ValueError('Missing native paper formatting or dual PDF pagination')
        if (report['module_origin'] != 'bundle' or report['first_run_search'] != first_run
                or not all(desk.get(key) is True for key in (
                    'home_search', 'compact_timer', 'same_local_time_on_home_and_shelf',
                    'pinned_work_title', 'compact_student_consent_cancelled',
                ))
                or desk['textbook_books'] != 5 or desk['model_calls'] != 0
                or not report['pdf_pages'] or report['uncaught_errors'] != []):
            raise ValueError('Incomplete first-run, textbook, navigation or rendering checks')
        restored = _restored_directory(temp / 'probe', report['lesson_backup'])
        native_env = env.copy()
        native_env.pop('QT_QPA_PLATFORM')
        print('Checking restored Windows launch and scaling ...', flush=True)
        _verify_native_launch(exe, temp, native_env, qa, restored=restored)
        report['lesson_backup']['native_restored_cli_start_and_close'] = True
        from typography_ci import scaled_runs
        original_environ = os.environ.copy()
        try:
            os.environ.clear()
            os.environ.update(native_env)
            scaled_runs(qa / 'font-scaling', executable=exe)
        finally:
            os.environ.clear()
            os.environ.update(original_environ)
        report['font_scaling'] = json.loads((qa / 'font-scaling/scaling-summary.json').read_text(encoding='utf-8'))
        for scale in report['font_scaling']:
            folder = 'scale-' + scale['requested_scale'].replace('.', '_')
            _verify_report(qa / 'font-scaling' / folder, scale, build)
        for key, folder, flag, filename, timeout in WORKFLOWS:
            report[key] = _run_probe(exe, temp, env, qa, build, folder=folder,
                                     flag=flag, filename=filename, timeout=timeout)
        if report['work_batch']['checks'].get('score_and_pending_without_catalog') is not True:
            raise ValueError('Missing batch review without local curriculum')
        report.update(source_commit=sha, workflow_run=run_id, executable_sha256=executable_sha,
                      normal_native_start_and_close=True, detached_directory=True,
                      cleared_python_and_workspace_environment=True, system_fonts_bundled=False)
        # Package the exact copied tree that was verified, never the developer directory.
        if _verify_build(detached, sha) != executable_sha:
            raise ValueError('Executable changed during verification')
        release.mkdir(parents=True, exist_ok=True)
        archive = Path(shutil.make_archive(str(temp / archive_name), 'zip', temp, detached.name))
        with archive.open('rb') as stream:
            report['archive_sha256'] = hashlib.file_digest(stream, 'sha256').hexdigest()
        shutil.move(archive, release / archive.name)
        (qa / 'package-verification.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'Verified {archive.name}  SHA-256 {report["archive_sha256"]}', flush=True)


if __name__ == '__main__':
    main()
