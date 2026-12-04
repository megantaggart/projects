"""Pure capacity-aware folder allocation; operational paths stay in private input."""
from pathlib import PurePosixPath


def relative(value):
    if (not isinstance(value, str) or not value or PurePosixPath(value).is_absolute()
            or any(c in value for c in "\\\r\n\x00")
            or any(p in {"", ".", ".."} for p in value.split("/"))):
        raise ValueError("Invalid NAS-relative assignment")
    return tuple(value.split("/"))


def allocate(units, drives):
    """Balance disjoint complete files/folders without exceeding per-disk budgets."""
    if not units or not drives:
        raise ValueError("Source units and disk budgets are required")
    parts = sorted(relative(unit["path"]) for unit in units)
    if any(after[:len(before)] == before for before, after in zip(parts, parts[1:])):
        raise ValueError("Overlapping or duplicate source units")
    state = {}
    for drive in drives:
        key, capacity = drive["disk_id"], drive["budget_bytes"]
        if key in state or type(capacity) is not int or capacity <= 0:
            raise ValueError("Distinct disks and positive byte budgets required")
        state[key] = {"disk_id": key, "budget_bytes": capacity, "assigned_bytes": 0, "source_paths": []}
    for unit in units:
        if type(unit.get("bytes")) is not int or unit["bytes"] < 0:
            raise ValueError("Nonnegative integer source sizes required")
    for unit in sorted(units, key=lambda item: (-item["bytes"], item["path"])):
        options = [disk for disk in state.values()
                   if disk["assigned_bytes"] + unit["bytes"] <= disk["budget_bytes"]]
        if not options:
            raise ValueError("Source unit does not fit; split its directory into smaller complete units")
        chosen = min(options, key=lambda disk: (disk["assigned_bytes"] / disk["budget_bytes"],
                                                -disk["budget_bytes"], disk["disk_id"]))
        chosen["source_paths"].append(unit["path"])
        chosen["assigned_bytes"] += unit["bytes"]
    for disk in state.values():
        disk["source_paths"].sort()
    return list(state.values())
