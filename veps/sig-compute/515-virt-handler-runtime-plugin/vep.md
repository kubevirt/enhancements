# VEP #515: Virt-Handler Runtime Plugin

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: `1.11`
- This VEP targets beta for version: `1.12`
- This VEP targets GA for version: `1.13`

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [ ] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Target version is explicitly mentioned and approved
- [ ] (R) Graduation criteria filled

## Overview

KubeVirt is undergoing an effort to decouple its virtualization-agnostic orchestration logic
from the underlying virtualization layer, which is covered by [VEP 82](https://github.com/kubevirt/enhancements/issue/82). Although a vast majority of the interaction with the virtualization layer is encapsulated in the `virt-launcher`, the `virt-handler` (being a node-level and a privileged component) is incharge of some operations that depend on the virtualization layer. As of today, the `virt-handler` logic is tightly coupled with the Libvirt/QEMU based virtualization stack. This VEP proposes a plugin framework for allowing cluster-admins (wanting to use alternative virtualization stacks) to provide their own implementations of these virtualization-oriented operations to the virt-handler core out-of-tree.

## Motivation

Alternative virtualization stacks such as Cloud-Hypervisor need privileged node operations whose implementation differ from Libvirt/QEMU, such as right-sizing memlock limit for the CloudHypervisor process. Today, these operations are built into `virt-handler` and hardcoded to assume Libvirt/QEMU, so a launcher plugin alone is not enough.

This proposal allows stack-specific node operations to be implemented out of tree.

## Goals

- Apply plugin-provided virtualization devices (e.g., `/dev/mshv`), node labels, resource adjustments, and housekeeping.
- Keep virtualization-stack-specific process and thread management out of `virt-handler` core.
- Preserve existing behavior for the default Libvirt/QEMU stack in-tree.

## Non-Goals

- Replace the launcher Command and Notify APIs or move VM lifecycle management into the runtime plugin.
- Create a plugin for Libvirt/QEMU functionality. The VEP proposes to keep existing logic in-tree.

## Definition of Users

- Plugin developer: implements and maintains an alternative virtualization stack's plugins.
- Cluster administrator: deploys and configures trusted virtualization stack plugins.

## User Stories

- As a plugin developer, I want to implement stack-specific node operations without forking `virt-handler`.
- As a cluster administrator, I want to deploy an alternative virtualization stack without rebuilding KubeVirt.

## Relationship to Structured Plugins

This VEP extends the Node Hooks in [Structured Plugins](https://github.com/kubevirt/user-guide/blob/main/docs/cluster_admin/plugins.md). We propose to reuse the `Plugin` CRD, hook selection, and `NodeHookService.ExecuteNodeHook` API over UNIX sockets. A separate Virt Runtime API is not needed.

The following extensions are needed:

1. Add `AdjustVMIResources` and `HandleHousekeeping` as independent Node Hooks, called where the existing runtime operations are called today.
2. Add `GetVirtStackDevices` and `GetNodeLabels` as Node Hooks called during node initialization, without a VMI.
3. Extend `NodeContext` with the launcher PID, domain spec, and KubeVirt configuration.

For VMIs created on an alternate virtualization stack, the new resource and housekeeping hooks replace the in-tree runtime operations. The default Libvirt/QEMU implementation remains in-tree.
Missing runtime hooks for an alternate-stack VMI are skipped entirely (with a warning), not treated as a fallback to Libvirt/QEMU or an error condition. Some virtualization stacks might not need to implement these hooks.

## Design

This follow-up to [#82](https://github.com/kubevirt/enhancements/issues/82) moves
virtualization-stack-specific node operations by the `virt-handler` behind Structured Plugins' Node Hooks.

### Deployment and responsibilities

**The Runtime Plugin is deployed as a privileged DaemonSet**, with one pod
on each node. It implements the Structured Plugins' `NodeHookService` over a local UNIX socket.

| Component | Responsibility |
| --- | --- |
| `virt-handler` | Reconcile VMIs, invoke high-level RPCs, retry failures, and report Kubernetes status. |
| Runtime plugin | Find the VM processes and perform backend-specific privileged operations. |

`virt-handler` core invokes operations such as `AdjustVMIResources` via RPC; it does not prescribe how exactly to carry out these operations - such as point out
individual process, affinity, cgroup, or resource-limit changes.
Plugin authors and cluster administrators are responsible for the privileged implementation of these core operations and their safety and correctness.

The administrator grants the DaemonSet the host PID visibility and host mounts
needed by its implementation (similar to `virt-handler`).

VM lifecycle commands still go directly from `virt-handler` to the selected
launcher through the existing Command API. The Notify API, `api.Domain`, and
`DomainStats` remain shared handler-launcher contracts.

### Registration and socket discovery

Use the cluster-scoped `Plugin` CRD. The cluster admin declares the UNIX socket and permitted hook points.
All four hook points are declared under `nodeHooks`.

```yaml
apiVersion: plugin.kubevirt.io/v1alpha1
kind: Plugin
metadata:
  name: cloud-hypervisor-mshv
spec:
  nodeHooks:
    - socket: /var/run/kubevirt/plugins/cloud-hypervisor-mshv.sock
      permittedHooks:
        - GetVirtStackDevices
        - GetNodeLabels
    - socket: /var/run/kubevirt/plugins/cloud-hypervisor-mshv.sock
      permittedHooks:
        - AdjustVMIResources
        - HandleHousekeeping
```

Both `virt-handler` and the plugin mount the socket directory through a shared volume.
The existing Node Hook manager reads the `Plugin` resources and connects to their declared sockets.

### Hook points

The following hook points use the shared `ExecuteNodeHook` RPC.
The `virt-handler` core invokes these hooks only if the `PluggableVirtualizationStack` FG is enabled.

**Distinction from existing Hook Points**: If any registered plugin supplies any of the below hook points, it is called instead of the corresponding in-tree default-stack implementation.  This applies to all four hook points below. For an alternate virtualization stack, we expect all 4 hook points to be defined.
The default Libvirt/QEMU stack continues to use the in-tree implementations.

| Hook point | Purpose |
| --- | --- |
| `GetVirtStackDevices` | Return a list of devices that need to be added to the virt-launcher pod (e.g., `/dev/kvm`, `/dev/userfaultd`). |
| `GetNodeLabels` | Return opaque node-label key/value pairs. |
| `AdjustVMIResources` | Apply backend-specific VM resource adjustments before starting VM or before operations like VFIO device hotplug. |
| `HandleHousekeeping` | Configure supporting VM processes and threads after VM synchronization. |

The 1st two hooks are called during Node Initialization. The last 2 hooks are called in the VM reconciliation loop. They are independent of `PreVMStart` and `PostVMStart`.

The existing request carries the hook point, JSON-encoded VMI, and `NodeContext`.
Today, `NodeContext` contains only the node name. This VEP adds the host PID of the local `virt-launcher`, the JSON-encoded `api.DomainSpec`, and KubeVirt configuration.
The domain spec is omitted when no domain is available, including before VM startup. `GetVirtStackDevices` and `GetNodeLabels` receive no VMI, launcher PID, or domain spec.

The currently empty `ExecuteNodeHookResponse` is extended with device-list and node-label fields for the initialization hooks. Resource and housekeeping hooks continue to return an empty response on success.
These additions preserve the existing request fields and RPC signature.

Hooks retain the existing timeouts and `Fail`/`Ignore` failure strategies. Errors are reported at the existing call sites.
Required runtime hooks use `Fail`; their failures cannot be ignored.
All hooks need to be idempotent, as they might be called again during reconciliation or handler restart.

### Node initialization

`GetVirtStackDevices` and `GetNodeLabels` run after the plugin informer and KubeVirt configuration have synced, before node-label and permanent-device-plugin initialization.
The `Plugin.spec.condition` field is ignored for them - this condition holds only for per-VMI hooks.
Hook ordering, timeouts, and failure strategies follow the existing Node Hooks mechanism.
Required runtime initialization must succeed before the stack is marked ready on the node.

### Hook arguments and runtime behavior

#### 1. `GetVirtStackDevices`

**Arguments:** `NodeContext`, containing the node name and KubeVirt configuration.

**Returns:** A non-empty `devices` list describing the `/dev/` devices required by launchers. Each element of this list contains the absolute host device path under `/dev/`, exposed at the same path in the launcher.

For example, a Cloud Hypervisor stack requiring userfaultfd access reports:

```yaml
devices:
  - /dev/mshv
  - /dev/userfaultfd
```

**How it is used:** During initialization of the VirtualMachineController, the `virt-handler` core queries the plugin for the set of devices that will be needed for launchers on this node. The `virt-handler` registers a "permanent" device plugin for each returned device - identical to how it's done today for `/dev/kvm` or `/dev/mshv`.

#### 2. `GetNodeLabels`

**Arguments:** `NodeContext`, containing the node name and KubeVirt configSuration.

**Returns:** Opaque node-label key/value pairs.

**How it is used:** The Virt-Runtime reads a file generated by it's `launcher` init container to read the virtualizaiton capabilities supported on the node, and converts them to appropriate node labels. (Note that this VEP does not mandate that the runtime plugin has to have an init container, or that node labels have to be written by init container to a file. We assume that to be a convenient way of getting node labels following how KubeVirt does it today. But the plugin authors are free to implement the process of generating node labels however they wish).
The virt-handler core simply applies them, tracks ownership, and removes stale labels.

For nodes using an alternate stack, the plugin-provided labels replace the default stack's labels. Existing Libvirt labels remain unchanged for the default stack.

#### 3. `AdjustVMIResources`

**Arguments:**

  1. VMI snapshot, including its UID, resource requirements, lifecycle
and migration status, and `Status.ActivePods`
  2. NodeContext, consisting of the following:
      1. the PID of the `virt-launcher` process.
      2. Node name
      3. KubeVirt configuration
      4. Domain spec, if available

**Returns:** Success or an error.

**How it is used:**

Today, the runtime's `AdjustResources` is invoked before VM startup, after migration-target preparation, when the target domain is detected, and before host-device hotplug.
The `AdjustVMIResources` hook would be used to perform privileged adjustments to the processes of the virt-launcher pod
for a VMI that is starting, or one that is about to undergo changes like VFIO passthrough (hotplug).

The `virt-runtime` plugin does the following:

1. Determine whether the VMI needs backend-specific resource adjustments, e.g., memlock limit adjustment.
2. Use the local launcher PID passed in `NodeContext`.
3. Locate the backend's VMM or supporting daemon. The Libvirt implementation
   adjusts `virtqemud` before local QEMU creation and QEMU once it is running.
4. Apply the required adjustments. Today this sets unlimited memory-lock limits
   for workloads requiring locked memory, including VFIO, realtime, and SEV.

Core retains calls before VM startup, after migration-target preparation, when
the target domain is detected, and before host-device hotplug. The Runtime plugin implementation decides
the kinds of adjustments it needs to do.

**VMM Process discovery:** The Virt Runtime plugin uses the launcher PID passed to it as part of the `NodeContext` struct to inspect its process-tree and locate the VMM process (or any other process that needs adjusting).

#### 4. `HandleHousekeeping`

**Arguments:**

  1. VMI snapshot, including its UID, resource requirements, lifecycle
and migration status, and `Status.ActivePods`
  2. NodeContext, consisting of the following:
      1. the PID of the `virt-launcher` process.
      2. Node name
      3. KubeVirt configuration
      4. Domain spec, if available

**Returns:** Success or an error.

**How it is used:** Apply post-VM-sync modification to the virt-launcher's processes to converge them toward the VMI's desired configuration. Today, for Libvirt/KVM this includes creating the housekeeping cgroup, assigning its
CPU set, moving non-vCPU threads, setting realtime vCPU scheduling, and applying
PIT-thread scheduling/affinity where required. Other runtimes implement their
equivalent behavior without assuming QEMU thread names or cgroup layout.

The hook is called immediately after VM synchronization, where the in-tree `HandleHousekeeping` is called today.
Today, KubeVirt passes `api.Domain` to the runtime implementation to obtain the current vCPU-pCPU pinning information.
The plugin receives its domain spec through `NodeContext`. Backend-specific information not represented in the domain spec may still require out-of-band communication between the runtime and launcher. How that out-of-band communication is setup by the plugin authors is out of scope of this VEP.

### Other Tight-Coupling with Libvirt/QEMU in virt-handler

#### Live migration

Today, `virt-handler` hardcodes that it needs 2 (or 3 in the case of block migration).

```go
const (
	LibvirtDirectMigrationPort = 49152
	LibvirtBlockMigrationPort  = 49153
)

var migrationPortsRange = []int{LibvirtDirectMigrationPort, LibvirtBlockMigrationPort}

......

migrationTargetSockets := []string{
   "/run/libvirt/virtqemud-sock",
}

migrationPortsRange := migrationproxy.GetMigrationPortsList(vmi.IsBlockMigration())
for _, port := range migrationPortsRange {
   key := migrationproxy.ConstructProxyKey(vmiUID, port)
   migrationTargetSockets = append(migrationTargetSockets, migrationproxy.SourceUnixFile("/run/kubevirt", key))
}
```

In this VEP, we propose that the `SyncMigrationTarget` Command API RPC should return an optional
`migrationEndpoints` array, with one entry per target socket:

```yaml
success: true
migrationEndpoints:
  - /run/libvirt/virtqemud-sock
  - /run/kubevirt/migration-state.sock
```

Paths refer to the target launcher's filesystem and must be accessible to
`virt-handler`. Path names are opaque to core; but the ordering needs to be fixed. 
Both source and target launcher plugins should agree on how many sockets are needed for migration, and which one in the list serves which purpose.

This change does not belong in the proposed Virt Runtime plugin. This is a change in the Handler-Launcher Command API.

Add the optional `migrationFields` field to the shared protobuf `Response` of `SyncMigrationTarget` RPC, preserving
existing fields and the RPC signature. Older handlers ignore the new field;
new handlers retain the hardcoded endpoint convention for older built-in
launchers that do not report endpoints.

#### Guest-agent connection/supported status

Today, the guest agent status reporting assumes the default Libvirt channel is used for host-GA transport.
This is an implementation detail, which should ideally be encapsulated in the virt-launcher itself.

Generalization of Guest Agent status reporting is relevant to this VEP, but is out of scope.
It is being proposed by the PR: [kubevirt/kubevirt#19995](https://github.com/kubevirt/kubevirt/pull/19995).
In essence, this PR proposes to move GA connection/supported status to the Command API.


### End-to-end installation and invocation

1. **Install the operator.** Install `virt-operator` without creating a KubeVirt
   CR. It installs the `PluginVirtualizationStack` CRD during bootstrap.
2. **Wait for the CRD.** Wait for its `Established=True` condition.
3. **Install the virtualization stack plugins.** The administrator deploys its privileged runtime
   DaemonSet and controller Service/Deployment, and makes its launcher image
   available.
4. **Register the stack.** Create the `VirtualizationStackPlugin` resource
   for the controller and launcher, and a `Plugin` resource declaring the runtime hooks and socket.
5. **Install KubeVirt core.** Create the KubeVirt CR with
   `PluggableVirtualizationStack` and `Plugins` enabled. The operator installs core and gives handler registration read/watch
   access and the shared socket mount.
6. **Discover Runtime Plugin and Finish Node Preparation.** After the plugin informer has synced,
   the handler calls `GetVirtStackDevices` and `GetNodeLabels` through the shared Node Hook API.
   Based on the responses it sets up the permanent device plugins and node labels before marking the stack ready.
7. **Create a VMI.** The `virt-controller` uses the launcher-rendering
   controller plugin to render a launcher pod with requests for all required device resources.
8. **Invoke the runtime.** During VMI reconciliation, the handler calls
   `AdjustVMIResources` and `HandleHousekeeping` through the shared Node Hook API. The plugin performs
   the operations and returns their results.

## Alternative Designs Considered

1. **Define a separate Virt Runtime API.**
The proposed operations can be exposed as Structured Plugins' hook points. A separate API would duplicate registration, socket handling, and hook execution.
2. **Fetch all domain information out-of-band.**
Passing the domain spec in `NodeContext` reuses information already available to `virt-handler`. Only backend-specific information outside that spec needs a separate channel.

## Implementation Plan

1. Isolate existing resource and housekeeping implementations without changing
   behavior; keep them available for default and legacy VMIs.
2. Extend the Structured Plugins API with four Node Hook points: `AdjustVMIResources`,
   `HandleHousekeeping`, `GetVirtStackDevices`, and `GetNodeLabels`.
   Add launcher PID, domain spec, and KubeVirt configuration to `NodeContext`,
   and device-list and node-label fields to `ExecuteNodeHookResponse`.
   Update the hook client, manager, API validation, and generated schemas.
3. Reuse the `Plugin` informer and socket handling. Add node-level hook selection
   without a VMI and invoke initialization hooks after informer sync, before
   node-label and permanent-device-plugin initialization. Keep stack registration
   feature-gated and add the required socket mounts.
4. Route resource and housekeeping calls through the shared hook manager for
   alternate-stack VMIs, preserving their existing call locations and error handling.
   Pass the local launcher PID and available domain spec. Keep the default
   implementation and launcher Command and Notify APIs unchanged.
5. Add opaque-label ownership, device-list discovery and registration, and
   virtualization-stack readiness after initialization hooks, label application, and
   startup of all required device plugins. Apply launcher device ownership to
   every reported device and preserve shared-device logical allocation.
   Coordinate launcher requests for all required device resources, per-VMI node
   selector assignment, and scheduling with the controller VEP.
6. Extend `SyncMigrationTarget` responses with ready migration endpoints and
   add named port mappings. Reuse core TLS proxies with the shared source socket
   convention, retaining compatibility with legacy built-in launchers.
7. Move guest-agent connection and support checks into the launcher, extend
   `GetGuestInfo`, and update its callers and generated schemas. Preserve
   legacy-launcher behavior and use connection events where available.
8. Obtain plugin-provided host topology in Libvirt capabilities XML format,
   retaining the existing parser, topology conversion, and launcher API fields.
   Add the shared topology mount, publication before `GetInfo` success,
   and handler startup retries before topology-dependent controller initialization.
   Keep backend-specific label capability consumption in the default node labeller.
9. Document console and ownership requirements. Add `GetVmmVersion` across the
   Command API, launchers, and downward metrics reporter, with legacy RPC
   fallback and dual-method support in new Libvirt launchers.
10. Provide a reference runtime DaemonSet and installation manifests; exercise
   the full registration-to-invocation flow and legacy-launcher compatibility.

Follow-up details:

- CBT readiness currently depends on `api.Domain` disk `DataStore` fields.
  A backend-independent readiness contract still needs agreement.
- SEV device preparation and its mapping to runtime RPCs need specification;
  the existing attestation Command API remains the starting point.
- QEMU-specific emulation status and error-string handling need normalization
  or explicit launcher compatibility requirements.
- Rollback with alternate-stack VMIs remains open.

## Open Questions

1. Should `GetVirtStackDevices` and `GetNodeLabels` be gated by a node-specific condition? Like how the other node-hooks (called during VM reconciliation) are gated on VMI-specific conditions. If so, what fields would constitute that condition predicate?
2. All plugins for virtualization stack, i.e., Virt Controller's plugin, Virt Runtime plugin and Virt Launcher are implemented by the same Plugin authors. They are responsible for maintaining any shared volume between the Virt Runtime pod and the Virt Launcher, which might be needed for any out-of-band management of the running VM process for specific virtualization stacks.
3. Are the proposed hook points - `AdjustVMIResources` and `HandleHousekeeping` adequate for any alternate virtualization stack?
   Answer: We believe so. Based on our research into Cloud Hypervisor, OpenVMM, and the existing QEMU/Libvirt stack, including KVM- and MSHV-backed configurations where supported, the two proposed hooks cover the privileged operations on virtualization-stack components identified for existing KubeVirt VMI features. The runtime plugin can apply these operations to whichever VMM processes, supporting daemons, workers, or threads its stack uses. The launcher retains ownership of its internal state and component lifecycle, coordinating with its runtime plugin when necessary. We have not identified a requirement for an additional privileged component-lifecycle hook in the stacks examined.
4. How should device lists and node labels from multiple matching initialization hooks be combined? How should conflicting labels be handled?
