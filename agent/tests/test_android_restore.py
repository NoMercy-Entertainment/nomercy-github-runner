"""SDK deletion recovery must not copy gigabytes before unrelated jobs."""
from pathlib import Path
import runpy
import shutil
from unittest.mock import patch

import pytest

pytest.importorskip('fcntl')
from agent.android_restore import link_tree

HOOK = Path(__file__).parents[2] / 'images/linux/unit/runner/job_started.py'


def test_existing_guarded_hook_restores_link_view_without_copying_payload(tmp_path):
    image, mirror, live = (tmp_path / name for name in ('image', 'mirror', 'live'))
    tools = image / 'sdk/tools'
    tools.mkdir(parents=True)
    executable = tools / 'sdkmanager'
    executable.write_bytes(b'unchanged SDK binary' * 1000)
    executable.chmod(0o755)
    (tools / 'current').symlink_to('sdkmanager')
    result = link_tree(image, mirror)
    hook = runpy.run_path(str(HOOK))
    with patch('shutil.copy2', side_effect=AssertionError('SDK payload copy forbidden')):
        assert hook['restore_tree'](mirror, live) == 2
    restored = live / 'sdk/tools/sdkmanager'
    assert restored.is_symlink() and restored.read_bytes() == executable.read_bytes()
    assert result['copied_payload_bytes'] == 0
    assert result['backing_payload_bytes'] == executable.stat().st_size
    assert not (live / 'sdk').is_symlink()
    # This is the same directory wipe performed by free-disk-space actions.
    shutil.rmtree(live / 'sdk')
    assert executable.exists()
    with patch('shutil.copy2', side_effect=AssertionError('SDK payload copy forbidden')):
        assert hook['restore_tree'](mirror, live) == 2
    assert executable.exists() and restored.read_bytes() == executable.read_bytes()


def test_partial_link_view_retry_is_idempotent_and_preserves_existing_sdk_files(tmp_path):
    image, mirror, live = (tmp_path / name for name in ('image', 'mirror', 'live'))
    image.mkdir()
    (image / 'file').write_text('original')
    assert link_tree(image, mirror) == link_tree(image, mirror)
    live.mkdir()
    (live / 'file').write_text('installed by workflow')
    hook = runpy.run_path(str(HOOK))
    assert hook['restore_tree'](mirror, live) == 0
    assert (live / 'file').read_text() == 'installed by workflow'


def test_link_view_rejects_foreign_content_and_directory_links(tmp_path):
    image, mirror, foreign = (tmp_path / name for name in ('image', 'mirror', 'foreign'))
    (image / 'sdk').mkdir(parents=True)
    (image / 'sdk/file').write_text('original')
    mirror.mkdir()
    foreign.mkdir()
    (mirror / 'sdk').symlink_to(foreign, target_is_directory=True)
    with pytest.raises(ValueError, match='ancestor'):
        link_tree(image, mirror)
    assert not (foreign / 'file').exists()


def test_small_launchers_keep_the_live_sdk_location(tmp_path):
    image, mirror, live = (tmp_path / name for name in ('image', 'mirror', 'live'))
    image.mkdir()
    launcher = image / 'sdkmanager'
    launcher.write_text('#!/bin/sh\nprintf SDK_ROOT\n')
    launcher.chmod(0o755)
    result = link_tree(image, mirror)
    assert not (mirror / 'sdkmanager').is_symlink()
    hook = runpy.run_path(str(HOOK))
    assert hook['restore_tree'](mirror, live) == 1
    assert not (live / 'sdkmanager').is_symlink()
    assert (live / 'sdkmanager').read_bytes() == launcher.read_bytes()
    assert result['launcher_bytes_copied'] == launcher.stat().st_size
    assert result['copied_payload_bytes'] == 0
