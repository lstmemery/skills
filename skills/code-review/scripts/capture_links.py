"""Resolve direct Git links against independent entries in one snapshot."""
import os
import posixpath


SYMLINK_MODE = '120000'
SYMLINK_GAP = 'symlink target recorded; target not followed'
REGULAR_MODES = ('100644', '100755')


def snapshot_directories(entries):
    directories = {name for name, entry in entries.items() if entry.get('mode') == 'directory'}
    for name in entries:
        parent = posixpath.dirname(name)
        while parent and parent not in directories:
            directories.add(parent)
            parent = posixpath.dirname(parent)
    # WIP inventories can contain an unsupported descendant of a symlink.
    return {name for name in directories if name not in entries or entries[name].get('mode') == 'directory'}


def resolved_link_target(entries, directories, name, link_data):
    """Return the path and digest of a direct regular target, if proven."""
    link_parts = os.fsdecode(link_data).split('/')
    if not link_parts[0] or link_parts[-1] in ('', '.', '..') or b'\x00' in link_data:
        return None
    name_parts = name.split('/')
    if any(part in ('', '.', '..') or '\x00' in part for part in name_parts):
        return None
    parents = name_parts[:-1]
    if any('/'.join(parents[:index]) not in directories for index in range(1, len(parents) + 1)):
        return None
    # Check each directory before a later '..' can remove it from the path.
    for part in link_parts[:-1]:
        if part == '..':
            if not parents:
                return None
            parents.pop()
        elif part not in ('', '.'):
            parents.append(part)
            if '/'.join(parents) not in directories:
                return None
    target = '/'.join([*parents, link_parts[-1]])
    entry = entries.get(target)
    if entry is not None and entry.get('mode') in REGULAR_MODES and 'sha256' in entry:
        return {'path': target, 'sha256': entry['sha256']}
    return None


def record_link_targets(entries, blobs, untracked=()):
    excluded = set(untracked)
    links = [name for name, entry in entries.items()
             if entry['mode'] == SYMLINK_MODE and 'sha256' in entry and name not in excluded]
    if not links:
        return
    directories = snapshot_directories(entries)
    for name in links:
        entry = entries[name]
        resolution = resolved_link_target(entries, directories, name, blobs[entry['sha256']])
        if resolution is not None:
            entry['resolved_target'] = resolution
            del entry['gap']
