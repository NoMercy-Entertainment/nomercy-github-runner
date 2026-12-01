"""Recover a deleted GitHub identity without recreating its owned storage."""
from . import retry
from .redact import remember


def queue_windows_registration_recovery(flow, spec):
    """Windows reuses its proven recreate path, retaining the data VHDX.

    Its registration pipe belongs to the job host service. An ordinary stopped
    service cannot register in place, unlike a running Linux/macOS appliance.
    """
    if (spec.get("provider") != "github" or spec.get("platform") != "windows"
            or spec.get("actual_state") not in ("idle", "busy", "stopped")
            or not spec.get("registration_id")
            or not flow.service.inventory.accepts_destructive_verbs(spec.get("host_id"))):
        return False
    provider = flow._provider(spec)
    records = flow._records(provider, spec=spec)
    if records is None or provider.record_for(spec, records) is not None:
        return False
    unit = retry.call(retry.agent_fast_for(spec), flow._runtime(spec).status, flow._ref(spec))
    if unit.exists is not True or unit.running is not False:
        return False
    records = flow._records(provider, fresh=True, spec=spec)
    if (records is None or provider.record_for(spec, records) is not None
            or any(record.get("name") == spec.get("display_name") for record in records)):
        return False
    flow.service.recreate(spec["runner_id"], requested_by="registration-recovery",
        idempotency_key=f"deleted-registration:{spec['runner_id']}:{spec['registration_id']}")
    return True


def recover_registration(flow, spec, operation):
    """Only a fresh complete forge list and stopped owned unit permit repair.

    An unavailable API, name collision or uncertain worker never authorizes
    replacement. Failure preserves the unit, storage and recorded identity;
    provisioning compensations must not run against an established runner.
    """
    if spec.get("provider") != "github" or not spec.get("registration_id"):
        return spec
    provider = flow._provider(spec)

    def mint():
        plan, error = provider.registration(
            dict(spec, registration_id=None, registration_uuid=None), flow.env)
        if plan is None or plan.replace is not True:
            raise RuntimeError(error or "GitHub supplied no replacement plan")
        return plan

    progress = flow.service.operations.progress(operation["operation_id"])
    if progress.get("registration_checked") == spec["registration_id"]:
        return spec
    records = flow._records(provider, fresh=True, spec=spec)
    if records is None:
        raise RuntimeError("registration recovery held: GitHub could not confirm the identity")
    if provider.record_for(spec, records) is None:
        if any(record.get("name") == spec.get("display_name") for record in records):
            raise RuntimeError("registration recovery held: a different GitHub ID already has this name")
        unit = retry.call(retry.agent_fast_for(spec), flow._runtime(spec).status, flow._ref(spec))
        if unit.exists is not True or unit.running is not False:
            raise RuntimeError("registration recovery held: the owned unit is not confirmed stopped")
        # Repeat after a slow guest read, and fence concurrent operator intent.
        records = flow._records(provider, fresh=True, spec=spec)
        current = flow.service.specs.get(spec["runner_id"])
        if (records is None or provider.record_for(spec, records) is not None
                or any(record.get("name") == spec.get("display_name") for record in records)
                or current.get("registration_id") != spec["registration_id"]
                or current.get("current_operation") != operation["operation_id"]
                or current.get("desired_state") != "running"):
            raise RuntimeError("registration recovery held: registration or requested state changed")

        # A durable marker prevents re-registration after a lost reply. Such
        # ambiguity needs evidence or review, never a second blind replacement.
        if progress.get("registration_attempted"):
            raise RuntimeError("registration recovery held: the earlier registration reply was lost")
        plan = retry.call(retry.FORGE_REGISTRATION, mint)
        remember(plan.token)
        flow.service.operations.merge_progress(operation["operation_id"],
            lambda value: dict(value, registration_attempted=True))
        registered = retry.call(retry.AGENT_SLOW, flow.agent.register,
                                spec["host_id"], flow._ref(spec), plan)
        if not registered.get("registration_id") or registered["registration_id"] == spec["registration_id"]:
            raise RuntimeError("GitHub replacement did not return a registration identity")
        current = flow.service.specs.get(spec["runner_id"])
        if (current.get("registration_id") != spec["registration_id"]
                or current.get("current_operation") != operation["operation_id"]):
            raise RuntimeError("registration recovery held: identity changed before recording the replacement")
        flow.service.specs.update(spec["runner_id"], current["spec_version"], **registered)
        flow.service._audit("registration-recovery", "completed", "reconciler",
            runner_id=spec["runner_id"],
            parameters={"old_registration": spec["registration_id"], **registered})
        spec = flow.service.specs.get(spec["runner_id"])
    flow.service.operations.merge_progress(operation["operation_id"],
        lambda value: dict(value, registration_checked=spec["registration_id"]))
    return spec
