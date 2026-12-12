"""Windows通知領域にアイコンと操作メニューを表示する。"""

import ctypes as ct
from ctypes import wintypes as wt
from collections import deque
from struct import pack
from uuid import UUID

from usage_display import remaining_color

INSTANCE_NAME = r"Local\CodexUsageWindows-5ba55688-a5fe-4189-b882-3487552dc509"
RESTORE_MESSAGE = "CodexUsageWindows.Restore.5ba55688-a5fe-4189-b882-3487552dc509"
ICON_IDS = (
    UUID("852731fb-6d4e-4f20-8e66-afb5df717e82"),
    UUID("89825c54-1ddf-46d7-9182-1db67314d302"),
)


def run_single_instance(run):
    """重複起動を防ぎ、既存インスタンスに画面表示を依頼する。"""
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (ct.c_void_p, wt.BOOL, wt.LPCWSTR)
    kernel.CreateMutexW.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = (wt.HANDLE,)
    handle = kernel.CreateMutexW(None, False, INSTANCE_NAME)
    if not handle:
        raise ct.WinError(ct.get_last_error())
    existing = ct.get_last_error() == 183
    try:
        if not existing:
            run()
            return
        user = ct.WinDLL("user32", use_last_error=True)
        user.RegisterWindowMessageW.argtypes = (wt.LPCWSTR,)
        user.PostMessageW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        message = user.RegisterWindowMessageW(RESTORE_MESSAGE)
        if message:
            user.PostMessageW(0xFFFF, message, 0, 0)
    finally:
        kernel.CloseHandle(handle)


# Three-column glyphs sized for the 16 px Windows notification area.
GLYPHS = {
    "0": (7, 5, 5, 5, 7), "1": (2, 6, 2, 2, 7), "2": (7, 1, 7, 4, 7),
    "3": (7, 1, 7, 1, 7), "4": (5, 5, 7, 1, 1), "5": (7, 4, 7, 1, 7),
    "6": (7, 4, 7, 5, 7), "7": (7, 1, 2, 2, 2), "8": (7, 5, 7, 5, 7),
    "9": (7, 5, 7, 1, 7), "%": (5, 1, 2, 4, 5), "-": (0, 0, 7, 0, 0),
    "h": (4, 4, 6, 5, 5), "w": (0, 0, 5, 5, 7), "k": (4, 5, 6, 5, 5),
}


def icon_resource(label, value, remaining=None):
    """Build the RT_ICON bitmap for one usage window."""
    side = 16
    heading = bytes.fromhex(remaining_color(remaining, tray=True)[1:])[::-1] + b"\xff"
    dark = b"\x20\x18\x10\xff"
    # The DIB stores bottom rows first. Only the label band carries the status color.
    pixels = bytearray((dark * side * 8) + (heading * side * 8))
    for top, text, ink in ((1, label, dark), (9, value, b"\xff" * 4)):
        left = (side - (len(text) * 4 - 1)) // 2
        for index, char in enumerate(text):
            for y, bits in enumerate(GLYPHS[char]):
                for x in range(3):
                    if bits & (4 >> x):
                        offset = ((side - 1 - top - y) * side + left + index * 4 + x) * 4
                        pixels[offset:offset + 4] = ink
    header = pack("<IiiHHIIiiII", 40, side, side * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    return header + pixels + bytes(side * 4)


class NotifyIconData(ct.Structure):
    """Shell_NotifyIconW が使用する通知アイコンのデータ。"""

    _fields_ = [
        ("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT),
        ("uFlags", wt.UINT), ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON),
        ("szTip", wt.WCHAR * 128), ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD),
        ("szInfo", wt.WCHAR * 256), ("uVersion", wt.UINT),
        ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
        ("guidItem", ct.c_ubyte * 16), ("hBalloonIcon", wt.HICON),
    ]


class TrayIcon:
    """TkのWindowsウィンドウで通知領域のイベントを受け取る。"""

    MESSAGE = 0x8001

    def __init__(self, root, restore, refresh, settings, quit_app):
        self.pending = deque()
        self.actions = (("表示する", restore), ("今すぐ更新", refresh),
                        ("設定", settings), ("終了", quit_app))
        user = ct.WinDLL("user32", use_last_error=True)
        shell = ct.WinDLL("shell32", use_last_error=True)
        callback = ct.WINFUNCTYPE(ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        self.get_ancestor = user.GetAncestor
        self.get_ancestor.argtypes = (wt.HWND, wt.UINT)
        self.get_ancestor.restype = wt.HWND
        self.set_proc = getattr(user, "SetWindowLongPtrW" if ct.sizeof(ct.c_void_p) == 8 else "SetWindowLongW")
        self.set_proc.argtypes = (wt.HWND, ct.c_int, ct.c_void_p)
        self.set_proc.restype = ct.c_void_p
        self.call_proc = user.CallWindowProcW
        self.call_proc.argtypes = (ct.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        self.call_proc.restype = ct.c_ssize_t
        self.create_menu = user.CreatePopupMenu
        self.create_menu.restype = wt.HMENU
        self.append_menu = user.AppendMenuW
        self.append_menu.argtypes = (wt.HMENU, wt.UINT, wt.WPARAM, wt.LPCWSTR)
        self.track_menu = user.TrackPopupMenu
        self.track_menu.argtypes = (wt.HMENU, wt.UINT, ct.c_int, ct.c_int, ct.c_int, wt.HWND, ct.c_void_p)
        self.destroy_menu = user.DestroyMenu
        self.destroy_menu.argtypes = (wt.HMENU,)
        self.cursor = user.GetCursorPos
        self.cursor.argtypes = (ct.POINTER(wt.POINT),)
        self.foreground = user.SetForegroundWindow
        self.foreground.argtypes = (wt.HWND,)
        self.post = user.PostMessageW
        self.post.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        self.notify = shell.Shell_NotifyIconW
        self.notify.argtypes = (wt.DWORD, ct.POINTER(NotifyIconData))
        user.RegisterWindowMessageW.argtypes = (wt.LPCWSTR,)
        self.taskbar_created = user.RegisterWindowMessageW("TaskbarCreated")
        self.restore_message = user.RegisterWindowMessageW(RESTORE_MESSAGE)
        self.create_icon = user.CreateIconFromResourceEx
        self.create_icon.argtypes = (ct.c_void_p, wt.DWORD, wt.BOOL, wt.DWORD, ct.c_int, ct.c_int, wt.UINT)
        self.create_icon.restype = wt.HICON
        self.destroy_icon = user.DestroyIcon
        self.destroy_icon.argtypes = (wt.HICON,)

        root.update_idletasks()
        self.hwnd = self.get_ancestor(root.winfo_id(), 2)
        self.icons = []
        for ident, guid in enumerate(ICON_IDS, 1):
            icon = NotifyIconData(cbSize=ct.sizeof(NotifyIconData), hWnd=self.hwnd, uID=ident,
                                  uFlags=0xA7, uCallbackMessage=self.MESSAGE,
                                  guidItem=(ct.c_ubyte * 16).from_buffer_copy(guid.bytes_le))
            self.icons.append(icon)
        self.registered = set()
        self.values = {}
        self.last_display = None
        self.callback = callback(self.window_proc)
        self.previous = self.set_proc(self.hwnd, -4, ct.cast(self.callback, ct.c_void_p))
        if not self.previous:
            raise ct.WinError(ct.get_last_error())

    def show(self, five_hours, week, text):
        """5時間枠・週間枠のアイコンを登録し、両方の表示結果を返す。"""
        self.last_display = (five_hours, week, text)
        for icon, label, remaining in zip(self.icons, ("5h", "wk"), (five_hours, week)):
            value = f"{remaining}%" if remaining is not None else "-"
            old_handle = icon.hIcon
            if self.values.get(icon.uID) != value:
                bitmap = icon_resource(label, value, remaining)
                icon.hIcon = self.create_icon(bitmap, len(bitmap), True, 0x00030000, 16, 16, 0)
                if not icon.hIcon:
                    icon.hIcon = old_handle
                    continue
                self.values[icon.uID] = value
            icon.szTip = text[:127]
            if not (icon.uID in self.registered and self.notify(1, ct.byref(icon))):
                if self.notify(0, ct.byref(icon)):
                    icon.uVersion = 4
                    self.notify(4, ct.byref(icon))
                    self.registered.add(icon.uID)
                elif self.notify(1, ct.byref(icon)):
                    self.registered.add(icon.uID)
                else:
                    self.registered.discard(icon.uID)
            if old_handle and old_handle != icon.hIcon:
                self.destroy_icon(old_handle)
        return len(self.registered) == len(self.icons)

    def notify_recovery(self, title, text):
        """登録済みアイコンからWindows通知を1件送る。"""
        for icon in self.icons:
            if icon.uID not in self.registered:
                continue
            notice = NotifyIconData.from_buffer_copy(icon)
            notice.uFlags = 0x30  # NIF_GUID | NIF_INFO
            notice.szInfoTitle = title[:63]
            notice.szInfo = text[:255]
            notice.dwInfoFlags = 1  # NIIF_INFO
            if self.notify(1, ct.byref(notice)):
                return True
        return False

    def hide(self):
        """アイコンを通知領域から外す。"""
        if self.last_display is not None:
            for icon in self.icons:
                self.notify(2, ct.byref(icon))
        self.registered.clear()
        self.last_display = None

    def close(self):
        """アイコンを削除し、Tkの元のウィンドウ処理を復元する。"""
        self.hide()
        self.set_proc(self.hwnd, -4, self.previous)
        for icon in self.icons:
            if icon.hIcon:
                self.destroy_icon(icon.hIcon)

    def window_proc(self, hwnd, msg, wp, lp):
        """Windowsコールバック内ではTkを呼ばず、操作をキューに積む。"""
        if msg == self.MESSAGE:
            event = lp & 0xFFFF
            if event in (0x0203, 0x0400, 0x0401):
                self.pending.append(self.actions[0][1])
            elif event in (0x0205, 0x007B):
                self.pending.append(self.menu)
            return 0
        if msg == self.restore_message:
            self.pending.append(self.actions[0][1])
            return 0
        if msg == self.taskbar_created and self.last_display is not None:
            self.registered.clear()
            self.pending.append(self.restore_icons)
        return self.call_proc(self.previous, hwnd, msg, wp, lp)

    def poll(self):
        """保留中の操作をTkのイベントループから一つ実行する。"""
        if self.pending:
            self.pending.popleft()()

    def restore_icons(self):
        """Explorer の再起動後に最新の表示内容を復元する。"""
        if self.last_display is not None:
            self.show(*self.last_display)

    def menu(self):
        """クリック位置に通知領域メニューを開く。"""
        cursor = wt.POINT()
        if not self.cursor(ct.byref(cursor)):
            return
        menu = self.create_menu()
        if not menu:
            return
        try:
            for index, (label, _) in enumerate(self.actions, 1):
                self.append_menu(menu, 0, index, label)
            self.foreground(self.hwnd)
            selected = self.track_menu(menu, 0x0102, cursor.x, cursor.y, 0, self.hwnd, None)
            self.post(self.hwnd, 0, 0, 0)
        finally:
            self.destroy_menu(menu)
        if 1 <= selected <= len(self.actions):
            self.actions[selected - 1][1]()
