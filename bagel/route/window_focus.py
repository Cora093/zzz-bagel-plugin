"""窗口前台检测与拉回：给路线执行器提供可降级的 Win32 封装。

所有函数都不向外抛异常：拿不到句柄、权限不足或非 Windows 环境时返回
安全默认值（0 / False / 空串 / ``unknown``），由调用方决定停机还是继续。
"""

from __future__ import annotations

import ctypes
import os
import threading
from collections.abc import Callable
from typing import Any

from one_dragon.utils.log_utils import log

SW_RESTORE = 9
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
UNKNOWN = 'unknown'

_USER32: Any = None
_KERNEL32: Any = None
_LIBS_LOCK = threading.Lock()


def _load_libs() -> tuple[Any, Any]:
    """按需加载并配置 Win32 函数签名；失败时抛出给调用方降级。"""
    global _USER32, _KERNEL32
    if _USER32 is not None and _KERNEL32 is not None:
        return _USER32, _KERNEL32
    with _LIBS_LOCK:
        if _USER32 is not None and _KERNEL32 is not None:
            return _USER32, _KERNEL32
        from ctypes import wintypes

        # 用模块私有实例加载，避免修改进程全局 ctypes.windll 单例的函数签名。
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.AttachThreadInput.argtypes = [
            wintypes.DWORD, wintypes.DWORD, wintypes.BOOL,
        ]
        user32.AttachThreadInput.restype = wintypes.BOOL
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        _USER32, _KERNEL32 = user32, kernel32
        return user32, kernel32


def _user32() -> Any:
    return _load_libs()[0]


def _kernel32() -> Any:
    return _load_libs()[1]


def current_process_id() -> int:
    """一条龙自身进程 PID。"""
    try:
        return int(os.getpid())
    except Exception:
        return 0


def get_foreground_hwnd() -> int:
    """当前前台窗口句柄；读不到时返回 0。"""
    try:
        value = _user32().GetForegroundWindow()
        return int(value or 0)
    except Exception:
        return 0


def get_window_pid(hwnd: int) -> int:
    """窗口所属进程 PID；hwnd 无效或读取失败时返回 0。"""
    if not hwnd:
        return 0
    try:
        pid = ctypes.c_ulong(0)
        _user32().GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def safe_window_title(title: str) -> str:
    """只保留路径最后一段，避免目录和换行进入日志。"""
    name = title.replace('\\', '/').rsplit('/', 1)[-1]
    return ' '.join(name.split())


def get_window_title(hwnd: int) -> str:
    """窗口标题；读不到时返回空串。"""
    if not hwnd:
        return ''
    try:
        user32 = _user32()
        length = int(user32.GetWindowTextLengthW(int(hwnd)))
        buffer = ctypes.create_unicode_buffer(max(1, length + 1))
        user32.GetWindowTextW(int(hwnd), buffer, len(buffer))
        return safe_window_title(buffer.value)
    except Exception:
        return ''


def get_window_process_name(pid: int) -> str:
    """进程名（exe 文件名）；拿不到或权限不足时返回 ``unknown``。"""
    if not pid:
        return UNKNOWN
    try:
        kernel32 = _kernel32()
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if handle:
            try:
                buffer = ctypes.create_unicode_buffer(1024)
                size = ctypes.c_ulong(len(buffer))
                ok = kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
                if ok and buffer.value:
                    return buffer.value.replace('\\', '/').rsplit('/', 1)[-1]
            finally:
                try:
                    kernel32.CloseHandle(handle)
                except Exception:
                    log.debug('关闭进程句柄失败', exc_info=True)
    except Exception:
        log.debug('读取进程名失败，降级为 unknown', exc_info=True)
    try:
        import psutil

        return str(psutil.Process(int(pid)).name() or UNKNOWN)
    except Exception:
        return UNKNOWN


def is_window_iconic(hwnd: int) -> bool:
    """窗口是否处于最小化状态；读取失败按未最小化处理。"""
    if not hwnd:
        return False
    try:
        return bool(_user32().IsIconic(int(hwnd)))
    except Exception:
        return False


def restore_window(hwnd: int) -> None:
    """还原最小化窗口；失败只记调试日志。"""
    if not hwnd:
        return
    try:
        _user32().ShowWindow(int(hwnd), SW_RESTORE)
    except Exception:
        log.debug('还原窗口失败', exc_info=True)


def force_foreground_window(hwnd: int, guard: Callable[[], str | None] | None = None) -> str | None:
    """第二层拉回：挂接前台线程输入后置顶并设为前台，``finally`` 必解除挂接。

    不盲信返回值，调用方需用真实 ``GetForegroundWindow()`` 二次核实。
    """
    if not hwnd:
        return
    try:
        user32 = _user32()
        fg_hwnd = get_foreground_hwnd()
        if fg_hwnd == hwnd:
            return None
        fg_tid = 0
        if fg_hwnd:
            try:
                pid = ctypes.c_ulong(0)
                fg_tid = int(user32.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(pid)))
                if pid.value and pid.value == current_process_id():
                    return guard() if guard else None
            except Exception:
                fg_tid = 0
        cur_tid = int(_kernel32().GetCurrentThreadId())
        attached = False
        try:
            if guard and (blocked := guard()) is not None:
                return blocked
            if fg_tid and fg_tid != cur_tid:
                try:
                    attached = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
                except Exception:
                    attached = False
                    log.debug('挂接前台窗口输入线程失败', exc_info=True)
            if guard and (blocked := guard()) is not None:
                return blocked
            try:
                user32.BringWindowToTop(int(hwnd))
            except Exception:
                log.debug('置顶窗口失败', exc_info=True)
            if guard and (blocked := guard()) is not None:
                return blocked
            try:
                user32.SetForegroundWindow(int(hwnd))
            except Exception:
                log.debug('设置前台窗口失败', exc_info=True)
        finally:
            if attached:
                try:
                    user32.AttachThreadInput(fg_tid, cur_tid, False)
                except Exception:
                    log.debug('解除前台窗口输入线程挂接失败', exc_info=True)
    except Exception:
        log.debug('尝试拉回游戏窗口失败', exc_info=True)
