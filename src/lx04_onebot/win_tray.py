"""Windows tray icon and login shortcut, matching PhoneBox's agent mode.

PhoneBox shows no console window: a Startup-folder shortcut launches the agent,
and the tray icon opens settings or quits. This module does the same for
``pythonw -m lx04_onebot --serve``. The message loop itself runs only on Windows.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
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
        IDI_APPLICATION = 32512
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
        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
        user32.LoadIconW.restype = wintypes.HICON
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

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == WM_TRAY:
                mouse = int(lparam) & 0xFFFFFFFF
                if mouse == WM_LBUTTONDBLCLK:
                    self._open(self._settings_url)
                elif mouse == WM_RBUTTONUP:
                    self._popup(hwnd, ID_SETTINGS, ID_LOG, ID_AUTOSTART, ID_QUIT, MF_STRING, MF_GRAYED, MF_CHECKED, MF_SEPARATOR, TPM_RIGHTALIGN, TPM_BOTTOMALIGN, TPM_NONOTIFY, TPM_RETURNCMD)
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc = WNDPROC(wndproc)
        instance = kernel32.GetModuleHandleW(None)
        class_name = "Lx04OnebotTray"
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = instance
        wc.lpszClassName = class_name
        if not user32.RegisterClassW(ctypes.byref(wc)):
            # 1410: class already registered in this process.
            if kernel32.GetLastError() not in (0, 1410):
                raise RuntimeError("注册托盘窗口失败")
        hwnd = user32.CreateWindowExW(0, class_name, "老爱桌面", 0, 0, 0, 0, 0, 0, 0, instance, None)
        if not hwnd:
            raise RuntimeError("创建托盘窗口失败")
        self._hwnd = hwnd
        icon = user32.LoadIconW(None, ctypes.cast(IDI_APPLICATION, wintypes.LPCWSTR))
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
