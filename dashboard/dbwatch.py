"""Native notifications for SQLite and its WAL; no periodic database reads."""
import ctypes
import os
from pathlib import Path
import select
import sqlite3
import struct
import sys
import time


class DatabaseChanges:
    def __init__(self, path):
        self.path = Path(path)
        self.directory = self.path.parent
        self.closed = False
        if sys.platform == "win32":
            from ctypes import wintypes as w
            self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            signatures = (
                ("FindFirstChangeNotificationW", [w.LPCWSTR, w.BOOL, w.DWORD], w.HANDLE),
                ("FindNextChangeNotification", [w.HANDLE], w.BOOL),
                ("FindCloseChangeNotification", [w.HANDLE], w.BOOL),
                ("WaitForSingleObject", [w.HANDLE, w.DWORD], w.DWORD),
            )
            for name, args, result in signatures:
                function = getattr(self.kernel, name)
                function.argtypes, function.restype = args, result
            self.fd = self.kernel.FindFirstChangeNotificationW(str(self.directory), False, 0x19)
            if not self.fd or self.fd == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
        elif sys.platform.startswith("linux"):
            self.libc = ctypes.CDLL(None, use_errno=True)
            self.libc.inotify_init1.argtypes = [ctypes.c_int]
            self.libc.inotify_init1.restype = ctypes.c_int
            self.libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
            self.libc.inotify_add_watch.restype = ctypes.c_int
            self.fd = self.libc.inotify_init1(os.O_CLOEXEC)
            if self.fd < 0:
                raise OSError(ctypes.get_errno(), "inotify_init1 failed")
            if self.libc.inotify_add_watch(self.fd, os.fsencode(self.directory), 0x03CA) < 0:
                os.close(self.fd)
                raise OSError(ctypes.get_errno(), "inotify_add_watch failed")
            try:
                self.notifications = select.epoll()
                self.notifications.register(self.fd, select.EPOLLIN)
                self.reader = None
                self._settle_at = None
                self._open_reader()
            except BaseException:
                if hasattr(self, "notifications"):
                    self.notifications.close()
                os.close(self.fd)
                raise
        elif sys.platform == "darwin":
            self.fd = os.open(self.directory, os.O_RDONLY)
            self.queue = select.kqueue()
            event = select.kevent(self.fd, filter=select.KQ_FILTER_VNODE,
                                  flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                                  fflags=select.KQ_NOTE_WRITE | select.KQ_NOTE_RENAME | select.KQ_NOTE_DELETE)
            self.queue.control([event], 0)
            self.mac_files = {}
            self._refresh_mac_files()
        else:
            raise RuntimeError("Native database notifications are unavailable on this platform")

    def wait(self, timeout=None):
        if self.closed:
            raise RuntimeError("Database watch is closed")
        if sys.platform == "win32":
            milliseconds = 0xFFFFFFFF if timeout is None else max(0, int(timeout * 1000))
            result = self.kernel.WaitForSingleObject(self.fd, milliseconds)
            if result == 258:
                return False
            if result != 0 or not self.kernel.FindNextChangeNotification(self.fd):
                raise ctypes.WinError(ctypes.get_last_error())
            return True
        if sys.platform == "darwin":
            events = self.queue.control(None, 16, timeout)
            if any(event.ident == self.fd and event.fflags &
                   (select.KQ_NOTE_RENAME | select.KQ_NOTE_DELETE) for event in events):
                raise RuntimeError("Database directory was removed")
            if events:
                self._refresh_mac_files()
            return bool(events)
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            until = deadline
            if self._settle_at is not None and (until is None or self._settle_at < until):
                until = self._settle_at
            ready = self.notifications.poll(-1 if until is None else max(0, until - time.monotonic()))
            if ready and self._linux_changed():
                return True
            if self._settle_at is not None and time.monotonic() >= self._settle_at:
                self._settle_at = None
                if self.reader is not None and self._version_changed():
                    return True
            if deadline is not None and time.monotonic() >= deadline:
                return False

    def _open_reader(self):
        # A read/write SQLite connection generates IN_CLOSE_WRITE even for
        # SELECT. The last close also removes the WAL and shared memory.
        # Keep a read-only handle (no transaction) and compare data_version
        # on that same connection only when the kernel signals activity.
        self._settle_at = None
        if self.reader is not None:
            self.reader.close()
            self.reader = None
        try:
            self.reader = sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro",
                                          uri=True, isolation_level=None, timeout=0.25,
                                          check_same_thread=False)
            self.version = self.reader.execute("PRAGMA data_version").fetchone()[0]
        except sqlite3.Error:
            # The database may not yet exist or may be getting replaced.
            if self.reader is not None:
                self.reader.close()
                self.reader = None

    def _linux_changed(self):
        events = os.read(self.fd, 65536)
        offset, changed, replaced, users = 0, False, False, False
        base = self.path.name
        while offset < len(events):
            _, mask, _, length = struct.unpack_from("iIII", events, offset)
            name = os.fsdecode(events[offset + 16:offset + 16 + length].split(b"\0", 1)[0])
            offset += 16 + length
            if mask & 0x8000:
                raise RuntimeError("Database watch was removed")
            # Queue overflow or a move/create/delete invalidates the handle.
            replaced |= bool(mask & 0x4000 or (name == base and mask & 0x03C0))
            users |= name == "users.json"
            if name in {base, base + "-wal", base + "-journal"}:
                changed = True
                # IN_MODIFY may precede publication of SQLite's commit.
                # A writer can keep its handle open, so a close is not
                # guaranteed. Recheck once after a real write, never on a
                # SELECT's close or an idle timeout.
                if mask & 0x0002:
                    self._settle_at = time.monotonic() + 0.05
        if replaced or (changed and self.reader is None):
            self._open_reader()
            return True
        if not changed:
            return users
        return self._version_changed() or users

    def _version_changed(self):
        try:
            version = self.reader.execute("PRAGMA data_version").fetchone()[0]
        except sqlite3.Error:
            return True  # Never hide a possible change on a failed check.
        previous, self.version = self.version, version
        return previous != version

    def _refresh_mac_files(self):
        # kqueue on a directory sees replacements, but an existing WAL's
        # append needs a vnode watch on that file itself.
        for name in (self.path.name, self.path.name + "-wal", self.path.name + "-journal", "users.json"):
            path = self.directory / name
            try:
                stat = path.stat()
                identity = (stat.st_dev, stat.st_ino)
            except FileNotFoundError:
                identity = None
            previous = self.mac_files.get(name)
            if previous and previous[1] != identity:
                os.close(previous[0])
                self.mac_files.pop(name)
            if identity is not None and name not in self.mac_files:
                try:
                    fd = os.open(path, os.O_RDONLY)
                except FileNotFoundError:
                    continue
                event = select.kevent(fd, filter=select.KQ_FILTER_VNODE,
                                      flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                                      fflags=select.KQ_NOTE_WRITE | select.KQ_NOTE_RENAME | select.KQ_NOTE_DELETE)
                self.queue.control([event], 0)
                self.mac_files[name] = (fd, identity)

    def close(self):
        if self.closed:
            return
        self.closed = True
        if sys.platform == "win32":
            self.kernel.FindCloseChangeNotification(self.fd)
        else:
            if hasattr(self, "notifications"):
                self.notifications.close()
                if self.reader is not None:
                    self.reader.close()
            if hasattr(self, "queue"):
                self.queue.close()
                for fd, _ in self.mac_files.values():
                    os.close(fd)
            os.close(self.fd)
