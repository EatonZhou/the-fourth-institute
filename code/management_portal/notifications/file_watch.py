from __future__ import annotations

import ctypes
import os
import select
import struct
import threading
import time
from pathlib import Path
from typing import Callable, Iterable
from management_common.clock import utc_now_iso
from management_common.scan_cancellation import ScanCancelled, cancellable_scan


class RecursiveFileChangeWatcher:
    """Small Linux inotify adapter shared by local projection producers."""

    _EVENT = struct.Struct("iIII")
    _IN_CLOSE_WRITE = 0x00000008
    _IN_MOVED_FROM = 0x00000040
    _IN_MOVED_TO = 0x00000080
    _IN_CREATE = 0x00000100
    _IN_DELETE = 0x00000200
    _IN_DELETE_SELF = 0x00000400
    _IN_MOVE_SELF = 0x00000800
    _IN_Q_OVERFLOW = 0x00004000
    _IN_IGNORED = 0x00008000
    _IN_ISDIR = 0x40000000
    _WATCH_MASK = (
        _IN_CLOSE_WRITE
        | _IN_MOVED_FROM
        | _IN_MOVED_TO
        | _IN_CREATE
        | _IN_DELETE
        | _IN_DELETE_SELF
        | _IN_MOVE_SELF
    )

    def __init__(
        self,
        directories: Iterable[Path] | Callable[[], Iterable[Path]],
        on_change: Callable[[str], None],
        on_overflow: Callable[[], None],
        *,
        thread_name: str = "portal-filesystem-projection",
        recursive: bool = True,
        track_new_directories: bool | None = None,
        watch_limit: int | None = None,
    ) -> None:
        self._discover_directories = directories if callable(directories) else None
        self._configured_directories = {
            Path(path).expanduser().resolve(strict=False)
            for path in (() if callable(directories) else directories)
            if Path(path).expanduser().is_dir()
        }
        self.on_change = on_change
        self.on_overflow = on_overflow
        self.recursive = bool(recursive)
        self.track_new_directories = (
            self.recursive
            if track_new_directories is None
            else bool(track_new_directories)
        )
        self.watch_limit = watch_limit
        self._at_capacity = False
        self._lock = threading.RLock()
        self._stopped = threading.Event()
        self._fd = -1
        self._paths_by_watch: dict[int, Path] = {}
        self._watch_by_path: dict[Path, int] = {}
        self._add_watch: object | None = None
        self._ready = False
        self._discovery_seconds = None
        self._last_event_at = ""
        self._last_error = ""
        self._thread = threading.Thread(
            target=self._run,
            name=str(thread_name or "portal-filesystem-projection"),
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()
        # The reader owns the descriptor until its final read. Closing it
        # here could let another thread reuse the number while poll returns.
        if self._thread.ident is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=6)

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "enabled": True,
                "recursive": self.recursive,
                "track_new_directories": self.track_new_directories,
                "ready": self._ready,
                "initial_directory_discovery_seconds": self._discovery_seconds,
                "watch_count": len(self._paths_by_watch),
                "watch_limit": self.watch_limit,
                "at_capacity": self._at_capacity,
                "last_event_at": self._last_event_at,
                "last_error": self._last_error,
            }

    def _set_error(self, error: object) -> None:
        with self._lock:
            self._last_error = str(error or "").strip()[:1000]

    def add_directories(
        self,
        directories: Iterable[Path],
        *,
        recursive: bool = False,
    ) -> None:
        resolved = {
            Path(path).expanduser().resolve(strict=False)
            for path in directories
            if Path(path).expanduser().is_dir()
        }
        with self._lock:
            self._configured_directories.update(resolved)
            add_watch = self._add_watch
            active = self._fd >= 0
        if not active or add_watch is None:
            return
        for path in sorted(resolved, key=str):
            try:
                if recursive:
                    self._add_tree(path, add_watch)
                else:
                    self._add_directory(path, add_watch)
            except OSError as exc:
                self._set_error(exc)

    def _add_directory(self, path: Path, add_watch: object) -> None:
        resolved = path.expanduser().resolve(strict=False)
        if not resolved.is_dir():
            return
        with self._lock:
            if self._stopped.is_set() or resolved in self._watch_by_path:
                return
            if self.watch_limit is not None and len(self._paths_by_watch) >= self.watch_limit:
                self._at_capacity = True
                return
            watch = int(add_watch(self._fd, os.fsencode(resolved), self._WATCH_MASK))
            if watch < 0:
                error_number = ctypes.get_errno()
                raise OSError(error_number, os.strerror(error_number), str(resolved))
            previous = self._paths_by_watch.get(watch)
            if previous is not None:
                self._watch_by_path.pop(previous, None)
            self._paths_by_watch[watch] = resolved
            self._watch_by_path[resolved] = watch

    def _add_tree(self, root: Path, add_watch: object) -> None:
        self._add_directory(root, add_watch)
        try:
            descendants = root.rglob("*")
            for path in descendants:
                if self._stopped.is_set():
                    return
                if (
                    path.is_dir()
                    and not path.name.startswith(".")
                    and "__pycache__" not in path.parts
                ):
                    self._add_directory(path, add_watch)
        except OSError as exc:
            self._set_error(exc)

    def _installation_priority(self, path: Path):
        return str(path)

    def _run(self) -> None:
        try:
            if self._discover_directories is not None:
                with cancellable_scan(self._stopped):
                    started = time.monotonic()
                    try:
                        self.add_directories(self._discover_directories())
                    finally:
                        with self._lock:
                            self._discovery_seconds = time.monotonic() - started
            libc = ctypes.CDLL(None, use_errno=True)
            init = libc.inotify_init1
            init.argtypes = [ctypes.c_int]
            init.restype = ctypes.c_int
            add_watch = libc.inotify_add_watch
            add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
            add_watch.restype = ctypes.c_int
            fd = int(init(os.O_NONBLOCK | os.O_CLOEXEC))
            if fd < 0:
                error_number = ctypes.get_errno()
                raise OSError(error_number, os.strerror(error_number))
            with self._lock:
                self._fd = fd
                self._add_watch = add_watch
                directories = tuple(
                    sorted(self._configured_directories, key=self._installation_priority)
                )
            for directory in directories:
                if self._stopped.is_set():
                    return
                try:
                    if self.recursive:
                        self._add_tree(directory, add_watch)
                    else:
                        self._add_directory(directory, add_watch)
                except OSError as exc:
                    self._set_error(exc)
            # Linux inotify descriptors can be above select's FD_SETSIZE.
            poll = select.poll()
            poll.register(fd, select.POLLIN)
            with self._lock:
                self._ready = True
            needs_refresh = False
            while not self._stopped.is_set():
                if needs_refresh:
                    # Recover a failed callback just like a lost event. The
                    # Watchboard consumer may temporarily lack its database.
                    try:
                        self.on_overflow()
                    except Exception as exc:
                        self._set_error(exc)
                        self._stopped.wait(1)
                        continue
                    needs_refresh = False
                    if self._stopped.is_set():
                        break
                readable = poll.poll(500)
                if self._stopped.is_set():
                    break
                if not readable:
                    continue
                if not readable[0][1] & select.POLLIN:
                    raise OSError("inotify descriptor closed")
                try:
                    payload = os.read(fd, 256 * 1024)
                except BlockingIOError:
                    continue
                offset = 0
                while offset + self._EVENT.size <= len(payload) and not self._stopped.is_set():
                    watch, mask, _cookie, name_length = self._EVENT.unpack_from(
                        payload,
                        offset,
                    )
                    offset += self._EVENT.size
                    raw_name = payload[offset : offset + name_length]
                    offset += name_length
                    if mask & self._IN_Q_OVERFLOW:
                        needs_refresh = True
                        continue
                    with self._lock:
                        directory = self._paths_by_watch.get(watch)
                    if directory is None:
                        continue
                    name = (
                        os.fsdecode(raw_name.split(b"\0", 1)[0])
                        if raw_name
                        else ""
                    )
                    # The event belongs to this directory entry even when
                    # the entry is a broken link or a symlink cycle.
                    path = directory / name if name else directory
                    if mask & self._IN_IGNORED:
                        with self._lock:
                            removed = self._paths_by_watch.pop(watch, None)
                            if removed is not None and self._watch_by_path.get(removed) == watch:
                                self._watch_by_path.pop(removed, None)
                        continue
                    try:
                        if (self.track_new_directories and mask & self._IN_ISDIR
                                and mask & (self._IN_CREATE | self._IN_MOVED_TO)):
                            self._add_tree(path, add_watch)
                        with self._lock:
                            self._last_event_at = utc_now_iso()
                        self.on_change(str(path))
                    except Exception as exc:
                        self._set_error(exc)
                        needs_refresh = True
        except ScanCancelled:
            return
        except Exception as exc:
            if not self._stopped.is_set():
                self._set_error(exc)
        finally:
            with self._lock:
                self._ready = False
                self._add_watch = None
                fd = self._fd
                self._fd = -1
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
