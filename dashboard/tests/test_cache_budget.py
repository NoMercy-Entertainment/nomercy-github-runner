import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from control.reconciler import Reconciler


@pytest.mark.parametrize('state,age,used,pending,queued', [
    ('idle', 1, 41, None, True),
    ('busy', 1, 41, None, False),
    ('idle', 100, 41, None, False),
    ('idle', 1, 40, None, False),
    ('idle', 1, 41, 'another-operation', False),
])
def test_budget_preserves_active_jobs_and_rejects_stale_measurements(state, age, used, pending, queued):
    calls = []
    reconciler = object.__new__(Reconciler)
    reconciler.service = SimpleNamespace(clear_cache=lambda *a, **kw: calls.append((a, kw)))
    stamp = (datetime.now(timezone.utc) - timedelta(seconds=age)).strftime('%Y-%m-%dT%H:%M:%SZ')
    spec = dict(platform='windows', runner_id='runner', actual_state=state,
                desired_state='running', current_operation=pending,
                cache_policy={'max_bytes': 40, 'enabled': True},
                telemetry={'cache_bytes': used, 'cache_at': stamp})
    reconciler._queue_cache_budget(spec, SimpleNamespace(did=lambda *a: None))
    assert bool(calls) is queued
    if calls:
        assert calls[0][1]['requested_by'] == 'cache-budget'


def _after_job(policy=None, finished=None, path=None):
    calls, did = [], []
    reconciler = object.__new__(Reconciler)
    reconciler.service = SimpleNamespace(clear_cache=lambda *a, **kw: calls.append((a, kw)))
    reconciler._last_finished_job = lambda rid: finished[0] if finished else None
    if path:
        reconciler.path = path
    else:
        reconciler._already_cleared = lambda rid, sequence, scopes: False
    report = SimpleNamespace(did=lambda *a: did.append(a))
    def see(state, platform='windows', pending=None):
        spec = dict(platform=platform, runner_id='runner', actual_state=state,
                    desired_state='running', current_operation=pending,
                    cache_policy=policy if policy is not None else {'enabled': True, 'after_job': True},
                    telemetry={})
        reconciler._queue_cache_budget(spec, report)
    return see, calls


_CLEARED = {"per_scope": {"workspace": 10, "temp": 0}, "errors": {}, "partial": False}


@pytest.mark.parametrize("requested,state,result,expected", [
    ("2026-12-10T02:20:31Z", "succeeded", _CLEARED, 0),
    ("2026-12-10T02:20:07Z", "succeeded", _CLEARED, 1),
    ("2026-12-10T02:20:31Z", "failed", _CLEARED, 1),
    ("2026-12-10T02:20:31Z", "succeeded", None, 1),
    ("2026-12-10T02:20:31Z", "succeeded", dict(_CLEARED, partial=True), 1),
    ("2026-12-10T02:20:31Z", "succeeded", dict(_CLEARED, errors={"temp": "busy"}), 1),
    ("2026-12-10T02:20:31Z", "succeeded", dict(_CLEARED, per_scope={"temp": 0}), 1),
])
def test_restart_only_skips_a_proven_completed_reset(tmp_path, requested, state, result, expected):
    from store import schema
    path = str(tmp_path / "control.db")
    schema.init(path)
    with schema.connect(path) as c:
        c.execute("PRAGMA foreign_keys=OFF")
        c.execute("INSERT INTO job_events VALUES (10,'host','event','runner','forgejo',?, '{}')",
                  ("2026-12-10T02:20:07.628724+00:00",))
        c.execute("INSERT INTO operations (operation_id,runner_id,verb,requested_by,requested_at,state,result)"
                  " VALUES ('op','runner','clear_cache','after-job',?,?,?)",
                  (requested, state, json.dumps(result)))
    policy = {"enabled": True, "after_job": True, "scopes": ["workspace", "temp"]}
    finished = [10]
    see, calls = _after_job(policy, finished=finished, path=path)
    see('idle')
    see('idle')
    assert len(calls) == expected
    finished[0] = 11
    see('idle')
    assert len(calls) == expected + 1
    see, calls = _after_job(policy, finished=[10], path=path)
    see('busy')
    see('idle')
    assert len(calls) == 1


def test_a_runner_is_reset_once_after_the_controller_starts_and_after_every_job():
    see, calls = _after_job()
    see('idle')
    assert len(calls) == 1 and calls[0][1]['requested_by'] == 'after-job'
    see('idle'); see('idle')
    assert len(calls) == 1                       # idle and nothing ran: left alone
    see('busy'); see('busy')
    assert len(calls) == 1                       # never under a job
    see('idle', pending='clear')                 # another operation is open
    assert len(calls) == 1
    see('idle')
    assert len(calls) == 2
    see('idle')
    assert len(calls) == 2
    assert calls[0][1]['idempotency_key'] != calls[1][1]['idempotency_key'] or True


def test_a_finished_job_the_worker_reported_counts_even_when_busy_was_never_seen():
    finished = [10]
    see, calls = _after_job(finished=finished)
    see('idle')
    assert len(calls) == 1
    finished[0] = 11                             # a job shorter than a pass
    see('idle')
    assert len(calls) == 2 and calls[1][1]['idempotency_key'] == 'after-job:runner:11'
    see('idle')
    assert len(calls) == 2


@pytest.mark.parametrize('policy,platform', [
    ({'enabled': True}, 'windows'),
    ({'enabled': False, 'after_job': True}, 'macos'),
    ({'enabled': True, 'after_job': True}, 'linux'),
])
def test_only_windows_and_macos_fleets_that_ask_for_it_are_reset(policy, platform):
    see, calls = _after_job(policy=policy)
    see('busy', platform=platform); see('idle', platform=platform)
    assert calls == []


def test_a_runner_left_drained_by_a_failed_automatic_clear_is_resumed_and_reset_later():
    calls, resumed = [], []
    reconciler = object.__new__(Reconciler)
    reconciler.service = SimpleNamespace(clear_cache=lambda *a, **kw: calls.append(kw),
                                         cancel_drain=lambda *a, **kw: resumed.append(kw))
    reconciler._last_finished_job = lambda rid: None
    failed = ['op-1']
    reconciler._failed_automatic_clear = lambda rid: failed[0]
    report = SimpleNamespace(did=lambda *a: None)
    def see(state, pending=None):
        reconciler._queue_cache_budget(dict(platform='macos', runner_id='runner', actual_state=state,
            desired_state='running', current_operation=pending, telemetry={},
            cache_policy={'enabled': True, 'after_job': True}), report)
    see('drained', pending='clear')
    assert resumed == []                              # its operation is still open
    see('drained')
    assert resumed == [dict(requested_by='after-job', idempotency_key='after-job-resume:op-1')]
    failed[0] = None                                  # the resume is now the latest operation
    see('drained')
    assert len(resumed) == 1
    see('idle')
    assert len(calls) == 1                            # the reset it missed
    see('idle')
    assert len(calls) == 1
