# VEP #515: Virt-Handler Runtime Plugin

## Overview

KubeVirt is undergoing an effort to decouple its virtualization-agnostic orchestration logic
from the underlying virtualization layer, which is covered by [VEP 82](https://github.com/kubevirt/enhancements/pull/311). Although a vast majority of the interaction with the virtualization layer is encapsulated in the `virt-launcher`, the `virt-handler` (being a node-level and a privileged component) is incharge of some operations that depend on the virtualization layer. As of today, the `virt-handler` logic is tightly coupled with the Libvirt/QEMU based virtualization stack. This VEP proposes a plugin framework for allowing cluster-admins (wanting to use alternative virtualization stacks) to provide their own implementations of these virtualization-oriented operations to the virt-handler core out-of-tree.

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

The plugin API proposed in this VEP is similar to the Node Hooks in [Structured Plugins](https://github.com/kubevirt/user-guide/blob/main/docs/cluster_admin/plugins.md). We propose to use the same gRPC over UNIX socket approach as the Structured Plugins. However, the two mechanisms differ in the following key aspect, that prevent us from simply designing the proposed plugins as yet another set of Structured Plugin Node Hooks.

1. Structured Plugins' Node Hooks are meant to **add** additional functionality beyond the default logic of virt-handler. This VEP proposes hooks that would **replace** the existing virtualization-oriented functionality.

2. Structured Plugins design allows multiple implementations of the same Node Hook. That is not a supported scenario for this VEP. Each plugin API RPC has a specific function and this VEP does not support multiple implementations of that function, called one after the other.

3. Structured Plugins Node Hooks are meant to be called during per-VMI reconciliation loop. This VEP proposes RPCs that need to be called during node initialization.

Structured Plugins are orthogonal to the proposed virt-runtime plugin in this VEP. Once the cluster-admin deploys the virt-runtime plugin to provide stack-specific functionality to virt-handler, they can still extend that functionality using Structured Plugins' Node Hooks.

## Design

This follow-up to [VEP 82](../82-plugin-virtstack/vep.md) moves
virtualization-stack-specific node operations by the `virt-handler` behind a runtime plugin.

![alt text](image.png)

### Deployment and responsibilities

**The Runtime Plugin is deployed as a privileged DaemonSet**, with one pod
on each node. It serves gRPC over a local UNIX socket.

| Component | Responsibility |
| --- | --- |
| `virt-handler` | Reconcile VMIs, invoke high-level RPCs, retry failures, and report Kubernetes status. |
| Runtime plugin | Find the VM processes and perform backend-specific privileged operations. |

`virt-handler` core invokes operations such as `AdjustVMIResources` via RPC; it does not prescribe
individual process, affinity, cgroup, or resource-limit changes.
Plugin authors and cluster administrators are responsible for the privileged implementation of these core operations and their safety and correctness.

The administrator grants the DaemonSet the host PID visibility and host mounts
needed by its implementation (similar to `virt-handler`).

VM lifecycle commands still go directly from `virt-handler` to the selected
launcher through the existing Command API. The Notify API, `api.Domain`, and
`DomainStats` remain shared handler-launcher contracts.

### Registration and socket discovery

Use the cluster-scoped `VirtualizationStackPlugin` CRD proposed by VEP #82.
The cluster admin declares the name of the UNIX socket which the runtime is listening on.

```yaml
apiVersion: virstackplugin.kubevirt.io/v1alpha1
kind: VirtualizationStackPlugin
metadata:
  name: cloud-hypervisor-mshv
spec:
  ...
  runtime:
    socketName: cloud-hypervisor-mshv-runtime.sock
  ...
```

Proposed host socket directory: `/var/run/kubevirt/virt-runtime/`.
Both `virt-handler` and the plugin mount it through `hostPath`. `virt-handler` looks for the socket declared in the `VirtualizationStackPlugin` CR and connects to it.

### Virt Runtime API

The Virt Runtime API consists of 4 RPCs.

| RPC | Purpose |
| --- | --- |
| `GetVirtStackDevices` | Return a list of devices that need to be added to the virt-launcher pod (e.g., `/dev/kvm`, `/dev/userfaultd`). |
| `GetNodeLabels` | Return opaque node-label key/value pairs. |
| `AdjustVMIResources` | Apply backend-specific VM resource adjustments before starting VM or before operations like VFIO device hotplug. |
| `HandleHousekeepingResources` | Configure supporting VM processes and threads after VM has started and all process/threads are created. |

The 1st two RPCs are called during Node Initialization. The last 2 RPCs are called in the VM reconciliation loop.

RPCs have deadlines and return explicit errors. The handler retries temporary failures and reports errors on affected VMIs. 
All RPC calls need to be idempotent, as they might be called multiple times due in the reconciliation process.

### RPC arguments and runtime behavior

#### 1. `GetVirtStackDevices`

**Arguments:** None

**Returns:** A non-empty `devices` list describing the `/dev/` devices required by launchers. Each element of this list contains the absolute host device path under `/dev/`, exposed at the same path in the launcher.

For example, a Cloud Hypervisor stack requiring userfaultfd access reports:

```yaml
devices:
  - /dev/mshv
  - /dev/userfaultfd
```

**How it is used:** During initialization of the VirtualMachineController, the `virt-handler` core queries the plugin for the set of devices that will be needed for launchers on this node. The `virt-handler` registers a "permanent" device plugin for each returned device - identical to how it's done today for `/dev/kvm` or `/dev/mshv`.

#### 2. `GetNodeLabels`

**Arguments:** None.

**Returns:** Opaque node-label key/value pairs.

**How it is used:** The Virt-Runtime reads a file generated by it's `launcher` init container to read the virtualizaiton capabilities supported on the node, and converts them to appropriate node labels.
The virt-handler core simply applies them, tracks ownership, and removes stale labels.

When the `PluggableVirtualizationStacks` FG is Enabled, the default node labels (generated by Libvirt) are not applied.

#### 3. `AdjustVMIResources`

**Arguments:**

  1. VMI snapshot, including its UID, resource requirements, lifecycle
and migration status, and `Status.ActivePods`
  2. VirtRuntimeContext, consisting of the following:
      1. the PID of the `virt-launcher` process.
      2. Node name
      3. KubeVirt configuration

**Returns:** Success or an error.

**How it is used:**

Today, `AdjustVMIResource` is invoked when reconciling VMI with VFIO passthrough.
This API would be used to perform privileged adjustments to the processes of the virt-launcher pod
for a VMI that is starting, or one that is about to undergo changes like VFIO passthrough (hotplug).

The `virt-runtime` plugin does the following:

1. Determine whether the VMI needs backend-specific resource adjustments, e.g., memlock limit adjustment.
2. Find the local launcher socket and obtain its server PID as described below.
3. Locate the backend's VMM or supporting daemon. The Libvirt implementation
   adjusts `virtqemud` before local QEMU creation and QEMU once it is running.
4. Apply the required adjustments. Today this sets unlimited memory-lock limits
   for workloads requiring locked memory, including VFIO, realtime, and SEV.

Core retains calls before VM startup, after migration-target preparation, when
the target domain is detected, and before host-device hotplug. The Runtime plugin implementation decides
the kinds of adjustments it needs to do.

**VMM Process discovery:** The Virt Runtime plugin uses the launcher PID passed to it as part of the `VirtRuntimeContext` struct to inspect its process-tree and locate the VMM process (or any other process that needs adjusting).

#### 4. `HandleHousekeepingResources`

**Arguments:**

  1. VMI snapshot, including its UID, resource requirements, lifecycle
and migration status, and `Status.ActivePods`
  2. VirtRuntimeContext, consisting of the following:
      1. the PID of the `virt-launcher` process.
      2. Node name
      3. KubeVirt configuration

**Returns:** Success or an error.

**How it is used:** Apply post-VM-sync modification to the virt-launcher's processes to converge them toward the VMI's desired configuration. Today, for Libvirt/KVM this includes creating the housekeeping cgroup, assigning its
CPU set, moving non-vCPU threads, setting realtime vCPU scheduling, and applying
PIT-thread scheduling/affinity where required. Other runtimes implement their
equivalent behavior without assuming QEMU thread names or cgroup layout.

Today, KubeVirt passes the `api.Domain` data structure to the Runtime interfaces to execute this function.
The `api.Domain` struct is used to get the current vCPU-pCPU pinning information.
For plugin virt-runtimes, this won't be available.
They will need to use an out-of-band RPC to fetch this information from the running VMM process in the virt-launcher.
The plugin-developer/cluster-admin would need to setup a shared volume between the `virt-runtime` pod and `virt-launcher` pod to store this RPC socket.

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
   pointing to those components.
5. **Install KubeVirt core.** Create the KubeVirt CR with
   `PluggableVirtualizationStack` enabled. The operator installs core and gives handler registration read/watch
   access and the shared socket mount.
6. **Discover Runtime Plugin and Finish Node Preparation.** If `PluggableVirtualizationStack` is enabled,
   the handler looks for the declared UNIX socket in the `virt-runtime` directory.
   On finding the desired socket, it connects to it and calls `GetVirtStackDevices` and `GetNodeLabels`.
   Based on the response of those RPCs it sets up the permanent device plugins and node labels.
8. **Create a VMI.** The `virt-controller` uses the launcher-rendering
   controller plugin to render a launcher pod with requests for all required device resources.
9. **Invoke the runtime.** During VMI reconciliation, the handler calls the
   runtime's resource and housekeeping RPCs. The plugin performs
   the operations and returns their results.

## Alternative Designs Considered

1. **Add `api.Domain` struct to the `HandleHousekeeping` plugin RPC call's arguments.**
Doing so would make it easy to get the most updated state of the running VM process
, without needing an out-of-band RPC to the VMM in virt-launcher.
However, it would require the virt-launcher plugin author to write a detailed adapter from their VMM's internal representation to `api.Domain` which is a non-trivial task.

## Implementation Plan

1. Isolate existing resource and housekeeping implementations without changing
   behavior; keep them available for default and legacy VMIs.
2. Define protobuf requests, responses, discovery negotiation, errors, and
   retry-safe operation semantics. Implement plugin-owned launcher discovery
   for resource adjustment and housekeeping. Pass serialized VMI/Domain data
   without handler object dependencies.
3. Add operator-bootstrap CRD installation and feature-gated registration
   watching.
   Add socket mounts, connection handling, and API negotiation to `virt-handler`.
4. Route resource and housekeeping calls using each VMI's resolved stack;
   preserve compatibility with the launcher Command and Notify APIs.
5. Add opaque-label ownership, device-list discovery and registration, and
   virtualization-stack readiness after the handshake, label application, and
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

1. Should the Virt-Runtime Plugin expose supported capabilities/functions through which the virt-handler core can determine if the plugin is supported ?
2. All plugins for virtualization stack, i.e., Virt Controller's plugin, Virt Runtime plugin and Virt Launcher are implemented by the same Plugin authors. They are responsible for maintaining any shared volume between the Virt Runtime pod and the Virt Launcher, which might be needed for any out-of-band management of the running VM process for specific virtualization stacks.
3. Are the proposed hook points - `AdjustVMIResources` and `HandleHousekeepingResources` adequate for any alternate virtualization stack?
   Answer: We believe so. Based on our research into Cloud Hypervisor, OpenVMM, and the existing QEMU/Libvirt stack, including KVM- and MSHV-backed configurations where supported, the two proposed RPCs— AdjustVMIResources and HandleHousekeepingResources —cover the privileged operations on virtualization-stack components identified for existing KubeVirt VMI features. The runtime plugin can apply these operations to whichever VMM processes, supporting daemons, workers, or threads its stack uses. The launcher retains ownership of its internal state and component lifecycle, coordinating with its runtime plugin when necessary. We have not identified a requirement for an additional privileged component-lifecycle hook in the stacks examined.
