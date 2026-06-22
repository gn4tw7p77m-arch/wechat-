from __future__ import annotations

import ctypes
from dataclasses import dataclass


try:
    import win32gui
    import win32process
except Exception:  # pragma: no cover - Windows optional dependency
    win32gui = None
    win32process = None


@dataclass
class WindowRect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top


@dataclass
class WeChatWindow:
    hwnd: int
    title: str
    rect: WindowRect


class WeChatWindowDetector:
    def foreground_chat(self) -> WeChatWindow | None:
        if win32gui is None:
            return None
        hwnd = win32gui.GetForegroundWindow()
        return self._window_from_hwnd(hwnd)

    def any_chat_window(self) -> WeChatWindow | None:
        if win32gui is None:
            return None
        candidates: list[WeChatWindow] = []

        def collect(hwnd: int, _extra: object) -> bool:
            window = self._window_from_hwnd(hwnd)
            if window:
                candidates.append(window)
            return True

        win32gui.EnumWindows(collect, None)
        if not candidates:
            return None
        candidates.sort(key=lambda item: item.rect.width * item.rect.height, reverse=True)
        return candidates[0]

    def _window_from_hwnd(self, hwnd: int) -> WeChatWindow | None:
        if win32gui is None:
            return None
        if not hwnd or not win32gui.IsWindowVisible(hwnd):
            return None
        title = win32gui.GetWindowText(hwnd).strip()
        if not title:
            return None
        if not self._looks_like_wechat(hwnd, title):
            return None
        raw = win32gui.GetWindowRect(hwnd)
        rect = WindowRect(*raw)
        if rect.width < 420 or rect.height < 360:
            return None
        return WeChatWindow(hwnd=hwnd, title=title, rect=rect)

    def snap_geometry(self, wechat: WeChatWindow, width: int, height: int) -> str:
        user32 = ctypes.windll.user32
        screen_w = user32.GetSystemMetrics(0)
        screen_h = user32.GetSystemMetrics(1)
        margin = 8
        x = wechat.rect.right + margin
        if x + width > screen_w:
            x = max(0, wechat.rect.left - width - margin)
        y = max(0, min(wechat.rect.top, screen_h - height - margin))
        return f"{width}x{height}+{x}+{y}"

    def _looks_like_wechat(self, hwnd: int, title: str) -> bool:
        title_l = title.lower()
        if title in {"微信", "WeChat"} or "wechat" in title_l or "weixin" in title_l:
            return True
        try:
            cls = win32gui.GetClassName(hwnd).lower()
            if cls.startswith("wechat") or cls.startswith("qt5"):
                return True
        except Exception:
            pass
        try:
            if win32process is None:
                return False
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            return self._pid_name_contains_wechat(pid)
        except Exception:
            return False

    @staticmethod
    def _pid_name_contains_wechat(pid: int) -> bool:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x0400 | 0x0010, False, int(pid))
        if not handle:
            return False
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_ulong(len(buf))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                name = buf.value.lower()
                return "wechat" in name or "weixin" in name
            return False
        finally:
            kernel32.CloseHandle(handle)

