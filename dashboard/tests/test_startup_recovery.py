"""Cold starts, missing identities and boot readiness preserve existing work."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from control.agent_runtime import AgentRuntime, AgentWiring
from control.readiness import platform_readiness
from control.recovery import recover_registration
from control.reconciler import Reconciler
from tests.test_reconciler import world, converge, live, GH, WORKER  # noqa: F401


def test_pending_start_releases_pass_and_reuses_operation(world):
    service, executor, reconciler = world
    service.scale_up(GH)
    converge(service, reconciler)
    spec = live(service)[0]
    service.specs.update(spec['runner_id'], spec['spec_version'], actual_state='stopped')
    requests = []
    executor.start_step = lambda spec, op: requests.append(op['operation_id']) or False
    reconciler.pass_once()
    first = service.specs.get(spec['runner_id'])
    assert first['actual_state'] == 'starting'
    assert first['current_operation']
    reconciler.pass_once()
    assert requests == [first['current_operation']] * 2
    assert service.operations.get(first['current_operation'])['attempts'] == 1
    executor.start_step = lambda spec, op: True
    reconciler.pass_once()
    assert service.specs.get(spec['runner_id'])['actual_state'] == 'idle'


def test_resuming_a_drained_guest_also_releases_the_pass(world):
    service, executor, reconciler = world
    service.scale_up(GH)
    converge(service, reconciler)
    spec = live(service)[0]
    service.specs.update(spec['runner_id'], spec['spec_version'], actual_state='drained')
    executor.resume_step = lambda spec, op: False
    reconciler.pass_once()
    current = service.specs.get(spec['runner_id'])
    assert current['actual_state'] == 'drained' and current['current_operation']
    executor.resume_step = lambda spec, op: True
    reconciler.pass_once()
    assert service.specs.get(spec['runner_id'])['actual_state'] == 'idle'


def test_only_one_pending_start_per_worker_but_other_workers_continue(world):
    service, executor, reconciler = world
    service.scale_up(GH, by=3)
    converge(service, reconciler)
    specs = live(service)
    service.inventory.register_worker('other-worker', 'hyperv-linux')
    service.inventory.heartbeat('other-worker')
    for n, spec in enumerate(specs):
        service.specs.update(spec['runner_id'], spec['spec_version'], actual_state='stopped',
                             host_id='other-worker' if n == 2 else WORKER)
    requests = []
    executor.start_step = lambda spec, op: requests.append(spec['host_id']) or False
    reconciler.pass_once()
    assert sorted(requests) == sorted([WORKER, 'other-worker'])


def test_worker_start_uses_a_persisted_idempotency_key_and_never_waits():
    calls = []
    answers = iter([{'accepted': True, 'state': 'running'},
                    {'accepted': True, 'state': 'succeeded'}])
    def call(*args, **kwargs):
        calls.append((args, kwargs))
        return next(answers)
    runtime = AgentRuntime(AgentWiring(SimpleNamespace(call=call)), 'worker')
    ref = SimpleNamespace(runner_id='owned', handle='rnr-owned')
    assert runtime.start_step(ref, 'operation-1') is False
    assert runtime.start_step(ref, 'operation-1') is True
    assert calls[0] == calls[1]
    assert calls[0][1]['idempotency_key'] == 'start:operation-1'
    assert 'wait_seconds' not in calls[0][1]


def readiness_service(specs, desired=1, healthy=True):
    return SimpleNamespace(
        specs=SimpleNamespace(list=lambda: specs),
        fleets=SimpleNamespace(list=lambda: [dict(fleet_id='fleet', available=True, desired_capacity=desired)]),
        inventory=SimpleNamespace(healthy=lambda: [dict(host_id='worker')] if healthy else []))


def ready_spec(**changes):
    stamp = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    return dict(dict(fleet_id='fleet', actual_state='idle', desired_state='running',
                     host_id='worker', unit_state='running', last_seen_at=stamp,
                     forge_state='idle', forge_seen_at=stamp), **changes)


@pytest.mark.parametrize('changes', [dict(forge_state='offline'), dict(unit_state='stopped'),
    dict(last_seen_at='2000-01-01T00:00:00Z'), dict(forge_seen_at='2000-01-01T00:00:00Z'),
    dict(actual_state='starting')])
def test_readiness_requires_both_fresh_serving_observations(changes):
    result = platform_readiness(readiness_service([ready_spec(**changes)]), {'running': True})
    assert result['ready'] is False and result['online'] == 0


def test_readiness_rejects_missing_capacity_unhealthy_worker_and_maintenance():
    spec = ready_spec()
    assert platform_readiness(readiness_service([spec], desired=2), {'running': True})['ready'] is False
    assert platform_readiness(readiness_service([spec], healthy=False), {'running': True})['ready'] is False
    assert platform_readiness(readiness_service([spec]), {'running': True, 'maintenance': True})['ready'] is False
    assert platform_readiness(readiness_service([spec]), {'running': False})['ready'] is False
    assert platform_readiness(readiness_service([spec]), {'running': True})['ready'] is True


def test_intentionally_stopped_runner_is_not_restarted_by_readiness():
    service = readiness_service([ready_spec(desired_state='stopped', actual_state='stopped')])
    assert platform_readiness(service, {'running': True})['ready'] is True


def test_public_readiness_exposes_no_runner_details(anon_client, monkeypatch):
    import api_v2
    monkeypatch.setattr(api_v2, 'control_plane', lambda: (readiness_service([ready_spec()]), None))
    monkeypatch.setattr(api_v2, 'controller_health', lambda: {'running': True})
    response = anon_client.get('/health/ready')
    assert response.status_code == 200
    assert set(response.json) == {'ready', 'controller', 'maintenance', 'desired', 'online', 'checked_at'}
    assert response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('records,running', [(None, False), ([{'id': 99, 'name': 'owned'}], False), ([], True), ([], None)])
def test_registration_recovery_never_guesses_when_forge_or_worker_is_uncertain(records, running):
    import providers
    provider = providers.by_key('github')
    spec = dict(runner_id='owned', display_name='owned', provider='github', registration_id='old',
                actual_state='starting', desired_state='running', current_operation='op', host_id='worker')
    operations = SimpleNamespace(progress=lambda op: {})
    service = SimpleNamespace(operations=operations)
    flow = SimpleNamespace(service=service, _provider=lambda spec: provider,
        _records=lambda *args, **kw: records, _ref=lambda spec: 'owned',
        _runtime=lambda spec: SimpleNamespace(status=lambda ref: SimpleNamespace(exists=True, running=running)))
    with pytest.raises(RuntimeError, match='held'):
        recover_registration(flow, spec, {'operation_id': 'op'})


def test_deleted_registration_is_replaced_once_without_recreating_storage(world, monkeypatch):
    import providers
    service, executor, reconciler = world
    service.scale_up(GH)
    converge(service, reconciler)
    spec = live(service)[0]
    operation, _ = service.operations.open('start', runner_id=spec['runner_id'])
    service.specs.update(spec['runner_id'], spec['spec_version'], actual_state='starting',
                         current_operation=operation['operation_id'])
    spec = service.specs.get(spec['runner_id'])
    provider = providers.by_key('github')
    monkeypatch.setattr(provider, 'registration', lambda *args:
                        (SimpleNamespace(token='test-token', replace=True), None))
    calls = []
    flow = SimpleNamespace(service=service, _provider=lambda spec: provider, env={},
        _records=lambda *args, **kw: [], _ref=lambda spec: spec['exec_unit_ref'],
        _runtime=lambda spec: SimpleNamespace(status=lambda ref: SimpleNamespace(exists=True, running=False)),
        agent=SimpleNamespace(register=lambda *args: calls.append(args) or
                              {'registration_id': '9001', 'registration_uuid': None}))
    recovered = recover_registration(flow, spec, operation)
    assert recovered['registration_id'] == '9001'
    assert recovered['exec_unit_ref'] == spec['exec_unit_ref']
    assert recover_registration(flow, recovered, operation)['registration_id'] == '9001'
    assert len(calls) == 1


def test_windows_deleted_registration_queues_its_existing_preserving_recreate():
    import providers
    from control.recovery import queue_windows_registration_recovery
    calls = []
    spec = dict(runner_id='owned', display_name='owned', provider='github', platform='windows',
                registration_id='1', actual_state='stopped', host_id='worker')
    service = SimpleNamespace(inventory=SimpleNamespace(accepts_destructive_verbs=lambda host: True),
        recreate=lambda *args, **kw: calls.append((args, kw)))
    flow = SimpleNamespace(service=service, _provider=lambda spec: providers.by_key('github'),
        _records=lambda *args, **kw: [], _ref=lambda spec: 'owned',
        _runtime=lambda spec: SimpleNamespace(status=lambda ref: SimpleNamespace(exists=True, running=False)))
    assert queue_windows_registration_recovery(flow, spec) is True
    assert len(calls) == 1 and calls[0][1]['requested_by'] == 'registration-recovery'
