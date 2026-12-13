"""Windows process listing and ending, for :mod:`copperlint.daemon.mcp_processes`. Standard library only."""

from __future__ import annotations

import sys

if sys.platform == "win32":
    import ctypes
    import os
    from ctypes import wintypes

    from copperlint.daemon.mcp_processes import Proc, select_mcp

    _TH32CS_SNAPPROCESS = 0x2
    _TERMINATE = 0x0001
    _QUERY_LIMITED = 0x1000
    _SYNCHRONIZE = 0x00100000
    _COMMAND_LINE_CLASS = 60  # ProcessCommandLineInformation (Windows 8.1 and later)

    class _Entry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    class _UnicodeString(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.USHORT),
            ("MaximumLength", wintypes.USHORT),
            ("Buffer", ctypes.c_void_p),
        ]

    _kernel32 = ctypes.WinDLL("kernel32")
    _ntdll = ctypes.WinDLL("ntdll")
    _shell32 = ctypes.WinDLL("shell32")
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    _kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_Entry))
    _kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_Entry))
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    _kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4)
    _kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
    _ntdll.NtQueryInformationProcess.restype = wintypes.LONG
    _ntdll.NtQueryInformationProcess.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
    )
    _shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    _shell32.CommandLineToArgvW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int))

    def _table() -> dict[int, tuple[int, str]]:
        """``pid -> (parent pid, file name)`` of every process."""
        snapshot = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if snapshot == wintypes.HANDLE(-1).value:
            raise OSError("cannot list the running processes")
        out: dict[int, tuple[int, str]] = {}
        try:
            entry = _Entry()
            entry.dwSize = ctypes.sizeof(_Entry)
            more = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                out[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
                more = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            _kernel32.CloseHandle(snapshot)
        return out

    def _image(handle: int) -> str | None:
        buffer = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buffer))
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return os.path.realpath(buffer.value)

    def _argv(handle: int) -> tuple[str, ...]:
        needed = wintypes.ULONG(0)
        _ntdll.NtQueryInformationProcess(handle, _COMMAND_LINE_CLASS, None, 0, ctypes.byref(needed))
        if not needed.value:
            return ()
        buffer = ctypes.create_string_buffer(needed.value)
        if _ntdll.NtQueryInformationProcess(
            handle, _COMMAND_LINE_CLASS, buffer, needed.value, ctypes.byref(needed)
        ):
            return ()
        text = _UnicodeString.from_buffer(buffer)
        if not text.Buffer or not text.Length:
            return ()
        line = ctypes.wstring_at(text.Buffer, text.Length // 2)
        count = ctypes.c_int(0)
        parts = _shell32.CommandLineToArgvW(line, ctypes.byref(count))
        if not parts:
            return ()
        try:
            return tuple(str(parts[i]) for i in range(count.value))
        finally:
            _kernel32.LocalFree(parts)

    def _started(pid: int) -> int | None:
        handle = _kernel32.OpenProcess(_QUERY_LIMITED, False, pid)
        if not handle:
            return None
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            if not _kernel32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                return None
            return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        finally:
            _kernel32.CloseHandle(handle)

    def _parent_name(pid: int, table: dict[int, tuple[int, str]]) -> str | None:
        parent = table[pid][0]
        if parent not in table:
            return None
        born, child = _started(parent), _started(pid)
        # a parent that is younger than its child is another process that got the same pid
        if born is None or child is None or born > child:
            return None
        return table[parent][1]

    def _inspect(handle: int, pid: int, parent: str | None) -> Proc | None:
        exe = _image(handle)
        return None if exe is None else Proc(pid, exe, _argv(handle), parent)

    def running(program: str) -> list[Proc]:
        """The processes of this user whose file name is that of ``program``, with their full paths."""
        name = os.path.basename(program).lower()
        table = _table()
        out: list[Proc] = []
        for pid, (_, file_name) in table.items():
            if file_name.lower() != name:  # only to open fewer processes; the full path decides
                continue
            handle = _kernel32.OpenProcess(_QUERY_LIMITED, False, pid)
            if not handle:
                continue
            try:
                proc = _inspect(handle, pid, _parent_name(pid, table))
            finally:
                _kernel32.CloseHandle(handle)
            if proc is not None:
                out.append(proc)
        return out

    def terminate(pid: int, program: str) -> None:
        """End ``pid`` if it still is an MCP connection of ``program``: checked on the handle that ends it."""
        handle = _kernel32.OpenProcess(_TERMINATE | _QUERY_LIMITED | _SYNCHRONIZE, False, pid)
        if not handle:
            return
        try:
            proc = _inspect(handle, pid, None)
            if proc is not None and select_mcp([proc], program, os.getpid()):
                if _kernel32.TerminateProcess(handle, 0):
                    _kernel32.WaitForSingleObject(handle, 5000)
        finally:
            _kernel32.CloseHandle(handle)
