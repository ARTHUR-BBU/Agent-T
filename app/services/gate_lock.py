"""Minimal cross-process coordination lock for the rule-validation gate domain.

安全恢复 v4 基础（codex 裁定范围）：**最小跨进程协调组件**——供未来的
正常验证与离线恢复流程共用；本模块**不接入任何现有业务路径**（普通单
进程启动零变化），也不实现/不暴露解锁。

- **锁域**：以目标库文件的（卷序列号, 文件索引）实体标识派生锁文件名。
  实体句柄（不含 FILE_SHARE_DELETE）**穿透整个持锁期**——持锁期间目标库
  不可被删除/替换（codex R8：防止取锁后文件被换导致锁域漂移）；取锁后
  重开句柄**复核身份**，不一致即 fail-closed。
- **锁目录**：固定同用户目录 `<可信profile>\\.agent-t-gate-locks`——profile
  从 **Windows 当前用户令牌**经系统 API（SHGetKnownFolderPath）取得，
  **不读 USERPROFILE/TEMP 等环境变量**（codex R9：env 可被改）；目录缺失
  则创建，符号链接或创建失败 fail-closed 拒绝。
- **Windows 互斥**：锁文件首字节 `msvcrt.locking`（非阻塞轮询 + 有界
  超时；msvcrt 延迟导入——非 Windows 平台导入本模块不报错，调用时抛
  明确平台异常）。
- **异常释放**：锁随上下文退出显式解锁；**持锁进程被强杀 → OS 关句柄
  自动释放**（无陈锁）。
- **诚实边界（不可声称）**：锁只协调**遵守本协议**的程序；旧版本服务、
  不认识本锁的程序、其他主机**不受控**；持锁**不构成**进程清场证明，
  **不构成**可安全解锁的依据。仅保证支持的 Windows 本地文件场景。
"""
from __future__ import annotations

import os
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

_LOCK_DIR_NAME = ".agent-t-gate-locks"
_GATE_LOCK_PREFIX = "agent-t-gate-lock-"
_LOCK_BYTES = 1
_GENERIC_READ = 0x80000000
_SHARE_READ_WRITE = 0x1 | 0x2  # 不含 FILE_SHARE_DELETE：持锁期间禁止删除/替换
_OPEN_EXISTING = 3


class GateLockBusy(RuntimeError):
    """有界超时内未获得锁——持锁者（遵守本协议的进程）仍占用。"""


class GateLockPlatformUnsupported(RuntimeError):
    """非 Windows 平台：跨进程闸锁未实现（真实 Linux 未验收）。"""


@dataclass(frozen=True)
class GateLockHandle:
    """持锁元数据；boundary 文案随对象交付，防调用方误读锁的能力。"""
    lock_path: str
    db_entity: str
    acquired_at: float
    boundaries: tuple[str, ...]


_BOUNDARIES = (
    "本锁只协调遵守本协议（app.services.gate_lock）的程序；旧版本服务、"
    "不认识本锁的程序、其他主机不受控",
    "持锁不构成进程清场证明：不验证旧进程/子进程是否退出",
    "持锁不构成可安全解锁的依据；解锁须经受控离线流程（尚未实现）",
    "锁目录从 Windows 用户令牌取得可信 profile（不读环境变量）；跨用户"
    "场景不在锁域内",
    "持锁期间目标库文件受删除/替换保护——仅对遵守本协议的进程有效",
)


def _windows_or_raise() -> None:
    # sys.platform（而非 os.name）：pyright 对 sys.platform 有静态收窄，
    # 之后的 WinDLL/msvcrt 用法在任何宿主上都能解析（CI 0 错基线）；
    # CPython 上 os.name=="nt" ⟺ sys.platform=="win32"，运行时语义不变
    if sys.platform != "win32":
        raise GateLockPlatformUnsupported(
            "当前平台尚不支持跨进程闸锁（Windows 专用；真实 Linux 未验收）")


def _ctypes_kernel() -> tuple[Any, Any, Any]:
    """延迟导入（codex R8：顶层 import msvcrt/ctypes 会在 Linux 破坏收集）。"""
    import ctypes
    from ctypes import wintypes

    kernel = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                   ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                   wintypes.HANDLE)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL

    class ByHandleFileInformation(ctypes.Structure):
        _fields_ = [("dwFileAttributes", wintypes.DWORD),
                    ("ftCreationTime", wintypes.FILETIME),
                    ("ftLastAccessTime", wintypes.FILETIME),
                    ("ftLastWriteTime", wintypes.FILETIME),
                    ("dwVolumeSerialNumber", wintypes.DWORD),
                    ("nFileSizeHigh", wintypes.DWORD),
                    ("nFileSizeLow", wintypes.DWORD),
                    ("nNumberOfLinks", wintypes.DWORD),
                    ("nFileIndexHigh", wintypes.DWORD),
                    ("nFileIndexLow", wintypes.DWORD)]

    def get_identity(handle: int) -> tuple[int, int, int]:
        info = ByHandleFileInformation()
        if not kernel.GetFileInformationByHandle(wintypes.HANDLE(handle), ctypes.byref(info)):
            raise RuntimeError("无法读取账户库文件实体标识")
        return (info.dwVolumeSerialNumber, info.nFileIndexHigh, info.nFileIndexLow)

    return kernel, get_identity, wintypes


def _invalid_handle(value: Any) -> bool:
    return value is None or value == -1 or value == 0xFFFFFFFFFFFFFFFF


def _open_db_handle(kernel: Any, wintypes: Any, path_str: str) -> int:
    """打开目标库：共享读/写但**不含 FILE_SHARE_DELETE**——句柄存续期间
    文件不可被删除或替换（锁域保持稳定的物理保证）。资源失败即关闭。"""
    handle = kernel.CreateFileW(path_str, _GENERIC_READ, _SHARE_READ_WRITE,
                                None, _OPEN_EXISTING, 0, None)
    if _invalid_handle(handle):
        raise RuntimeError("无法以删除/替换保护方式打开账户库文件")
    return handle


def _lock_dir() -> Path:
    """固定同用户锁目录：profile 路径从 **Windows 当前用户令牌**经系统 API
    取得（SHGetKnownFolderPath FOLDERID_Profile）——**不读 USERPROFILE 等
    环境变量**（codex R9：env 可被改）；API 失败/目录异常一律 fail-closed。"""
    import ctypes
    from ctypes import wintypes

    shell32 = getattr(ctypes, "WinDLL")("shell32", use_last_error=True)
    ole32 = getattr(ctypes, "WinDLL")("ole32", use_last_error=True)

    class GUID(ctypes.Structure):
        # 内存布局与 Windows GUID 一致（小端字段原样排列）：
        # Data1=DWORD, Data2/Data3=USHORT, Data4=8 字节
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.USHORT),
                    ("Data3", wintypes.USHORT), ("Data4", ctypes.c_ubyte * 8)]

    # FOLDERID_Profile = {5E6C858F-0E22-4760-9AFE-EA3317B67173}
    # （Microsoft Learn knownfolderid 官方值；R10 修正此前误写的 GUID）
    fid = GUID(0x5E6C858F, 0x0E22, 0x4760, (0x9A, 0xFE, 0xEA, 0x33, 0x17, 0xB6, 0x71, 0x73))
    path_ptr = wintypes.LPWSTR()
    hr = shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(path_ptr))
    if hr != 0 or not path_ptr.value:
        raise RuntimeError("无法从 Windows 用户令牌取得可信用户目录，闸锁 fail-closed")
    profile = Path(path_ptr.value)
    ole32.CoTaskMemFree(path_ptr)
    if not profile.is_dir():
        raise RuntimeError("可信用户目录不可用，闸锁 fail-closed")
    lock_dir = profile / _LOCK_DIR_NAME
    if lock_dir.is_symlink():
        raise RuntimeError("闸锁目录是符号链接，fail-closed 拒绝")
    if not lock_dir.is_dir():
        try:
            lock_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RuntimeError(f"闸锁目录创建失败，fail-closed：{exc}") from exc
    if not lock_dir.is_dir():
        raise RuntimeError("闸锁目录不可用，fail-closed 拒绝")
    return lock_dir


def _validate_db_path(path: Path) -> Path:
    if not path.is_absolute():
        # 先拒绝相对路径：resolve() 会补全盘符，吞掉「显式指定」的要求
        raise ValueError("账户数据库必须使用绝对路径（显式指定）")
    resolved = path.resolve()
    if not resolved.exists() or not resolved.is_file():
        raise ValueError(f"账户数据库不存在或不是文件：{resolved}")
    return resolved


def _validate_timeout(timeout_seconds: float) -> None:
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) \
            or not 0 < timeout_seconds <= 600:
        raise ValueError("锁超时参数无效")


@contextmanager
def acquire_gate_lock(db_path: Path, *, timeout_seconds: float = 10.0,
                      poll_interval: float = 0.05) -> Iterator[GateLockHandle]:
    """以目标库文件实体为域获取跨进程闸锁（codex R8：**进入时才获取**——
    调用方未进入/进入前异常不持锁、不泄漏句柄）；用法：

        with acquire_gate_lock(db_path, timeout_seconds=10) as lock:
            ...

    有界超时内未获得 → 抛 `GateLockBusy`。上下文退出/异常/进程终止均释放
    （进程终止由 OS 关闭句柄自动释放；目标库句柄存续期间不可删除/替换）。"""
    _windows_or_raise()
    resolved = _validate_db_path(Path(db_path))
    _validate_timeout(timeout_seconds)
    kernel, get_identity, wintypes = _ctypes_kernel()
    db_handle = _open_db_handle(kernel, wintypes, str(resolved))
    try:
        identity = get_identity(db_handle)
        lock_path = _lock_dir() / _lock_file_for_name(identity)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR)
        locked = False
        try:
            import msvcrt  # 延迟导入：非 Windows 平台不收集失败（codex R8）
            deadline = time.monotonic() + timeout_seconds
            while True:
                try:
                    getattr(msvcrt, "locking")(fd, getattr(msvcrt, "LK_NBLCK"), _LOCK_BYTES)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise GateLockBusy(
                            f"闸锁被其他遵守本协议的进程占用（实体 {identity[0]:08x}），"
                            f"等待 {timeout_seconds} 秒后超时") from None
                    time.sleep(poll_interval)
            # codex R8：加锁后**复核身份**——重开目标库比对实体，防止取锁
            # 期间文件被替换造成锁域漂移；复核失败 fail-closed
            verify_handle = _open_db_handle(kernel, wintypes, str(resolved))
            try:
                identity_now = get_identity(verify_handle)
            finally:
                kernel.CloseHandle(wintypes.HANDLE(verify_handle))
            if identity_now != identity:
                raise RuntimeError("目标库在获取闸锁期间被替换，闸锁拒绝持有（fail-closed）")
            handle = GateLockHandle(
                lock_path=str(lock_path),
                db_entity=f"volume={identity[0]:08x} index={identity[1]:08x}{identity[2]:08x}",
                acquired_at=time.time(), boundaries=_BOUNDARIES)
            yield handle
        finally:
            if locked:
                try:
                    getattr(msvcrt, "locking")(fd, getattr(msvcrt, "LK_UNLCK"), _LOCK_BYTES)
                finally:
                    os.close(fd)
            else:
                os.close(fd)
    finally:
        # 目标库删除/替换保护句柄随持锁期结束关闭（含异常路径）
        kernel.CloseHandle(wintypes.HANDLE(db_handle))


def _lock_file_for_name(identity: tuple[int, int, int]) -> str:
    return f"{_GATE_LOCK_PREFIX}{identity[0]:08x}-{identity[1]:08x}{identity[2]:08x}.lock"
