"""A private, zero-copy SDK recovery view inside an owned Linux runner.

The existing guarded hook restores symlinks as symlinks. Expose a small link
tree at its pristine path while retaining the real image files on a private
bind mount. Workflows can remove the live SDK without deleting its backing
files. No guarded hook or SDK executable is changed, and no payload is copied.
All mounts live in the container's mount namespace and disappear on stop.
"""
import fcntl
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import uuid

PRISTINE = Path('/opt/nomercy/android-sdk.pristine')
ROOT = Path('/run/nomercy-sdk-view')


def link_tree(source, destination):
    """Real directories, link leaves: deleting an SDK directory cannot recurse
    into the backing tree. Existing valid links make partial retries safe."""
    source, destination = Path(source), Path(destination)
    if source.is_symlink() or not source.is_dir() or destination.is_symlink():
        raise ValueError('SDK view roots must be real directories')
    files, payload, launchers = 0, 0, 0
    for base, directories, names in os.walk(source, followlinks=False):
        target = destination / Path(base).relative_to(source)
        if target.is_symlink():
            raise ValueError('SDK mirror has a symlink directory ancestor')
        target.mkdir(mode=0o755, parents=True, exist_ok=True)
        for name in directories + names:
            src, dst = Path(base) / name, target / name
            info = src.lstat()
            if stat.S_ISDIR(info.st_mode):
                continue
            if stat.S_ISLNK(info.st_mode):
                wanted = os.readlink(src)
            elif stat.S_ISREG(info.st_mode):
                payload += info.st_size
                # Launchers derive SDK_ROOT from their own location. Keep
                # small executable scripts real so package installs target
                # the live SDK; large binaries/data remain zero-copy links.
                if info.st_size <= 65536 and info.st_mode & 0o111:
                    with src.open('rb') as stream:
                        script = stream.read() if stream.read(2) == b'#!' else None
                    if script is not None:
                        contents = b'#!' + script
                        if os.path.lexists(dst):
                            if dst.is_symlink() or dst.read_bytes() != contents:
                                raise ValueError('SDK mirror contains an unexpected launcher')
                        else:
                            dst.write_bytes(contents)
                            dst.chmod(stat.S_IMODE(info.st_mode))
                        launchers += len(contents)
                        files += 1
                        continue
                wanted = str(src)
            else:
                raise ValueError('SDK source contains a special file')
            if os.path.lexists(dst):
                if not dst.is_symlink() or os.readlink(dst) != wanted:
                    raise ValueError('SDK mirror contains unexpected content')
            else:
                os.symlink(wanted, dst)
            files += 1
    return {'files': files, 'backing_payload_bytes': payload,
            'copied_payload_bytes': 0, 'launcher_bytes_copied': launchers}


def same_inode(left, right):
    try:
        a, b = left.stat(), right.stat()
        return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)
    except OSError:
        return False


def prepare():
    if not Path('/.dockerenv').is_file() or os.geteuid() != 0:
        raise RuntimeError('SDK view is permitted only inside a root runner container')
    uuid.UUID(os.environ.get('NOMERCY_RUNNER_ID', ''))
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        fields = line.split()
        if fields[4] == '/' and any(value.startswith('shared:')
                                   for value in fields[6:fields.index('-')]):
            raise RuntimeError('SDK view requires a private container root mount')
    if os.environ.get('RUNNER_KIND') != 'github' or not PRISTINE.exists():
        return {'status': 'not-applicable'}
    if PRISTINE.is_symlink() or PRISTINE.resolve() != PRISTINE:
        raise RuntimeError('Unexpected pristine SDK path')
    mirror, backing = ROOT / 'links', ROOT / 'backing'
    if os.path.ismount(PRISTINE):
        if same_inode(PRISTINE, mirror) and os.path.ismount(backing):
            return {'status': 'already-prepared', 'copied_payload_bytes': 0}
        raise RuntimeError('Refusing to cover an unrelated SDK mount')
    if ROOT.is_symlink() or ROOT.resolve() != ROOT:
        raise RuntimeError('Unexpected SDK view path')
    ROOT.mkdir(mode=0o755, exist_ok=True)
    if not os.path.ismount(ROOT):
        if any(ROOT.iterdir()):
            raise RuntimeError('Refusing to cover a nonempty SDK view directory')
        # Literal argument lists only (agent/tests/test_verbs.py).
        subprocess.run(['mount', '-t', 'tmpfs', '-o', 'size=64m,nodev,nosuid,mode=0755',
                        'nomercy-sdk-view', str(ROOT)], check=True, capture_output=True, text=True, timeout=30)
    subprocess.run(['mount', '--make-private', str(ROOT)], check=True, capture_output=True, text=True, timeout=30)
    backing.mkdir(mode=0o755, exist_ok=True)
    if backing.is_symlink():
        raise RuntimeError('Unexpected SDK backing link')
    if not os.path.ismount(backing):
        if any(backing.iterdir()):
            raise RuntimeError('Refusing to cover SDK backing data')
        subprocess.run(['mount', '--bind', str(PRISTINE), str(backing)], check=True, capture_output=True, text=True, timeout=30)
    result = link_tree(backing, mirror)
    subprocess.run(['mount', '--bind', str(mirror), str(PRISTINE)], check=True, capture_output=True, text=True, timeout=30)
    if not same_inode(PRISTINE, mirror):
        raise RuntimeError('SDK view mount could not be verified')
    return {'status': 'prepared', **result}


def main():
    # Repeated agent starts and a manual preparation must not race mounts.
    with open('/run/nomercy-sdk-view.lock', 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({'status': 'preparing'}), flush=True)
            return
        print(json.dumps(prepare()), flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(json.dumps({'status': 'held', 'error': str(error)[:300]}), flush=True)
        sys.exit(1)
