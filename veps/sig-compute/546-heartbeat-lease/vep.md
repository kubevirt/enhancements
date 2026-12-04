# VEP #546: Lease-based virt-handler heartbeat

| | |
| --- | --- |
| Author | Vladik Romanovsky |
| Date | 2026-11-29 |
| Status | Draft |
| VEP number | 546. Tracking issue: https://github.com/kubevirt/enhancements/issues/546. Directory: `veps/sig-compute/546-heartbeat-lease/vep.md`. |
| Owning SIG | sig-compute. sig-control-plane (virt-controller, virt-operator) reviews the watch and RBAC. |

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.11
- This VEP targets beta for version:
- This VEP targets GA for version:

Beta and GA stay blank. "The release that introduces the gate" and "the following release" below stay relative.

### Release Signoff Checklist

- [ ] (R) Enhancement issue created, which links to the VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

virt-handler proves it is alive by strategic-merge-patching its Node on every heartbeat tick. The patch always carries a new `kubevirt.io/heartbeat` timestamp, so the Node `resourceVersion` moves even when the labels do not. Every cluster-wide Node watcher — kube-scheduler, kube-controller-manager, virt-controller, and anything else listing Nodes — receives that update. At 1000 nodes that is about 10 Node patches per second, each of a large object.

This VEP does not try to lower that request rate. The same jittered one-minute ticker stays, and the steady-state rate stays about 10 writes per second. Each write becomes a `coordination.k8s.io/v1` Lease of a few hundred bytes in the KubeVirt install namespace, instead of a Node. Node watchers stop waking up. virt-handler still patches the Node, but only when `kubevirt.io/schedulable` or `kubevirt.io/cpumanager` actually changes.

The behavior change is feature gate `HeartbeatLease`, Alpha, off by default. Gate off is today's annotation heartbeat.

```mermaid
flowchart LR
  subgraph today [Today]
    HH[virt-handler tick]
    HH -->|Node patch every tick| Node[Node]
    Node -->|watch| Watchers[scheduler, kube-controller-manager, virt-controller]
  end
  subgraph proposed [Gate on]
    HH2[virt-handler same tick]
    HH2 -->|small Lease patch| Lease[Lease in install namespace]
    HH2 -->|Node patch only if a label changed| Node2[Node]
  end
```

## Why the heartbeat exists

A Ready node is not a node that can run a VMI. The kubelet Lease says the kubelet is up. virt-handler is the process that registers device plugins, prepares the node, and reconciles VMIs. It can be crash-looping, wedged, or still waiting on device plugins while the node is Ready.

Two things depend on knowing that:

- New virt-launcher pods select `kubevirt.io/schedulable=true`. virt-handler sets that label from device-plugin readiness. If the handler has been silent for 5 minutes, the node controller clears it. Without that, the scheduler keeps placing VMIs on a node where nothing will start them.
- A VMI whose virt-launcher pod is already gone has nobody left to reconcile it once virt-handler is dead. The node controller fails those VMIs. Without a heartbeat they stay Running.

The heartbeat stays. This VEP only changes where the liveness bit is written. `kubevirt.io/cpumanager` is not a reason for it. Dedicated-CPU scheduling still reads that label, so virt-handler keeps it up to date when the value changes. DRA is the expected replacement, and when the label goes away the Lease design does not change: the only remaining Node write is a `schedulable` transition. This VEP does not wait for DRA and does not remove the label.

## Motivation

`HeartBeat.do` (`pkg/virt-handler/heartbeat/heartbeat.go`) patches the Node on every tick with:

- annotation `kubevirt.io/heartbeat`, a new timestamp
- label `kubevirt.io/schedulable`, from `deviceManagerController.Initialized()`
- label `kubevirt.io/cpumanager`, from the CPU-manager state file when that gate is on

The loop is `wait.JitterUntil(do, 1*time.Minute, 1.2, sliding=true)` (`pkg/virt-handler/vm.go`). The wait is 1 minute to 2 minutes 12 seconds, mean about 96 seconds. At 1000 nodes that is about 10.4 Node writes per second. The same tick also calls `RefreshMediatedDeviceTypes()`, which scans host mediated devices. That work is not liveness and moves off this loop in its own change.

The node controller (`pkg/virt-controller/watch/node/node.go`) looks at each node about once a minute. It sets `schedulable=false` only when the label is still `true`. It never writes `true`. It fails orphaned VMIs even if the label is already `false`. A graceful shutdown sets `schedulable=false` immediately, in `cmd/virt-handler/virt-handler.go`, and does not wait for the 5 minutes.

The current flow, without heartbeat leases, and the flow with heartbeat leases use the same bound. Heartbeat leases do not add a minute. The one-minute look is already there, because a timestamp going stale emits no watch event.

In the current flow, virt-handler writes `kubevirt.io/heartbeat` when it starts and again on every tick. Each write moves the timestamp forward, so the 5 minutes starts over from that write. If the annotation is present and older than 5 minutes, the next look sets the node unschedulable. If the timestamp crosses 5 minutes just after a look, the next look is up to a minute later. Worst case from the last write is about 6 minutes. If the annotation is absent, the controller leaves `kubevirt.io/schedulable` as it is. virt-handler is what sets that label to `true`, in the same patch as the annotation.

With heartbeat leases, the tick and the 5 minutes stay the same. After the first successful renew, the annotation stops moving and the Lease `renewTime` is what each tick pushes forward. virt-controller uses that time the same way. Worst case from the last renew is about 6 minutes.

The tick is 1 minute to 2 minutes 12 seconds. The 5-minute check is measured from the timestamp, not from the ticker.

## Goals

- Stop steady-state Node heartbeat patches. Liveness is a Lease, renewed on the current ticker.
- Keep the request rate on the order of today's heartbeat. The win is object size and Node watch fan-out.
- Keep `kubevirt.io/schedulable=true` as the scheduler contract. virt-handler remains the only writer of `true`.
- Ship behind `HeartbeatLease`, Alpha, off by default. A missing Lease stays healthy, so an old virt-handler that only writes the annotation is left alone.
- Move mediated-device refresh off the liveness tick, with no feature gate.

## Non Goals

- `kube-node-lease`, kubelet's 10 second renew, or a fixed 30–60 second renew. A 60 second fixed renew is about 17 writes per second at 1000 nodes, a 30 second renew about 33, a 10 second renew about 100. All of those are more requests than today.
- Setting `schedulable=true` from a fresh Lease. Liveness is not device-plugin readiness.
- Removing `kubevirt.io/heartbeat` in the release that introduces the gate.
- Removing `kubevirt.io/cpumanager`. That is DRA's job.
- A load generator in `kubevirt/kubevirt`. kube-burner and KWOK create VMIs. They do not run virt-handler.

## Definition of Users

- Cluster administrators who pay for Node writes and Node watch fan-out.
- Anyone placing VMIs. They keep selecting `kubevirt.io/schedulable=true`.
- Owners of mediated devices. Refresh moves off the liveness tick.
- Downstream readers of `kubevirt.io/heartbeat`. They need the overlap releases to move.

## User Stories

- As a cluster administrator, I want virt-handler liveness to stop rewriting Nodes, so scheduler and controller-manager watches are not woken by a timestamp.
- As a cluster administrator, I want the request rate to stay on the order of today's heartbeat. The win is smaller objects, not fewer requests.
- As a VMI owner, I want a dead virt-handler to clear `schedulable` and fail VMIs whose launcher pods are gone, and a live one to stay schedulable while its device plugins are ready.

## Repos

- `kubevirt/kubevirt` — virt-handler, virt-controller, virt-operator, metrics, tests.
- `kubevirt/enhancements` — this VEP.

No API bump. The gate is the existing `developerConfiguration.featureGates` list.

## Design

### Gate

Register `HeartbeatLease` in `pkg/virt-config/featuregate/active.go` as Alpha, the same way as the other gates. No new CRD field.

Gate off, including a downgrade that does not know the gate: today's annotation path. Leftover Leases are ignored.

Gate on: renew the Lease on the same ticker. Keep writing `kubevirt.io/heartbeat` until the first renew in this process succeeds, so a missing RBAC permission cannot take a live node dark. After that, omit the annotation. Enable the gate only after virt-controller and virt-handler have both rolled onto this release. `createOrRollBackSystem` rolls them in the same pass, so a new handler can otherwise meet an old controller that only understands the annotation.

### Lease

One Lease per node, in the install namespace virt-handler already resolved at startup.

| Field | Value |
| --- | --- |
| name | `kubevirt-heartbeat-<node>`, or a hashed form if that exceeds 253 characters |
| labels | `app.kubernetes.io/component=virt-handler-heartbeat` |
| holderIdentity | node name |
| leaseDurationSeconds | 300, matching the 5 minute timeout |
| renewTime | set on every successful renew |

Renewal is one JSON merge patch. CREATE on 404. No GET on the steady path, and not `leaderelection.LeaderElector`: that helper owns a 2 second retry loop and GETs on every renew. There is nothing to elect.

Do not delete the Lease on shutdown. A missing Lease means healthy, because that is how an old virt-handler looks. Shutdown patches `schedulable=false` and stops renewing. A crash leaves the object until it goes stale. The node controller deletes `kubevirt-heartbeat-<node>` when the Node is deleted, and no other Lease.

Staleness is `now > renewTime + 5 minutes`, using the controller's own constant. A nil `renewTime` is stale. Expiry emits no watch event, so the controller keeps the one-minute requeue.

### Who writes the Node

virt-handler already watches only its own Node. Compare `kubevirt.io/schedulable` and `kubevirt.io/cpumanager` to that cache, and patch only the keys that differ. `Initialized()` can go back to false while the process stays up, and the CPU-manager file can change without a restart, so this is not a write-once.

The node controller writes `schedulable=false` only when the node is stale and the label is still `true`. It never writes `true`. On the stale path it still fails orphaned VMIs.

### Reading the Lease

virt-controller does not watch Leases today. Construct the install-namespace Lease informer in `initCommon`, before leadership, and wait for it to sync. An informer built after `onStartedLeading` starts the factory never syncs. The cache key is `namespace/name`. Until sync has finished, do not treat a missing Lease as healthy and do not mark nodes unschedulable: the annotation is left in place on purpose and would look stale.

Do not enqueue the node workqueue from Lease renewals. That would add about 10 reconciles per second at 1000 nodes and would not detect a dead handler any sooner.

With the gate on, a node is healthy if any signal that exists is fresh. It is unresponsive only when every signal that exists is stale. A missing annotation and a missing Lease is healthy. A bad annotation value is not a fresh signal, and it must not skip the one-minute requeue. A fresh Lease still wins over it.

| Annotation | Lease | Gate on |
| --- | --- | --- |
| missing | missing | healthy |
| fresh | missing | healthy, old handler |
| stale | missing | unresponsive |
| missing | fresh | healthy, new handler |
| missing or stale | stale | unresponsive |
| fresh | stale | healthy |
| stale | fresh | healthy |

Without heartbeat leases, the controller ignores the Lease column and keeps the current rule.

Switching from heartbeat leases back to the current flow uses the same 6 minute bound. virt-handler writes one annotation immediately and then keeps the current tick. The controller stores `now + 5 minutes` on a single install-namespace Lease, `kubevirt-unresponsive-suppression`, and does not treat a stale annotation as an unschedulable node until that deadline. A live virt-handler keeps the annotation fresh, so the node stays schedulable. If virt-handler is already dead at the switch, nobody writes that annotation. Detection from the switch is about 6 minutes: the deadline, then one look. The annotation is already stale, so those 5 minutes are not counted twice. The suppression Lease stays. Its deadline is what makes it stop applying, and the next switch overwrites that deadline. A new leader reads the deadline. It does not invent a window just because it became leader. virt-operator must ignore both this Lease and the per-node heartbeat Leases. Its existing Lease watch requeues the KubeVirt CR on every renewal, which at 1000 nodes is about 10 install reconciles per second.

### RBAC

virt-controller already has lease verbs in the install namespace. virt-handler's Role gains `get`, `create`, and `patch` on `coordination.k8s.io/leases`, and not `delete`. That Role cannot name one Lease at generate time, so a ValidatingAdmissionPolicy, added in `strategy.go` next to the handler node policy, allows the handler ServiceAccount to CREATE and UPDATE only objects named `kubevirt-heartbeat-*` with the heartbeat label. `failurePolicy: Fail`. Do not reuse the node binding. It matches Nodes. Do not enable the gate on a cluster where that policy is not installed.

### Mediated devices

`RefreshMediatedDeviceTypes()` leaves `HeartBeat.do` in its own PR, with no gate. Refresh on startup, on KubeVirt CR changes, and on node label changes. While desired mdev types are configured for the node, also retry every 15 seconds for the first 2 minutes, then on a slow timer (10 to 22 minutes). Clusters with no mediated devices do no periodic scan. A device that appears with no CR or label change is no longer noticed on the next heartbeat.

### What we measure, and what we keep

The rates above are the ticker arithmetic. A 3-node kubevirtci run on 2026-11-30 checked the mechanism. It is not the 1000-node table.

Gate off for 10 minutes: 28 Node PATCH, about one per handler per minute, and no Lease writes. `kubevirt.io/schedulable` stayed `true`. Gate on, no pod restart: within two minutes each node had `kubevirt-heartbeat-<node>`. The first PATCH was a 404, then renewals. `renewTime` moved about every 70 to 120 seconds. `kubevirt.io/heartbeat` stopped moving. Over the next five minutes each handler patched its Node once. `virt-operator` workqueue adds rose by 3 when the CR was patched and did not rise while the Leases renewed. `virt-controller-node` adds fell from about 5.5 a minute to about 3 to 4 a minute, the one-minute requeue for three nodes. Node `resourceVersion` still moved. Kubelet status reports bump it, so the handler PATCH counter is the Node-write count.

The before/after study uses series that already exist, plus one counter that is also the regression canary:

- `apiserver_request_total` and `apiserver_request_duration_seconds` for Node PATCH and Lease PATCH
- `kubevirt_rest_client_requests_total{resource="nodes",verb="PATCH"}` on virt-handler
- `kubevirt_workqueue_adds_total{name="virt-controller-node"}` and `{name="virt-operator"}`

`virt-controller-node` adds do not fall to zero. The one-minute requeue remains, about `N/60` per second. The drop should be about the old Node-watch rate. A rise in virt-operator adds is a failed filter. Run the same cluster, node count, and duration with the gate off, then on. Record it on the tracking issue. Do not add a script to `kubevirt/kubevirt`.

Three new series are worth keeping after the study. The rest are not.

| Series | Keep | Why |
| --- | --- | --- |
| `kubevirt_heartbeat_lease_renewals_total{result}` | yes | The heartbeat's own health. Errors or a dropped rate show up before a node is marked unschedulable. |
| `kubevirt_node_unresponsive_total` | yes | Counts a node becoming unresponsive, once, not on every recheck. That is an incident signal with or without this project. |
| `kubevirt_heartbeat_node_patches_total` | yes | Steady state with the gate on is about zero. A sustained rate means label flapping, or the "patch only on change" path is broken and Node writes are back. It is also the baseline counter. |
| patch-byte histogram, `do` duration histogram | no | They exist to fill one table. API-server latency and request metrics already cover the study. |

## Rollout

```mermaid
sequenceDiagram
  participant HH as virt-handler
  participant HC as virt-controller
  Note over HH,HC: Upgrade, gate off
  HH->>HH: annotation heartbeat, unchanged
  Note over HH,HC: After both have rolled, enable HeartbeatLease
  HH->>HH: Lease renew, annotation until first success
  HH->>HH: then Lease only, Node only when a label changes
  HC->>HC: stale only if every present signal is stale
  Note over HH,HC: Disable the gate before downgrading virt-controller
  HH->>HH: one annotation write, then today's ticker
  HC->>HC: honor the suppression Lease, then ignore Leases
```

- Alpha, off: annotation still written when the gate is off, and until the first renew when it is on. Tell external readers the annotation is deprecated once the gate is on.
- Beta, on by default, still disable-able: handlers stop annotation writes unless the gate is disabled. The controller still accepts a fresh annotation. Fill the measurement table before this. `virt-operator` adds must not rise. Unresponsive transitions must not rise.
- GA: move the gate to `inactive.go` as `State: GA`. Do not unregister it while a call site remains; an unknown name is off. Delete the annotation fallback. The controller stops reading `kubevirt.io/heartbeat`.

## API Examples

No new CRD field.

```yaml
spec:
  configuration:
    developerConfiguration:
      featureGates:
        - HeartbeatLease
```

```yaml
apiVersion: coordination.k8s.io/v1
kind: Lease
metadata:
  name: kubevirt-heartbeat-worker-1
  namespace: kubevirt
  labels:
    app.kubernetes.io/component: virt-handler-heartbeat
spec:
  holderIdentity: worker-1
  leaseDurationSeconds: 300
  renewTime: "2026-11-29T00:01:36.000000Z"
```

A label change is still a Node patch, and only of the key that changed:

```json
{"metadata":{"labels":{"kubevirt.io/schedulable":"false"}}}
```

## Alternatives

- **`kube-node-lease`.** A watch there also delivers every kubelet renewal, about 100 events per second at 1000 nodes. Rejected.
- **Faster renew.** Raises the request rate. The 5 minute detection window does not need it. Rejected.
- **`schedulable=true` from a fresh Lease.** The controller cannot see device-plugin readiness. Rejected.
- **Keep mdev refresh on the tick.** It does not decide liveness, and a slow scan stretches the sliding heartbeat interval. Rejected.
- **`LeaderElector` per node.** It GETs every renew and runs its own timer. Rejected.
- **Delete the Lease on shutdown.** A missing Lease is healthy. A deleted Lease from a handler that never returns leaves no stale signal, so orphaned VMIs are not failed. Rejected.
- **One ungated PR.** The baseline would be taken after the behavior change. Rejected.

## Does it belong to core KubeVirt?

Yes. The heartbeat is how virt-handler and the in-tree node controller agree that a node may run virt-launcher pods. The label those pods select is written in `pkg/virt-controller/services/nodeselectorrenderer.go`. An external controller cannot see `DeviceController.Initialized()` or the CPU-manager file. Those are local to virt-handler.

## Scalability

At 1000 nodes the mean period is about 96 seconds, so about 10.4 writes per second. Today each write is a Node and wakes every Node watcher. With the gate on, each write is a Lease and Node watchers are idle unless a label changes. `virt-controller-node` workqueue adds do not fall to zero: the one-minute requeue remains, about `N/60` per second. The drop is the old Node-watch rate, about 10 per second at 1000 nodes.

## Update/Rollback Compatibility

Leave the gate off through the upgrade. Enable it only after virt-controller and virt-handler have both rolled. Turn it off before downgrading virt-controller, and wait until `kubevirt.io/heartbeat` is fresh again. Gate off ignores leftover Leases. `kubevirt.io/schedulable` and `kubevirt.io/cpumanager` are not renamed.

## Functional Testing Approach

Unit tests land with the behavior they prove. The default functional lane stays on the annotation (`tests/vmi_lifecycle_test.go`, `tests/testsuite/kubevirtresource.go`). Gate-on coverage, not the default CI gate while Alpha:

- Lease `renewTime` moves, and `schedulable` is healed by virt-handler. The controller does not write `true`.
- Handler gone, annotation removed, `renewTime` at least 10 minutes old: node goes unschedulable and the orphaned VMI fails. The wait is 2 minutes. A Lease edit does not enqueue the node, so today's 10 second wait flakes.
- Fresh annotation and no Lease: node stays schedulable.
- Device-plugin de-init and both shutdown paths are unit tests. Do not require a SIGTERM functional test.

## Pull requests

1. **`observability: count virt-handler heartbeat and unresponsive transitions`.** The three counters above. No behavior change. This is the baseline. https://github.com/kubevirt/kubevirt/pull/20114
2. **`virt-handler: refresh mediated devices on config and label changes`.** No gate. Independent of PR 1. Prefer merging PR 1 first so the patch counter shows this change separately from the Lease. https://github.com/kubevirt/kubevirt/pull/20115
3. **`virt-handler: optional lease heartbeat`.** One PR, gate off by default, commits in order: register the gate; virt-operator ignores heartbeat and suppression Leases; handler RBAC and the admission policy; renew on the current ticker; patch labels only when they change; shutdown leaves the Lease in place; node controller dual signal, synced Lease informer, suppression Lease; functional coverage. https://github.com/kubevirt/kubevirt/pull/20116

The filled measurement table is not a fourth code PR.

## Implementation History

- 2026-11-29: Draft opened as VEP 546.
- 2026-11-30: 3-node kubevirtci mechanism check. The annotation stopped, the Lease renewed on the existing ticker, and operator adds did not follow renewals. Not the scalability table.

## Graduation Requirements

### Alpha

- [ ] `HeartbeatLease` registered Alpha, off unless listed in `featureGates`.
- [ ] Gate off is the annotation heartbeat.
- [ ] Gate on renews the install-namespace Lease on the existing ticker and patches Node labels only when they change.
- [ ] Fresh Lease or fresh annotation means alive. Missing Lease, after sync, means healthy.
- [ ] Handler RBAC and the admission policy are installed by virt-operator. virt-operator ignores heartbeat Leases.
- [ ] The three counters above are present. The before/after table is not required yet.

### Beta

- [ ] The measurement table is filled. Node heartbeat patches dropped. Operator workqueue adds did not rise. No new unresponsive transitions.
- [ ] On by default. `disabledFeatureGates: ["HeartbeatLease"]` returns to the annotation.
- [ ] A fresh annotation is still accepted.
- [ ] Mediated-device refresh is no longer on the heartbeat tick.

#### On-By-Default Readiness

Beta flips `State` from Alpha to Beta only after the table is reviewed, the gate has run for the Alpha release without a false unschedulable transition, and disable-then-downgrade has been done once: annotations fresh, old controller, leftover Leases ignored.

### GA

- [ ] One Beta release has completed.
- [ ] Gate moves to `inactive.go` as GA. The Lease path is unconditional. The annotation is not written and not read.
- [ ] External readers have had the overlap releases to move.

## Open Questions

Which downstreams read `kubevirt.io/heartbeat`? This repo has the writer and the node controller and does not show the consumers. The list is needed before GA drops the read, not before Alpha.

## References

- `pkg/virt-handler/heartbeat/heartbeat.go`, `pkg/virt-handler/vm.go`
- `pkg/virt-controller/watch/node/node.go`
- `pkg/virt-controller/services/nodeselectorrenderer.go` — virt-launcher selects `kubevirt.io/schedulable=true`
- `cmd/virt-handler/virt-handler.go` — SIGTERM sets `schedulable=false`
- `pkg/virt-operator/kubevirt.go` — Lease watch requeues the KubeVirt CR
- `pkg/virt-config/featuregate/active.go`
- Kubernetes KEP-589, node heartbeats moved to Leases for the same reason: the Node object was the wrong size for a timestamp
- VEP template: `kubevirt/enhancements` `veps/NNNN-vep-template/vep.md`
