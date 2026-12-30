"""Small, handle-bound primitives for local transfer data and private evidence."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
from threading import local


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _regular(st, *, directory=False, data=False):
    _check(not (getattr(st, "st_file_attributes", 0) & 0x400) and
           (stat.S_ISDIR(st.st_mode) if directory else
            stat.S_ISREG(st.st_mode) and (data or st.st_nlink == 1)),
           "indirect, linked or special path")
    return st


def ordinary(path, *, directory=False, data=False):
    return _regular(path.lstat(), directory=directory, data=data)


def _same(before, after):
    _check(before.st_ino and os.path.samestat(before, after),
           "file identity changed during access")


if os.name == "nt":
    import ctypes as c
    from ctypes import wintypes as w
    from functools import lru_cache
    import msvcrt

    _adv = c.WinDLL("advapi32", use_last_error=True)
    _kernel = c.WinDLL("kernel32", use_last_error=True)
    _kernel.CreateFileW.restype = w.HANDLE
    _INVALID = w.HANDLE(-1).value
    _READ_CONTROL = 0x20000
    _WRITE_DAC = 0x40000
    _OPEN_REPARSE_POINT = 0x200000
    _BACKUP_SEMANTICS = 0x2000000
    _ADMIN = "S-1-5-32-544"
    _SYSTEM = "S-1-5-18"
    _OWNER_RIGHTS = "S-1-3-4"

    class _SecurityAttributes(c.Structure):
        _fields_ = [("length", w.DWORD), ("descriptor", c.c_void_p), ("inherit", w.BOOL)]

    def _ok(status):
        if not status:
            raise c.WinError(c.get_last_error())

    def _sid(pointer):
        text = w.LPWSTR()
        _ok(_adv.ConvertSidToStringSidW(pointer, c.byref(text)))
        try:
            return text.value
        finally:
            _kernel.LocalFree(text)

    @lru_cache(maxsize=1)
    def _principal():
        token = w.HANDLE()
        _ok(_adv.OpenProcessToken(w.HANDLE(-1), 8, c.byref(token)))
        try:
            def info(kind):
                buf = c.create_string_buffer(4 if kind == 20 else 1024)
                size = w.DWORD()
                _ok(_adv.GetTokenInformation(token, kind, buf, len(buf), c.byref(size)))
                return buf
            user, owner, elevated = info(1), info(4), info(20)
            sid = _sid(c.c_void_p.from_buffer(user))
            default = c.c_void_p.from_buffer(owner)
            member = w.BOOL()
            if _sid(default) == _ADMIN and w.DWORD.from_buffer(elevated).value:
                _ok(_adv.CheckTokenMembership(None, default, c.byref(member)))
            return sid, bool(member.value)
        finally:
            _kernel.CloseHandle(token)

    @contextmanager
    def _descriptor(directory):
        user, _ = _principal()
        flags = "OICI" if directory else ""
        desc = c.c_void_p()
        _ok(_adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            f"O:{user}D:P(A;{flags};FA;;;{user})", 1, c.byref(desc), None))
        try:
            yield desc
        finally:
            _kernel.LocalFree(desc)

    def _handle(path, access, *, directory=False, create=False):
        def acquire(attributes):
            # Prevent renaming while the object is inspected or in use.
            handle = _kernel.CreateFileW(str(path), w.DWORD(access), 3, attributes,
                                         1 if create else 3,
                                         _OPEN_REPARSE_POINT | (_BACKUP_SEMANTICS if directory else 0), None)
            if handle == _INVALID:
                raise c.WinError(c.get_last_error())
            handle = w.HANDLE(handle)
            try:
                # FileAttributeTagInfo covers directory junctions as well as symlinks.
                result = (w.DWORD * 2)()
                _ok(_kernel.GetFileInformationByHandleEx(handle, 9, result, c.sizeof(result)))
                _check(not result[0] & 0x400 and bool(result[0] & 0x10) == directory,
                       "unexpected Windows reparse point or object type")
                return handle
            except BaseException:
                _kernel.CloseHandle(handle)
                raise
        if not create:
            return acquire(None)
        with _descriptor(False) as desc:
            attrs = _SecurityAttributes(c.sizeof(_SecurityAttributes), desc, False)
            return acquire(c.byref(attrs))

    def _acl(handle, *, private, ownership_only=False, project_warnings=None):
        # Only trust the current token's default administrator owner when
        # elevated. Even then, inspect every effective grant on this object.
        owner, acl, desc = (c.c_void_p() for _ in range(3))
        status = _adv.GetSecurityInfo(handle, 1, 5, c.byref(owner), None,
                                      c.byref(acl), None, c.byref(desc))
        if status:
            raise c.WinError(status)
        try:
            user, admin_owner = _principal()
            sid = _sid(owner)
            if sid != user and not (admin_owner and sid == _ADMIN):
                return False
            if ownership_only:
                return True
            if not acl or not _adv.IsValidAcl(acl):
                return False
            # Generic write/all, delete, WRITE_DAC/OWNER, data/attribute
            # writes, append, and directory DELETE_CHILD.
            forbidden = 0x500D0156
            if private:
                forbidden |= 0xA00000A9  # generic and specific reads/execute
            count = c.c_ushort.from_address(acl.value + 4).value
            for index in range(count):
                ptr = c.c_void_p()
                _ok(_adv.GetAce(acl, index, c.byref(ptr)))
                kind, flags = (c.c_ubyte * 2).from_address(ptr.value)
                # Inherit-only grants still reach new children in a private
                # directory. A normal read-only source has no such requirement.
                if (flags & 8 and not private) or kind in (1, 6, 10, 12):
                    continue
                if kind != 0:  # no guessing about object-specific or conditional grants
                    return False
                mask = w.DWORD.from_address(ptr.value + 4).value
                if mask & forbidden:
                    who = _sid(c.c_void_p(ptr.value + 8))
                    if flags & 8 and who == "S-1-3-0":  # CREATOR OWNER
                        continue
                    # A project may inherit Modify from a Windows volume root.
                    # Never allow explicit, broader or private-object grants.
                    if (project_warnings is not None and not private and flags & 0x10
                            and who == "S-1-5-11" and mask in (0x1301bf, 0x301bf)):
                        note = "Inherited Modify for Authenticated Users (S-1-5-11). Stop other writers before copying."
                        if note not in project_warnings:
                            project_warnings.append(note)
                        continue
                    if who not in (user, _ADMIN, _SYSTEM, _OWNER_RIGHTS):
                        return False
            return True
        finally:
            _kernel.LocalFree(desc)

    def _windows_owner(path, initial, *, private=False, fresh=False, project_warnings=None):
        directory = stat.S_ISDIR(initial.st_mode)
        access = _READ_CONTROL | 0x80 | (_WRITE_DAC if fresh else 0)
        if private and directory:
            # Exercise effective FILE_ADD_FILE and FILE_ADD_SUBDIRECTORY.
            access |= 6
        try:
            handle = _handle(path, access, directory=directory)
        except PermissionError:
            return False
        try:
            # FileIdInfo binds even a directory handle to the checked object.
            # Older Python builds expose the low 32 bits of the volume ID.
            identity = (c.c_ulonglong * 3)()
            _ok(_kernel.GetFileInformationByHandleEx(handle, 18, identity, c.sizeof(identity)))
            volume, low, high = identity
            _check(initial.st_ino == (high << 64 | low) and
                   initial.st_dev in (volume, volume & 0xffffffff),
                   "Windows object identity changed during access")
            _same(initial, path.lstat())
            if fresh:
                _check(directory and _acl(handle, private=False, ownership_only=True)
                       and not any(path.iterdir()), "fresh empty directory owned by the current user required")
                # Only a caller-created directory may receive a new DACL.
                with _descriptor(True) as descriptor:
                    _ok(_adv.SetKernelObjectSecurity(handle, w.DWORD(0x80000004), descriptor))
            return _acl(handle, private=private, project_warnings=project_warnings if directory else None)
        finally:
            _kernel.CloseHandle(handle)

    def _open_fd(path, flags, *, create=False):
        read = not (flags & os.O_WRONLY)
        access = _READ_CONTROL | 0x80 | (0x80000000 if read else 0)
        if flags & (os.O_WRONLY | os.O_RDWR):
            access |= 0x40000000
        handle = _handle(path, access, create=create)
        try:
            return msvcrt.open_osfhandle(handle.value,
                os.O_BINARY | (flags & (os.O_WRONLY | os.O_RDWR | os.O_APPEND)))
        except BaseException:
            _kernel.CloseHandle(handle)
            raise
else:
    def _open_fd(path, flags, *, create=False):
        # O_NONBLOCK avoids hanging if a FIFO was swapped in after lstat.
        return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)


def owned(path, *, project_warnings=None):
    initial = path.lstat()
    if os.name == "nt":
        return _windows_owner(path, initial, project_warnings=project_warnings)
    return initial.st_uid == os.geteuid()


def private_directory(path, *, fresh=False):
    initial = ordinary(path, directory=True)
    if os.name == "nt":
        _check(_windows_owner(path, initial, private=True, fresh=fresh),
               "use a writable private local directory: check ownership and remove other users' ACL grants")
    else:
        _check(initial.st_uid == os.geteuid() and stat.S_IMODE(initial.st_mode) == 0o700,
               "journal must be owned by the current user with mode 0700")
    return initial


def _validate(path, fd, initial, *, private=False, data=False, journal=False):
    actual = _regular(os.fstat(fd), data=data and not private)
    _same(initial, actual)
    _same(actual, ordinary(path, data=data and not private))
    if private:
        if os.name == "nt":
            allowed = _acl(w.HANDLE(msvcrt.get_osfhandle(fd)), private=True)
        else:
            allowed = actual.st_uid == os.geteuid() and not actual.st_mode & 0o077
            # RC5 created some receipts with the caller's umask. A 0644
            # receipt under an owned 0700 directory is still private. This
            # exception is never used for keys or configuration copies.
            if (not allowed and journal and actual.st_uid == os.geteuid()
                    and stat.S_IMODE(actual.st_mode) in (0o640, 0o644)):
                private_directory(path.parent)
                allowed = True
        _check(allowed, "private file required: check the owner and restrict access to the current user (0600 or private ACL)")
    return actual


def private_opener(path, flags):
    _check(flags & os.O_EXCL and flags & os.O_CREAT, "exclusive private creation required")
    fd = _open_fd(path, flags, create=True)
    try:
        _validate(Path(path), fd, os.fstat(fd), private=True)
        return fd
    except BaseException:
        os.close(fd)
        raise


def reader(path, initial, *, private=False, data=False, journal=False):
    """Check the opened object before any payload is read. Keep stream.name."""
    _regular(initial, data=data and not private)
    stream = open(path, "rb", opener=_open_fd)
    try:
        _validate(path, stream.fileno(), initial, private=private, data=data, journal=journal)
        return stream
    except BaseException:
        stream.close()
        raise


def private_file(path, *, journal=False):
    initial = ordinary(path)
    with reader(path, initial, private=True, journal=journal):
        return initial


def read_bytes(path, maximum, *, private=False, data=False, journal=False):
    initial = ordinary(path, data=data and not private)
    _check(initial.st_size <= maximum, "file exceeds size limit")
    with reader(path, initial, private=private, data=data, journal=journal) as stream:
        raw = stream.read(min(maximum, initial.st_size) + 1)
        _check(len(raw) == initial.st_size, "file size changed during access")
    return raw


def _object(pairs):
    result = dict(pairs)
    _check(len(result) == len(pairs), "duplicate integrity field")
    return result


def read_json(path, maximum=65536, *, journal=False):
    return json.loads(read_bytes(path, maximum, private=True, journal=journal), object_pairs_hook=_object)


def create_json(path, value):
    with open(path, "xb", opener=private_opener) as stream:
        stream.write(json.dumps(value, ensure_ascii=False, sort_keys=True).encode())
        stream.flush()
        os.fsync(stream.fileno())


def _append(path, *, binary):
    mode = "a+b" if binary else "a"
    settings = {} if binary else {"encoding": "utf8", "newline": "\n"}
    try:
        initial = ordinary(path)
    except FileNotFoundError:
        def create(name, flags):
            return private_opener(name, flags | os.O_EXCL)
        return open(path, mode, opener=create, **settings)
    def existing(name, flags):
        return _open_fd(name, flags & ~os.O_CREAT)
    stream = open(path, mode, opener=existing, **settings)
    try:
        _validate(path, stream.fileno(), initial, private=True, journal=True)
        return stream
    except BaseException:
        stream.close()
        raise


def append_text(path):
    return _append(path, binary=False)


def lock_file(path):
    return _append(path, binary=True)


# A direct writer also takes the coordinator lock. Only an explicit call from
# the coordinator currently holding that lock may borrow it on this thread.
_journal = local()


def _identity(path):
    st = ordinary(path, directory=True)
    _check(st.st_ino, "stable journal directory identity required")
    return os.getpid(), st.st_dev, st.st_ino


@contextmanager
def coordinated(path):
    current = _identity(path)
    _check(current == getattr(_journal, "held", None), "coordinator lock required")
    previous = getattr(_journal, "borrow", None)
    _journal.borrow = current
    try:
        yield
    finally:
        _journal.borrow = previous


@contextmanager
def _exclusive(path):
    with lock_file(path) as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("journal lock unavailable: wait for the active operation to finish") from exc
        _validate(path, lock.fileno(), os.fstat(lock.fileno()), private=True, journal=True)
        yield


@contextmanager
def journal_lock(path, coordinator):
    current = _identity(path)
    if not coordinator and current == getattr(_journal, "borrow", None):
        with _exclusive(path / "git-transfer.lock"):
            yield
        return
    with _exclusive(path / "migration.lock"):
        _check(current == _identity(path), "journal directory changed during lock acquisition")
        if not coordinator:
            # Existing read-only bundle reviews and pre-RC6 direct writers.
            with _exclusive(path / "git-transfer.lock"):
                yield
            return
        previous = getattr(_journal, "held", None)
        _journal.held = current
        try:
            yield
        finally:
            _journal.held = previous


def directory_mode(path, initial):
    mode = stat.S_IMODE(initial.st_mode)
    if os.name != "nt":
        return mode
    # Include the owner and DACL, including inherited ACEs and protection flags.
    import hashlib
    size = w.DWORD()
    _adv.GetFileSecurityW(str(path), 5, None, 0, c.byref(size))
    _check(0 < size.value <= 1048576, "cannot inspect directory security descriptor")
    buf = c.create_string_buffer(size.value)
    _ok(_adv.GetFileSecurityW(str(path), 5, buf, size.value, c.byref(size)))
    _same(initial, ordinary(path, directory=True))
    return mode, hashlib.sha256(buf.raw[:size.value]).hexdigest()
