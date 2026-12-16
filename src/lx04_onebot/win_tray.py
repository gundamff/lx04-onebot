"""Windows tray icon and login shortcut.

PhoneBox shows no console window: a Startup-folder shortcut launches the agent,
and the tray icon opens settings or quits. This module does the same for
``pythonw -m lx04_onebot --serve``. There is no window UI: clicking the tray
icon opens the web console, and the right-click menu has log/login/quit.
The message loop itself runs only on Windows.
"""

from __future__ import annotations

import os
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

STARTUP_LINK_NAME = "老爱桌面.lnk"
_CREATE_NO_WINDOW = 0x08000000


def settings_url(bind_host: str, port: int) -> str:
    """Browser URL for the wizard. A wildcard bind is not a host a browser can open."""
    host = (bind_host or "").strip()
    if host in {"", "0.0.0.0", "::", "[::]"}:
        host = "127.0.0.1"
    return f"http://{host}:{port}/phonebox/settings"


def serve_arguments(host: str, port: int) -> str:
    return f"-m lx04_onebot --serve --host {host} --port {port}"


def resolve_pythonw(executable: Path) -> str:
    """Prefer the windowless interpreter next to the one that is running."""
    sibling = executable.with_name("pythonw.exe")
    if sibling.is_file():
        return str(sibling)
    return str(executable)


def startup_shortcut(appdata_roaming: Path) -> Path:
    """Same folder PhoneBox uses: the per-user Startup folder."""
    return (
        appdata_roaming
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Startup"
        / STARTUP_LINK_NAME
    )


def start_menu_shortcut(appdata_roaming: Path) -> Path:
    return (
        appdata_roaming
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / STARTUP_LINK_NAME
    )


def log_path(local_appdata: Path) -> Path:
    return local_appdata / "lx04-onebot" / "agent.log"


ICON_SIZES = (16, 20, 24, 32, 40, 48, 64)
_ICON_SUPERSAMPLE = 4


def app_icon_bytes() -> bytes:
    """32-bit ICO used for the notification icon (no external asset needed)."""
    images = [_icon_image(size) for size in ICON_SIZES]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = bytearray()
    for size, blob in zip(ICON_SIZES, images):
        entries += struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
    return bytes(header + entries + b"".join(images))


def _icon_image(size: int) -> bytes:
    samples = _ICON_SUPERSAMPLE
    rows = []
    for y in range(size):
        row = bytearray()
        for x in range(size):
            r = g = b = a = 0.0
            for sy in range(samples):
                for sx in range(samples):
                    px = (x + (sx + 0.5) / samples) / size
                    py = (y + (sy + 0.5) / samples) / size
                    cr, cg, cb, ca = _icon_sample(px, py)
                    r += cr * ca
                    g += cg * ca
                    b += cb * ca
                    a += ca
            if a > 0:
                r, g, b = r / a, g / a, b / a
            row += bytes((
                int(round(min(1.0, max(0.0, b)) * 255)),
                int(round(min(1.0, max(0.0, g)) * 255)),
                int(round(min(1.0, max(0.0, r)) * 255)),
                int(round(min(1.0, max(0.0, a / (samples * samples))) * 255)),
            ))
        rows.append(bytes(row))
    # ICO stores its BMP pixels bottom-up.
    pixels = b"".join(reversed(rows))
    mask_stride = ((size + 31) // 32) * 4
    header = struct.pack(
        "<IiiHHIIiiII",
        40,
        size,
        size * 2,
        1,
        32,
        0,
        len(pixels),
        0,
        0,
        0,
        0,
    )
    return header + bytes(pixels) + bytes(mask_stride * size)


def _icon_sample(x: float, y: float) -> tuple[float, float, float, float]:
    """One supersampled icon point: rounded gradient tile + friendly white face."""
    if not _inside_rounded_square(x, y, margin=0.045, radius=0.21):
        return (0.0, 0.0, 0.0, 0.0)

    # Indigo -> teal gradient tile.
    t = _clamp01((x + y - 0.09) / 1.82)
    color = _mix((79 / 255, 70 / 255, 229 / 255), (8 / 255, 145 / 255, 178 / 255), t)

    # Soft top-left gloss.
    if _inside_ellipse(x, y, 0.36, 0.27, 0.30, 0.15):
        color = _mix(color, (1.0, 1.0, 1.0), 0.16)

    # Cute face: two rounded eyes and a warm smile.
    face = (1.0, 1.0, 1.0)
    if (_inside_ellipse(x, y, 0.365, 0.43, 0.062, 0.105)
            or _inside_ellipse(x, y, 0.635, 0.43, 0.062, 0.105)):
        color = face
    smile_d = ((x - 0.5) ** 2 + (y - 0.52) ** 2) ** 0.5
    if abs(smile_d - 0.16) <= 0.045 and y >= 0.615 and abs(x - 0.5) <= 0.14:
        color = face
    return (color[0], color[1], color[2], 1.0)


def _clamp01(value: float) -> float:
    return min(1.0, max(0.0, value))


def _mix(a: tuple[float, float, float], b: tuple[float, float, float], t: float) -> tuple[float, float, float]:
    return (
        a[0] + (b[0] - a[0]) * t,
        a[1] + (b[1] - a[1]) * t,
        a[2] + (b[2] - a[2]) * t,
    )


def _inside_ellipse(x: float, y: float, cx: float, cy: float, rx: float, ry: float) -> bool:
    return ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 <= 1.0


def _inside_rounded_square(x: float, y: float, *, margin: float, radius: float) -> bool:
    half = 0.5 - margin
    qx = max(abs(x - 0.5) - (half - radius), 0.0)
    qy = max(abs(y - 0.5) - (half - radius), 0.0)
    return qx * qx + qy * qy <= radius * radius


def write_app_icon(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "laoai.ico"
    path.write_bytes(app_icon_bytes())
    return path


def needs_stdio_redirect(stdout: object, stderr: object) -> bool:
    """pythonw.exe starts with no console, so both streams are None."""
    return stdout is None or stderr is None


@dataclass(frozen=True)
class LaunchSpec:
    pythonw: str
    workdir: str
    host: str
    port: int

    @property
    def arguments(self) -> str:
        return serve_arguments(self.host, self.port)


def ensure_stdio(local_appdata: Path | None = None) -> Path | None:
    """Send pythonw's missing stdout/stderr to the agent log. Leave a real console alone."""
    if not needs_stdio_redirect(sys.stdout, sys.stderr):
        return None
    root = local_appdata
    if root is None:
        env = os.environ.get("LOCALAPPDATA")
        root = Path(env) if env else Path.home() / "AppData" / "Local"
    path = log_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = handle
    if sys.stderr is None:
        sys.stderr = handle
    return path


def _ps_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def login_launcher(
    repo: Path,
    host: str,
    port: int,
    *,
    powershell: str | None = None,
    pythonw: str | None = None,
) -> tuple[str, str]:
    """Shortcut target. Prefer the repo script so any clone gets PYTHONPATH and pythonw lookup."""
    script = repo / "scripts" / "windows" / "lx04-onebot.ps1"
    if script.is_file():
        exe = powershell or str(
            Path(os.environ.get("SystemRoot", r"C:\Windows"))
            / "System32"
            / "WindowsPowerShell"
            / "v1.0"
            / "powershell.exe"
        )
        arguments = (
            "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass "
            f'-File "{script}" -Action start -ListenHost {host} -Port {port}'
        )
        return exe, arguments
    exe = pythonw or resolve_pythonw(Path(sys.executable))
    return exe, serve_arguments(host, port)


def set_login_shortcut(path: Path, spec: LaunchSpec | None) -> None:
    """Create or delete a .lnk the way PhoneBox setup does, via WScript.Shell."""
    if spec is None:
        path.unlink(missing_ok=True)
        return
    target, arguments = login_launcher(
        Path(spec.workdir),
        spec.host,
        spec.port,
        pythonw=spec.pythonw,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    script = "\n".join(
        [
            "$shell = New-Object -ComObject WScript.Shell",
            f"$lnk = $shell.CreateShortcut({_ps_literal(str(path))})",
            f"$lnk.TargetPath = {_ps_literal(target)}",
            f"$lnk.Arguments = {_ps_literal(arguments)}",
            f"$lnk.WorkingDirectory = {_ps_literal(spec.workdir)}",
            "$lnk.WindowStyle = 7",
            "$lnk.Description = '老爱桌面'",
            "$lnk.Save()",
        ]
    )
    completed = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        check=False,
        capture_output=True,
        text=True,
        creationflags=_CREATE_NO_WINDOW,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(detail or "创建快捷方式失败")


def _message_box(text: str) -> None:
    import ctypes
    from ctypes import wintypes

    message_box = ctypes.windll.user32.MessageBoxW
    message_box.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
    message_box.restype = ctypes.c_int
    message_box(None, text, "老爱桌面", 0x10)


def run_tray(
    *,
    settings_url: str,
    tooltip: str,
    on_quit: Callable[[], None],
    launch_spec: LaunchSpec | None,
    log_file: Path | None = None,
) -> None:
    """Block on the tray message loop until the user chooses 退出."""
    if sys.platform != "win32":
        raise RuntimeError("托盘图标只在 Windows 上运行")
    _TrayLoop(
        settings_url=settings_url,
        tooltip=tooltip,
        on_quit=on_quit,
        launch_spec=launch_spec,
        log_file=log_file,
    ).run()


def serve_with_tray(runtime: object, *, host: str | None, port: int | None) -> int:
    """Start ``--serve`` on a background thread and keep a PhoneBox-style tray icon."""
    from lx04_onebot.web.server import run_web_server

    log_file = ensure_stdio()
    try:
        server = run_web_server(runtime, host=host, port=port, block=False)
    except OSError as exc:
        message = f"老爱桌面没有启动：{exc}\n如果端口已被占用，说明已经有一个实例在运行，看通知区域的托盘图标。"
        print(message, file=sys.stderr)
        try:
            _message_box(message)
        except Exception:
            pass
        return 1
    if server is None:
        return 1

    actual_host, actual_port = server.server_address
    bind_host = str(actual_host)
    bind_port = int(actual_port)
    thread = threading.Thread(target=server.serve_forever, name="lx04-http", daemon=True)
    thread.start()
    appdata = os.environ.get("APPDATA")
    spec = LaunchSpec(
        pythonw=resolve_pythonw(Path(sys.executable)),
        workdir=str(Path.cwd()),
        host=bind_host,
        port=bind_port,
    )

    def _quit() -> None:
        server.shutdown()

    try:
        run_tray(
            settings_url=settings_url(bind_host, bind_port),
            tooltip=f"老爱桌面 · {bind_port}",
            on_quit=_quit,
            launch_spec=spec if appdata else None,
            log_file=log_file,
        )
    except KeyboardInterrupt:
        print("\n正在关闭服务...")
    except RuntimeError as exc:
        print(f"[托盘] {exc}", file=sys.stderr)
        try:
            _message_box(str(exc))
        except Exception:
            pass
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        close = getattr(runtime, "close", None)
        if callable(close):
            close()
    return 0


class _TrayLoop:
    def __init__(
        self,
        *,
        settings_url: str,
        tooltip: str,
        on_quit: Callable[[], None],
        launch_spec: LaunchSpec | None,
        log_file: Path | None,
    ) -> None:
        self._settings_url = settings_url
        self._tooltip = tooltip[:127]
        self._on_quit = on_quit
        self._spec = launch_spec
        self._log_file = log_file
        self._running = True
        self._hwnd = None
        self._last_settings_click = 0.0

    def run(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        kernel32 = ctypes.windll.kernel32
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
            ]

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        class MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM),
                ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD),
                ("pt", POINT),
            ]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
            ]

        WM_APP = 0x8000
        WM_TRAY = WM_APP + 1
        WM_LBUTTONUP = 0x0202
        WM_LBUTTONDBLCLK = 0x0203
        WM_RBUTTONUP = 0x0205
        WM_QUIT = 0x0012
        NIM_ADD = 0
        NIM_DELETE = 2
        NIF_MESSAGE = 0x1
        NIF_ICON = 0x2
        NIF_TIP = 0x4
        MF_STRING = 0
        MF_GRAYED = 0x1
        MF_CHECKED = 0x8
        MF_SEPARATOR = 0x800
        PM_REMOVE = 0x1
        TPM_RIGHTALIGN = 0x8
        TPM_BOTTOMALIGN = 0x20
        TPM_NONOTIFY = 0x80
        TPM_RETURNCMD = 0x100
        ID_SETTINGS = 1
        ID_LOG = 2
        ID_AUTOSTART = 3
        ID_QUIT = 4
        QS_ALLINPUT = 0x04FF

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.DestroyIcon.argtypes = [wintypes.HANDLE]
        user32.DestroyIcon.restype = wintypes.BOOL
        shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL
        user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        user32.TrackPopupMenu.argtypes = [
            wintypes.HMENU,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            ctypes.c_void_p,
        ]
        user32.TrackPopupMenu.restype = wintypes.UINT
        user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]

        self._user32 = user32
        self._nid_type = NOTIFYICONDATAW
        self._point_type = POINT
        self._wm_tray = WM_TRAY
        self._ids = (ID_SETTINGS, ID_LOG, ID_AUTOSTART, ID_QUIT)

        WM_CLOSE = 0x0010
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x00000010
        LR_DEFAULTSIZE = 0x00000040

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == WM_CLOSE:
                self._running = False
                return 0
            if msg == WM_TRAY:
                mouse = int(lparam) & 0xFFFFFFFF
                if mouse == WM_LBUTTONUP or mouse == WM_LBUTTONDBLCLK:
                    self._open_settings_click()
                    return 0
                if mouse == WM_RBUTTONUP:
                    self._popup(hwnd, ID_SETTINGS, ID_LOG, ID_AUTOSTART, ID_QUIT, MF_STRING, MF_GRAYED, MF_CHECKED, MF_SEPARATOR, TPM_RIGHTALIGN, TPM_BOTTOMALIGN, TPM_NONOTIFY, TPM_RETURNCMD)
                    return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc = WNDPROC(wndproc)
        icon_file = write_app_icon((self._log_file.parent if self._log_file is not None else Path.cwd()))
        icon = user32.LoadImageW(None, str(icon_file), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
        if not icon:
            raise RuntimeError("加载托盘图标失败")
        self._owned_icon = icon
        instance = kernel32.GetModuleHandleW(None)
        class_name = "Lx04OnebotTray"
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = instance
        wc.hIcon = icon
        wc.hbrBackground = 6  # COLOR_WINDOW + 1
        wc.lpszClassName = class_name
        if not user32.RegisterClassW(ctypes.byref(wc)):
            # 1410: class already registered in this process.
            if kernel32.GetLastError() not in (0, 1410):
                raise RuntimeError("注册托盘窗口失败")
        # Hidden message-only top-level window: no taskbar button and no UI.
        hwnd = user32.CreateWindowExW(
            0,
            class_name,
            "老爱桌面",
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            instance,
            None,
        )
        if not hwnd:
            raise RuntimeError("创建托盘窗口失败")
        self._hwnd = hwnd
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = icon
        nid.szTip = self._tooltip
        if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            user32.DestroyWindow(hwnd)
            user32.DestroyIcon(icon)
            raise RuntimeError("添加托盘图标失败")

        msg = MSG()
        try:
            while self._running:
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    if msg.message == WM_QUIT:
                        self._running = False
                        break
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                if not self._running:
                    break
                user32.MsgWaitForMultipleObjects(0, None, False, 200, QS_ALLINPUT)
        finally:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            user32.DestroyWindow(hwnd)
            self._on_quit()
            user32.DestroyIcon(icon)

    def _startup_link(self) -> Path | None:
        appdata = os.environ.get("APPDATA")
        if not appdata or self._spec is None:
            return None
        return startup_shortcut(Path(appdata))

    def _popup(self, hwnd, id_settings, id_log, id_autostart, id_quit, mf_string, mf_grayed, mf_checked, mf_separator, tpm_right, tpm_bottom, tpm_nonotify, tpm_return) -> None:
        user32 = self._user32
        menu = user32.CreatePopupMenu()
        from lx04_onebot import __version__

        user32.AppendMenuW(menu, mf_string | mf_grayed, 100, f"老爱桌面 {__version__}")
        user32.AppendMenuW(menu, mf_separator, 0, None)
        user32.AppendMenuW(menu, mf_string, id_settings, "打开配置")
        user32.AppendMenuW(menu, mf_string, id_log, "打开日志")
        user32.AppendMenuW(menu, mf_separator, 0, None)
        link = self._startup_link()
        flags = mf_string
        if link is not None and link.is_file():
            flags |= mf_checked
        if link is None:
            flags |= mf_grayed
        user32.AppendMenuW(menu, flags, id_autostart, "登录时启动")
        user32.AppendMenuW(menu, mf_separator, 0, None)
        user32.AppendMenuW(menu, mf_string, id_quit, "退出")
        pt = self._point_type()
        user32.GetCursorPos(ctypes_byref(pt))
        user32.SetForegroundWindow(hwnd)
        cmd = user32.TrackPopupMenu(
            menu,
            tpm_right | tpm_bottom | tpm_nonotify | tpm_return,
            pt.x,
            pt.y,
            0,
            hwnd,
            None,
        )
        user32.PostMessageW(hwnd, 0, 0, 0)
        user32.DestroyMenu(menu)
        if cmd == id_settings:
            self._open(self._settings_url)
        elif cmd == id_log:
            self._open_log()
        elif cmd == id_autostart:
            self._toggle_autostart(link)
        elif cmd == id_quit:
            self._running = False

    def _open(self, target: str) -> None:
        os.startfile(target)  # noqa: S606 - Windows shell open of our own URL or log

    def _open_settings_click(self) -> None:
        """Single tray click opens the console; debounce the second click of a double-click."""
        now = time.monotonic()
        if now - self._last_settings_click < 0.8:
            return
        self._last_settings_click = now
        self._open(self._settings_url)

    def _open_log(self) -> None:
        if self._log_file is None or not self._log_file.is_file():
            _message_box("这次是从控制台启动的，输出在那个窗口里，没有单独的日志文件。")
            return
        self._open(str(self._log_file))

    def _toggle_autostart(self, link: Path | None) -> None:
        if link is None or self._spec is None:
            return
        try:
            if link.is_file():
                set_login_shortcut(link, None)
            else:
                set_login_shortcut(link, self._spec)
        except Exception as exc:
            _message_box(f"没能改登录启动：{exc}")


def ctypes_byref(obj):
    import ctypes

    return ctypes.byref(obj)
