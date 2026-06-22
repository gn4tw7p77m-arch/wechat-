from __future__ import annotations

import time


try:
    import pyautogui
except Exception:  # pragma: no cover
    pyautogui = None

try:
    import pyperclip
except Exception:  # pragma: no cover
    pyperclip = None

try:
    import win32gui
    import win32con
except Exception:  # pragma: no cover
    win32gui = None
    win32con = None


class WeChatSender:
    def send(self, hwnd: int, text: str) -> tuple[bool, str]:
        text = text.strip()
        if not text:
            return False, "发送内容为空。"
        if pyautogui is None:
            return False, "缺少 pyautogui，无法自动发送。"
        if pyperclip is None:
            return False, "缺少 pyperclip，无法写入剪贴板。"
        try:
            self._activate(hwnd)
            time.sleep(0.15)
            self._click_input(hwnd)
            pyperclip.copy(text)
            time.sleep(0.08)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.12)
            pyautogui.press("enter")
            return True, "已发送"
        except Exception as exc:
            return False, f"发送失败：{exc}"

    @staticmethod
    def _activate(hwnd: int) -> None:
        if win32gui is None or not hwnd:
            return
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass

    @staticmethod
    def _click_input(hwnd: int) -> None:
        if win32gui is None or not hwnd or pyautogui is None:
            return
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        width = right - left
        pyautogui.click(left + width // 2, bottom - 58)


