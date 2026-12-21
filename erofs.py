"""Build a standalone EROFS image while retaining Android inode metadata."""
import mmap
from pathlib import Path
import stat
import struct
import subprocess
import tarfile

from contextlib import closing


class Reader:
    """Read inode metadata and uncompressed directories from verified OTA images.

    fsck.erofs handles compressed file data; this reader retains uid/gid,
    hardlinks, mode, SELinux labels and binary Linux capability xattrs that
    cannot be represented faithfully by a macOS extracted directory.
    """
    def __init__(self, path):
        self.file = Path(path).open('rb')
        self.data = mmap.mmap(self.file.fileno(), 0, access=mmap.ACCESS_READ)
        if struct.unpack_from('<I', self.data, 1024)[0] != 0xe0f5e1e2:
            raise RuntimeError('Expected a raw EROFS partition: ' + str(path))
        self.block = 1 << self.data[1036]
        self.root = struct.unpack_from('<H', self.data, 1038)[0]
        self.meta = struct.unpack_from('<I', self.data, 1064)[0] * self.block
        self.shared = struct.unpack_from('<I', self.data, 1068)[0] * self.block
        if self.data[1115]:
            raise RuntimeError('Long xattr prefixes are not supported by this OTA reader.')

    def close(self):
        self.data.close()
        self.file.close()

    def xattr(self, offset):
        length, index, size = struct.unpack_from('<BBH', self.data, offset)
        prefixes = {1: 'user.', 2: 'system.posix_acl_access',
                    3: 'system.posix_acl_default', 4: 'trusted.', 6: 'security.'}
        if index not in prefixes:
            raise RuntimeError('Unsupported xattr namespace: ' + str(index))
        name = prefixes[index] + self.data[offset + 4:offset + 4 + length].decode()
        value = self.data[offset + 4 + length:offset + 4 + length + size]
        return name, value, (4 + length + size + 3) // 4 * 4

    def inode(self, nid):
        offset = self.meta + nid * 32
        fmt, count, mode = struct.unpack_from('<HHH', self.data, offset)
        extended = bool(fmt & 1)
        size = struct.unpack_from('<Q' if extended else '<I', self.data, offset + 8)[0]
        uid, gid = struct.unpack_from('<II' if extended else '<HH', self.data, offset + 24)
        inode_size = 64 if extended else 32
        xsize = 12 + (count - 1) * 4 if count else 0
        attrs = {}
        if count:
            start = offset + inode_size
            shared_count = self.data[start + 4]
            cursor = start + 12
            for _ in range(shared_count):
                index = struct.unpack_from('<I', self.data, cursor)[0]
                key, value, _ = self.xattr(self.shared + index * 4)
                attrs[key] = value
                cursor += 4
            while cursor < start + xsize:
                key, value, length = self.xattr(cursor)
                attrs[key] = value
                cursor += length
            if cursor != start + xsize:
                raise RuntimeError('Malformed inode xattrs.')
        return {'nid': nid, 'mode': mode, 'size': size, 'uid': uid, 'gid': gid,
                'attrs': attrs, 'layout': (fmt >> 1) & 7,
                'address': struct.unpack_from('<I', self.data, offset + 16)[0] * self.block,
                'inline': offset + inode_size + xsize}

    def flat(self, inode):
        size = inode['size']
        if inode['layout'] == 0:
            return self.data[inode['address']:inode['address'] + size]
        if inode['layout'] != 2:
            raise RuntimeError('Expected a flat directory or symlink.')
        full = size // self.block * self.block
        return (self.data[inode['address']:inode['address'] + full]
                + self.data[inode['inline']:inode['inline'] + size - full])

    def walk(self, nid=None, path=''):
        inode = self.inode(self.root if nid is None else nid)
        yield path, inode
        if not stat.S_ISDIR(inode['mode']):
            return
        data = self.flat(inode)
        for base in range(0, len(data), self.block):
            block = data[base:base + self.block]
            count = struct.unpack_from('<H', block, 8)[0] // 12
            for i in range(count):
                child, start = struct.unpack_from('<QH', block, i * 12)
                end = struct.unpack_from('<H', block, (i + 1) * 12 + 8)[0] if i + 1 < count else len(block)
                name = block[start:end].rstrip(b'\0').decode('utf-8', 'surrogateescape')
                if name in ('.', '..'):
                    continue
                if not name or '/' in name or '\0' in name:
                    raise RuntimeError('Invalid directory entry.')
                yield from self.walk(child, path + '/' + name if path else name)


def tar_entry(path, inode):
    entry = tarfile.TarInfo(path or '.')
    entry.uid, entry.gid = inode['uid'], inode['gid']
    entry.mode = stat.S_IMODE(inode['mode'])
    entry.mtime = 1230768000
    entry.pax_headers = {'SCHILY.xattr.' + name: value.decode('utf-8', 'surrogateescape')
                         for name, value in inode['attrs'].items()}
    return entry


def repack(source, extracted, output, changes, removals):
    """Stream a complete EROFS tree, retaining the base file metadata."""
    import io

    with closing(Reader(source)) as reader:
        tree = dict(reader.walk())
        for path in list(tree):
            if any(path == root or path.startswith(root + '/') for root in removals):
                del tree[path]
        for path in changes:
            if path.startswith('/') or any(p in ('', '.', '..') for p in path.split('/')):
                raise ValueError(path)
            if path in tree:
                if not stat.S_ISREG(tree[path]['mode']):
                    raise ValueError(f'Expected a regular file: {path}')
                continue
            if not path.startswith('product/ai/taiyi/plugin/wps/'):
                raise ValueError(f'Unknown replacement target: {path}')
            parent = str(Path(path).parent)
            if parent not in tree:
                tree[parent] = dict(tree[str(Path(parent).parent)])
            tree[path] = dict(tree[parent], mode=stat.S_IFREG | 0o644)

        compression = ['-zlz4hc,12', '-C65536'] if output.name == 'product.img' else ['-zlz4hc,9']
        command = ['mkfs.erofs', '--quiet', '-b4096', *compression, '-T1230768000',
                   '--workers=4', '--tar=f', '--sort=none', output]
        with subprocess.Popen(command, stdin=subprocess.PIPE) as process:
            links = {}
            with process.stdin, tarfile.open(fileobj=process.stdin, mode='w|',
                                             format=tarfile.PAX_FORMAT) as archive:
                for path, inode in sorted(tree.items()):
                    entry = tar_entry(path, inode)
                    mode = inode['mode']
                    if stat.S_ISDIR(mode):
                        entry.type = tarfile.DIRTYPE
                        archive.addfile(entry)
                    elif stat.S_ISLNK(mode):
                        entry.type = tarfile.SYMTYPE
                        entry.linkname = reader.flat(inode).decode('utf-8', 'surrogateescape')
                        archive.addfile(entry)
                    elif not stat.S_ISREG(mode):
                        raise ValueError(f'Unsupported file type: {path}')
                    elif path not in changes and inode['nid'] in links:
                        entry.type = tarfile.LNKTYPE
                        entry.linkname = links[inode['nid']]
                        archive.addfile(entry)
                    else:
                        if path not in changes:
                            links[inode['nid']] = path
                        content = changes.get(path, extracted / path)
                        if isinstance(content, bytes):
                            entry.size = len(content)
                            archive.addfile(entry, io.BytesIO(content))
                        else:
                            if content.is_symlink() or not content.is_file():
                                raise ValueError(path)
                            entry.size = content.stat().st_size
                            if path not in changes and entry.size != inode['size']:
                                raise ValueError(f'Extraction size mismatch: {path}')
                            with content.open('rb') as stream:
                                archive.addfile(entry, stream)
            if process.wait():
                raise RuntimeError(f'Failed to pack {output}')

    with closing(Reader(output)) as rebuilt:
        actual = dict(rebuilt.walk())
        if actual.keys() != tree.keys():
            raise ValueError(f'Unexpected files: {actual.keys() ^ tree.keys()}')
        for path, inode in tree.items():
            for field in ('uid', 'gid', 'mode', 'attrs'):
                if actual[path][field] != inode[field]:
                    raise ValueError(f'Changed {field} for {path}')
    print(f'Verified metadata for {len(tree)} entries in {output.name}')
