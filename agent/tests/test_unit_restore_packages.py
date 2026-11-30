"""What a job removes from a unit's root is put back before the next job.

A unit's root outlives its jobs. jlumbroso/free-disk-space with its default
`large-packages: true` (nomercy-whisper-models' build-model, 2026-11-22)
removed llvm/clang, every php package, mysql, azure-cli, chrome, firefox and
google-cloud-cli from six of the ten GitHub units; the media server's
build_packages purged libenchant (2026-11-14). Every later job on those units
ran without them.
"""
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).parents[2] / "images/linux/unit/runner/restore_packages.py"
spec = importlib.util.spec_from_file_location("unit_restore_packages", SCRIPT)
restore = importlib.util.module_from_spec(spec)
spec.loader.exec_module(restore)


class Apt:
    """dpkg-query and apt-get, as far as the restore uses them."""

    def __init__(self, installed, unavailable=()):
        self.installed = set(installed)
        self.unavailable = set(unavailable)
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        if args[0] == "dpkg-query":
            return 0, "".join(f"ii |{p}\n" for p in sorted(self.installed)) + "rc |gone\n"
        if args[0] == "apt-get" and "install" in args:
            wanted = [a for a in args[args.index("install") + 1:] if not a.startswith("-")]
            if self.unavailable & set(wanted):
                return 100, "E: Unable to locate package"
            self.installed |= set(wanted)
            return 0, ""
        return 0, ""


def image_list(tmp_path, packages):
    path = tmp_path / "image-packages"
    path.write_text("".join(p + "\n" for p in packages))
    return path


def test_nothing_missing_is_one_query_and_no_apt(tmp_path):
    apt = Apt({"clang", "php8.5-cli"})
    assert restore.restore(image_list(tmp_path, ["clang", "php8.5-cli"]), run=apt) == []
    assert [c[0] for c in apt.calls] == ["dpkg-query"]


def test_what_a_job_removed_is_installed_again(tmp_path):
    apt = Apt({"php8.5-cli"})
    left = restore.restore(image_list(tmp_path, ["clang", "google-cloud-cli", "php8.5-cli"]), run=apt)
    assert left == []
    assert {"clang", "google-cloud-cli"} <= apt.installed
    install = next(c for c in apt.calls if "install" in c)
    assert install[-2:] == ["clang", "google-cloud-cli"]
    assert "--no-install-recommends" in install
    assert any(c[:2] == ["apt-get", "-o"] and "update" in c for c in apt.calls)


def test_a_package_the_repositories_no_longer_have_does_not_stop_the_rest(tmp_path):
    apt = Apt(set(), unavailable={"firefox"})
    left = restore.restore(image_list(tmp_path, ["clang", "firefox", "mysql-common"]), run=apt)
    assert left == ["firefox"]
    assert {"clang", "mysql-common"} <= apt.installed


def test_a_unit_without_an_image_list_is_left_alone(tmp_path):
    """The Forgejo unit runs its jobs in job containers, not in its own
    root, and its image carries no list."""
    apt = Apt(set())
    assert restore.restore(tmp_path / "absent", run=apt) == []
    assert apt.calls == []


def test_only_installed_packages_count(tmp_path):
    """`rc` - removed, its configuration kept - is exactly what a job leaves."""
    apt = Apt({"clang"})
    assert restore.missing(image_list(tmp_path, ["clang", "gone"]), run=apt) == ["gone"]


def test_the_hook_runs_it_after_every_job_and_at_start():
    wrapper = (SCRIPT.parent / "cleanup").read_text(encoding="utf-8")
    assert "/runner/restore_packages.py" in wrapper
    assert wrapper.rstrip().endswith("exit 0"), "a restore that fails must not fail the job"
