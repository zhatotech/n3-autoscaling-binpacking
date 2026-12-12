# Scheduler (factor B): deterministic 2D FFD bin-packing

`policy.py` implements the deterministic B1 placement policy used in the
M2.3 factorial campaign: a two-dimensional (CPU + memory) First-Fit
Decreasing (FFD) bin-packing of pending pod workloads onto cluster nodes.

The module is pure Python standard library with no Kubernetes dependency.
It maps a list of workload requests onto a list of node capacities and
returns an ordered list of placement decisions.

## Interface

    schedule_ffd(policy, workloads, nodes) -> list[Decision]

* Workloads are sorted in decreasing order of `(CPU, memory, name)`.
* Nodes are visited in deterministic name order; each workload is placed on
  the first node with enough remaining CPU *and* memory (first-fit).
* Requests failing a policy check are rejected without retry or preemption:
  `namespace_not_allowed`, `workload_not_allowed`, `requests_missing`,
  `requests_invalid`, `insufficient_capacity`.

## Run the tests

    python3 -m unittest code.tests.test_policy
