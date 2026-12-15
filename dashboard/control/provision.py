"""One provisioning flow, for all six cells.

The nine steps of design section 12.4, written once. What changes from one cell
to another is which runtime adapter and which provider adapter are used, and
nothing else: both are looked up from the runner's (provider, platform) through
the service's tables. The agent and the scheduler are the same for every cell.
A test runs the flow against all six cells and asserts the identical sequence,
and another reads this file and fails on any branch that names a platform or a
forge.

The steps, in the order they run:

    1-2  collected and validated by RunnerService.plan()      (already done)
    3    place          pick a healthy worker of the right kind
    4    create_unit    the runtime creates the unit and its storage
    5    mint_token     the provider mints a short-lived registration token
    6    register       the agent registers the runner with that token
    7-8  verify_online  the agent says ready AND the forge shows it online
    9    on failure, the compensations of 12.5 run in reverse

The reconciler drives this in two of its passes: `provision` is steps 3-4 and
`register` is steps 5-8, so no single pass holds everything up for the minutes
a real registration takes. Each half compensates for its own failures before
returning, so a failure leaves nothing behind - which is NFR-8's "no half
instances", and T-0308 extends it to crashes.

**A crash leaves nothing behind (T-0308).** Every step that creates something
outside records its intent first, as design 12.5 lists: the worker before the
unit is built on it, and the forge's ids the moment the agent confirms them.
The unit's name is derived from the runner_id, so a controller that died after
creating it can find it again. Re-running `provision` after such a crash adopts
the unit rather than failing to create a second one with the same name, and a
runner left mid-creation past its deadline is swept by `abandon`, which runs
the same compensations the flow runs for an ordinary failure.

**The registration token goes nowhere but the agent.** It is not logged, not
put in an operation's trace or result, not stored on the spec, and every error
message is scrubbed of it by value before it leaves this module. A test mints a
sentinel token and searches every table and all captured output for it.
"""
from typing import Any, Callable, Mapping, Optional, Protocol

import time

import providers

from . import cpusets, placement, retry
from .service import Refused, forget_adoption
from .redact import redact
from .retry import (AGENT_SLOW, FORGE_DELETE, FORGE_DRAIN,
                    FORGE_REGISTRATION, FORGE_STATUS)

#: The flow's own steps, in order. Asserted by test.
STEPS = ("place", "create_unit", "mint_token", "register", "verify_online")

#: Design 12.5: what undoes the work up to and including a failed step, in the
#: order it must run. Every compensation is safe when there is nothing to undo
#: - that is why 12.5 insists on "safe if absent" - so the failed step is
#: compensated as well as the ones before it: a create that died half-way may
#: have left half a unit.
#:
#:   place          - nothing was made
#:   create_unit    - the unit, possibly partial
#:   mint_token     - a token is short-lived and needs no undoing; the unit does
#:   register       - the forge record, then the unit
#:   verify_online  - "as above": the same two
COMPENSATIONS = {
    "place": (),
    "create_unit": ("remove_unit",),
    "mint_token": ("remove_unit",),
    "register": ("deregister", "remove_unit"),
    "verify_online": ("deregister", "remove_unit"),
}

#: Which worker kind hosts which platform; one table, in placement.py.
WORKER_KIND = placement.WORKER_KIND

#: How long one reading of a forge's runner list serves every runner that
#: pass looks at. Shorter than the shortest pass interval, so a pass reads
#: once and the next pass reads again.
FORGE_WINDOW = 10


class Agent(Protocol):
    """The platform-neutral channel to a worker. Phase 3 builds the real one."""

    def register(self, host_id: str, ref: Any, plan: Any) -> Mapping: ...
    def deregister(self, host_id: str, ref: Any) -> None: ...
    def drain(self, host_id: str, ref: Any) -> None: ...
    def cancel_drain(self, host_id: str, ref: Any) -> None: ...
    def ready(self, host_id: str, ref: Any) -> bool: ...
    #: Whether the unit's process is running at all. Raises when the agent
    #: cannot tell: a drain is proven by the process having gone, and an
    #: agent that did not answer has proven nothing.
    def running(self, host_id: str, ref: Any) -> bool: ...


class Forges(Protocol):
    """The forge side: what it knows about runners, and deleting a record."""

    def records(self, provider: Any) -> Optional[list]: ...
    def delete(self, provider: Any, registration_id: str) -> bool: ...
    def drain(self, provider: Any, spec: Mapping) -> None: ...
    def cancel_drain(self, provider: Any, spec: Mapping) -> None: ...


class StepFailed(Exception):
    """A step failed and its compensations have run.

    Carries what was undone so the reconciler can clear the references to
    things that no longer exist - a failed runner pointing at a unit that was
    removed would send the next `remove` looking for it.

    Compensation failures are collected, not swallowed. A compensation that
    could not run is the one fact an operator most needs: it is where
    something was left behind.
    """

    def __init__(self, step, message, compensated=(), compensation_errors=()):
        self.step = step
        self.compensated = tuple(compensated)
        self.compensation_errors = tuple(compensation_errors)
        detail = f"{step}: {message}"
        if self.compensation_errors:
            detail += ("; could not undo: "
                       + "; ".join(self.compensation_errors))
        super().__init__(detail)

    @property
    def removed_unit(self):
        return "remove_unit" in self.compensated

    @property
    def deregistered(self):
        return "deregister" in self.compensated


class NoWorker(Exception):
    pass


class RollbackHeld(StepFailed):
    """Rollback could end a job or discard unconfirmed registration state."""
    rollback_held = True

    def __init__(self, *args, retry_preflight=False, **kwargs):
        self.retry_preflight = retry_preflight
        super().__init__(*args, **kwargs)


class ProvisioningFlow:
    """The real executor behind the reconciler.

    `sleep` and `verify_timeout` are injectable so the wait for a runner to
    come online can be tested without waiting.
    """

    def __init__(self, service, agent: Agent, forges: Forges, env=None,
                 verify_timeout=120, verify_interval=5,
                 sleep: Optional[Callable[[float], None]] = None):
        self.service = service
        self.agent = agent
        self.forges = forges
        self.env = env or {}
        self.verify_timeout = verify_timeout
        self.verify_interval = verify_interval
        if sleep is None:
            import time
            sleep = time.sleep
        self.sleep = sleep
        #: What the flow did, in order, for the tests that assert the order.
        self.trail = []
        #: runner_id -> what the forge last said of it in `observe`.
        self.forge_words = {}
        #: runner_id -> the label names the forge's own record lists for it,
        #: or None when the last read said nothing about labels (T-1803).
        self.forge_labels = {}
        #: One reading of each forge's runner list, for the runners of one
        #: pass. See `_records` for why.
        self._forge_records = {}
        self._forge_read_at = {}
        self.registration_health = None
        self.forge_observed_at = {}
        self._observed_at = {}

    # ---- the two adapters, looked up per cell ------------------------------

    def _runtime(self, spec, host_id=None):
        """The cell's runtime, bound to the runner's worker - `host_id` when
        the caller knows it before the spec records it, as the steps of one
        pass do."""
        if host_id and not spec.get("host_id"):
            spec = dict(spec, host_id=host_id)
        return self.service.runtime(spec)

    def _provider(self, spec):
        return providers.by_key(spec["provider"])

    def _ref(self, spec, handle=None):
        from runtime.base import ExecUnitKind, ExecUnitRef
        from .service import EXEC_KINDS
        return ExecUnitRef(kind=ExecUnitKind(EXEC_KINDS[spec["platform"]]),
                           handle=handle or spec["exec_unit_ref"],
                           runner_id=spec["runner_id"])

    # ---- steps 3-4 ----------------------------------------------------------

    def provision(self, spec, on_placed=None):
        """Place the runner and create its unit. Returns what the reconciler
        records: the unit's handle and the worker it is on.

        `on_placed` is called with the chosen worker before the unit is built
        on it - 12.5's "recorded before" for placement. Without it, a crash
        after the unit was created would leave the next attempt free to place
        the runner somewhere else, orphaning the unit on the first worker.
        """
        state = {"host_id": spec.get("host_id"), "ref": None}
        hooks = {"place": (lambda: on_placed(state["host_id"]))
                 if on_placed else None}
        return self._run(spec, ("place", "create_unit"), state,
                         lambda: {"exec_unit_ref": state["ref"].handle,
                                  "host_id": state["host_id"]}, hooks)

    def placement(self, spec):
        """(host_id, None) or (None, why): where this runner would go now.
        The reconciler asks before moving a runner out of `planned`, so one
        with nowhere to go waits there instead of failing (T-1502)."""
        kind = WORKER_KIND[spec["platform"]]
        workers = self.service.inventory.healthy(kind=kind)
        hosts = {w["host_id"] for w in workers}
        placed = [self.service.reserved_spec(s) for s in self.service.specs.list()
                  if s.get("host_id") in hosts and s["actual_state"] != "absent"]
        return placement.choose(
            self.service.for_placement(spec, self.service.effective_spec(spec)),
            workers, placed)

    def _step_place(self, spec, state):
        """Scheduler.place(): a healthy worker of the right kind and
        architecture with room, the least loaded first. A runner already
        placed keeps its worker, because its storage is there."""
        if state["host_id"]:
            return
        host_id, why = self.placement(spec)
        if host_id is None:
            raise NoWorker(why)
        state["host_id"] = host_id

    def _step_create_unit(self, spec, state):
        """Create the unit - or adopt it, if a previous attempt already did.

        The name comes from the runner_id, so a unit by that name IS this
        runner's. After a crash between creating it and recording it, the
        next attempt finds it here instead of failing on a name already in
        use, and the runner converges rather than being failed for a
        collision with itself.
        """
        from store import storage
        runtime = self._runtime(spec, state["host_id"])
        name = storage.unit_name(spec["runner_id"])
        ref = self._ref(spec, handle=name)
        try:
            existing = retry.call(retry.agent_fast_for(spec), runtime.status, ref)
        except Exception as error:
            raise RollbackHeld("create_unit", f"worker status is unknown; preserving registration and storage: {error}", retry_preflight=True) from None
        exists = getattr(existing, "exists", None)
        if exists is True:
            state["ref"] = ref
            return
        if exists is not False:
            raise RollbackHeld("create_unit", "worker has not proven the previous unit absent; preserving registration and storage", retry_preflight=True)
        if spec.get("adopt_unit"):
            # An adoption drives the unit that was already there. The worker
            # has just said there is no unit, so there is nothing left to
            # adopt and this runner is built from its fleet's image like any
            # other - the alternative is asking a worker, for ever, to adopt
            # something that is gone (2026-09-20).
            # Ended the one way an adoption ends, so this runner also
            # takes the name its fleet gives rather than keeping the one the
            # unit it was adopted from happened to carry.
            forget_adoption(self.service.specs, spec)
            spec = self.service.specs.get(spec["runner_id"])
        self._void_registration(spec)
        spec = self.service.specs.get(spec["runner_id"])
        # `state["host_id"]` is the first point a pinned platform's window
        # can be computed at all: place, just above, is what determines it,
        # and effective_spec leaves cpu_limit alone without one
        # (finding 1, 2026-09-23). Recorded now, on the spec itself, not
        # only in the dict handed to `runtime.create` below - the same
        # "recorded before" 12.5 already asks for `host_id` itself
        # (`on_placed`), so a later read of this runner (a recreate's "keep
        # my own window", another runner's occupancy, the dashboard's card)
        # sees the window it actually got, not none at all.
        unit = self.service.effective_spec(spec, host_id=state["host_id"])
        if unit.get("cpu_limit") != spec.get("cpu_limit"):
            self.service.specs.update(spec["runner_id"], spec["spec_version"],
                                      cpu_limit=unit["cpu_limit"])
            spec = self.service.specs.get(spec["runner_id"])
        fleet = self.service.fleets.get(spec.get("fleet_id")) or {}
        if self.service._pinned_width(fleet, spec) is not None and not cpusets.is_cpuset(unit.get("cpu_limit")):
            # The backstop (2026-09-23): unreachable today - effective_spec
            # above either returns a real window or raises - but a pinned
            # platform's unit must never be created without one, whatever a
            # future change might otherwise let slip through silently with
            # the full host's cores instead of the one it was promised.
            raise Refused(f"provision refuses: {spec['platform']} pins a "
                          f"CPU window and {spec['runner_id']} has none")
        # The same kind of backstop for GitHub #5: plan, add and recreate
        # already refuse a Linux or Windows runner with no CPU or memory
        # limit, and this holds for any path that reaches creation anyway.
        why = self.service.unit_limits_problem(unit)
        if why:
            raise Refused(why)
        unit["name"] = name
        unit["storage"] = storage.names(spec["runner_id"], spec["platform"])
        unit["host_id"] = state["host_id"]
        state["ref"] = retry.call(AGENT_SLOW, runtime.create, unit)

    # ---- steps 5-8 ----------------------------------------------------------

    def register(self, spec, on_registered=None):
        """Mint a token, register with it, and wait until the runner is up
        and the forge agrees. Returns the forge's identifiers for it.

        `on_registered` is called with those identifiers as soon as the agent
        confirms them, before the wait for the runner to come online - 12.5's
        "registration_id written with the agent's confirmation". A crash during
        the wait then leaves a runner whose forge record can be found and
        deleted by id, rather than one nobody can attribute.
        """
        state = {"host_id": spec.get("host_id"), "ref": self._ref(spec),
                 "plan": None, "registration": {}}
        if spec.get("current_operation"):
            progress = self.service.operations.merge_progress(spec["current_operation"],
                lambda progress: {"registration_attempted": False, **progress})
            if progress.get("registration_retry_used"):
                state["retry"] = progress
        hooks = {"register": (lambda: on_registered(
            dict(state["registration"]))) if on_registered else None}
        steps = ("mint_token", "register", "verify_online")
        still = self._still_registered(spec)
        if still is None:
            # Nothing was done, so nothing is compensated.
            raise StepFailed(
                "mint_token", "the forge could not be asked whether "
                f"registration {spec.get('registration_id')} still exists; "
                "not registering again blind - that would strand it")
        if still:
            # Only the incomplete steps (T-1303). A repair of a runner that
            # failed after it was registered finds its record still at the
            # forge; registering again would make a second record and strand
            # this one. So it only waits for it to come online.
            state["registration"] = {
                "registration_id": str(spec.get("registration_id") or ""),
                "registration_uuid": spec.get("registration_uuid")}
            existing = retry.call(retry.agent_fast_for(spec), self._runtime(spec).status, self._ref(spec))
            if getattr(existing, "exists", None) is True and getattr(existing, "running", None) is False:
                # A failed registration can retain a deliberately stopped
                # unit. Repair must resume that unit before waiting for its
                # existing forge identity, without registering it twice.
                self.start(spec)
            steps = ("verify_online",)
        else:
            # The forge was successfully read and no longer has this ID.
            # Retained unit credentials must be replaced; presenting the old
            # spec ID to the provider would make its plan reuse a deleted one.
            spec = dict(spec, registration_id=None, registration_uuid=None)
        return self._run(spec, steps, state,
                         lambda: dict(state["registration"]), hooks)

    def _still_registered(self, spec):
        """Whether the registration this spec records is still a record at
        the forge: True, False, or None when the forge could not be asked.
        A spec that records no registration has none to find."""
        if not (spec.get("registration_id") or spec.get("registration_uuid")):
            return False
        provider = self._provider(spec)
        records = self._records(provider)
        if records is None:
            return None
        return provider.record_for(spec, records) is not None

    def _void_registration(self, spec):
        """A unit about to be made carries none of the old one's registration.

        The record this spec names belongs to the unit being replaced. Left
        in place, the register step finds it still at the forge, takes it for
        this runner and waits for a container that is gone to come online -
        which is a wait that can only end at the deadline (2026-09-20). So
        the record is deleted before the spec stops naming it. A busy or
        unreadable record, or a failed deletion, holds replacement while
        preserving the identity needed to recover it.
        """
        if not (spec.get("registration_id") or spec.get("registration_uuid")):
            return
        provider = self._provider(spec)
        try:
            self._delete_record_instead(
                provider, spec, provider.deregistration(spec),
                RuntimeError("the unit it belonged to is being replaced"))
        except Exception as error:
            raise RollbackHeld("create_unit", f"previous registration could not be safely removed; preserving identity and storage: {error}", retry_preflight=True) from None
        fresh = self.service.specs.get(spec["runner_id"])
        self.service.specs.update(fresh["runner_id"], fresh["spec_version"],
                                  registration_id=None,
                                  registration_uuid=None)

    def _step_mint_token(self, spec, state):
        provider = self._provider(spec)

        def mint():
            # Raising inside the retried call is what lets a transient failure
            # be retried at all: `registration` reports failure as (None,
            # reason), which the retry loop would otherwise take as an answer.
            from .federation_provision import registration_for
            requested = registration_for(self.service, spec)
            if requested is not None:
                return requested
            plan, error = provider.registration(spec, self.env)
            if plan is None:
                raise RuntimeError(error or "no registration plan")
            return plan

        plan = retry.call(FORGE_REGISTRATION, mint)
        state["plan"] = plan
        # Kept only so every later error message in this call can be scrubbed
        # of it by value. `state` is local to one call and dies with it; the
        # redaction registry keeps the value, never the plan, so a record
        # written elsewhere is masked too (T-1801).
        state["secret"] = plan.token
        from .redact import remember
        remember(plan.token)

    def _step_register(self, spec, state):
        # Minting a new token can take a minute. Check the name and intent
        # again immediately before dispatching a replacement registration.
        if "retry" in state and not self._retry_safe(spec, state["retry"]):
            raise RollbackHeld("register", "registration retry no longer safe; preserving unit")
        state["registration_attempted"] = True
        state["registration_attempted_at"] = at = time.time()
        if spec.get("current_operation"):
            self.service.operations.merge_progress(spec["current_operation"],
                lambda progress: dict(progress, registration_attempted=True,
                                      registration_attempted_at=at))
        result = retry.call(AGENT_SLOW, self.agent.register,
                            state["host_id"], state["ref"],
                            state["plan"]) or {}
        state["registration"] = {
            "registration_id": str(result.get("registration_id") or ""),
            "registration_uuid": result.get("registration_uuid"),
        }
        from .federation_provision import registration_consumed
        registration_consumed(self.service, spec)
        # What was asked for, kept to compare with what the forge then shows
        # (T-0902). Labels and group only - not the token.
        state["expect"] = {"labels": state["plan"].labels,
                           "runner_group": state["plan"].runner_group}
        # The plan has done its one job; nothing after this step needs it.
        state["plan"] = None

    def _step_verify_online(self, spec, state):
        """Ready means both: the agent says the process is up, AND the forge
        shows the runner online. Either alone has already been wrong on this
        fleet - the macOS runner's process was healthy for hours while the
        forge showed it offline."""
        provider = self._provider(spec)
        probe = dict(spec, **state["registration"])
        waited = 0
        while True:
            if self._ready(state["host_id"], state["ref"], spec):
                # Asked afresh every time round: this loop is waiting for
                # the forge to change its mind, and a remembered answer
                # would make it wait for something it could never see.
                records = self._records(provider, fresh=True)
                seen = provider.job_state(probe, records)
                if seen in (providers.IDLE, providers.BUSY):
                    # Online. Whether it registered with what the fleet
                    # asked for is a separate question, answered here and
                    # recorded rather than failed on: a runner with a wrong
                    # label still works, it just takes the wrong jobs, and
                    # that has to be visible (T-0902).
                    drift = provider.registration_drift(
                        state.get("expect") or {},
                        provider.record_for(probe, records))
                    if drift:
                        state["registration"]["drift"] = drift
                    return
            if waited >= self.verify_timeout:
                raise TimeoutError(
                    f"not online within {self.verify_timeout}s: the agent "
                    f"and the forge did not both report it ready")
            self.sleep(self.verify_interval)
            waited += self.verify_interval

    def _ready(self, host_id, ref, spec=None):
        """The agent's answer, or False when it could not give one. An agent
        that did not answer has not said the runner is ready."""
        try:
            return bool(retry.call(retry.agent_fast_for(spec), self.agent.ready, host_id,
                                   ref))
        except Exception:               # noqa: BLE001
            return False

    def begin_pass(self):
        """A pass is starting: forget what the forges said during the last
        one. The window in `_records` is a safety net for callers outside a
        pass; this is the real boundary, and it keeps the freshness of an
        observation tied to the pass it belongs to rather than to a clock."""
        self._forge_records.clear()
        self._forge_read_at.clear()

    def _records(self, provider, fresh=False, spec=None):
        """The forge's runner list, or None - unknown - when it could not be
        read. Never the last list that did arrive: 17.2.

        Read once for all the runners a pass looks at, except where a caller
        asks for it `fresh` - a loop waiting for the forge to change its
        mind must not be served a remembered answer. Asking per runner is
        how a token's hour is spent - fifteen runners on a pass every fifteen
        seconds is 3600 calls an hour against a limit shared with everything
        else - and GitHub answered 403 for it, which made every card on the
        page read `unknown` (2026-09-20). The window is shorter than a pass,
        and a failure is never kept: 17.2 is about not serving a stale list
        when the forge cannot be asked, not about two reads a second apart.
        """
        key = getattr(provider, "key", str(provider))
        if self.registration_health is not None and self.registration_health.active:
            records, captured = (self.registration_health.read(provider, spec=spec) if fresh
                                 else self.registration_health.snapshot(provider, spec=spec))
            self._observed_at[key] = captured
            return records
        self._observed_at.pop(key, None)
        age = time.monotonic() - self._forge_read_at.get(key, -FORGE_WINDOW)
        if not fresh and age < FORGE_WINDOW and key in self._forge_records:
            return self._forge_records[key]
        try:
            records = retry.call(FORGE_STATUS, self.forges.records, provider)
        except Exception:               # noqa: BLE001
            records = None
        if records is None:
            self._forge_records.pop(key, None)
            self._forge_read_at.pop(key, None)
            return None
        self._forge_records[key] = records
        self._forge_read_at[key] = time.monotonic()
        return records

    # ---- running steps, and undoing them ------------------------------------

    def _run(self, spec, steps, state, result, hooks=None):
        hooks = hooks or {}
        for step in steps:
            self.trail.append(step)
            try:
                getattr(self, f"_step_{step}")(spec, state)
                if hooks.get(step):
                    # The record of what this step made, written before the
                    # next step starts. If this write fails, the step is
                    # treated as failed and undone: something made that
                    # nothing has recorded is the thing to avoid.
                    hooks[step]()
            except RollbackHeld:
                raise
            except Exception as error:          # noqa: BLE001
                token = state.get("secret")
                try:
                    compensated, errors = self._compensate(spec, step, state)
                except RollbackHeld as held:
                    raise RollbackHeld(step, redact(f"{error}; {held}", token)) from None
                raise StepFailed(step, redact(str(error), token),
                                 compensated,
                                 [redact(e, token) for e in errors]) \
                    from None
        return result()

    def compensations(self, spec, failed_step):
        """What undoes the work up to and including a failed step.

        Nothing, for a runner that was adopted (T-0802). A compensation
        undoes what this flow did, and for an adopted runner the flow made
        nothing: the unit was serving before the controller knew it and the
        forge's record is older still. Removing it is not an undo, it is a
        deletion of someone else's work - which is exactly what happened to
        two live runners before this rule existed.
        """
        if (spec or {}).get("adopt_unit"):
            return ()
        return COMPENSATIONS[failed_step]

    def _compensate(self, spec, failed_step, state):
        return self._undo(spec, self.compensations(spec, failed_step), state)

    def _undo(self, spec, actions, state):
        """Run compensations in order. **A unit is never removed after its
        deregistration failed** (T-0903): the unit is where the runner's own
        credentials are, and with the record still at the forge, removing it
        is what strands a registration for good. Both are left, and the error
        says so - a half instance that can still be cleaned up, rather than
        an orphan that cannot."""
        if actions:
            try:
                self._rollback_preflight(spec, state)
            except RollbackHeld:
                raise
            except Exception as error:
                raise RollbackHeld("rollback", f"safety preflight could not complete: {error}") from None
        done, errors = [], []
        for action in actions:
            if action == "remove_unit" and any(
                    e.startswith("deregister:") for e in errors):
                self.trail.append("skip:remove_unit")
                errors.append("remove_unit: not run - the forge record is "
                              "still there, and the unit is kept so it can "
                              "still be removed")
                continue
            self.trail.append(f"undo:{action}")
            try:
                getattr(self, f"_undo_{action}")(spec, state)
                done.append(action)
            except Exception as e:              # noqa: BLE001
                errors.append(f"{action}: {e}")
        return done, errors

    def _rollback_preflight(self, spec, state):
        """Prove rollback safe before the first deregistration or removal."""
        from store import storage
        ref = state.get("ref")
        target = dict(spec, host_id=state.get("host_id") or spec.get("host_id"),
                      exec_unit_ref=(ref.handle if ref else spec.get("exec_unit_ref"))
                      or storage.unit_name(spec["runner_id"]))
        target.update(state.get("registration") or {})
        registered = target.get("registration_id") or target.get("registration_uuid")
        if not registered and state.get("registration_attempted"):
            if not self._proven_unregistered(target, state):
                raise RollbackHeld("rollback", "registration reply is unknown; unit and storage are preserved")
            # Never registered, so it has never had a job to finish: the
            # removal may stop it, as removing a unit always does first.
            return
        if registered:
            provider = self._provider(target)
            records = self._records(provider, fresh=True)
            seen = provider.job_state(target, records)
            if records is not None and provider.record_for(target, records) is None:
                seen = providers.OFFLINE  # confirmed absent differs from an unreadable forge
            if records is None or seen not in (providers.IDLE, providers.OFFLINE):
                raise RollbackHeld("rollback", "runner is busy or forge status is unknown; registration and storage are preserved")
            if not self.quiescent(target):
                if seen != providers.IDLE or self.drain(target) is not True:
                    raise RollbackHeld("rollback", "runner has not safely drained; registration and storage are preserved")
        if not self.quiescent(target):
            raise RollbackHeld("rollback", "worker has not proven the unit stopped; unit and storage are preserved")

    #: The longest agent registration timeout is five minutes. A retry
    #: waits this long from the failed reply as well as from dispatch.
    REGISTRATION_SETTLE = 300

    def can_retry_registration(self, spec, progress):
        """One retry on the existing owned unit after a lost registration.

        A recorded identity is only observed. An adopted or lent runner
        cannot be re-registered with a fresh local replacement credential.
        """
        failed = progress.get("registration_failed_at")
        if (not isinstance(failed, (int, float)) or time.time() - failed < self.REGISTRATION_SETTLE
                or not progress.get("registration_attempted")
                or spec.get("registration_id") or spec.get("registration_uuid")
                or spec.get("desired_state") != "running" or spec.get("adopt_unit")
                or (spec.get("capabilities") or {}).get("federation_owned")
                or not spec.get("exec_unit_ref") or not spec.get("host_id")):
            return False
        try:
            unit = retry.call(retry.agent_fast_for(spec), self._runtime(spec).status, self._ref(spec))
        except Exception:
            return False
        return (unit.exists is True and type(unit.running) is bool
                and self._retry_safe(spec, progress))

    def _retry_safe(self, spec, progress):
        from .forge_health import event_marker
        from .operations import OPEN, _iso, _now
        if not self._proven_unregistered(spec, progress):
            return False
        current = self.service.specs.get(spec["runner_id"])
        operation = self.service.operations.get(spec["current_operation"])
        return (operation and operation["state"] in OPEN
                and _iso(_now()) < (operation.get("deadline_at") or "")
                and current is not None and current["spec_version"] == spec["spec_version"]
                and current["actual_state"] == "registering"
                and event_marker(current) == event_marker(spec)
                and current.get("current_operation") == spec.get("current_operation")
                and self.service.inventory.accepts_destructive_verbs(spec["host_id"]))

    def _proven_unregistered(self, target, state):
        """Whether a registration whose reply was lost provably never reached
        the forge. Only once it cannot still be in flight, and only by the
        forge listing no runner of this runner's name: a registration would
        carry that name. A forge that cannot be read, or that lists the name,
        proves nothing - the name is never used to pick a record, only to
        show there is none (2026-09-22)."""
        at = state.get("registration_attempted_at")
        if not isinstance(at, (int, float)) or time.time() - at < self.REGISTRATION_SETTLE:
            return False
        name = str(target.get("display_name") or "")
        if not name:
            return False
        records = self._records(self._provider(target), fresh=True)
        if not isinstance(records, list):
            return False
        return all(isinstance(r, dict) and isinstance(r.get("name"), str)
                   and r["name"].strip() and r["name"].casefold() != name.casefold()
                   for r in records)

    def _undo_remove_unit(self, spec, state):
        """Safe if there is no unit: that is the case 12.5 designs for.

        Falls back to the name derived from the runner_id, so a unit created
        by a call that failed or was cut off before returning its handle is
        still found and removed.
        """
        from store import storage
        from .federation_provision import retirement_safe
        retirement_safe(self.service, spec, require_absent=True)
        ref = state.get("ref")
        if ref is None and spec.get("exec_unit_ref"):
            ref = self._ref(spec)
        if ref is None:
            ref = self._ref(spec, handle=storage.unit_name(spec["runner_id"]))
        operation = (self.service.operations.get(spec["current_operation"])
                     if spec.get("current_operation") else None)
        # A replacement reuses the previous runner's work and cache. Undoing
        # this attempt must not destroy the data the earlier removal kept.
        keep_data = bool(operation and operation["verb"] in ("recreate", "repair"))
        retry.call(AGENT_SLOW, self._runtime(spec, state.get("host_id")).remove,
                   ref, keep_data=keep_data)

    def _undo_deregister(self, spec, state):
        """Safe if nothing was registered. A registration whose reply was lost
        cannot be found by id from here; the reconciler reports forge records
        with no spec rather than guessing (17.3)."""
        registration = state.get("registration") or {}
        if not registration.get("registration_id"):
            return
        self._deregister(dict(spec, **registration), state.get("ref"))

    # ---- the rest of the executor protocol ----------------------------------

    def _deregister(self, spec, ref=None):
        from .federation_provision import retirement_safe
        retirement_safe(self.service, spec)
        provider = self._provider(spec)
        plan = provider.deregistration(spec)
        if plan.via_api:
            # Forgejo: only the API can delete the record, and a removal that
            # cannot reach it must fail rather than strand the registration.
            if not retry.call(FORGE_DELETE, self.forges.delete, provider,
                              plan.registration_id):
                raise RuntimeError(
                    f"the forge did not delete registration "
                    f"{plan.registration_id}; refusing to continue rather "
                    f"than strand it")
        else:
            # GitHub: the runner deregisters itself when told to.
            try:
                retry.call(AGENT_SLOW, self.agent.deregister,
                           spec.get("host_id"), ref or self._ref(spec))
                return
            except Exception as e:              # noqa: BLE001
                own = e
            self._delete_record_instead(provider, spec, plan, own)

    def _delete_record_instead(self, provider, spec, plan, cause):
        """A runner that could not deregister itself - its unit is gone, or
        its worker is not answering, or it holds no credential to do it with
        - still has a record the forge can delete by id, needing nothing from
        the unit. Done only when the forge does not show it running a job:
        deleting the record from under one would abort it (MIG-9)."""
        if not plan.registration_id:
            raise cause
        # Asked fresh: this is the check that keeps a deletion off a
        # running job, and a list read seconds ago can already be out of
        # date.
        records = self._records(provider, fresh=True)
        seen = provider.job_state(spec, records)
        if records is not None and provider.record_for(spec, records) is None:
            seen = providers.OFFLINE
        if records is None or seen not in (providers.IDLE, providers.OFFLINE):
            raise RuntimeError(
                f"the runner could not deregister itself ({cause}) and the "
                f"forge shows it running a job or its status is unknown; "
                f"its record is not deleted")
        if not retry.call(FORGE_DELETE, self.forges.delete, provider,
                          plan.registration_id):
            raise RuntimeError(
                f"the runner could not deregister itself ({cause}) and the "
                f"forge did not delete registration {plan.registration_id}")

    def deregister(self, spec):
        self._deregister(spec)

    def abandon(self, spec):
        """Undo a creation that was interrupted and not finished in time.

        The sweep's half of 12.5: the same compensations the flow runs for an
        ordinary failure - deregister what was registered, then remove the
        unit - driven from what the spec recorded rather than from the state
        of a call that no longer exists. Returns what was done, and raises if
        any of it could not be, because a compensation that failed is where
        something was left behind.
        """
        progress = self.service.operations.progress(spec["current_operation"]) if spec.get("current_operation") else {}
        state = {"ref": None,
                 "registration_attempted": progress.get("registration_attempted",
                     spec.get("actual_state") == "registering"),
                 "registration_attempted_at": progress.get("registration_attempted_at"),
                 "registration": {
                     "registration_id": spec.get("registration_id"),
                     "registration_uuid": spec.get("registration_uuid")}}
        if spec.get("exec_unit_ref"):
            state["ref"] = self._ref(spec)
        done, errors = self._undo(spec, self.compensations(spec,
                                                           "verify_online"),
                                  state)
        if errors:
            raise StepFailed("abandon", "could not finish undoing", done,
                             errors)
        return tuple(done)

    def observe(self, spec, fresh=False):
        """What the forge says, translated into the machine's words.

        Only for runners that are serving, draining or drained; everything
        else is reported by the step that moved it. A draining runner is
        drained once `_drained` can prove it. A drained runner the forge
        shows busy took a job after all - GitHub will still send one that
        asks only for labels a drain cannot take off - and goes back to
        draining, so nothing ends it under that job. Unknown and offline are
        not observations of a serving runner: they say nothing new about the
        machine and must not be read as idle. An offline registration plus a
        fresh, healthy worker's explicit stopped-unit report can confirm an
        unexpected host shutdown, allowing desired-running units to recover.
        """
        actual = spec["actual_state"]
        if actual not in ("idle", "busy", "draining", "drained",
                          "registering"):
            return None
        provider = self._provider(spec)
        records = self._records(provider, fresh=fresh, spec=spec)
        if provider.key in self._observed_at and self._observed_at[provider.key] is None:
            self.forge_words.pop(spec["runner_id"], None)
            self.forge_labels.pop(spec["runner_id"], None)
            self.forge_observed_at.pop(spec["runner_id"], None)
            return None
        seen = provider.job_state(spec, records)
        # What the forge said, kept for the reconciler to record as an
        # observation: readiness needs it, not only the machine (T-1803).
        self.forge_words[spec["runner_id"]] = seen
        if provider.key in self._observed_at:
            self.forge_observed_at[spec["runner_id"]] = self._observed_at.get(provider.key)
        if records is not None:
            self.forge_labels[spec["runner_id"]] = provider.record_labels(
                provider.record_for(spec, records))
        if actual == "registering":
            # A registration interrupted during the wait to come online. If
            # the forge now shows the runner and the agent says it is up, the
            # wait is over: that is the observed `registering -> idle` edge,
            # and the runner converges to healthy instead of being swept.
            if not spec.get("registration_id"):
                return None
            if seen not in (providers.IDLE, providers.BUSY):
                return None
            ready = self._ready(spec.get("host_id"), self._ref(spec), spec)
            return "idle" if ready else None
        if actual == "draining":
            return "drained" if self._drained(spec, provider, seen) else None
        if actual == "drained":
            return "draining" if seen == providers.BUSY else None
        if (actual in ("idle", "busy") and spec.get("desired_state") == "running"
                and not spec.get("current_operation")
                and (seen == providers.OFFLINE or (records is not None
                     and provider.record_for(spec, records) is None))
                and self._observed_shutdown(spec, provider)):
            return "stopped"
        if seen == providers.BUSY:
            return "busy"
        if seen == providers.IDLE:
            return "idle"
        return None

    def _observed_shutdown(self, spec, provider):
        """A host reboot is down only with fresh agreement from both sides."""
        if not self.service.inventory.accepts_destructive_verbs(spec.get("host_id")):
            return False
        try:
            unit = retry.call(retry.agent_fast_for(spec), self._runtime(spec).status, self._ref(spec))
        except Exception:
            return False
        if unit.exists is not True or unit.running is not False:
            return False
        # Capture forge agreement after the potentially slow worker read.
        # Routine health can advance while a slow worker or its storage is
        # answering; a stamp from before that wait is rejected by the atomic
        # observation fence.
        records = self._records(provider, fresh=True, spec=spec)
        seen = provider.job_state(spec, records)
        self.forge_words[spec["runner_id"]] = seen
        if provider.key in self._observed_at:
            self.forge_observed_at[spec["runner_id"]] = self._observed_at[provider.key]
        if records is None:
            return False
        if provider.record_for(spec, records) is None:
            if not spec.get("registration_id") or any(
                    record.get("name") == spec.get("display_name") for record in records):
                return False
            # A complete fresh list proves deletion; the stopped worker above
            # independently proves that no listener is still serving this ID.
            self.forge_words[spec["runner_id"]] = providers.OFFLINE
            return True
        if seen != providers.OFFLINE:
            return False
        return True

    def observe_fresh(self, spec):
        return self.observe(spec, fresh=True)

    def recover_missing(self, spec):
        from .recovery import queue_windows_registration_recovery
        return queue_windows_registration_recovery(self, spec)

    def start(self, spec):
        """Started, and in service. The runtime undoes on the worker what a
        drain did there; a runner drained at its forge is put back there as
        well. A restart of a busy runner is drain, stop, start, and without
        this it would come back unable to take a job."""
        retry.call(AGENT_SLOW, self._runtime(spec).start, self._ref(spec))
        provider = self._provider(spec)
        if provider.drain_plan(spec).via_forge:
            retry.call(FORGE_DRAIN, self.forges.cancel_drain, provider, spec)

    def start_step(self, spec, operation, resume=False):
        """Advance a persisted start; cold guests never hold the whole pass."""
        runtime = self._runtime(spec)
        step = getattr(runtime, "resume_step" if resume else "start_step", None)
        if step is None:
            (self.cancel_drain if resume else self.start)(spec)
            return True
        from .recovery import recover_registration
        spec = recover_registration(self, spec, operation)
        complete = retry.call(retry.agent_fast_for(spec), step,
                              self._ref(spec), operation["operation_id"])
        if complete:
            provider = self._provider(spec)
            if provider.drain_plan(spec).via_forge:
                retry.call(FORGE_DRAIN, self.forges.cancel_drain, provider, spec)
        return complete

    def resume_step(self, spec, operation):
        return self.start_step(spec, operation, resume=True)

    def stop(self, spec):
        retry.call(AGENT_SLOW, self._runtime(spec).stop, self._ref(spec))

    def quiescent(self, spec):
        """A fresh worker answer fences every destructive controller step."""
        from .federation_provision import retirement_safe
        try:
            retirement_safe(self.service, spec)
        except Exception:
            return False
        if not spec.get("host_id"):
            return True
        from store import storage
        ref = self._ref(spec, handle=spec.get("exec_unit_ref") or
                        storage.unit_name(spec["runner_id"]))
        try:
            return retry.call(AGENT_SLOW, self.agent.running,
                              spec["host_id"], ref) is False
        except Exception:
            return False

    # ---- drain (OPEN-7) -----------------------------------------------------

    def drain(self, spec):
        """Stop the runner taking jobs, where its provider says, and report
        whether it is drained already: True only when that is proven, so the
        reconciler moves it to `drained` on evidence and not because the
        machine last saw it idle. Asked again on every pass while it is
        draining, so every layer of it is idempotent.

        GitHub's runner cancels its job on SIGTERM, so it is drained at
        GitHub; forgejo-runner finishes its job on SIGTERM, so it is drained
        on its worker (`DrainPlan`).
        """
        provider = self._provider(spec)
        if provider.drain_plan(spec).via_forge:
            records = self._records(provider, fresh=True)
            if (records is not None and spec.get("registration_id")
                    and provider.record_for(spec, records) is None):
                # A deleted registration cannot join the drain group. It is
                # safe to continue only after the worker independently confirms
                # the unit stopped; deletion alone never proves a job ended.
                return retry.call(AGENT_SLOW, self.agent.running,
                                  spec.get("host_id"), self._ref(spec)) is False
            retry.call(FORGE_DRAIN, self.forges.drain, provider, spec)
        else:
            # This waits for asynchronous maintenance completion, including
            # native watcher/storage teardown. A short read deadline would
            # abandon that work and retry while its original request runs.
            retry.call(AGENT_SLOW, self.agent.drain, spec.get("host_id"),
                       self._ref(spec))
        seen = provider.job_state(spec, self._records(provider, fresh=True))
        if provider.drain_plan(spec).via_forge and seen == providers.IDLE:
            # The forge gate is confirmed before idle is sampled. Only then
            # can stopping the listener avoid cancelling a running job.
            retry.call(AGENT_SLOW, self._runtime(spec).stop, self._ref(spec))
        return self._drained(spec, provider, seen)

    def _drained(self, spec, provider, seen=None):
        """Whether the runner has no job and will take none - proven, never
        assumed. The forge must show it without a job: idle, or offline,
        which a runner that has exited is. Unknown proves nothing. A runner
        drained on its worker must also have stopped: its runner exits once
        its job is done, and a process still up may still be finishing one
        the forge has stopped reporting - offline is also what a network
        break mid-job looks like."""
        if seen is None:
            seen = provider.job_state(spec, self._records(provider))
        if seen not in (providers.IDLE, providers.OFFLINE):
            return False
        try:
            running = retry.call(AGENT_SLOW, self.agent.running,
                                 spec.get("host_id"), self._ref(spec))
        except Exception:               # noqa: BLE001 - unknown is not down
            return False
        return running is False

    def cancel_drain(self, spec):
        """Back into service from `drained`, where its provider drained it:
        the forge gives it jobs again, or its unit is started again."""
        provider = self._provider(spec)
        if provider.drain_plan(spec).via_forge:
            retry.call(AGENT_SLOW, self._runtime(spec).start, self._ref(spec))
            retry.call(FORGE_DRAIN, self.forges.cancel_drain, provider, spec)
        else:
            retry.call(AGENT_SLOW, self.agent.cancel_drain,
                       spec.get("host_id"), self._ref(spec))

    def remove(self, spec, keep_data=False):
        """Remove the unit, by the handle the spec records or - when it
        records none - by the name every unit of this runner has.

        A create that failed before it could say what it made still made
        something: the first Windows unit left its directory tree behind,
        its compensation having failed too, and with no handle recorded
        nothing would ever have removed it. The name comes from the
        runner_id alone (15.1), so asking for it is safe: the worst case is
        that there is nothing by that name, which every runtime treats as
        done.
        """
        from store import storage
        from .federation_provision import retirement_safe
        retirement_safe(self.service, spec, require_absent=True)
        if spec.get("exec_unit_ref"):
            ref = self._ref(spec)
        elif spec.get("host_id"):
            ref = self._ref(spec, handle=storage.unit_name(spec["runner_id"]))
        else:
            return                      # never placed: nothing anywhere
        retry.call(AGENT_SLOW, self._runtime(spec).remove, ref,
                   keep_data=keep_data)

    def clear_cache(self, spec):
        """One clear, whatever the runtime (T-1602): what each scope freed,
        what each failing scope said, usage before and after, and whether
        any of it was measured. A scope that failed does not hide the ones
        that did not, and "could not measure" is never reported as zero."""
        freed = retry.call(AGENT_SLOW, self._runtime(spec).clear_cache,
                           self._ref(spec), spec.get("cache_policy") or {})
        get = (freed.get if isinstance(freed, dict)
               else lambda k, d=None: getattr(freed, k, d))
        errors = dict(get("errors", {}) or {})
        measured = bool(get("measured", False))
        return {"per_scope": dict(get("per_scope", {}) or {}),
                "errors": errors,
                "total_bytes": get("total_bytes", 0) if measured else None,
                "measured": measured,
                "before": get("before"), "after": get("after"),
                "partial": bool(errors)}
