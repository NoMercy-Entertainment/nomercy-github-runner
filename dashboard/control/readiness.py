"""Cheap startup readiness from existing signed worker and forge observations."""
from datetime import datetime, timezone

import cards


def platform_readiness(service, controller):
    result = {"ready": False, "controller": bool(controller.get("running")),
              "maintenance": bool(controller.get("maintenance")),
              "desired": 0, "online": 0,
              "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    if service is None:
        return result
    healthy = {worker["host_id"] for worker in service.inventory.healthy()}
    specs = [spec for spec in service.specs.list() if spec["actual_state"] != "absent"]
    for fleet in service.fleets.list():
        if not fleet.get("available"):
            continue
        members = [spec for spec in specs if spec["fleet_id"] == fleet["fleet_id"]]
        paused = sum(spec["desired_state"] in ("stopped", "drained") for spec in members)
        wanted = [spec for spec in members if spec["desired_state"] == "running"]
        result["desired"] += max(0, fleet["desired_capacity"] - paused, len(wanted))
        result["online"] += sum(
            spec["actual_state"] in ("idle", "busy")
            and spec.get("host_id") in healthy and cards.readiness(spec)["ready"]
            for spec in wanted)
    result["ready"] = (result["controller"] and not result["maintenance"]
                       and result["desired"] == result["online"])
    return result
