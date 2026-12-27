"""Linux guard for a single explicit ABSENT-V1 observation."""
import ctypes
import os
import stat
import struct

from .rfid.authorization import load_rfid_authorization

# linux/inotify.h. Watch namespace changes, metadata and writes. Never
# subscribe to reads (including the classic loader's own accesses).
_CHILD = 0x002 | 0x004 | 0x008 | 0x040 | 0x080 | 0x100 | 0x200
_SELF = 0x400 | 0x800  # DELETE_SELF, MOVE_SELF
_EVENT = struct.Struct("iIII")


class AbsenceGuard:
    def __init__(self, policy):
        self.policy = policy
        self.parent = policy.parent
        self.name = os.fsencode(policy.name)
        libc = ctypes.CDLL(None, use_errno=True)
        self.fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify unavailable")
        try:
            # Pin the exact directory. Never follow a substituted leaf symlink.
            self.directory = os.open(self.parent, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            pin = os.fsencode(f"/proc/self/fd/{self.directory}")
            self.watch = libc.inotify_add_watch(self.fd, pin, _CHILD | _SELF)
            if self.watch < 0:
                raise OSError(ctypes.get_errno(), "policy watch unavailable")
            self.check()
        except Exception:
            self.close()
            raise

    def close(self):
        os.close(self.fd)
        if hasattr(self, "directory"):
            os.close(self.directory)

    def events(self):
        # Bound work even under unrelated filesystem churn. Fail closed
        # on backlog, overflow, unmount, watch loss or directory metadata drift.
        for _ in range(4):
            try:
                data = os.read(self.fd, 16384)
            except BlockingIOError:
                return
            offset = 0
            while offset < len(data):
                wd, _mask, _, length = _EVENT.unpack_from(data, offset)
                offset += _EVENT.size
                name = data[offset:offset + length].rstrip(b"\0")
                if wd != self.watch or not name or name == self.name:
                    raise ValueError
                offset += length
        raise ValueError

    def check(self):
        info = os.fstat(self.directory)
        if (not os.path.samestat(info, self.parent.lstat())
                or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o022):
            raise ValueError
        try:
            os.stat(self.name, dir_fd=self.directory, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise ValueError
        policy = load_rfid_authorization(self.parent)
        if not policy.valid or not policy.allow_all:
            raise ValueError
        self.events()
