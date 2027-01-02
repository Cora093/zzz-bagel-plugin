"""浮层所需的 Win32 操作，旧版主仓缺少的接口由插件补齐。"""

import ctypes
from ctypes import wintypes

import win32con

try:
    from one_dragon_qt.overlay.utils import win32_utils as _host
except ImportError:
    _host = None

_user32 = ctypes.WinDLL('user32', use_last_error=True)
_dwmapi = ctypes.WinDLL('dwmapi', use_last_error=True)

_LWA_ALPHA = 0x00000002
_WDA_NONE = 0x0
_WDA_EXCLUDEFROMCAPTURE = 0x11


class _MARGINS(ctypes.Structure):
    _fields_ = [
        ('cxLeftWidth', ctypes.c_int),
        ('cxRightWidth', ctypes.c_int),
        ('cyTopHeight', ctypes.c_int),
        ('cyBottomHeight', ctypes.c_int),
    ]


_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.IsIconic.restype = wintypes.BOOL
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.restype = wintypes.BOOL
_user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowLongW.restype = ctypes.c_long
_user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
_user32.SetWindowLongW.restype = ctypes.c_long
_user32.SetLayeredWindowAttributes.argtypes = [
    wintypes.HWND,
    wintypes.COLORREF,
    wintypes.BYTE,
    wintypes.DWORD,
]
_user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
_user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
_user32.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowDisplayAffinity.restype = wintypes.BOOL
_dwmapi.DwmExtendFrameIntoClientArea.argtypes = [wintypes.HWND, ctypes.POINTER(_MARGINS)]
_dwmapi.DwmExtendFrameIntoClientArea.restype = ctypes.c_long


def _is_window_minimized(hwnd: int) -> bool:
    return bool(_user32.IsIconic(wintypes.HWND(hwnd)))


def _is_window_visible(hwnd: int) -> bool:
    return bool(_user32.IsWindowVisible(wintypes.HWND(hwnd)))


def _set_window_click_through(hwnd: int, enabled: bool) -> bool:
    handle = wintypes.HWND(hwnd)
    ctypes.set_last_error(0)
    style = _user32.GetWindowLongW(handle, win32con.GWL_EXSTYLE)
    if not style and ctypes.get_last_error():
        return False
    style |= win32con.WS_EX_LAYERED
    if enabled:
        style |= win32con.WS_EX_TRANSPARENT
    else:
        style &= ~win32con.WS_EX_TRANSPARENT
    ctypes.set_last_error(0)
    previous = _user32.SetWindowLongW(handle, win32con.GWL_EXSTYLE, style)
    return bool(previous) or not ctypes.get_last_error()


def enable_transparent_overlay(hwnd: int) -> bool:
    """启用 DWM 透明帧与分层 alpha，支持逐像素透明且兼容防截屏。"""
    if not hwnd:
        return False
    handle = wintypes.HWND(hwnd)
    margins = _MARGINS(-1, -1, -1, -1)
    if _dwmapi.DwmExtendFrameIntoClientArea(handle, ctypes.byref(margins)) != 0:
        return False
    ctypes.set_last_error(0)
    style = _user32.GetWindowLongW(handle, win32con.GWL_EXSTYLE)
    if not style and ctypes.get_last_error():
        return False
    if not (style & win32con.WS_EX_LAYERED):
        ctypes.set_last_error(0)
        previous = _user32.SetWindowLongW(handle, win32con.GWL_EXSTYLE, style | win32con.WS_EX_LAYERED)
        if not previous and ctypes.get_last_error():
            return False
    ctypes.set_last_error(0)
    return bool(_user32.SetLayeredWindowAttributes(handle, 0, 255, _LWA_ALPHA))


def _set_window_display_affinity(hwnd: int, enabled: bool) -> bool:
    """设置窗口截图可见性；通过 use_last_error=True 保留真实 Win32 错误码。"""
    if not hwnd:
        ctypes.set_last_error(0)
        return False
    ctypes.set_last_error(0)
    # WDA_EXCLUDEFROMCAPTURE / WDA_NONE
    return bool(
        _user32.SetWindowDisplayAffinity(
            wintypes.HWND(hwnd),
            _WDA_EXCLUDEFROMCAPTURE if enabled else _WDA_NONE,
        )
    )


def get_window_display_affinity(hwnd: int) -> int | None:
    """读取窗口当前的 Display Affinity；查询失败返回 None。"""
    if not hwnd:
        return None
    affinity = wintypes.DWORD(0)
    ctypes.set_last_error(0)
    if not _user32.GetWindowDisplayAffinity(wintypes.HWND(hwnd), ctypes.byref(affinity)):
        return None
    return int(affinity.value)


is_window_minimized = getattr(_host, 'is_window_minimized', _is_window_minimized)
is_window_visible = getattr(_host, 'is_window_visible', _is_window_visible)
set_window_click_through = getattr(_host, 'set_window_click_through', _set_window_click_through)
# 主仓封装使用 ctypes.windll.user32（未启用 use_last_error），这里始终走本模块实现以保留真实错误码。
set_window_display_affinity = _set_window_display_affinity


def is_process_dpi_aware() -> bool | None:
    """主仓将查询失败也视为未感知，直通坐标前需确认系统确实返回了 0。"""
    try:
        host_query = getattr(_host, 'is_process_dpi_aware', None)
        if host_query is not None and host_query():
            return True
        awareness = ctypes.c_int(-1)
        result = ctypes.windll.shcore.GetProcessDpiAwareness(None, ctypes.byref(awareness))
    except (AttributeError, OSError):
        return None
    if result != 0 or awareness.value not in (0, 1, 2):
        return None
    return awareness.value != 0
