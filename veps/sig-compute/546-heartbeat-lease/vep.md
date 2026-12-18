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

### Release Signoff Checklist

- [ ] (R) Enhancement issue created, which links to the VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

virt-handler proves it is alive by strategic-merge-patching its Node on every heartbeat tick. The patch always carries a new `kubevirt.io/heartbeat` timestamp, so the Node `resourceVersion` moves even when the labels do not. Every cluster-wide Node watcher — kube-scheduler, kube-controller-manager, virt-controller, and anything else listing Nodes — receives that update. At 1000 nodes that is about 10 Node patches per second, each of a large object.

This VEP does not try to lower that request rate. The same jittered one-minute ticker stays, and the steady-state rate stays about 10 writes per second. Each write becomes a `coordination.k8s.io/v1` Lease of a few hundred bytes in the KubeVirt install namespace, instead of a Node. Node watchers stop waking up. virt-handler still patches the Node, but only when `kubevirt.io/schedulable`, `kubevirt.io/cpumanager`, or `kubevirt.io/virt-handler-image-hash` changes.

The behavior change is feature gate `HeartbeatLease`, Alpha, off by default. The current flow, without leases, is today's annotation heartbeat.

```mermaid
flowchart LR
  subgraph today [Today]
    HH[virt-handler tick]
    HH -->|Node patch every tick| Node[Node]
    Node -->|watch| Watchers[scheduler, kube-controller-manager, virt-controller]
  end
  subgraph proposed [With heartbeat leases]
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
- label `kubevirt.io/cpumanager`. The value comes from the CPU-manager state file when CPUManager is enabled, and is `false` otherwise
- label `kubevirt.io/virt-handler-image-hash`, when the image hash is set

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
- Anyone who reads `kubevirt.io/heartbeat`. In this repo the only production reader is the node controller. A named downstream reader needs a plan before Beta.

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

With the gate disabled, including a downgrade that does not know the gate: today's annotation path. Leftover Leases are ignored.

With heartbeat leases: renew the Lease on the same ticker. Keep writing `kubevirt.io/heartbeat` until the first renew in this process succeeds, so a missing RBAC permission cannot take a live node dark. After that, omit the annotation, except while a rollout is in progress, as described below. While the gate is off by default, enable it only after virt-controller and virt-handler have both rolled onto this release.

On an upgrade, `updateKubeVirtSystem` finishes the virt-handler DaemonSet before it updates virt-controller. While the gate stays disabled, the new handler still writes the annotation, so the old controller can still read it. Do not enable the gate in that window.

Once the gate is on by default, nothing keeps it disabled through that roll. Each binary treats a Beta gate as enabled. The new virt-handler would stop the annotation after its first renew, while the virt-controller still running is the previous release and can only read the annotation. If that roll takes longer than 5 minutes, the node looks unresponsive.

virt-handler closes that window. On every tick it keeps writing `kubevirt.io/heartbeat` until `Status.ObservedDeploymentID` equals `Status.TargetDeploymentID` and both are set. An empty observed id means the rollout state is unknown, so the annotation stays. The check runs every tick. A renew that succeeded before the handler saw the new target does not stick. The next tick writes the annotation again while the ids differ. `Status.Phase` stays Deployed across an upgrade. It is set to Deploying only when the phase is empty, so phase is not the signal.

virt-handler already watches the KubeVirt CR. It reads the two status ids from that object. When they match, the new virt-controller is up and reading Leases, and the first-renew rule applies again. Every upgrade pays Node heartbeat patches until every Deployment and DaemonSet is ready. Steady state is unchanged.

Reading Leases in the previous release would also cover this window. That informer would run even while the gate is disabled. A missing Lease stays healthy, so it is safe, and it is extra work on every cluster. This VEP uses the writer check instead. The informer stays behind the gate.

`createOrRollBackSystem` is install and rollback. It starts virt-api, then updates virt-controller and virt-handler in the same pass, without waiting for virt-controller to finish. This change does not reorder either path. Before the gate is on by default, test this handler-first upgrade, including a roll that takes longer than 5 minutes.

### Lease

One Lease per node, in the install namespace virt-handler already resolved at startup.

| Field | Value |
| --- | --- |
| name | `kubevirt-heartbeat-<node>`. When that is longer than 253 characters, `kubevirt-hb-` plus a generated suffix |
| labels | `app.kubernetes.io/component=virt-handler-heartbeat` |
| annotations | `kubevirt.io/node` = node name. Set on every renew. Not changeable after create |
| holderIdentity | node name |
| leaseDurationSeconds | 300, matching the 5 minute timeout |
| renewTime | set on every successful renew |
| owner | the Node, on create only. `controller` is true, `blockOwnerDeletion` is false |

Renewal is one JSON merge patch. CREATE on 404. No GET on the steady path, and not `leaderelection.LeaderElector`: that helper owns a 2 second retry loop and GETs on every renew. There is nothing to elect.

Do not delete the Lease on shutdown. A missing Lease means healthy, because that is how an old virt-handler looks. Shutdown patches `schedulable=false` and stops renewing. A crash leaves the object until it goes stale. The node controller deletes that node's heartbeat Lease when the Node is deleted: `kubevirt-heartbeat-<node>` when the name fits, and any `kubevirt-hb-` Lease whose `kubevirt.io/node` is that node. A Lease annotated for a different node is left alone. No other Lease is deleted.

On create, the Lease names its Node as owner. `controller` is true and `blockOwnerDeletion` is false. Garbage collection then deletes the Lease when the Node is deleted, including while virt-controller is down. virt-handler sets the reference only on create, and only when that Node is already in its cache, so the UID is known. The renew patch does not include `ownerReferences`. Changing them on update needs `delete` on the Lease, and virt-handler does not have that verb. `blockOwnerDeletion` stays false, so the create does not edit the Node. If the Node is not cached yet, that tick does not create the Lease. The annotation stays, and the next tick tries again. Shutdown still does not delete the Lease. The node controller still deletes that node's heartbeat Lease. That covers a controller that is already running, and a Lease created before this reference existed.

Staleness is `now > renewTime + 5 minutes`, using the controller's own constant. A nil `renewTime` is stale. Expiry emits no watch event, so the controller keeps the one-minute requeue.

### Who writes the Node

virt-handler already watches only its own Node. Compare `kubevirt.io/schedulable`, `kubevirt.io/cpumanager`, and `kubevirt.io/virt-handler-image-hash` to that cache, and patch only when one of them differs. The patch carries the labels virt-handler owns. `Initialized()` can go back to false while the process stays up, and the CPU-manager file can change without a restart, so this is not a write-once. The image hash changes once per virt-handler upgrade.

The node controller writes `schedulable=false` only when the node is stale and the label is still `true`. It never writes `true`. On the stale path it still fails orphaned VMIs.

virt-controller keeps watching Nodes. The same informer feeds the node controller, evacuation, migration, the topology hinter, and the node topology updater. Heartbeat renewals do not go through that watch.

### Reading the Lease

virt-controller does not watch Leases today. Construct the install-namespace Lease informer in `initCommon`, before leadership, and wait for it to sync. An informer built after `onStartedLeading` starts the factory never syncs. The cache key is `namespace/name`. Until that sync finishes, a missing Lease is unknown. Do not mark the node from it.

Do not enqueue the node workqueue from Lease renewals. That would add about 10 reconciles per second at 1000 nodes, and it would not detect a dead handler any sooner. Expiry has no watch event either. The one-minute requeue covers both.

The controller matches a Lease to a node with `kubevirt.io/node`. A Lease whose annotation names a different node does not count, even when the object name looks like this node's.

With heartbeat leases, a node is healthy when any signal that is present is fresh. It is unresponsive only when every signal that is present is stale.

Missing both stays healthy. The usual case is that virt-handler has not reported yet. It sets `kubevirt.io/schedulable=true` in the same patch as the annotation, so that label was never set. Something outside KubeVirt can also delete both after `schedulable=true` was already set. The controller cannot tell those cases apart, so it leaves the node alone. There is no metric for that. A dead virt-handler does not look like this. It leaves the Lease behind, and a stale Lease marks the node even when the annotation is gone.

A value that is not a timestamp is a stale annotation when heartbeat leases are in use. A fresh Lease still means the node is alive. A stale Lease, or no Lease, marks the node. On the current flow, without leases, that bad value does not mark the node, and the controller keeps checking it every minute. On main today, the same bad value also drops the node off that check. This change puts it back on the check. It still does not mark the node unless heartbeat leases are in use.

| Annotation | Lease | With heartbeat leases |
| --- | --- | --- |
| missing | missing | healthy |
| fresh | missing | healthy, old handler |
| stale | missing | unresponsive |
| missing | fresh | healthy, new handler |
| missing or stale | stale | unresponsive |
| unparsable | fresh | healthy |
| unparsable | missing or stale | unresponsive |
| fresh | stale | healthy |
| stale | fresh | healthy |

Without heartbeat leases, the controller ignores the Lease column and keeps today's rule. An unparsable annotation does not mark the node.

### Switching back

Switching from heartbeat leases back to the current flow uses the same 6 minute bound.

virt-handler writes one annotation as soon as the gate is disabled, then keeps the current tick. The controller stores `now + 5 minutes` on one install-namespace Lease, `kubevirt-unresponsive-suppression`. A stale annotation does not mark the node before that deadline.

The controller stays on the lease path until that write succeeds, and it retries a failed write. During the wait, a fresh Lease still means the node is alive. A stale Lease can still mark the node. A new leader does not open a new window just because it became leader. It reads a deadline that is already stored. If heartbeat Leases are still fresh and no deadline is stored yet, it stays on the lease path until the write succeeds.

The first config callback can run before the Lease cache has synced. An unsynced cache is not an empty set of Leases. The controller looks again after sync, before it reconciles nodes.

Once the deadline is stored, detection from the switch is about 6 minutes: the deadline, then one look. The annotation is already stale, so those 5 minutes are not counted twice. A live virt-handler keeps the new annotation fresh, so the node stays schedulable. A virt-handler that is already dead writes nothing. The suppression Lease is not deleted. The next switch overwrites the deadline.

virt-operator already ignores heartbeat Leases and this suppression Lease. Its Lease watch allowlists `virt-synchronization-controller` and ignores renewals, so a heartbeat renewal does not requeue the KubeVirt CR. Keep that filter. A watch that requeued on every renewal would be about 10 install reconciles per second at 1000 nodes. The filter that is already there prevents that.

### RBAC

virt-controller already has lease verbs in the install namespace. virt-handler's Role gains `get`, `list`, `create`, and `patch` on `coordination.k8s.io/leases`, and not `delete`. `list` is how a restarted virt-handler finds the `kubevirt-hb-` Lease it already created. The steady-state renew is still one patch. The Role cannot name one Lease at generate time, so virt-operator installs a ValidatingAdmissionPolicy next to the handler node policy. `failurePolicy: Fail`. Do not enable the gate where that policy is not installed. Do not reuse the node policy. It matches Nodes.

The policy applies to the virt-handler ServiceAccount only. virt-controller and every other account skip it, so virt-controller can still write the suppression Lease. virt-handler may create or update a Lease only when all of these hold:

- The name starts with `kubevirt-heartbeat-` or `kubevirt-hb-`, and the label is `app.kubernetes.io/component=virt-handler-heartbeat`. `kubevirt-hb-` is not a prefix of `kubevirt-heartbeat-`, so the two forms cannot be the same object.
- Annotation `kubevirt.io/node` equals `authentication.kubernetes.io/node-name`. A request with no node identity is denied. The renewal patch sets this annotation on every write, and an update cannot change it.
- When `kubevirt-heartbeat-` plus the node name fits in 253 characters, that is the only name this node may write. Another node cannot create it.
- When that name does not fit, the object name must start with `kubevirt-hb-`, and the API server adds the rest of the name. A node whose name fits cannot use that form. virt-handler creates one such Lease and renews the same object after that. virt-controller finds it by `kubevirt.io/node`, which only that node can set. There is no shared computed name, so one long node name cannot take another node's Lease.

The suppression Lease does not match either prefix, so virt-handler cannot write it.

### Mediated devices

`RefreshMediatedDeviceTypes()` leaves `HeartBeat.do` in its own PR, with no feature gate. Startup, a KubeVirt CR change, and a node label change still refresh immediately.

While the node has desired mediated device types, virt-handler also retries every 15 seconds for the first 2 minutes, then on its own loop. That loop is `JitterUntil` with a 1 minute period, factor 1.2, and sliding false. Each wait is 1 minute to 2 minutes 12 seconds, the same period as the heartbeat. Sliding is false so a slow scan does not stretch the next scan, and it does not stretch the heartbeat. The scan leaves the heartbeat tick because a slow scan there would delay the next heartbeat. That tick is sliding.

A node with no desired mediated device types does not scan. A device that shows up with no CR change and no label change is still noticed on this loop.

### What we measure, and what we keep

The rates above are the ticker arithmetic. A 3-node kubevirtci run on 2026-11-30 checked the mechanism. It is not the 1000-node table.

With heartbeat leases disabled, for 10 minutes: 28 Node PATCH, about one per handler per minute, and no Lease writes. `kubevirt.io/schedulable` stayed `true`. With heartbeat leases enabled, and no pod restart: within two minutes each node had `kubevirt-heartbeat-<node>`. The first PATCH was a 404, then renewals. `renewTime` moved about every 70 to 120 seconds. `kubevirt.io/heartbeat` stopped moving. Over the next five minutes each handler patched its Node once. `virt-operator` workqueue adds rose by 3 when the CR was patched, and did not rise while the Leases renewed. `virt-controller-node` adds fell from about 5.5 a minute to about 3 to 4 a minute, the one-minute requeue for three nodes. Node `resourceVersion` still moved. Kubelet status reports bump it, so the handler PATCH counter is the Node-write count.

The before/after study uses series that already exist, plus one counter that is also the regression canary:

- `apiserver_request_total` and `apiserver_request_duration_seconds` for Node PATCH and Lease PATCH
- `kubevirt_rest_client_requests_total{resource="nodes",verb="PATCH"}` on virt-handler
- `kubevirt_workqueue_adds_total{name="virt-controller-node"}` and `{name="virt-operator"}`

`virt-controller-node` adds do not fall to zero. The one-minute requeue remains, about `N/60` per second. The drop should be about the old Node-watch rate. A rise in virt-operator adds is a failed filter. Run the same cluster, node count, and duration with heartbeat leases disabled, then enabled. Record it on the tracking issue. Do not add a script to `kubevirt/kubevirt`.

Three new series are worth keeping after the study. The rest are not.

| Series | Keep | Why |
| --- | --- | --- |
| `kubevirt_heartbeat_lease_renewals_total{result}` | yes | The heartbeat's own health. Errors or a dropped rate show up before a node is marked unschedulable. |
| `kubevirt_node_unresponsive_total` | yes | Counts a node becoming unresponsive, once, not on every recheck. That is an incident signal with or without this project. |
| `kubevirt_heartbeat_node_patches_total` | yes | Steady state with heartbeat leases is about zero. A sustained rate means label flapping, or the "patch only on change" path is broken and Node writes are back. It is also the baseline counter. One patch per node is expected when `kubevirt.io/virt-handler-image-hash` changes on upgrade. |
| patch-byte histogram, `do` duration histogram | no | They exist to fill one table. API-server latency and request metrics already cover the study. |

## Rollout

```mermaid
sequenceDiagram
  participant HH as virt-handler
  participant HC as virt-controller
  Note over HH,HC: Upgrade while heartbeat leases stay disabled. virt-handler rolls first
  HH->>HH: annotation heartbeat, unchanged
  Note over HH,HC: After both have rolled, enable HeartbeatLease
  HH->>HH: Lease renew, annotation until first success
  HH->>HH: then Lease only, Node only when a label changes
  Note over HH,HC: Upgrade into the first release where the gate is on by default
  HH->>HH: keep the annotation while the observed id is empty or differs from the target id
  HH->>HH: once the ids match, omit the annotation after the first renew
  HC->>HC: stale only if every present signal is stale
  Note over HH,HC: Disable the gate before downgrading virt-controller
  HH->>HH: one annotation write, then today's ticker
  HC->>HC: stay on Leases until the suppression deadline is stored, then ignore Leases
```

- Alpha, off by default: the annotation is still written on the current flow, and until the first renew once heartbeat leases are enabled. The only in-tree reader is virt-controller. It keeps accepting a fresh annotation until GA.
- Beta, on by default, still disable-able: handlers stop annotation writes unless `HeartbeatLease` is listed in `disabledFeatureGates`, and unless a rollout is still in progress. During an upgrade the handler keeps writing `kubevirt.io/heartbeat` until `Status.ObservedDeploymentID` equals `Status.TargetDeploymentID`. An empty observed id keeps the annotation. The controller still accepts a fresh annotation. A functional lane keeps `disabledFeatureGates: ["HeartbeatLease"]` until GA deletes the annotation path. Fill the measurement table before this. `virt-operator` adds must not rise. Unresponsive transitions must not rise. Before default-on, test the handler-first upgrade, including one that takes longer than 5 minutes, so a new virt-handler does not stop the annotation while an old virt-controller is still the only reader.
- GA: move the gate to `inactive.go` as `State: GA`. Do not unregister it while a call site remains; an unknown name is off. Delete the annotation write path, the annotation read path, the dual-signal tally, and the suppression Lease.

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
  annotations:
    kubevirt.io/node: worker-1
spec:
  holderIdentity: worker-1
  leaseDurationSeconds: 300
  renewTime: "2026-11-29T00:01:36.000000Z"
```

A node name that does not fit uses a different object name: `kubevirt-hb-` plus a generated suffix. `kubevirt.io/node` is still that node. The object above is the name that fits.

A label change is still a Node patch. The patch carries the labels virt-handler owns, and it is sent only when one of them differs:

```json
{"metadata":{"labels":{"kubevirt.io/schedulable":"false","kubevirt.io/cpumanager":"false"}}}
```

`kubevirt.io/virt-handler-image-hash` is included in that same patch when the hash is set. It changes once per virt-handler upgrade, not on the steady-state tick.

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

At 1000 nodes the mean period is about 96 seconds, so about 10.4 writes per second. Today each write is a Node and wakes every Node watcher. With heartbeat leases, each write is a Lease. The scheduler, kube-controller-manager, and every other Node watcher stop waking on the timestamp. virt-controller still watches Nodes. Its memory goes up slightly, because the Lease informer is extra. The objects are small. Renewals do not enqueue the node workqueue. `virt-controller-node` workqueue adds do not fall to zero: the one-minute requeue remains, about `N/60` per second. The drop is the old Node-watch rate at the processes that watch Nodes and do not need the heartbeat, about 10 per second at 1000 nodes. It is not a win inside virt-controller itself.

## Update/Rollback Compatibility

While heartbeat leases are disabled, leave them disabled through the upgrade. `updateKubeVirtSystem` rolls virt-handler to completion before virt-controller. Enable the gate only after both have rolled. A new handler that has already renewed would stop the annotation while an old controller still depends on it.

When the gate is on by default, virt-handler keeps writing `kubevirt.io/heartbeat` on every tick until `Status.ObservedDeploymentID` equals `Status.TargetDeploymentID` and both are set. An empty observed id keeps the annotation. The annotation stops only after the new virt-controller is up and reading Leases. Disable HeartbeatLease before downgrading virt-controller, and wait until `kubevirt.io/heartbeat` is fresh again. With the gate disabled, leftover Leases are ignored. `kubevirt.io/schedulable`, `kubevirt.io/cpumanager`, and `kubevirt.io/virt-handler-image-hash` are not renamed.

## Functional Testing Approach

Unit tests land with the behavior they prove. The default functional lane stays on the annotation (`tests/vmi_lifecycle_test.go`, `tests/testsuite/kubevirtresource.go`). A lane with `disabledFeatureGates: ["HeartbeatLease"]` stays through Beta. GA deletes that path. Coverage with heartbeat leases, not the default CI gate while Alpha:

- Lease `renewTime` moves, and `schedulable` is healed by virt-handler. The controller does not write `true`.
- Handler gone, annotation removed, `renewTime` at least 10 minutes old: node goes unschedulable and the orphaned VMI fails. The wait is 2 minutes. A Lease edit does not enqueue the node, so today's 10 second wait flakes.
- Fresh annotation and no Lease: node stays schedulable.
- Device-plugin de-init and both shutdown paths are unit tests. Do not require a SIGTERM functional test.

## Pull requests

1. **`observability: count virt-handler heartbeat and unresponsive transitions`.** The three counters above. No behavior change. This is the baseline. https://github.com/kubevirt/kubevirt/pull/20114
2. **`virt-handler: refresh mediated devices on config and label changes`.** No gate. The scan leaves the heartbeat tick and keeps the same one-minute period on its own loop, sliding false. Independent of PR 1. Prefer merging PR 1 first so the patch counter shows this change separately from the Lease. https://github.com/kubevirt/kubevirt/pull/20115
3. **`virt-handler: optional lease heartbeat`.** One PR, off by default, commits in order: register the gate; handler RBAC and the admission policy, including the authenticated-node binding; renew on the current ticker; patch labels only when they change; shutdown leaves the Lease in place; node controller dual signal, synced Lease informer, suppression deadline retried until it is stored; functional coverage. virt-operator already allowlists `virt-synchronization-controller` and ignores renewals. This PR does not change that watch. Create sets the Node as owner. While the rollout ids differ, the annotation stays. https://github.com/kubevirt/kubevirt/pull/20116

The filled measurement table is not a fourth code PR.

## Implementation History

- 2026-11-29: Draft opened as VEP 546.
- 2026-11-30: 3-node kubevirtci mechanism check. The annotation stopped, the Lease renewed on the existing ticker, and operator adds did not follow renewals. Not the scalability table.

## Graduation Requirements

### Alpha

- [ ] `HeartbeatLease` registered Alpha, off unless listed in `featureGates`.
- [ ] The current flow, without leases, is the annotation heartbeat.
- [ ] With heartbeat leases, renew the install-namespace Lease on the existing ticker and patch Node labels only when they change.
- [ ] Fresh Lease or fresh annotation means alive. Missing both, after sync, stays healthy. An unparsable annotation counts as stale only when leases are in use.
- [ ] Handler RBAC and the admission policy are installed by virt-operator. The policy binds `kubevirt.io/node` and the object name to the authenticated node. A name that does not fit uses the `kubevirt-hb-` prefix. The existing virt-operator Lease filter still allowlists only `virt-synchronization-controller` and ignores renewals.
- [ ] The three counters above are present. The before/after table is not required yet.

### Beta

- [ ] The measurement table is filled. Node heartbeat patches dropped. Operator workqueue adds did not rise. No new unresponsive transitions.
- [ ] On by default. `disabledFeatureGates: ["HeartbeatLease"]` returns to the annotation. That disabled lane stays through Beta.
- [ ] On an upgrade, virt-handler keeps writing `kubevirt.io/heartbeat` until `Status.ObservedDeploymentID` equals `Status.TargetDeploymentID`. An empty observed id keeps the annotation. The handler-first roll has been tested, including one longer than 5 minutes.
- [ ] A fresh annotation is still accepted.
- [ ] Mediated-device refresh is no longer on the heartbeat tick. Its own loop stays on the one-minute period.

#### On-By-Default Readiness

Beta flips `State` from Alpha to Beta only after the table is reviewed, the gate has run for the Alpha release without a false unschedulable transition, disable-then-downgrade has been done once, and the handler-first upgrade has been tested. On that upgrade virt-handler finishes before virt-controller. There is no step that keeps the gate disabled through the roll: each binary treats a Beta gate as enabled. The new handler keeps writing `kubevirt.io/heartbeat` until `Status.ObservedDeploymentID` equals `Status.TargetDeploymentID`, so the old controller still has the annotation while it is the only reader. An empty observed id keeps the annotation. After the ids match, a successful renew may omit the annotation. After the switch back, annotations are fresh, the old controller ignores leftover Leases, and a failed suppression write does not start the current flow early.

### GA

- [ ] One Beta release has completed.
- [ ] Gate moves to `inactive.go` as GA. The Lease path is unconditional. Delete the annotation write path, the annotation read path, the dual-signal tally, and the suppression Lease.
- [ ] virt-controller has stopped reading `kubevirt.io/heartbeat`. Any named downstream reader has had the overlap releases to move.

## Open Questions

Which downstreams read `kubevirt.io/heartbeat`? The only production reader in this repo is `pkg/virt-controller/watch/node/node.go`. The other hits are the writer and tests. If someone names a downstream reader, that reader needs a plan before Beta. Otherwise virt-controller keeps accepting a fresh annotation until GA, and GA is when that read is deleted. The annotation stops moving when the gate is enabled. At Beta the gate is on by default, so GA is not the moment the annotation stops.

## References

- `pkg/virt-handler/heartbeat/heartbeat.go`, `pkg/virt-handler/vm.go`
- `pkg/virt-controller/watch/node/node.go`
- `pkg/virt-controller/services/nodeselectorrenderer.go` — virt-launcher selects `kubevirt.io/schedulable=true`
- `cmd/virt-handler/virt-handler.go` — SIGTERM sets `schedulable=false`
- `pkg/virt-operator/kubevirt.go` — Lease watch allowlists `virt-synchronization-controller` and ignores renewals
- `pkg/virt-config/featuregate/active.go`
- Kubernetes KEP-589, node heartbeats moved to Leases for the same reason: the Node object was the wrong size for a timestamp
- VEP template: `kubevirt/enhancements` `veps/NNNN-vep-template/vep.md`
