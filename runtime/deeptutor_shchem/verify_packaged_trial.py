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

ROOT = Path(__file__).resolve().parents[2]
APP = '沪上化学智研台'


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
    assert not fonts, 'Do not redistribute system/font files: '+str(fonts)
    (package/'使用前请读.txt').write_text(
        f'沪上化学智研台 · Windows x64 测试构建\n程序内版本号 {DESKTOP_VERSION}，源码提交 {sha}。\n'
        '请完整解压，保留 _internal 目录，双击“沪上化学智研台.exe”。无需另装 Python。\n'
        '本包包含教材速查索引，不附教材原书、个人草稿、学生资料或模型配置。\n'
        '原书阅读需要匹配版本的本地 PDF。真实试卷分页需要 LibreOffice 或 Microsoft Word。\n'
        '直接启动会沿用当前用户的本地工作台资料。请用设置中的本机检查确认路径。\n'
        '本包未签名。使用前请核对交付清单中的 SHA-256，保留系统防护。\n', encoding='utf-8')
    with tempfile.TemporaryDirectory(prefix='shchem-detached-') as temporary:
        temp=Path(temporary)
        detached=temp/'app'
        shutil.copytree(package,detached)
        exe=detached/(APP+'.exe')
        env=os.environ.copy()
        for key in ('PYTHONHOME','PYTHONPATH','PYTHONPYCACHEPREFIX','SHCHEM_WORKSPACE_ROOT',
                    'QT_QPA_PLATFORM','QT_PLUGIN_PATH','QML2_IMPORT_PATH','QT_SCALE_FACTOR'):
            env.pop(key,None)
        system_root = os.environ.get('SystemRoot') or os.environ.get('SYSTEMROOT')
        if not system_root:
            raise RuntimeError('Windows system directory is unavailable')
        env['PATH']=os.pathsep.join((str(Path(system_root)/'System32'),system_root))
        env['GITHUB_SHA'] = sha
        env['LOCALAPPDATA']=str(temp/'profile')
        normal=subprocess.Popen([str(exe)],cwd=temp,env=env)
        found=[]
        user32=ctypes.WinDLL('user32',use_last_error=True)
        callback=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
        user32.IsWindowVisible.argtypes=[wintypes.HWND]
        user32.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
        user32.PostMessageW.argtypes=[wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM]
        @callback
        def visit(hwnd, _):
            pid=wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd,ctypes.byref(pid))
            if pid.value==normal.pid and user32.IsWindowVisible(hwnd): found.append(hwnd)
            return True
        started=time.monotonic()
        try:
            while not found and time.monotonic()-started<45:
                assert normal.poll() is None, 'Normal executable exited before opening'
                user32.EnumWindows(visit,0)
                time.sleep(.1)
            assert found, 'Normal native window did not open'
            time.sleep(1)
            user32.PostMessageW(found[0],0x0010,0,0)
            assert normal.wait(timeout=20)==0
        finally:
            if normal.poll() is None: normal.kill();normal.wait()
            for file in (temp/'profile').rglob('startup-error.log'):
                shutil.copyfile(file,qa/'normal-startup-error.log')
        errors=list((temp/'profile').rglob('startup-error.log'))
        for file in errors: shutil.copyfile(file,qa/'normal-startup-error.log')
        assert not errors, 'Normal executable wrote startup error'
        probe=temp/'probe'
        env['QT_QPA_PLATFORM']='offscreen'
        if args.office_program:
            env['PATH'] += os.pathsep + str(args.office_program.resolve())
        run=subprocess.run([str(exe),'--verify-package',str(probe)],cwd=temp,env=env,timeout=420)
        if probe.exists(): shutil.copytree(probe,qa/'probe',dirs_exist_ok=True)
        for file in (temp/'profile').rglob('startup-error.log'):
            shutil.copyfile(file,qa/'probe-startup-error.log')
        assert run.returncode==0, 'Packaged smoke failed; see collected diagnostic'
        report=json.loads((probe/'package-probe.json').read_text(encoding='utf-8'))
        assert report['frozen'] and report['module_origin']=='bundle'
        assert report['version'] == DESKTOP_VERSION
        assert report['teacher_desk']['home_search'] and report['teacher_desk']['compact_timer']
        assert report['teacher_desk']['textbook_books'] == 5
        assert report['pdf_pages'] and not report['uncaught_errors']
        restored_name=(probe/'backup-demo/restored-directory.txt').read_text(encoding='utf-8').strip()
        restored=probe/'backup-demo'/restored_name
        assert restored.is_dir() and Path(restored_name).name==restored_name
        found.clear()
        native_env=env.copy();native_env.pop('QT_QPA_PLATFORM',None)
        normal=subprocess.Popen([str(exe),'--personal-state',str(restored)],cwd=temp,env=native_env)
        started=time.monotonic()
        try:
            while not found and time.monotonic()-started<45:
                assert normal.poll() is None, 'Restored-profile executable exited early'
                user32.EnumWindows(visit,0);time.sleep(.1)
            assert found, 'Restored-profile window did not open'
            title=ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
            user32.GetWindowTextW(found[0],title,512)
            assert '独立恢复副本' in title.value, 'Wrong personal profile was opened'
            user32.PostMessageW(found[0],0x0010,0,0)
            assert normal.wait(timeout=20)==0
        finally:
            if normal.poll() is None:normal.kill();normal.wait()
        report['lesson_backup']['native_restored_cli_start_and_close']=True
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
        scan_target = qa / 'scan'
        scan_run = subprocess.run([str(exe), '--verify-scan-numbers', str(scan_target)],cwd=temp,env=env,timeout=240)
        for file in (temp/'profile').rglob('startup-error.log'):
            shutil.copyfile(file,qa/'scan-startup-error.log')
        assert scan_run.returncode == 0, 'Packaged scan-number workflow failed'
        report['scan_numbering'] = json.loads((scan_target/'scan-probe.json').read_text(encoding='utf-8'))
        explorer_target = qa / 'explorer'
        explorer_run = subprocess.run([str(exe), '--verify-explorer', str(explorer_target)], cwd=temp, env=env, timeout=180)
        for file in (temp/'profile').rglob('startup-error.log'):
            shutil.copyfile(file,qa/'explorer-startup-error.log')
        assert explorer_run.returncode == 0, 'Packaged question-page workflow failed'
        report['explorer_performance'] = json.loads((explorer_target/'explorer-probe.json').read_text(encoding='utf-8'))
        review_target = qa / 'student-review'
        review_run = subprocess.run([str(exe), '--verify-student-review', str(review_target)], cwd=temp, env=env, timeout=240)
        for file in (temp/'profile').rglob('startup-error.log'):
            shutil.copyfile(file,qa/'review-startup-error.log')
        assert review_run.returncode == 0, 'Packaged student-review workflow failed'
        report['student_review'] = json.loads((review_target/'student-review-probe.json').read_text(encoding='utf-8'))
        batch_target = qa / 'work-batch'
        batch_run = subprocess.run([str(exe), '--verify-work-batch', str(batch_target)], cwd=temp, env=env, timeout=180)
        for file in (temp/'profile').rglob('startup-error.log'):
            shutil.copyfile(file,qa/'batch-startup-error.log')
        assert batch_run.returncode == 0, 'Packaged work-batch workflow failed'
        report['work_batch'] = json.loads((batch_target/'work-batch-probe.json').read_text(encoding='utf-8'))
        exam_target = qa / 'exam'
        exam_run = subprocess.run([str(exe), '--verify-exam', str(exam_target)], cwd=temp, env=env, timeout=180)
        for file in (temp/'profile').rglob('startup-error.log'):
            shutil.copyfile(file,qa/'exam-startup-error.log')
        assert exam_run.returncode == 0, 'Packaged exam dashboard failed'
        report['exam_analysis'] = json.loads((exam_target/'exam-probe.json').read_text(encoding='utf-8'))
        closure_target = qa / 'closure'
        closure_run = subprocess.run([str(exe), '--verify-closure', str(closure_target)], cwd=temp, env=env, timeout=300)
        for file in (temp/'profile').rglob('startup-error.log'):
            shutil.copyfile(file,qa/'closure-startup-error.log')
        assert closure_run.returncode == 0, 'Packaged teacher-score / real-library / retest workflow failed'
        report['teaching_closure'] = json.loads((closure_target/'closure-probe.json').read_text(encoding='utf-8'))
        lesson_target = qa / 'lesson-design'
        lesson_run = subprocess.run([str(exe), '--verify-lesson-design', str(lesson_target)],
                                    cwd=temp, env=env, timeout=300)
        for file in (temp/'profile').rglob('startup-error.log'):
            shutil.copyfile(file,qa/'lesson-startup-error.log')
        assert lesson_run.returncode == 0, 'Packaged lesson design and linked-output workflow failed'
        report['lesson_design'] = json.loads((lesson_target/'lesson-design-probe.json').read_text(encoding='utf-8'))
        imported_target = qa / 'lesson-import'
        imported_run = subprocess.run([str(exe), '--verify-lesson-import', str(imported_target)], cwd=temp, env=env, timeout=300)
        for file in (temp/'profile').rglob('startup-error.log'):
            shutil.copyfile(file,qa/'lesson-import-startup-error.log')
        assert imported_run.returncode == 0, 'Packaged existing-result import and restored lesson outputs failed'
        report['lesson_import'] = json.loads((imported_target/'lesson-import-probe.json').read_text(encoding='utf-8'))
        report.update(source_commit=sha,workflow_run=run_id,
            executable_sha256=hashlib.sha256(exe.read_bytes()).hexdigest(),normal_native_start_and_close=True,detached_directory=True,
            cleared_python_and_workspace_environment=True,system_fonts_bundled=False)
        (qa/'package-verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    (package/'BUILD.json').write_text(json.dumps(build,indent=2),encoding='utf-8')
    release.mkdir(parents=True,exist_ok=True)
    shutil.make_archive(str(release/archive_name),'zip',package.parent,package.name)


if __name__=='__main__': main()
