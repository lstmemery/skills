"""One private scratch directory per worker attempt; only the launcher removes it.

The directories live beside the shared admission state, outside every run
directory: result discovery, closeout and cleanup scan whole run trees and must
not find a worker's temporary files there. The ownership record is the attempt's
own `scratch_created` history entry in the run state.
"""

import errno
import os
from pathlib import Path
import uuid

from .records import JobError


ROOT_NAME = "attempt-scratch"
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW


def supported(spec):
    """Agent panes share the launcher's filesystem. A jail cannot see a host path."""
    return spec["route"]["mode"] == "agent"


def instruction(path):
    return (f"Scratch directory: {path}\n"
            "It is new, empty and private to this attempt. You may write temporary files there in addition to "
            "the declared paths; it is not a deliverable and nothing in it is collected. Put every file that your "
            "result cites in the output directory. If writing there is refused, work without it; do not ask for access. "
            "You do not need to empty or remove it: the launcher does that after your result is validated.\n")


def new_path(state_dir, job_id, attempt_id):
    # The random part lets a launch that crashed before its checkpoint start again with another new directory.
    return Path(state_dir).absolute() / ROOT_NAME / f"{job_id}-{attempt_id}-{uuid.uuid4().hex[:8]}"


def _open_root(state_dir):
    parent = os.open(Path(state_dir).absolute(), DIRECTORY)
    try:
        return os.open(ROOT_NAME, DIRECTORY, dir_fd=parent)
    finally:
        os.close(parent)


def create(state_dir, job_id, attempt_id):
    """Create a directory that did not exist before and return its ownership record."""
    path = new_path(state_dir, job_id, attempt_id)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    root = _open_root(state_dir)
    try:
        os.mkdir(path.name, 0o700, dir_fd=root)
        inode = os.stat(path.name, dir_fd=root, follow_symlinks=False).st_ino
    finally:
        os.close(root)
    return {"attempt_id": attempt_id, "path": str(path), "inode": inode, "status": "in_use", "detail": None}


def _mount_id(descriptor):
    """Tell mounts apart even when a bind mount shares its device number."""
    with open(f"/proc/self/fdinfo/{descriptor}", encoding="ascii") as stream:
        return next(line.split()[1] for line in stream if line.startswith("mnt_id:"))


def _walk(directory, mount, delete):
    """Visit everything below an open directory without following links."""
    if _mount_id(directory) != mount:
        raise JobError("conflict", "the scratch directory is or contains a mount point")
    if delete:
        os.fchmod(directory, 0o700)  # Tools such as module caches leave read-only directories.
    with os.scandir(directory) as entries:
        found = [(entry.name, entry.is_dir(follow_symlinks=False)) for entry in entries]
    for name, is_directory in found:
        if is_directory:
            child = os.open(name, DIRECTORY, dir_fd=directory)
            try:
                _walk(child, mount, delete)
            finally:
                os.close(child)
            if delete:
                os.rmdir(name, dir_fd=directory)
        elif delete:
            os.unlink(name, dir_fd=directory)


def remove(state_dir, job_id, attempt_id, record):
    """Remove exactly the recorded directory of this attempt, or raise and leave it.

    Returns False when the directory was already absent.
    """
    if (not isinstance(record, dict) or not isinstance(record.get("path"), str)
            or type(record.get("inode")) is not int):
        raise JobError("conflict", "there is no ownership record for this scratch directory")
    if record.get("attempt_id") != attempt_id:
        raise JobError("conflict", "the ownership record names another attempt")
    path = Path(record["path"])
    if path.parent != Path(state_dir).absolute() / ROOT_NAME:
        raise JobError("conflict", "the recorded path is outside the scratch root")
    if not path.name.startswith(f"{job_id}-{attempt_id}-"):
        raise JobError("conflict", "the recorded path belongs to another job or attempt")
    root = _open_root(state_dir)
    try:
        try:
            directory = os.open(path.name, DIRECTORY, dir_fd=root)
        except FileNotFoundError:
            return False
        except OSError as error:
            if error.errno in (errno.ELOOP, errno.ENOTDIR):
                raise JobError("conflict", "the recorded path is no longer a directory") from error
            raise
        try:
            # These checks and the removal use the same open directory, so a later swap of the name cannot redirect it.
            opened = os.fstat(directory)
            if (opened.st_ino, opened.st_dev, opened.st_uid) != (
                    record["inode"], os.fstat(root).st_dev, os.geteuid()):
                raise JobError("conflict", "the recorded path now holds another directory")
            mount = _mount_id(root)
            _walk(directory, mount, delete=False)
            _walk(directory, mount, delete=True)
        finally:
            os.close(directory)
        if os.stat(path.name, dir_fd=root, follow_symlinks=False).st_ino != record["inode"]:
            raise JobError("conflict", "the recorded path was replaced during removal")
        os.rmdir(path.name, dir_fd=root)
        return True
    finally:
        os.close(root)
