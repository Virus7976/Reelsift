"""The icon on Windows, with the system's own functions (nothing to install). Everything happens in one thread: a
hidden window gets the clicks, and a timer looks at the worker's file."""
from __future__ import annotations

import ctypes
from ctypes import wintypes as w

from .status import tooltip
from .tray import POLL, Model, menu, png, say

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
WM_DESTROY, WM_CLOSE, WM_NULL, WM_TIMER, WM_LBUTTONUP, WM_RBUTTONUP, WM_ICON = 2, 0x10, 0, 0x113, 0x202, 0x205, 0x8001
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF = 1 | 2 | 4                 # message, icon, tip
MF_SEPARATOR = 0x800
TPM = 0x2 | 0x80 | 0x100        # right button too, no messages, return the choice


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", w.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", w.HINSTANCE), ("hIcon", w.HICON), ("hCursor", w.HANDLE), ("hbrBackground", w.HBRUSH),
                ("lpszMenuName", w.LPCWSTR), ("lpszClassName", w.LPCWSTR)]


class NOTIFYICONDATA(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("hWnd", w.HWND), ("uID", w.UINT), ("uFlags", w.UINT), ("uCallbackMessage", w.UINT),
                ("hIcon", w.HICON), ("szTip", w.WCHAR * 128), ("dwState", w.DWORD), ("dwStateMask", w.DWORD),
                ("szInfo", w.WCHAR * 256), ("uVersion", w.UINT), ("szInfoTitle", w.WCHAR * 64), ("dwInfoFlags", w.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", w.HICON)]


def _fn(dll, name, res, *args):
    f = getattr(dll, name)
    f.restype, f.argtypes = res, args
    return f


GetModuleHandle = _fn(kernel32, "GetModuleHandleW", w.HMODULE, w.LPCWSTR)
RegisterClass = _fn(user32, "RegisterClassW", w.ATOM, ctypes.POINTER(WNDCLASS))
CreateWindowEx = _fn(user32, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int,
                     ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
DefWindowProc = _fn(user32, "DefWindowProcW", LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
DestroyWindow = _fn(user32, "DestroyWindow", w.BOOL, w.HWND)
GetMessage = _fn(user32, "GetMessageW", ctypes.c_int, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
DispatchMessage = _fn(user32, "DispatchMessageW", LRESULT, ctypes.POINTER(w.MSG))
PostMessage = _fn(user32, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
PostQuitMessage = _fn(user32, "PostQuitMessage", None, ctypes.c_int)
RegisterWindowMessage = _fn(user32, "RegisterWindowMessageW", w.UINT, w.LPCWSTR)
SetTimer = _fn(user32, "SetTimer", ctypes.c_size_t, w.HWND, ctypes.c_size_t, w.UINT, w.LPVOID)
GetSystemMetrics = _fn(user32, "GetSystemMetrics", ctypes.c_int, ctypes.c_int)
CreateIconFromResourceEx = _fn(user32, "CreateIconFromResourceEx", w.HICON, ctypes.c_char_p, w.DWORD, w.BOOL, w.DWORD,
                               ctypes.c_int, ctypes.c_int, w.UINT)
CreatePopupMenu = _fn(user32, "CreatePopupMenu", w.HMENU)
AppendMenu = _fn(user32, "AppendMenuW", w.BOOL, w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR)
SetMenuDefaultItem = _fn(user32, "SetMenuDefaultItem", w.BOOL, w.HMENU, w.UINT, w.UINT)
DestroyMenu = _fn(user32, "DestroyMenu", w.BOOL, w.HMENU)
TrackPopupMenu = _fn(user32, "TrackPopupMenu", ctypes.c_int, w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                     w.HWND, w.LPVOID)
GetCursorPos = _fn(user32, "GetCursorPos", w.BOOL, ctypes.POINTER(w.POINT))
SetForegroundWindow = _fn(user32, "SetForegroundWindow", w.BOOL, w.HWND)
NotifyIcon = _fn(shell32, "Shell_NotifyIconW", w.BOOL, w.DWORD, ctypes.POINTER(NOTIFYICONDATA))


def make_icon(state: str, size: int):
    data = png(state, size)
    h = CreateIconFromResourceEx(data, len(data), True, 0x00030000, size, size, 0)
    if not h:
        raise ctypes.WinError(ctypes.get_last_error())
    return h


class Icon:
    def __init__(self, model: Model):
        self.model, self.added, self.shown, self.icons = model, False, None, {}
        try:
            _fn(user32, "SetProcessDpiAwarenessContext", w.BOOL, w.HANDLE)(w.HANDLE(-4))   # sharp on big screens
        except (AttributeError, OSError):
            pass
        self.size = GetSystemMetrics(49) or 16
        self.proc = WNDPROC(self.message)               # kept: Windows calls it as long as the window lives
        here = GetModuleHandle(None)
        cls = WNDCLASS(lpfnWndProc=self.proc, hInstance=here, lpszClassName="ReelsiftTray")
        if not RegisterClass(ctypes.byref(cls)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.taskbar = RegisterWindowMessage("TaskbarCreated")      # Explorer started again: put the icon back
        self.hwnd = CreateWindowEx(0, "ReelsiftTray", "Reelsift", 0, 0, 0, 0, 0, None, None, here, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        model.quit = lambda: PostMessage(self.hwnd, WM_CLOSE, 0, 0)
        SetTimer(self.hwnd, 1, int(POLL * 1000), None)
        self.refresh()

    def message(self, hwnd, msg, wp, lp):
        try:
            if msg == WM_TIMER:
                self.refresh()
                return 0
            if msg == WM_ICON:
                if lp == WM_LBUTTONUP:
                    self.model.do("window")
                elif lp == WM_RBUTTONUP:
                    self.menu()
                return 0
            if msg == WM_DESTROY:
                self.tell(NIM_DELETE)
                PostQuitMessage(0)
                return 0
            if msg == self.taskbar:
                self.added = False
                self.refresh()
                return 0
        except Exception as e:  # noqa: BLE001 - carry on with the next message
            say(f"icon: {type(e).__name__}: {e}")
        return DefWindowProc(hwnd, msg, wp, lp)

    def tell(self, how: int, state: str = "", tip: str = "") -> bool:
        d = NOTIFYICONDATA(cbSize=ctypes.sizeof(NOTIFYICONDATA), hWnd=self.hwnd, uID=1)
        if how != NIM_DELETE:
            if state not in self.icons:
                self.icons[state] = make_icon(state, self.size)
            d.uFlags, d.uCallbackMessage, d.hIcon, d.szTip = NIF, WM_ICON, self.icons[state], tip
        return bool(NotifyIcon(how, ctypes.byref(d)))

    def refresh(self) -> None:
        if self.model.leaving():
            DestroyWindow(self.hwnd)
            return
        v = self.model.look()
        want = (v["state"], _fit(tooltip(v)))
        if self.added and want == self.shown:
            return
        if self.added:
            self.added = self.tell(NIM_MODIFY, *want)
        if not self.added:                              # at sign-in the taskbar may not be there yet: next time, then
            self.tell(NIM_DELETE)
            self.added = self.tell(NIM_ADD, *want)
        self.shown = want

    def menu(self) -> None:
        items = menu(self.model.look())
        h = CreatePopupMenu()
        for i, (what, text) in enumerate(items, start=1):
            if what == "-":
                AppendMenu(h, MF_SEPARATOR, 0, None)
            else:
                AppendMenu(h, 0, i, text.replace("&", "&&"))
            if what == "window":
                SetMenuDefaultItem(h, i, 0)
        at = w.POINT()
        GetCursorPos(ctypes.byref(at))
        SetForegroundWindow(self.hwnd)                  # or the menu stays open when clicking elsewhere
        n = TrackPopupMenu(h, TPM, at.x, at.y, 0, self.hwnd, None)
        PostMessage(self.hwnd, WM_NULL, 0, 0)
        DestroyMenu(h)
        if n and items[n - 1][0] != "-":
            self.model.do(items[n - 1][0] or "window")  # the lines that tell something (greyed out they're hard to read)


def _fit(text: str) -> str:
    """At most 127 of Windows' own characters (an emoji in a file name counts as two)."""
    while len(text.encode("utf-16-le")) > 254:
        text = text[:-2] + "…"
    return text


def show_icon(model: Model) -> None:
    icon = Icon(model)
    m = w.MSG()
    while GetMessage(ctypes.byref(m), None, 0, 0) > 0:
        DispatchMessage(ctypes.byref(m))
    icon.model.quit = lambda: None
