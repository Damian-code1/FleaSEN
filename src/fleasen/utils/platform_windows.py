"""Windows-specific utilities."""

import ctypes
import ctypes.wintypes
import locale
import os
import stat
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional, cast

from .logging import log_buffer
from .paths import ROBLOX_PROCESS, STORAGE_DB, STORAGE_DB_GDK


def _windows_oem_encoding() -> str:
    """Return the code page used by localized Windows console programs."""
    try:
        windll = ctypes.windll
        code_page = int(windll.kernel32.GetOEMCP())
        if code_page > 0:
            return f'cp{code_page}'
    except AttributeError, OSError, TypeError, ValueError:
        pass
    return locale.getpreferredencoding(False) or 'utf-8'


def run_cmd(args: list[str], timeout: float = 10.0) -> tuple[int, str]:
    """Run a Windows command and return (return_code, combined output)."""
    result = subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding=_windows_oem_encoding(),
        errors='replace',
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        timeout=timeout,
    )
    output = '\n'.join(
        part.strip() for part in (result.stdout, result.stderr) if part and part.strip()
    )
    return result.returncode, output


_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0x00000000
_INVALID_HANDLE_VALUE = ctypes.wintypes.HANDLE(-1).value


class _PROCESSENTRY32(ctypes.Structure):
    _fields_ = [
        ('dwSize', ctypes.wintypes.DWORD),
        ('cntUsage', ctypes.wintypes.DWORD),
        ('th32ProcessID', ctypes.wintypes.DWORD),
        ('th32DefaultHeapID', ctypes.c_size_t),  # ULONG_PTR — 8 bytes on x64
        ('th32ModuleID', ctypes.wintypes.DWORD),
        ('cntThreads', ctypes.wintypes.DWORD),
        ('th32ParentProcessID', ctypes.wintypes.DWORD),
        ('pcPriClassBase', ctypes.c_long),
        ('dwFlags', ctypes.wintypes.DWORD),
        ('szExeFile', ctypes.c_char * 260),
    ]


def _iter_processes():
    """Yield (pid, exe_name_lower) for every running process.

    Uses CreateToolhelp32Snapshot — no subprocess, no WMI.
    """
    k32 = ctypes.windll.kernel32
    snap = k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snap == _INVALID_HANDLE_VALUE:
        return
    try:
        entry = _PROCESSENTRY32()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32)
        if k32.Process32First(snap, ctypes.byref(entry)):
            while True:
                yield (
                    entry.th32ProcessID,
                    entry.szExeFile.decode('utf-8', errors='replace').lower(),
                )
                if not k32.Process32Next(snap, ctypes.byref(entry)):
                    break
    finally:
        k32.CloseHandle(snap)


def _find_pid(exe_name: str) -> Optional[int]:
    """Return the PID of the first process matching exe_name (case-insensitive)."""
    pids = _find_pids(exe_name)
    return pids[0] if pids else None


def _find_pids(exe_name: str) -> list[int]:
    """Return all PIDs whose executable name matches *exe_name*."""
    target = exe_name.casefold()
    return [pid for pid, name in _iter_processes() if name == target]


def _describe_pids(pids: list[int]) -> str:
    """Return concise PID/path details for process diagnostics."""
    if not pids:
        return 'none'
    descriptions = []
    for pid in pids:
        path = _query_exe_path(pid)
        descriptions.append(f'{pid} ({path or "path unavailable"})')
    return ', '.join(descriptions)


def _summarize_command_output(output: str, limit: int = 500) -> str:
    """Make command output suitable for a single persistent log line."""
    summary = ' '.join(output.split())
    if not summary:
        return '<no output>'
    if len(summary) > limit:
        return f'{summary[: limit - 3]}...'
    return summary


def _terminate_process_direct(pid: int) -> tuple[bool, str]:
    """Force-terminate *pid* using only the PROCESS_TERMINATE access right."""
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [
        ctypes.wintypes.DWORD,
        ctypes.wintypes.BOOL,
        ctypes.wintypes.DWORD,
    ]
    kernel32.OpenProcess.restype = ctypes.wintypes.HANDLE
    kernel32.TerminateProcess.argtypes = [ctypes.wintypes.HANDLE, ctypes.wintypes.UINT]
    kernel32.TerminateProcess.restype = ctypes.wintypes.BOOL
    kernel32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
    kernel32.CloseHandle.restype = ctypes.wintypes.BOOL

    handle = kernel32.OpenProcess(_PROCESS_TERMINATE, False, pid)
    if not handle:
        error = int(kernel32.GetLastError())
        return False, f'OpenProcess(PROCESS_TERMINATE) failed with WinError {error}'
    try:
        if not kernel32.TerminateProcess(handle, 1):
            error = int(kernel32.GetLastError())
            return False, f'TerminateProcess failed with WinError {error}'
        return True, 'TerminateProcess issued successfully'
    finally:
        kernel32.CloseHandle(handle)


def _query_exe_path(pid: int) -> Optional[Path]:
    """Return the full executable path for a given PID via QueryFullProcessImageNameW."""
    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = ctypes.wintypes.DWORD(32768)
        if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value)
        return None
    finally:
        k32.CloseHandle(handle)


_WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
_WM_CLOSE = 0x0010


def _request_process_window_close(pid: int) -> bool:
    """Ask every top-level window owned by *pid* to close normally."""
    user32 = ctypes.windll.user32
    user32.EnumWindows.argtypes = [_WNDENUMPROC, ctypes.wintypes.LPARAM]
    user32.EnumWindows.restype = ctypes.wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [
        ctypes.wintypes.HWND,
        ctypes.POINTER(ctypes.wintypes.DWORD),
    ]
    user32.GetWindowThreadProcessId.restype = ctypes.wintypes.DWORD
    user32.PostMessageW.argtypes = [
        ctypes.wintypes.HWND,
        ctypes.wintypes.UINT,
        ctypes.wintypes.WPARAM,
        ctypes.wintypes.LPARAM,
    ]
    user32.PostMessageW.restype = ctypes.wintypes.BOOL
    requested = False

    def _cb(hwnd, _):
        nonlocal requested
        window_pid = ctypes.wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(window_pid))
        if window_pid.value == pid and user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0):
            requested = True
        return True

    user32.EnumWindows(_WNDENUMPROC(_cb), 0)
    return requested


def _pid_is_running(pid: int, exe_name: str) -> bool:
    target = exe_name.casefold()
    if not any(process_pid == pid and name == target for process_pid, name in _iter_processes()):
        return False

    # Toolhelp snapshots can still expose a process object after its threads
    # have terminated; confirm liveness through the process object's signaled
    # state so an already-dead Player is not mistaken for a running one
    try:
        kernel32 = ctypes.windll.kernel32
    except AttributeError:
        return True
    kernel32.OpenProcess.argtypes = [
        ctypes.wintypes.DWORD,
        ctypes.wintypes.BOOL,
        ctypes.wintypes.DWORD,
    ]
    kernel32.OpenProcess.restype = ctypes.wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [ctypes.wintypes.HANDLE, ctypes.wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = ctypes.wintypes.DWORD
    kernel32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
    kernel32.CloseHandle.restype = ctypes.wintypes.BOOL

    handle = kernel32.OpenProcess(_SYNCHRONIZE, False, pid)
    if not handle:
        # Preserve the Toolhelp result when process security prevents the
        # synchronization handle from being opened
        return True
    try:
        wait_result = int(kernel32.WaitForSingleObject(handle, 0))
        return wait_result != _WAIT_OBJECT_0
    finally:
        kernel32.CloseHandle(handle)


def _find_running_pids(exe_name: str) -> list[int]:
    """Return matching PIDs whose process objects are not yet signaled."""
    return [pid for pid in _find_pids(exe_name) if _pid_is_running(pid, exe_name)]


def _wait_for_pid_exit(
    pid: int,
    exe_name: str,
    timeout: float,
    cancel_event: threading.Event | None = None,
) -> bool:
    deadline = time.monotonic() + max(0.0, timeout)
    while _pid_is_running(pid, exe_name):
        if cancel_event is not None and cancel_event.is_set():
            return False
        if time.monotonic() >= deadline:
            return False
        # Poll tightly after taskkill; this is only process-exit detection, not
        # a grace period for Roblox to finish writing session state.
        time.sleep(0.01)
    return True


def _force_close_process_immediately(
    pid: int,
    exe_name: str,
    *,
    label: str,
    timeout: float = 8.0,
    cancel_event: threading.Event | None = None,
) -> bool:
    """Kill the exact Player immediately, then wait only for process exit."""
    if cancel_event is not None and cancel_event.is_set():
        return False

    log_buffer.log('Launcher', f'{label} forcing exact Player exit immediately')
    try:
        returncode, output = run_cmd(['taskkill', '/F', '/PID', str(pid)])
        log_buffer.log(
            'Launcher',
            f'{label} taskkill /F /PID {pid} returned {returncode}: '
            f'{_summarize_command_output(output)}',
        )
        if returncode == 0:
            return _wait_for_pid_exit(pid, exe_name, timeout, cancel_event)
        log_buffer.log(
            'Launcher',
            f'{label} taskkill /PID {pid} failed with exit code {returncode}',
        )
    except subprocess.TimeoutExpired:
        log_buffer.log(
            'Launcher',
            f'{label} taskkill /F /PID {pid} timed out after 10 seconds',
        )
    except Exception as exc:
        log_buffer.log(
            'Launcher',
            f'{label} taskkill /F /PID {pid} failed: {type(exc).__name__}',
        )

    if cancel_event is not None and cancel_event.is_set():
        return False

    try:
        direct_ok, direct_detail = _terminate_process_direct(pid)
    except Exception as exc:
        log_buffer.log(
            'Launcher',
            f'{label} direct PROCESS_TERMINATE fallback failed: {type(exc).__name__}',
        )
        return False

    log_buffer.log(
        'Launcher',
        f'{label} direct PROCESS_TERMINATE fallback for PID {pid}: {direct_detail}',
    )
    if not direct_ok:
        return False
    return _wait_for_pid_exit(pid, exe_name, timeout, cancel_event)


def is_roblox_running() -> bool:
    """Check if Roblox is currently running."""
    return bool(_find_running_pids(ROBLOX_PROCESS))


def is_roblox_gdk_exe_path(exe_path: Path | str | None) -> bool:
    """Return whether *exe_path* is the Xbox/Store GDK Roblox client.

    The GDK client is an AppX/Xbox-launched game, so a close request has to
    go to the exact process; it is worth saying so in the log when FleaSEN
    closes it.
    """
    if not exe_path:
        return False
    normalized = str(exe_path).replace('/', '\\').casefold()
    return ('\\windowsapps\\' in normalized and 'robloxgdk' in normalized) or normalized.endswith(
        '\\xboxgames\\roblox\\content\\robloxplayerbeta.exe'
    )


def terminate_roblox() -> bool:
    """Terminate Roblox if it is running. Return True when that termination completes."""
    pids = _find_running_pids(ROBLOX_PROCESS)
    if not pids:
        return False

    log_buffer.log(
        'Launcher',
        f'Cache termination starting: elevated={_is_process_elevated()}; '
        f'Roblox PID(s)={_describe_pids(pids)}',
    )

    for pid in pids:
        if not _pid_is_running(pid, ROBLOX_PROCESS):
            log_buffer.log('Launcher', f'Roblox PID {pid} exited before taskkill ran')
            continue

        taskkill_failed = False
        try:
            returncode, output = run_cmd(['taskkill', '/F', '/PID', str(pid)])
        except subprocess.TimeoutExpired:
            log_buffer.log(
                'Launcher',
                f'taskkill /F /PID {pid} timed out after 10 seconds',
            )
            taskkill_failed = True
        except OSError as exc:
            log_buffer.log(
                'Launcher',
                f'taskkill /F /PID {pid} could not start: {type(exc).__name__}: {exc}',
            )
            taskkill_failed = True
        else:
            log_buffer.log(
                'Launcher',
                f'taskkill /F /PID {pid} returned {returncode}: '
                f'{_summarize_command_output(output)}',
            )
            taskkill_failed = returncode != 0

        if _wait_for_pid_exit(pid, ROBLOX_PROCESS, timeout=5.0):
            if taskkill_failed:
                log_buffer.log(
                    'Launcher',
                    f'Roblox PID {pid} exited despite taskkill not reporting success',
                )
            continue

        log_buffer.log(
            'Launcher',
            f'Roblox PID {pid} remained after taskkill /F; '
            f'current details={_describe_pids(_find_pids(ROBLOX_PROCESS))}',
        )

        # Independently retry the exact PID through Win32 while requesting only
        # PROCESS_TERMINATE, the sole documented right required by
        # TerminateProcess.  This may succeed when taskkill's own access checks
        # fail, and remains a forced-kill path rather than a graceful behavior
        # change.
        direct_ok, direct_detail = _terminate_process_direct(pid)
        log_buffer.log(
            'Launcher',
            f'Roblox PID {pid} direct PROCESS_TERMINATE fallback: {direct_detail}',
        )
        if direct_ok and _wait_for_pid_exit(pid, ROBLOX_PROCESS, timeout=5.0):
            log_buffer.log(
                'Launcher',
                f'Roblox PID {pid} exited after direct PROCESS_TERMINATE fallback',
            )
            continue

        # If even termination-only access is denied, retain the previous
        # top-level-window close as a final non-handle fallback.  Headless or
        # already-half-terminated Players legitimately have no window here.
        if _request_process_window_close(pid):
            log_buffer.log(
                'Launcher',
                f'Roblox PID {pid} received WM_CLOSE fallback after forced termination failed',
            )
            if _wait_for_pid_exit(pid, ROBLOX_PROCESS, timeout=5.0):
                log_buffer.log('Launcher', f'Roblox PID {pid} exited after WM_CLOSE fallback')
        else:
            log_buffer.log(
                'Launcher',
                f'Roblox PID {pid} has no top-level window available for WM_CLOSE fallback',
            )

    remaining_pids = _find_running_pids(ROBLOX_PROCESS)
    if remaining_pids:
        log_buffer.log(
            'Launcher',
            f'Cache termination left Roblox running: {_describe_pids(remaining_pids)}',
        )
        return False
    return True


def close_roblox_gracefully() -> bool:
    """Ask Roblox to close, falling back to an immediate exact-PID close."""
    pid = _find_pid(ROBLOX_PROCESS)
    if pid is None:
        return False

    if is_roblox_gdk_exe_path(_query_exe_path(pid)):
        log_buffer.log('Roblox', 'Closing the Xbox/GDK client by its exact pid')

    if _request_process_window_close(pid) and _wait_for_pid_exit(
        pid,
        ROBLOX_PROCESS,
        20.0,
    ):
        return True

    return _force_close_process_immediately(pid, ROBLOX_PROCESS, label='Roblox')


def wait_for_roblox_exit(timeout: float = 10.0) -> bool:
    """Wait for Roblox to exit. Returns True if it exited before timeout."""
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        if not _find_running_pids(ROBLOX_PROCESS):
            return True
        time.sleep(0.5)
    remaining_pids = _find_running_pids(ROBLOX_PROCESS)
    if remaining_pids:
        log_buffer.log(
            'Launcher',
            f'Roblox exit wait timed out after {timeout:g} seconds; '
            f'remaining PID(s)={_describe_pids(remaining_pids)}',
        )
    return False


def _clear_read_only(path: Path) -> None:
    """Clear the read-only attribute on an existing path."""
    if not path.exists():
        return
    current_mode = path.stat().st_mode
    if current_mode & stat.S_IWRITE:
        return
    path.chmod(current_mode | stat.S_IWRITE)


def _rmtree_clear_readonly_retry(func, path: str, _exc_info) -> None:
    """Allow shutil.rmtree() to retry after clearing a read-only attribute."""
    target = Path(path)
    _clear_read_only(target)
    func(path)


def _delete_db_file(db_path: Path, messages: list, label: str = 'Storage database') -> None:
    """Delete a single rbx-storage.db file, attempting win32 unlock on PermissionError."""
    if not db_path.exists():
        messages.append(f'{label} not found')
        return
    try:
        _clear_read_only(db_path)
        db_path.unlink()
        messages.append(f'{label} deleted successfully')
    except PermissionError:
        messages.append(f'{label}: Permission denied - attempting to unlock...')
        try:
            import pywintypes
            import win32con
            import win32file

            try:
                handle = win32file.CreateFile(
                    str(db_path),
                    win32con.GENERIC_READ | win32con.GENERIC_WRITE,
                    win32con.FILE_SHARE_DELETE,
                    None,
                    win32con.OPEN_EXISTING,
                    0,
                    None,
                )
                win32file.CloseHandle(cast('int', handle))
            except pywintypes.error:
                pass

            _clear_read_only(db_path)
            db_path.unlink()
            messages.append(f'{label}: unlocked and deleted successfully')
        except ImportError:
            messages.append(f'{label}: Failed: pywin32 not available for unlock')
        except Exception as e:
            messages.append(f'{label}: Failed to unlock: {e}')
    except OSError as e:
        messages.append(f'{label}: Failed: {e}')


def _delete_cache_file(path: Path, messages: list, label: str) -> None:
    if not path.exists():
        return
    try:
        _clear_read_only(path)
        path.unlink()
        messages.append(f'{label} deleted successfully')
    except OSError as exc:
        messages.append(f'{label}: Failed: {exc}')


def _delete_storage_family(db_path: Path, messages: list, suffix: str = '') -> None:
    """Delete one complete Roblox RbxStorage database and file-cache family."""
    import shutil

    label_suffix = f' ({suffix})' if suffix else ''
    _delete_db_file(db_path, messages, f'Storage database{label_suffix}')
    for companion_suffix, companion_label in (
        ('-wal', 'Storage database WAL'),
        ('-shm', 'Storage database shared memory'),
        ('-journal', 'Storage database journal'),
    ):
        _delete_cache_file(
            Path(f'{db_path}{companion_suffix}'),
            messages,
            f'{companion_label}{label_suffix}',
        )
    _delete_cache_file(
        db_path.parent / 'rbx-storage.id',
        messages,
        f'Storage identifier{label_suffix}',
    )

    for folder_name, folder_label in (
        ('rbx-storage', 'Storage folder'),
        ('rbx-storage-sc', 'Session storage folder'),
    ):
        folder = db_path.parent / folder_name
        if not folder.exists():
            if folder_name == 'rbx-storage':
                messages.append(f'{folder_label}{label_suffix} not found')
            continue
        try:
            shutil.rmtree(folder, onerror=_rmtree_clear_readonly_retry)
            messages.append(f'{folder_label}{label_suffix} deleted successfully')
        except OSError as exc:
            messages.append(f'Failed to delete {folder_label.lower()}{label_suffix}: {exc}')


_CACHE_STORAGE_SUCCESS_LABELS = {
    'Storage database': 'database',
    'Storage database WAL': 'database WAL',
    'Storage database shared memory': 'database shared memory',
    'Storage database journal': 'database journal',
    'Storage identifier': 'identifier',
    'Storage folder': 'folder',
    'Session storage folder': 'session storage folder',
}


def _cache_storage_success_label(message: str) -> str | None:
    """Return a short label for a routine storage-deletion success message."""
    suffix = ' deleted successfully'
    if not message.endswith(suffix):
        return None
    label = message.removesuffix(suffix)
    is_gdk = label.endswith(' (GDK)')
    if is_gdk:
        label = label.removesuffix(' (GDK)')
    if compact_label := _CACHE_STORAGE_SUCCESS_LABELS.get(label):
        return f'GDK {compact_label}' if is_gdk else compact_label
    return None


def _summarize_cache_messages(messages: list[str]) -> list[str]:
    """Combine routine cache-cleanup statuses without hiding failures."""
    summary: list[str] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        if (
            message == 'Roblox is running, terminating...'
            and index + 1 < len(messages)
            and messages[index + 1] == 'Roblox terminated successfully'
        ):
            summary.append('Roblox was running; terminated successfully')
            index += 2
            continue

        if compact_label := _cache_storage_success_label(message):
            labels = [compact_label]
            index += 1
            while index < len(messages):
                next_label = _cache_storage_success_label(messages[index])
                if next_label is None:
                    break
                labels.append(next_label)
                index += 1
            if len(labels) == 1:
                summary.append(message)
            else:
                summary.append(f'Roblox cache storage deleted successfully ({", ".join(labels)})')
            continue

        if message == 'Storage database (GDK) not found':
            missing_gdk_storage = [message]
            index += 1
            while index < len(messages) and messages[index] in {
                'Storage database (GDK) not found',
                'Storage folder (GDK) not found',
            }:
                missing_gdk_storage.append(messages[index])
                index += 1
            if len(missing_gdk_storage) == 1:
                summary.append(message)
            else:
                summary.append('Microsoft Store / GDK cache storage not found')
            continue

        summary.append(message)
        index += 1
    return summary


def delete_cache() -> list[str]:
    """Delete Roblox cache with cleanup. Returns list of status messages."""
    messages = []

    if is_roblox_running():
        messages.append('Roblox is running, terminating...')
        if not terminate_roblox():
            messages.append('Roblox termination failed (taskkill did not succeed)')
            messages.append('Cache deletion aborted')
            return messages
        if wait_for_roblox_exit():
            messages.append('Roblox terminated successfully')
        else:
            messages.append('Roblox termination timed out (process still running)')
            messages.append('Cache deletion aborted')
            return messages
    else:
        messages.append('Roblox was closed')

    # Delete the complete standard and Microsoft Store/GDK cache families.
    _delete_storage_family(Path(STORAGE_DB), messages)
    if Path(STORAGE_DB_GDK) != Path(STORAGE_DB) and Path(STORAGE_DB_GDK).parent.exists():
        _delete_storage_family(Path(STORAGE_DB_GDK), messages, 'GDK')

    return _summarize_cache_messages(messages)


def _is_process_elevated() -> bool:
    """Return True when the current process is running elevated on Windows."""
    if not hasattr(ctypes, 'windll'):
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


_TOKEN_ASSIGN_PRIMARY = 0x0001
_TOKEN_DUPLICATE = 0x0002
_TOKEN_QUERY = 0x0008
_TOKEN_ADJUST_DEFAULT = 0x0080
_TOKEN_ADJUST_SESSIONID = 0x0100
_SECURITY_IMPERSONATION = 2
_TOKEN_PRIMARY = 1
_STARTF_USESHOWWINDOW = 0x00000001
_SW_SHOWNORMAL = 1
_LOGON_WITH_PROFILE = 0x00000001


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ('cb', ctypes.wintypes.DWORD),
        ('lpReserved', ctypes.wintypes.LPWSTR),
        ('lpDesktop', ctypes.wintypes.LPWSTR),
        ('lpTitle', ctypes.wintypes.LPWSTR),
        ('dwX', ctypes.wintypes.DWORD),
        ('dwY', ctypes.wintypes.DWORD),
        ('dwXSize', ctypes.wintypes.DWORD),
        ('dwYSize', ctypes.wintypes.DWORD),
        ('dwXCountChars', ctypes.wintypes.DWORD),
        ('dwYCountChars', ctypes.wintypes.DWORD),
        ('dwFillAttribute', ctypes.wintypes.DWORD),
        ('dwFlags', ctypes.wintypes.DWORD),
        ('wShowWindow', ctypes.wintypes.WORD),
        ('cbReserved2', ctypes.wintypes.WORD),
        ('lpReserved2', ctypes.POINTER(ctypes.c_ubyte)),
        ('hStdInput', ctypes.wintypes.HANDLE),
        ('hStdOutput', ctypes.wintypes.HANDLE),
        ('hStdError', ctypes.wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ('hProcess', ctypes.wintypes.HANDLE),
        ('hThread', ctypes.wintypes.HANDLE),
        ('dwProcessId', ctypes.wintypes.DWORD),
        ('dwThreadId', ctypes.wintypes.DWORD),
    ]


def _close_handle(handle) -> None:
    """Close a Win32 handle if it is valid."""
    raw = getattr(handle, 'value', handle)
    if raw:
        ctypes.windll.kernel32.CloseHandle(raw)


def _build_explorer_command(path: Path) -> tuple[str, str]:
    """Return the command line and working directory that open *path*."""
    system_root = Path(os.environ.get('SystemRoot', r'C:\Windows'))
    explorer = system_root / 'explorer.exe'
    return f'"{explorer}" "{path}"', str(path)


def _open_folder_with_shell_token(path: Path) -> bool:
    """Open *path* with the desktop shell's token, so Explorer is not elevated."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    advapi32 = ctypes.windll.advapi32

    advapi32.OpenProcessToken.argtypes = [
        ctypes.wintypes.HANDLE,
        ctypes.wintypes.DWORD,
        ctypes.POINTER(ctypes.wintypes.HANDLE),
    ]
    advapi32.OpenProcessToken.restype = ctypes.wintypes.BOOL

    advapi32.DuplicateTokenEx.argtypes = [
        ctypes.wintypes.HANDLE,
        ctypes.wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.POINTER(ctypes.wintypes.HANDLE),
    ]
    advapi32.DuplicateTokenEx.restype = ctypes.wintypes.BOOL

    advapi32.CreateProcessWithTokenW.argtypes = [
        ctypes.wintypes.HANDLE,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.LPCWSTR,
        ctypes.wintypes.LPWSTR,
        ctypes.wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.wintypes.LPCWSTR,
        ctypes.POINTER(_STARTUPINFOW),
        ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    advapi32.CreateProcessWithTokenW.restype = ctypes.wintypes.BOOL

    shell_hwnd = user32.GetShellWindow()
    if not shell_hwnd:
        log_buffer.log('Shell', 'Could not get shell window for de-elevated Explorer')
        return False

    shell_pid = ctypes.wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(shell_hwnd, ctypes.byref(shell_pid))
    if not shell_pid.value:
        log_buffer.log('Shell', 'Could not resolve shell process id for de-elevated Explorer')
        return False

    shell_process = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, shell_pid.value)
    if not shell_process:
        err = kernel32.GetLastError()
        log_buffer.log('Shell', f'OpenProcess(shell) failed: WinError {err}')
        return False

    shell_token = ctypes.wintypes.HANDLE()
    primary_token = ctypes.wintypes.HANDLE()
    proc_info = _PROCESS_INFORMATION()
    try:
        open_access = _TOKEN_DUPLICATE | _TOKEN_ASSIGN_PRIMARY | _TOKEN_QUERY
        if not advapi32.OpenProcessToken(shell_process, open_access, ctypes.byref(shell_token)):
            err = kernel32.GetLastError()
            log_buffer.log('Shell', f'OpenProcessToken(shell) failed: WinError {err}')
            return False

        dup_access = (
            _TOKEN_ASSIGN_PRIMARY
            | _TOKEN_DUPLICATE
            | _TOKEN_QUERY
            | _TOKEN_ADJUST_DEFAULT
            | _TOKEN_ADJUST_SESSIONID
        )
        if not advapi32.DuplicateTokenEx(
            shell_token,
            dup_access,
            None,
            _SECURITY_IMPERSONATION,
            _TOKEN_PRIMARY,
            ctypes.byref(primary_token),
        ):
            err = kernel32.GetLastError()
            log_buffer.log('Shell', f'DuplicateTokenEx(shell) failed: WinError {err}')
            return False

        cmdline, cwd = _build_explorer_command(path)
        startup = _STARTUPINFOW()
        startup.cb = ctypes.sizeof(_STARTUPINFOW)
        startup.dwFlags = _STARTF_USESHOWWINDOW
        startup.wShowWindow = _SW_SHOWNORMAL

        cmd_buf = ctypes.create_unicode_buffer(cmdline)
        created = advapi32.CreateProcessWithTokenW(
            primary_token,
            _LOGON_WITH_PROFILE,
            None,
            cmd_buf,
            0,
            None,
            cwd,
            ctypes.byref(startup),
            ctypes.byref(proc_info),
        )
        if not created:
            err = kernel32.GetLastError()
            log_buffer.log('Shell', f'CreateProcessWithTokenW failed: WinError {err}')
            return False

        return True
    finally:
        _close_handle(proc_info.hThread)
        _close_handle(proc_info.hProcess)
        _close_handle(primary_token)
        _close_handle(shell_token)
        _close_handle(shell_process)


def open_folder(path: Path) -> None:
    """Open a folder in Windows Explorer, de-elevated when FleaSEN is not."""
    path.mkdir(parents=True, exist_ok=True)
    if _is_process_elevated() and _open_folder_with_shell_token(path):
        return
    os.startfile(path)
