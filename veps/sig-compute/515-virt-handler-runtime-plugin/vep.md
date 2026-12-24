# VEP #515: Virt-Handler Runtime Plugin

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: `1.11`
- This VEP targets beta for version: `TBD`
- This VEP targets GA for version: `TBD`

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

The long-term goal is to support out-of-tree virtualization operations in
`virt-handler` through [Structured Plugins](https://github.com/kubevirt/user-guide/blob/main/docs/cluster_admin/plugins.md).
This VEP keeps the runtime mechanism separate for now. It uses gRPC over a local
UNIX socket, like Structured Plugins, but does not depend on the `Plugin` CRD,
the `Plugins` feature gate, or the Node Hook API.

Structured Plugins' Node Hooks add behavior at VMI lifecycle points and can
invoke multiple matching plugins. The runtime plugin replaces the in-tree
virtualization operations for the selected alternate stack, with one runtime
endpoint per stack on each node. It also supplies devices and labels during
node initialization, before there is a VMI to match.

Existing Structured Plugins can still run independently at their existing hook
points. Moving the runtime operations to Structured Plugins is future work and
would need to preserve stack selection, semantics for replacing default-stack operations semantics, and node
initialization.

## Design

This follow-up to [#82](https://github.com/kubevirt/enhancements/issues/82) moves
virtualization-stack-specific node operations in `virt-handler` behind a
dedicated Virt Runtime API.

### Deployment and responsibilities

**The Runtime Plugin is deployed as a privileged DaemonSet**, with one pod
on each node. It serves the Virt Runtime API over a local UNIX socket.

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

Use the cluster-scoped `VirtualizationStackPlugin` CRD proposed by
[VEP 82](https://github.com/kubevirt/enhancements/issues/82). The cluster
administrator declares the runtime socket name in the same registration as the
stack's controller and launcher. This example shows only the runtime fields:

```yaml
apiVersion: virstackplugin.kubevirt.io/v1alpha1
kind: VirtualizationStackPlugin
metadata:
  name: cloud-hypervisor-mshv
spec:
  runtime:
    socketName: cloud-hypervisor-mshv-runtime.sock
    permittedHooks:
    - GetNodeLabels
    - AdjustVMIResources
    - HandleHousekeeping
```

Both `virt-handler` and the runtime DaemonSet mount the host directory
`/var/run/kubevirt/virt-runtime/`. `virt-handler` watches
`VirtualizationStackPlugin` registrations and connects to the declared socket
under that directory.

### Virt Runtime API

The following operations are separate RPCs on the Virt Runtime API.
`virt-handler` uses the API only when `PluggableVirtualizationStack` is enabled, an alternate stack is selected and when the specific hook is permitted. Enabling the feature gate alone does not
change behavior. VMIs using the default Libvirt/QEMU stack continue to use
the in-tree implementation.

| RPC | Purpose |
| --- | --- |
| `GetVirtStackDevices` | Return a list of devices that need to be added to the virt-launcher pod (e.g., `/dev/kvm`, `/dev/userfaultd`). |
| `GetNodeLabels` | Return opaque node-label key/value pairs. |
| `AdjustVMIResources` | Apply backend-specific VM resource adjustments before starting VM or before operations like VFIO device hotplug. |
| `HandleHousekeeping` | Configure supporting VM processes and threads after VM synchronization. |

The first two RPCs are called during node initialization. The last two are
called during VMI reconciliation and go only to the runtime endpoint for the
VMI's resolved stack, independently of `PreVMStart` and `PostVMStart`.

The initialization requests carry the node name and KubeVirt configuration.
The per-VMI requests carry a JSON-encoded VMI snapshot and a
`VirtRuntimeContext` that also contains the host PID of the local
`virt-launcher` and the JSON-encoded `api.DomainSpec`, when available.

Alternate runtimes implement can implement one or more of these RPCs.
A runtime that does not need resource adjustment or housekeeping returns success without making changes for that operation.
A runtime that doesn't want to replace the default logic for a certain operation can omit it from `spec.runtime.permittedHooks` in the `VirtualizationStackPlugin` CR above. RPCs have deadlines and must be idempotent. An unavailable
endpoint, an unimplemented RPC, or any other RPC failure is reported rather
than ignored or routed to the in-tree runtime. `virt-handler` retries transient
failures and reports per-VMI failures through the existing reconciliation paths.

### Node initialization

After the stack registration informer and KubeVirt configuration have synced,
`virt-handler` connects to the registered runtime for the alternate stack
being prepared on the node and calls `GetVirtStackDevices` and `GetNodeLabels`
without a VMI. Separately, `virt-handler` reads the host topology published by
the runtime on the shared mount and retries if it is not yet available.
Topology-dependent controller initialization waits for valid topology data.
The stack is not marked ready on the node until topology-dependent
initialization is complete, both RPCs succeed, the labels are applied, and
all required permanent device plugins have started.

### RPC arguments and runtime behavior

#### 1. `GetVirtStackDevices`

**Arguments:** Node name and KubeVirt configuration.

**Returns:** A non-empty `devices` list describing the `/dev/` devices required by launchers. Each element of this list contains the absolute host device path under `/dev/`, exposed at the same path in the launcher.

For example, a Cloud Hypervisor stack requiring userfaultfd access reports:

```yaml
devices:
  - /dev/mshv
  - /dev/userfaultfd
```

**How it is used:** During initialization of the VirtualMachineController, the `virt-handler` core queries the plugin for the set of devices that will be needed for launchers on this node. The `virt-handler` registers a "permanent" device plugin for each returned device - identical to how it's done today for `/dev/kvm` or `/dev/mshv`.

**Validation:** Before registering any device plugin, `virt-handler` validates
the returned list. Each entry must be a clean absolute path under `/dev/` that
resolves to a character device. It rejects block devices and restricted
devices unrelated to virtualization stacks, such as `/dev/mem`, `/dev/kmem`, and
`/dev/port`. A list with any invalid entry is rejected as a whole, and the stack
is not marked ready on the node. Since launcher pods can only request device
resources that `virt-handler` registers, the stack's launcher renderer plugin cannot
use this mechanism to expose restricted host devices to launchers.

#### 2. `GetNodeLabels`

**Arguments:** Node name and KubeVirt configuration.

**Returns:** Opaque node-label key/value pairs.

**How it is used:** The Virt-Runtime reads a file generated by it's `launcher` init container to read the virtualizaiton capabilities supported on the node, and converts them to appropriate node labels. (Note that this VEP does not mandate that the runtime plugin has to have an init container, or that node labels have to be written by init container to a file. We assume that to be a convenient way of getting node labels following how KubeVirt does it today. But the plugin authors are free to implement the process of generating node labels however they wish).
The virt-handler core simply applies them, tracks ownership, and removes stale labels.

For nodes using an alternate stack, the plugin-provided labels replace the default stack's labels. Existing Libvirt labels remain unchanged for the default stack.

#### 3. `AdjustVMIResources`

**Arguments:**

  1. VMI snapshot, including its UID, resource requirements, lifecycle
and migration status, and `Status.ActivePods`
  2. `VirtRuntimeContext`, consisting of the following:
      1. the PID of the `virt-launcher` process.
      2. Node name
      3. KubeVirt configuration
      4. Domain spec, if available

**Returns:** Success or an error.

**How it is used:**

Today, the runtime's `AdjustResources` is invoked before VM startup, after migration-target preparation, when the target domain is detected, and before host-device hotplug.
The `AdjustVMIResources` RPC is used to perform privileged adjustments to the processes of the virt-launcher pod
for a VMI that is starting, or one that is about to undergo changes like VFIO passthrough (hotplug).

The `virt-runtime` plugin does the following:

1. Determine whether the VMI needs backend-specific resource adjustments, e.g., memlock limit adjustment.
2. Use the local launcher PID passed in `VirtRuntimeContext`.
3. Locate the backend's VMM or supporting daemon. The Libvirt implementation
   adjusts `virtqemud` before local QEMU creation and QEMU once it is running.
4. Apply the required adjustments. Today this sets unlimited memory-lock limits
   for workloads requiring locked memory, including VFIO, realtime, and SEV.

Core retains calls before VM startup, after migration-target preparation, when
the target domain is detected, and before host-device hotplug. The Runtime plugin implementation decides
the kinds of adjustments it needs to do.

**VMM Process discovery:** The Virt Runtime plugin uses the launcher PID passed to it as part of the `VirtRuntimeContext` struct to inspect its process tree and locate the VMM process (or any other process that needs adjusting).

#### 4. `HandleHousekeeping`

**Arguments:**

  1. VMI snapshot, including its UID, resource requirements, lifecycle
and migration status, and `Status.ActivePods`
  2. `VirtRuntimeContext`, consisting of the following:
      1. the PID of the `virt-launcher` process.
      2. Node name
      3. KubeVirt configuration
      4. Domain spec, if available

**Returns:** Success or an error.

**How it is used:** Apply post-VM-sync modification to the virt-launcher's processes to converge them toward the VMI's desired configuration. Today, for Libvirt/KVM this includes creating the housekeeping cgroup, assigning its
CPU set, moving non-vCPU threads, setting realtime vCPU scheduling, and applying
PIT-thread scheduling/affinity where required. Other runtimes implement their
equivalent behavior without assuming QEMU thread names or cgroup layout.

The RPC is called immediately after VM synchronization, where the in-tree `HandleHousekeeping` is called today.
Today, KubeVirt passes `api.Domain` to the runtime implementation to obtain the current vCPU-pCPU pinning information.
The plugin receives its domain spec through `VirtRuntimeContext`. Backend-specific
information not represented in the domain spec may still require out-of-band
communication between the runtime and launcher. Stack plugin authors are
responsible for that channel and any shared mounts it requires.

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
   CR. It installs the `VirtualizationStackPlugin` CRD during bootstrap.
2. **Wait for the CRD.** Wait for its `Established=True` condition.
3. **Install the virtualization stack plugins.** The administrator deploys its privileged runtime
   DaemonSet and controller Service/Deployment, and makes its launcher image
   available.
4. **Register the stack.** Create the `VirtualizationStackPlugin` resource
   for the controller, launcher, and runtime socket.
5. **Install KubeVirt core.** Create the KubeVirt CR with
   `PluggableVirtualizationStack` enabled. The operator installs core and gives handler registration read/watch
   access and the shared socket mount.
6. **Discover Runtime Plugin and Finish Node Preparation.** After the plugin informer has synced,
   the handler connects to the declared runtime socket and calls
   `GetVirtStackDevices` and `GetNodeLabels` through the Virt Runtime API.
   The handler reads the host topology from the shared mount, sets up the
   permanent device plugins and node labels, and completes node initialization
   before marking the stack ready.
7. **Create a VMI.** The `virt-controller` uses the launcher-rendering
   controller plugin to render a launcher pod with requests for all required device resources.
8. **Invoke the runtime.** During VMI reconciliation, the handler calls
   `AdjustVMIResources` and `HandleHousekeeping` on the runtime registered for the VMI's stack. The plugin performs
   the operations and returns their results.

## Alternative Designs Considered

1. **Use Structured Plugins' Node Hooks now.**
This would reuse hook registration, dispatch, and socket handling, but requires
changes to select a single stack runtime, replace the in-tree operations, and
initialize a node without a VMI. This VEP defers that integration rather than
changing the existing Node Hook contract. The main reason for deferring that is
because the hook points in Plugin API need to be generic - and not specific to 
replacing virtualization functionality in virt-handler. By letting this design be
implemented in next release, we aim to get lessons about plugging in virtualization 
functionality in virt-handler and use it to inform the design of additional Node Hook
points in the Structured Plugins API.

2. **Fetch all domain information out-of-band.**
Passing the domain spec in `VirtRuntimeContext` reuses information already available to `virt-handler`. Only backend-specific information outside that spec needs a separate channel.

## Implementation Plan

1. Isolate existing resource and housekeeping implementations without changing
   behavior; keep them available for default and legacy VMIs.
2. Define the Virt Runtime protobuf service for `AdjustVMIResources`,
   `HandleHousekeeping`, `GetVirtStackDevices`, and `GetNodeLabels`.
   Define request and response types, deadlines, and error
   handling, and generate the client and server bindings.
3. Add `spec.runtime.socketName` to `VirtualizationStackPlugin`. Extend the
   operator bootstrap schema and add feature-gated registration watching, socket
   mounts, and connection handling to `virt-handler`. Invoke the initialization
   RPCs after informer and configuration sync, before initializing labels and
   permanent device plugins.
4. Route resource and housekeeping calls to the resolved stack's runtime for
   alternate-stack VMIs, preserving their existing call locations and error handling.
   Pass the local launcher PID and available domain spec. Keep the default
   runtime implementation and separate launcher Command and Notify paths.
5. Add opaque-label ownership, device-list discovery, validation, and registration, and
   virtualization-stack readiness after topology-dependent initialization,
   initialization RPCs, label application, and startup of all required device
   plugins. Apply launcher device ownership to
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
   Publish the topology on a shared mount. Have `virt-handler` retry reads
   while the file is unavailable and validate it before starting
   topology-dependent controller initialization.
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

1. Are `AdjustVMIResources` and `HandleHousekeeping` adequate for any alternate virtualization stack?
   Answer: We believe so. Based on our research into Cloud Hypervisor, OpenVMM, and the existing QEMU/Libvirt stack, including KVM- and MSHV-backed configurations where supported, the two proposed RPCs cover the privileged operations on virtualization-stack components identified for existing KubeVirt VMI features. The runtime plugin can apply these operations to whichever VMM processes, supporting daemons, workers, or threads its stack uses. The launcher retains ownership of its internal state and component lifecycle, coordinating with its runtime plugin when necessary. We have not identified a requirement for an additional privileged component-lifecycle RPC in the stacks examined.
