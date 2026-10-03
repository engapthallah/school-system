from pathlib import Path, PurePosixPath, PureWindowsPath

from django.core.files.storage import FileSystemStorage
from django.conf import settings


class UnsafeStoragePath(ValueError):
    """Raised when an untrusted storage path could escape the private storage root."""


class PrivateFileSystemStorage(FileSystemStorage):
    """Dedicated private file storage backend preventing public URL exposure."""
    
    def __init__(self, location=None, base_url=None):
        if location is None:
            location = getattr(settings, 'PRIVATE_MEDIA_ROOT', str(settings.BASE_DIR / 'private_media'))
        super().__init__(location=location, base_url=None)

    def url(self, name):
        raise NotImplementedError("Private storage files do not expose public URLs.")


def is_within_root(root, target):
    """True only if `target` resolves to a path strictly below the resolved `root`.

    Compares resolved path components with Path.is_relative_to(), so a sibling such as
    'private_media_evil' is NOT treated as inside 'private_media' (a plain string-prefix
    comparison would wrongly accept it).
    """
    root_resolved = Path(root).resolve()
    target_resolved = Path(target).resolve()
    return target_resolved != root_resolved and target_resolved.is_relative_to(root_resolved)


def resolve_inside_root(root, candidate):
    """Resolve an untrusted relative storage path `candidate` against `root`.

    Returns the resolved absolute Path. Raises UnsafeStoragePath when the candidate:
      - is empty or contains a NUL byte,
      - is absolute (POSIX '/x', Windows 'C:\\x', 'C:x', '\\x' or UNC '\\\\host\\share'),
      - contains a '..' segment (checked for both '/' and '\\' separators),
      - passes through or points at a symlink below the root,
      - does not resolve to a location strictly inside the resolved root.
    """
    if candidate is None:
        raise UnsafeStoragePath("Empty storage path.")
    raw = str(candidate)
    if not raw or '\x00' in raw:
        raise UnsafeStoragePath("Empty storage path or NUL byte in storage path.")

    windows_view = PureWindowsPath(raw)
    posix_view = PurePosixPath(raw.replace('\\', '/'))
    if windows_view.drive or windows_view.root or posix_view.is_absolute():
        raise UnsafeStoragePath(f"Absolute storage path rejected: {raw!r}")
    if '..' in posix_view.parts:
        raise UnsafeStoragePath(f"Parent-directory segment rejected: {raw!r}")
    if not posix_view.parts:
        raise UnsafeStoragePath(f"Storage path does not name a file: {raw!r}")

    root_resolved = Path(root).resolve()

    # Reject symlinks at every component below the root (directory or final file).
    current = root_resolved
    for part in posix_view.parts:
        current = current / part
        if current.is_symlink():
            raise UnsafeStoragePath(f"Symlink in storage path rejected: {raw!r}")

    target = root_resolved.joinpath(*posix_view.parts)
    if not is_within_root(root_resolved, target):
        raise UnsafeStoragePath(f"Storage path escapes the private root: {raw!r}")
    return target.resolve()
