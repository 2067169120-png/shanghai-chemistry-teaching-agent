"""Exercise the detached package launch without opening a window or starting a process."""
import ctypes
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import Mock, call

import pytest

from runtime.deeptutor_shchem import verify_packaged_trial as trial


class Window(NamedTuple):
    title: str = trial.APP
    pid: int = 42
    visible: bool = True
    enabled: bool = True
    owner: int = 0
    ex_style: int = 0
    kind: str = 'Qt6QWindowIcon'


RESTORED = trial.APP + ' · 独立恢复副本'


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    """Fake the Win32 calls below the handle, PID and message checks."""
    clock = SimpleNamespace(now=0.0)
    clock.monotonic = lambda: clock.now
    clock.sleep = lambda seconds: setattr(clock, 'now', clock.now + seconds)
    monkeypatch.setattr(trial, 'time', clock)
    process = Mock(pid=42)
    process.poll.return_value = None
    process.wait.return_value = 0
    popen = Mock(return_value=process)
    monkeypatch.setattr(trial, 'subprocess', SimpleNamespace(Popen=popen))
    api = Mock()
    monkeypatch.setattr(ctypes, 'WinDLL', lambda *a, **kw: api, raising=False)
    monkeypatch.setattr(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE, raising=False)
    monkeypatch.setattr(ctypes, 'WinError', lambda code: OSError(f'Win32 {code}'), raising=False)
    monkeypatch.setattr(ctypes, 'get_last_error', lambda: 5, raising=False)
    windows = {}
    api.EnumWindows.side_effect = lambda visit, arg: all(visit(hwnd, arg) for hwnd in windows)

    def get_pid(hwnd, pointer):
        ctypes.cast(pointer, ctypes.POINTER(trial.wintypes.DWORD))[0] = windows[hwnd].pid
        return 1

    api.GetWindowThreadProcessId.side_effect = get_pid
    api.IsWindowVisible.side_effect = lambda hwnd: windows[hwnd].visible
    api.IsWindowEnabled.side_effect = lambda hwnd: windows[hwnd].enabled
    api.GetWindow.side_effect = lambda hwnd, _: windows[hwnd].owner
    api.GetWindowLongW.side_effect = lambda hwnd, _: windows[hwnd].ex_style
    api.GetWindowTextW.side_effect = lambda hwnd, out, _: setattr(out, 'value', windows[hwnd].title)
    api.GetClassNameW.side_effect = lambda hwnd, out, _: setattr(out, 'value', windows[hwnd].kind)
    api.SendMessageTimeoutW.return_value = api.PostMessageW.return_value = True
    qa = tmp_path / 'qa'
    qa.mkdir()
    env = {'LOCALAPPDATA': str(tmp_path / 'profile')}
    exe = tmp_path / 'test.exe'

    def launch(restored=None):
        trial._verify_native_launch(exe, tmp_path, env, qa, restored=restored)

    return SimpleNamespace(launch=launch, api=api, windows=windows, process=process, clock=clock,
                           popen=popen, qa=qa, exe=exe, env=env)


@pytest.mark.parametrize('restore', [False, True])
def test_only_close_the_responsive_main_window_of_this_launch(desktop, tmp_path, restore):
    d = desktop
    restored = tmp_path / '备课恢复-1' if restore else None
    title = RESTORED if restore else trial.APP
    main = 0x100000001  # x64 HWND must survive enumeration without truncation
    d.windows.update({
        1: Window('Qt helper'), 2: Window(title, pid=99), 3: Window(title, visible=False),
        4: Window(title, enabled=False), 5: Window(title, owner=main),
        6: Window(title, kind='#32770'), 7: Window(trial.APP if restore else RESTORED),
        8: Window('对话框 - ' + title), 9: Window(title, ex_style=0x80),
        main: Window(title + ' - 沪上化学智研台'),
    })
    d.api.SendMessageTimeoutW.side_effect = [False, True]
    d.launch(restored)
    expected = [str(d.exe)] + (['--personal-state', str(restored)] if restore else [])
    d.popen.assert_called_once_with(expected, cwd=tmp_path, env=d.env)
    assert all(c.args[0] != 2 for c in d.api.GetWindowTextW.call_args_list)
    assert d.clock.now >= 2
    for check in d.api.SendMessageTimeoutW.call_args_list:
        assert check.args[:4] == (main, 0, 0, 0) and 0 < check.args[5] <= 500
    d.api.PostMessageW.assert_called_once_with(main, 0x0010, 0, 0)
    d.process.wait.assert_called_once_with(timeout=20)
    d.process.kill.assert_not_called()
    assert not list(d.qa.iterdir())


@pytest.mark.parametrize('changed', [Window(pid=91), Window(enabled=False), Window(RESTORED)])
def test_recheck_hwnd_after_response_and_wait_for_stable_replacement(desktop, changed):
    d = desktop
    d.windows[1] = Window()

    def respond(hwnd, *_):
        if hwnd == 1:
            d.windows[1] = changed
            d.windows[2] = Window()
        return True

    d.api.SendMessageTimeoutW.side_effect = respond
    d.launch()
    assert d.clock.now >= 2
    d.api.PostMessageW.assert_called_once_with(2, 0x0010, 0, 0)


def test_late_response_cannot_extend_the_startup_deadline(desktop):
    d = desktop
    d.windows[1] = Window()

    def late_response(*_):
        d.clock.now = 45
        return True

    d.api.SendMessageTimeoutW.side_effect = late_response
    with pytest.raises(TimeoutError):
        d.launch()
    d.api.PostMessageW.assert_not_called()
    d.process.kill.assert_called_once_with()


@pytest.mark.parametrize('titles', [(trial.APP,), (RESTORED, RESTORED)])
def test_wrong_or_ambiguous_restored_window_times_out_without_closing(desktop, tmp_path, titles):
    d = desktop
    d.windows.update({i: Window(title) for i, title in enumerate(titles, 1)})
    d.windows[10] = Window('unrelated', pid=99)
    with pytest.raises(TimeoutError, match='restored'):
        d.launch(tmp_path / 'restored')
    assert d.clock.now == pytest.approx(45)
    d.api.PostMessageW.assert_not_called()
    d.process.kill.assert_called_once_with()
    d.process.wait.assert_called_once_with(timeout=5)
    failure = json.loads((d.qa / 'restored-native-failure.json').read_text(encoding='utf-8'))
    assert failure['pid'] == 42 and failure['phase'] == 'startup'
    assert [entry['title'] for entry in failure['windows']] == list(titles)


def test_zero_exit_before_close_is_not_a_success(desktop):
    d = desktop
    d.process.poll.return_value = 0
    with pytest.raises(RuntimeError, match='before WM_CLOSE'):
        d.launch()
    d.api.PostMessageW.assert_not_called()
    d.process.kill.assert_not_called()


def test_failed_post_never_counts_as_a_clean_close(desktop):
    d = desktop
    d.windows[1] = Window()
    d.api.PostMessageW.return_value = False
    with pytest.raises(OSError, match='Win32 5'):
        d.launch()
    d.process.kill.assert_called_once_with()
    d.process.wait.assert_called_once_with(timeout=5)


def test_close_timeout_is_bounded_and_does_not_send_again(desktop):
    d = desktop
    d.windows[1] = Window()
    d.process.wait.side_effect = [subprocess.TimeoutExpired('test.exe', 20), 1]
    with pytest.raises(subprocess.TimeoutExpired):
        d.launch()
    d.api.PostMessageW.assert_called_once_with(1, 0x0010, 0, 0)
    d.process.kill.assert_called_once_with()
    assert d.process.wait.call_args_list == [call(timeout=20), call(timeout=5)]


def test_nonzero_exit_fails_without_killing_an_exited_process(desktop):
    d = desktop
    d.windows[1] = Window()

    def fail(timeout):
        d.process.poll.return_value = 4
        return 4

    d.process.wait.side_effect = fail
    with pytest.raises(RuntimeError, match='code 4'):
        d.launch()
    d.process.kill.assert_not_called()


@pytest.mark.parametrize('stage', ['normal', 'restored'])
def test_startup_log_is_fatal_even_on_zero_exit(desktop, tmp_path, stage):
    d = desktop
    d.windows[1] = Window(RESTORED if stage == 'restored' else trial.APP)

    def exit_with_log(timeout):
        log = Path(d.env['LOCALAPPDATA']) / 'ShanghaiChem/DesktopWorkbench/startup-error.log'
        log.parent.mkdir(parents=True)
        log.write_bytes(b'synthetic failure')
        d.process.poll.return_value = 0
        return 0

    d.process.wait.side_effect = exit_with_log
    with pytest.raises(RuntimeError, match='startup error'):
        d.launch(tmp_path / 'restore' if stage == 'restored' else None)
    assert (d.qa / f'{stage}-startup-error.log').read_bytes() == b'synthetic failure'
    d.process.kill.assert_not_called()


def test_trial_environment_is_private_and_detached(tmp_path, monkeypatch):
    cleared = ('PYTHONHOME', 'PYTHONPATH', 'PYTHONPYCACHEPREFIX', 'SHCHEM_WORKSPACE_ROOT',
               'QT_QPA_PLATFORM', 'QT_PLUGIN_PATH', 'QML2_IMPORT_PATH', 'QT_SCALE_FACTOR')
    original = dict.fromkeys(cleared, 'developer')
    original.update(SYSTEMROOT=str(tmp_path / 'Windows'), APPDATA='external', LOCALAPPDATA='external')
    monkeypatch.setattr(trial, 'os', SimpleNamespace(
        environ=original.copy(), path=trial.os.path, pathsep=trial.os.pathsep))
    env = trial._trial_environment(tmp_path, 'a' * 40)
    assert original == trial.os.environ
    assert env['GITHUB_SHA'] == 'a' * 40 and not set(cleared).intersection(env)
    for key in ('APPDATA', 'LOCALAPPDATA', 'USERPROFILE', 'HOME', 'TEMP', 'TMP', 'TMPDIR'):
        assert Path(env[key]).parent == tmp_path and Path(env[key]).is_dir()
    assert env['LOCALAPPDATA'] != env['APPDATA']
    assert env['HOMEDRIVE'] + env['HOMEPATH'] == env['USERPROFILE']


def test_restored_profile_must_be_the_marked_child_reported_by_the_probe(tmp_path):
    root = tmp_path / 'backup-demo'
    restored = root / '备课恢复-1'
    restored.mkdir(parents=True)
    marker = root / 'restored-directory.txt'
    marker.write_text(restored.name, encoding='utf-8')
    report = {'restored_profile': restored.name, 'restore_checked': True}
    with pytest.raises(ValueError):
        trial._restored_directory(tmp_path, report)
    (restored / 'restored-profile.json').write_text(
        '{"schema_version": "shchem.restored-profile.v1"}', encoding='utf-8')
    assert trial._restored_directory(tmp_path, report) == restored
    with pytest.raises(ValueError):
        trial._restored_directory(tmp_path, dict(report, restore_checked=False))
    with pytest.raises(ValueError):
        trial._restored_directory(tmp_path, dict(report, restored_profile='other'))
    marker.write_text('..', encoding='utf-8')
    with pytest.raises(ValueError):
        trial._restored_directory(tmp_path, dict(report, restored_profile='..'))
