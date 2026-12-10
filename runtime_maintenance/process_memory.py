"""Optional Windows working-set bound for an owned, file-backed model process."""
import ctypes as c
from ctypes import wintypes as w
import os


def limit_working_set(pid, maximum_bytes):
    if os.name != 'nt':
        raise OSError('Working-set limits require Windows')
    if type(pid) is not int or pid <= 0 or type(maximum_bytes) is not int or maximum_bytes <= 0:
        raise ValueError('Provide a positive process ID and byte limit')
    dll=c.WinDLL('kernel32',use_last_error=True)
    dll.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD]
    dll.OpenProcess.restype=w.HANDLE
    dll.GetProcessWorkingSetSizeEx.argtypes=[w.HANDLE,c.POINTER(c.c_size_t),c.POINTER(c.c_size_t),c.POINTER(w.DWORD)]
    dll.SetProcessWorkingSetSizeEx.argtypes=[w.HANDLE,c.c_size_t,c.c_size_t,w.DWORD]
    dll.CloseHandle.argtypes=[w.HANDLE]
    handle=dll.OpenProcess(0x500,False,pid)  # SET_QUOTA | QUERY_INFORMATION
    if not handle:
        raise c.WinError(c.get_last_error())
    try:
        minimum,maximum,flags=c.c_size_t(),c.c_size_t(),w.DWORD()
        if not dll.GetProcessWorkingSetSizeEx(handle,c.byref(minimum),c.byref(maximum),c.byref(flags)):
            raise c.WinError(c.get_last_error())
        if not dll.SetProcessWorkingSetSizeEx(handle,minimum.value,maximum_bytes,0x6):
            raise c.WinError(c.get_last_error())
        if not dll.GetProcessWorkingSetSizeEx(handle,c.byref(minimum),c.byref(maximum),c.byref(flags)):
            raise c.WinError(c.get_last_error())
        if not flags.value & 4 or maximum.value>maximum_bytes:
            raise RuntimeError('Model working-set limit did not apply')
        return {'pid':pid,'maximum_bytes':maximum.value,'flags':flags.value}
    finally:
        dll.CloseHandle(handle)
