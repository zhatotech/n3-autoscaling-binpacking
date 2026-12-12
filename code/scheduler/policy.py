"""Pure, deterministic B1 placement policy; no Kubernetes dependency."""
from dataclasses import dataclass
from typing import Optional, Sequence

DECISION_SCHEMA_VERSION = "b1.scheduler.decision/v1"


@dataclass(frozen=True)
class NodeCapacity:
    name: str
    cpu_milli: int
    memory_mi: int


@dataclass(frozen=True)
class PlacementPolicy:
    allowed_namespace: str
    allowed_workloads: tuple[str, ...]


@dataclass(frozen=True)
class WorkloadRequest:
    namespace: str
    workload: str
    cpu_milli: Optional[int]
    memory_mi: Optional[int]


@dataclass(frozen=True)
class Decision:
    schema_version: str
    namespace: str
    workload: str
    action: str
    reason: str
    node: Optional[str] = None


def _valid_request(w: WorkloadRequest) -> bool:
    return w.cpu_milli is not None and w.memory_mi is not None and w.cpu_milli > 0 and w.memory_mi > 0


def schedule_ffd(policy: PlacementPolicy, workloads: Sequence[WorkloadRequest], nodes: Sequence[NodeCapacity]) -> list[Decision]:
    """Schedule in deterministic FFD order; reject invalid input without retry/preemption."""
    sorted_workloads = sorted(workloads, key=lambda w: (-(w.cpu_milli or 0), -(w.memory_mi or 0), w.workload))
    sorted_nodes = sorted(nodes, key=lambda n: n.name)
    used = {n.name: [0, 0] for n in sorted_nodes}
    allowed = set(policy.allowed_workloads)
    out: list[Decision] = []
    for w in sorted_workloads:
        base = dict(schema_version=DECISION_SCHEMA_VERSION, namespace=w.namespace, workload=w.workload, action="reject", node=None)
        if not policy.allowed_namespace or w.namespace != policy.allowed_namespace:
            out.append(Decision(reason="namespace_not_allowed", **base)); continue
        if w.workload not in allowed:
            out.append(Decision(reason="workload_not_allowed", **base)); continue
        if w.cpu_milli is None or w.memory_mi is None:
            out.append(Decision(reason="requests_missing", **base)); continue
        if not _valid_request(w):
            out.append(Decision(reason="requests_invalid", **base)); continue
        for n in sorted_nodes:
            cpu, mem = used[n.name]
            if cpu + w.cpu_milli <= n.cpu_milli and mem + w.memory_mi <= n.memory_mi:
                used[n.name] = [cpu + w.cpu_milli, mem + w.memory_mi]
                out.append(Decision(reason="ffd_first_fit", action="place", node=n.name, **{k: v for k, v in base.items() if k not in ("action", "node")}))
                break
        else:
            out.append(Decision(reason="insufficient_capacity", **base))
    return out
