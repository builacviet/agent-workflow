"""Test-only Linux seccomp restriction inherited by fixture descendants.

Deny socket creation (including DNS/INET/UNIX); local Git uses pipes/files.
Production images and their entrypoints never load this module.
"""

import ctypes
import errno
import platform


def deny_network() -> None:
    # Explicit native ABIs only; never guess syscall numbers on another platform.
    abi = {
        "x86_64": (0xC000003E, 41, 53),
        "aarch64": (0xC00000B7, 198, 199),
    }.get(platform.machine())
    if platform.system() != "Linux" or abi is None:
        raise RuntimeError("fixture network restriction requires Linux x86_64/aarch64")
    arch, socket_call, socketpair_call = abi

    class Filter(ctypes.Structure):
        _fields_ = [
            ("code", ctypes.c_ushort),
            ("jt", ctypes.c_ubyte),
            ("jf", ctypes.c_ubyte),
            ("k", ctypes.c_uint),
        ]

    class Program(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ushort), ("filters", ctypes.POINTER(Filter))]

    # seccomp_data: nr at offset 0, arch at offset 4. Kill unknown ABIs,
    # including x32 syscall numbers; return EPERM for socket/socketpair.
    instructions = [
        (0x20, 0, 0, 4),
        (0x15, 1, 0, arch),
        (0x06, 0, 0, 0x80000000),
        (0x20, 0, 0, 0),
        (0x35, 0, 1, 0x40000000),
        (0x06, 0, 0, 0x80000000),
        (0x15, 2, 0, socket_call),
        (0x15, 1, 0, socketpair_call),
        (0x06, 0, 0, 0x7FFF0000),
        (0x06, 0, 0, 0x00050000 | errno.EPERM),
    ]
    filters = (Filter * len(instructions))(*(Filter(*row) for row in instructions))
    program = Program(len(instructions), filters)
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.restype = ctypes.c_int
    if (
        libc.prctl(38, 1, 0, 0, 0) != 0
        or libc.prctl(22, 2, ctypes.byref(program), 0, 0) != 0
    ):
        raise RuntimeError("fixture network restriction could not be installed")
