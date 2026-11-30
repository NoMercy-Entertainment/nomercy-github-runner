"""Put back the image's packages that a job removed from the unit's root.

A unit's root outlives its jobs. On GitHub's own runners a job may remove
whatever it likes, because the machine is thrown away afterwards; here the
next job gets what is left. jlumbroso/free-disk-space with its default
`large-packages: true` (nomercy-whisper-models' build-model, 2026-11-22)
removed llvm/clang, every php package, mysql, azure-cli, chrome, firefox and
google-cloud-cli from six of the ten GitHub units, and the media server's
build_packages purged libenchant (2026-11-14), which every later `php` call
warned about.

The image records what it has installed (/opt/nomercy/image-packages,
written last in its build). Run between jobs and at start: when nothing is
missing this is one dpkg-query; otherwise it installs what is missing from
the same repositories. Packages a job added are left alone. A package the
repositories no longer have does not stop the rest, and nothing here ever
fails a job: the caller ignores the exit status.
"""
import os
import subprocess
import sys

IMAGE_PACKAGES = "/opt/nomercy/image-packages"
APT = ["-o", "DPkg::Lock::Timeout=300", "-o", "Acquire::Retries=3"]


def _run(args):
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
    p = subprocess.run(args, capture_output=True, text=True, env=env, check=False)
    return p.returncode, p.stdout + p.stderr


def missing(image_list, run=_run):
    """The image's packages that are not installed now, in its own order."""
    try:
        with open(image_list, encoding="utf-8") as fh:
            wanted = [line.strip() for line in fh if line.strip()]
    except FileNotFoundError:
        return []
    code, out = run(["dpkg-query", "-W", "-f=${db:Status-Abbrev}|${binary:Package}\n"])
    if code != 0:
        return []
    installed = set()
    for line in out.splitlines():
        status, _, name = line.partition("|")
        if status.startswith("ii"):
            installed.add(name)
            installed.add(name.split(":")[0])
    return [p for p in wanted if p not in installed and p.split(":")[0] not in installed]


def restore(image_list=IMAGE_PACKAGES, run=_run):
    """Install what is missing. Returns what could not be put back."""
    gone = missing(image_list, run)
    if not gone:
        return []
    print(f"Restoring {len(gone)} image package(s) an earlier job removed: "
          + " ".join(gone[:20]) + (" ..." if len(gone) > 20 else ""), flush=True)
    run(["apt-get", *APT, "update", "-qq"])
    code, _ = run(["apt-get", *APT, "install", "-y", "-qq", "--no-install-recommends", *gone])
    if code != 0:
        # One unavailable package fails the whole transaction; the others
        # still go back one by one.
        for package in gone:
            run(["apt-get", *APT, "install", "-y", "-qq", "--no-install-recommends", package])
    left = missing(image_list, run)
    run(["apt-get", "clean"])
    if left:
        print("Could not restore: " + " ".join(left), file=sys.stderr, flush=True)
    return left


if __name__ == "__main__":
    restore()
