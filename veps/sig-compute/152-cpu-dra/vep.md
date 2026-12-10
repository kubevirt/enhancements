# VEP #152: Support CPUs with DRA

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.10
- This VEP targets beta for version: TBD
- This VEP targets GA for version: TBD

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [x] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [x] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

This proposal adds support for [DRA](https://kubernetes.io/docs/concepts/scheduling-eviction/dynamic-resource-allocation/)-provisioned exclusive CPUs in KubeVirt.

With CPU DRA, CPU topology is advertised to the Kubernetes scheduler through `ResourceSlice` objects.
This makes CPU placement scheduler-visible and composable with other DRA resources such as GPUs, SR-IOV NICs and host devices.

This VEP uses [`dra-driver-cpu`](https://github.com/kubernetes-sigs/dra-driver-cpu) CPU DRA driver implementation.
That driver is an out-of-tree alternative to kubelet CPU Manager: it discovers node CPU topology, publishes CPUs via `ResourceSlice` (individual per-CPU devices or grouped consumable capacity), and isolates claimed workloads by pinning the consumer container cgroup through NRI.
It is mutually exclusive with kubelet CPU Manager on the same node.

Kubernetes is also closing the scheduler/kubelet accounting gap for DRA-managed node-allocatable resources (CPU, memory, and similar) via [KEP-5517](https://github.com/kubernetes/enhancements/issues/5517).
That work unifies DRA claim allocations with standard `node.status.allocatable` accounting so drivers like `dra-driver-cpu` no longer need fragile request-mirroring workarounds to avoid double-booking.

This VEP builds upon the core DRA infrastructure defined in VEP #10 ([kubevirt/enhancements/pull/11](https://github.com/kubevirt/enhancements/pull/11)).

## Motivation

Today, exclusive CPU placement in KubeVirt relies on `dedicatedCpuPlacement`. It requests a Guaranteed QoS virt-launcher pod so kubelet's static CPU Manager can pin exclusive host CPUs to the container. Which CPUs are chosen remains entirely in kubelet's hands after the pod is scheduled.

Operators can tune Topology Manager to improve CPU/device alignment, but that remains kubelet-local after bind. Exclusive CPUs can miss the NUMA of a GPU or SR-IOV NIC, or the pod can fail after the scheduler has already placed it.

CPU DRA addresses this by advertising CPU topology through `ResourceSlice`, allocating via standard claims, and letting the scheduler and driver cooperate on placement before the pod starts. The CPU DRA driver enables VirtualMachine workloads to request CPUs with specific topology and performance characteristics.

Key advantages:

- **Standard Kubernetes APIs:** Allocation uses `ResourceClaim`, `ResourceClaimTemplate`, and `DeviceClass` instead of kubelet-policy-specific side channels.
- **Same exclusive CPU request:** VMs keep using `cpu.cores` and `dedicatedCpuPlacement`. KubeVirt generates the CPU `ResourceClaim`.
- **Scheduler-visible allocation:** The synthesized claim is scheduled through standard DRA (`ResourceClaim`, `DeviceClass`, `ResourceSlice`) instead of kubelet-local CPU Manager.
- **Better lifecycle management:** The driver manages allocation, reservation, cleanup, and reclaim of unused CPUs.
- **Composable with other DRA devices:** The virt-launcher pod can carry the CPU claim alongside GPU/NIC claims from VEP #10.

## Goals

- Enable KubeVirt VMs to consume CPU resources via DRA using externally supplied DRA drivers (primarily [`dra-driver-cpu`](https://github.com/kubernetes-sigs/dra-driver-cpu))
- Have virt-controller synthesize the CPU claim from the VMI CPU topology (`cpu.cores` and related host-CPU accounting)
- For Beta, support CPU Manager and CPU DRA in separate worker pools in the same cluster
- For Beta, support live compute migration between compatible CPU DRA workers and preserve existing CPU Manager migrations

## Non Goals

- Deprecate kubelet CPU Manager support
- Deploy or manage external DRA CPU drivers in-tree
- Live migration of DRA-pinned VMIs in Alpha
- Live conversion between CPU Manager and CPU DRA, and live storage or decentralized migration for CPU DRA in the initial Beta scope
- CPU hotplug and post-copy live migration for DRA-backed VMIs in the initial Beta scope
- Provide memory placement or NUMA memory binding via the CPU DRA driver
- NUMA passthrough with CPU DRA is out of scope for this VEP and will be addressed in [VEP #115](../115-pcie-numa-topology-awareness/pcie-numa-topology-awareness.md).
- `groupBy: machine` (opaque `cpuset` from an external scheduler). This VEP’s synthesized claim has no such assignment.
- Allow the same node to publish the same CPUs in both grouped and individual CPU DRA modes
- Support both kubelet CPU Manager (`static` policy) and the DRA CPU driver on the same node at the same time
- Managed claim (see [Appendix: Phased follow-ups](#appendix-phased-follow-ups); covered by VEP #300)
- Advanced use cases that need host-allocation intent on the VMI (Phase 3; see [Appendix: Phased follow-ups](#appendix-phased-follow-ups)). 

## Definition of Users

- **User:** A person who wants exclusive, topology-aware CPUs for a VM via DRA
- **Admin:** A person who manages infrastructure, deploys the DRA CPU driver, and configures `DeviceClass` resources

## User Stories

- As a user, I want exclusive DRA CPUs by setting `dedicatedCpuPlacement` the way I do today but with a dra-driver, without writing a `ResourceClaim`
- As an admin, I want to control CPU allocation policies through DRA APIs (`DeviceClass`, driver mode) without modifying the VMI schema
- As a user running heterogeneous workloads, I want the virt-launcher pod to carry both the synthesized CPU claim and my GPU/NIC claims so the scheduler can select a node where all resources are available
- As an admin, I want to add a CPU DRA pool and live evacuate its workers while existing CPU Manager workloads keep their allocation and migration behavior

## Repos

[KubeVirt](https://github.com/kubevirt/kubevirt)
[user-guide](https://github.com/kubevirt/user-guide)

## Design

Alpha introduces `CPUsWithDRA`. With the gate disabled, `dedicatedCpuPlacement` uses kubelet CPU Manager. With it enabled, virt-controller synthesizes a DRA CPU claim for eligible dedicated-CPU VMIs. Beta separates feature availability from backend selection.

### Beta coexistence and boot defaults

A cluster can run CPU Manager (`cpuManagerPolicy: static`) on one worker pool and `dra-driver-cpu` (`cpuManagerPolicy: none`) on another. Separate pools let operators add DRA capacity while existing CPU Manager VMs keep booting and live migrating on their pool. A cluster with only CPU Manager workers can upgrade without deploying the driver. Each worker uses one backend and each live migration stays within its backend.

The administrator scopes the driver DaemonSet to the DRA pool using its worker enrollment selector and configures a compatible `DeviceClass`. The administrator or their platform operator maintains the proposed `kubevirt.io/dra-cpu=true` node capability label after verifying the node has CPU Manager disabled, the driver is registered with kubelet, the runtime supports NRI pinning, and the driver publishes the compatible CPU resources. Clear the label before removing that configuration and when the node no longer meets those requirements. The enrollment selector can place the driver before its capability label is present.

Virt-controller renders the CPU request before applying placement. CPU Manager launchers and migration targets keep their standard CPU requests and limits and require `kubevirt.io/cpumanager=true`. DRA launchers, volume-binding Pods and migration targets require the DRA capability label and carry a generated CPU claim. The scheduler also checks whether the claim fits the advertised capacity alongside the workload's other placement constraints. A DRA Pod with no fitting allocation stays Pending and reports the scheduling reason.

#### Beta backend configuration

The proposed `domain.cpu.allocationBackend` field accepts `CPUManager` or `DRA` with `dedicatedCpuPlacement: true`. A VM can override the cluster default in its VMI template. A standalone VMI sets the same field under `spec.domain.cpu`. The following fragments show the proposed API for review.

```yaml
# VirtualMachine
spec:
  template:
    spec:
      domain:
        cpu:
          dedicatedCpuPlacement: true
          allocationBackend: CPUManager
---
# KubeVirt
spec:
  configuration:
    cpuAllocation:
      defaultBackend: DRA
```

An explicit choice wins. Virt-api defaults the VM template when a new VM requests dedicated CPUs without specifying a backend. It uses the KubeVirt CR default, then `CPUManager` if the cluster default is unset. Virt-api defaults a new standalone VMI in the same way. Controllers that replace standalone VMIs should save the explicit choice in their source manifests. Virt-controller uses the stored choice on subsequent VM starts. Changing the cluster default affects new choices. Editing the VM template changes the backend on the next cold start. A running launcher keeps its current backend, including during live migration.

Check the effective `CPUsWithDRA` gate at admission and before creating each new DRA launcher, volume-binding Pod, or migration target. The upstream Beta default can be overridden by distributors or operators. A resolved DRA choice with the gate off fails with a clear reason and keeps its configured choice. CPU Manager starts and migrations continue with either gate state. Admission applies DRA-specific restrictions to the selected backend, so CPU Manager workloads can retain `numa.guestMappingPassthrough`. See [Beta upgrade and rollback](#beta-upgrade-and-rollback) for already-running workloads and the transition from Alpha.

### Beta live migration

Live compute migration preserves the backend of the running launcher Pod. For a dedicated-CPU VMI, the reserved CPU claim reference identifies a DRA launcher, including one using an Alpha named claim. Admission, `LiveMigratable` status and target rendering use the backend observed for the active launcher UID. If the source cannot be identified, wait for it to reconcile or fail with a clear reason. Migration placement still checks CPU compatibility, storage, affinity and version constraints.

| Running source | CPU Manager destination | CPU DRA destination |
| --- | --- | --- |
| CPU Manager | Existing path, with the gate on or off | Deferred |
| CPU DRA | Deferred | Supported when the gate is enabled and another compatible worker can satisfy the claim |

For CPU DRA, the destination needs its own CPU allocation before the guest moves:

1. Virt-controller creates or reuses a namespaced, VMI-owned `ResourceClaimTemplate` containing the source's effective grouped CPU request. Template reuse requires the same VMI UID and request spec. The target launcher references the template and exposes the reserved claim alias to the compute container.
2. Kubernetes creates a separate `ResourceClaim` owned by the target Pod and allocates it on a different worker. The source retains its own claim and allocation during preparation. The target never references the source claim or copies its allocation status.
3. The CPU driver prepares the allocation and NRI restricts the target compute container's cpuset. The existing dedicated-CPU migration pinning path maps vCPU, emulator and supported IO thread pins to the target CPUs. The guest keeps its CPU topology.
4. Keep the source allocation until the migration completes, the target acknowledges a ready domain and takes ownership of the VMI, and the migration state permits source teardown. Kubernetes releases the allocation when normal source Pod cleanup ends its consumption. Target preparation and timeout alone cannot release the source allocation. On pre-cutover abort, keep the source claim while the source remains authoritative and clean up the failed target. If ownership has transferred, recovery preserves the active target and its claim through migration-object cleanup. A retry that creates a new target Pod gets a new claim.

Initial DRA migration uses pre-copy with a fixed effective CPU count. If the migration policy allows post-copy, the DRA migration still uses pre-copy and the existing pause or abort behavior. CPU hotplug on a running DRA VMI would need a separate allocation-growth design. Reject a DRA migration with an in-flight CPU resize or a request that changes the running CPU allocation. The existing CPU Manager hotplug path continues.

#### Beta cold-start accounting and volume binding

Keep the named VMI-owned claim for cold starts and the `WaitForFirstConsumer` temporary Pod. Beta launches, temporary Pods and migration targets use native CPU accounting on the supported Kubernetes and driver versions. Their CPU claim supplies the exclusive CPU quantity without Alpha's mirrored compute-container CPU requests and limits. An already-running Alpha Pod keeps its mirrored requests, allocation and cgroup setup until retirement. Enabling the native accounting path for new Pods does not rewrite it. The supported upgrade must verify that the driver can preserve its prepared allocation and that the scheduler counts its CPU footprint once while it overlaps a claim-only target.

[KEP 5517](https://www.kubernetes.dev/resources/keps/5517/#sharing-mapped-claims-across-pods) allows a directly mapped claim to have only one consuming Pod. KubeVirt sequences the storage-binding handoff:

1. Schedule the temporary Pod with the named CPU claim and the unbound volumes. The scheduler finds a worker that can satisfy both.
2. Once the PVCs are bound, stop the temporary Pod. Wait until it has stopped and Kubernetes has removed its UID from the claim's consumer reservations before creating the real launcher. Keep the claim object and use normal Kubernetes deallocation and driver cleanup.
3. Create the launcher with the named claim and the bound volumes. The scheduler checks the bound volumes' topology and allocates CPUs again if Kubernetes cleared the old allocation. If capacity was taken in the meantime, report why the launcher is Pending and retry through ordinary scheduling. Retain the volumes and their placement constraints.

Reconciliation must resume this sequence after controller restart. Once volumes have bound, it must not recreate the temporary consumer. Migration targets always use their separate template-generated claim.

### Mutual exclusivity with guest NUMA passthrough

Alpha: CPU DRA and `spec.domain.cpu.numa.guestMappingPassthrough` are **mutually exclusive**.

`guestMappingPassthrough` mirrors host NUMA cells into the guest and depends on kubelet Memory Manager / Topology Manager to keep guest memory on those cells, with exclusive CPUs from CPU Manager. The CPU DRA path has no memory-alignment anchor, and the synthesized claim is one request from one group device (typically one NUMA node). That cannot back a multi-cell passthrough map.

When `CPUsWithDRA` is enabled and the VMI sets `numa.guestMappingPassthrough`:

- **virt-api** rejects the combination at admission so the user gets a clear error instead of a topology that is not memory-backed.
- **virt-controller** does not synthesize a CPU `ResourceClaim` and uses the existing dedicated-CPU / kubelet CPU Manager pod path — the same path as when the feature gate is off.

#### After CPU and memory DRA drivers

Users still set `dedicatedCpuPlacement` and `guestMappingPassthrough`. Once a memory DRA driver exists, virt-controller or VEP #300 can align CPU and memory claims with `matchAttribute` on NUMA so the scheduler places both on the same node or leaves the pod `Pending`. Topology Manager `best-effort` does not guarantee that today, and CPU DRA alone gives Memory Manager no CPU hint — that is why Alpha refuses the combination. Multi-cell passthrough stays [VEP #115](../115-pcie-numa-topology-awareness/pcie-numa-topology-awareness.md); this Alpha stays XOR with `guestMappingPassthrough`.

### Responsibility boundary

- **Admin owns:**
  - driver/operator deployment
  - `DeviceClass` definitions (this VEP uses `dra.cpu` to match [`dra-driver-cpu`](https://github.com/kubernetes-sigs/dra-driver-cpu))
  - grouped-mode **group granularity** via `driverConfig.groupBy` (default `numanode`; also `socket` or `machine`). This is driver/admin config, not a field on the synthesized claim. `groupBy: machine` is unsupported here (see [Grouped mode](#grouped-mode)).
  - node mutual exclusivity for exclusive CPU allocation: run either kubelet CPU Manager (`static`) or the CPU DRA driver on a node, not both (`cpuManagerPolicy: none` on DRA CPU nodes; see [`dra-driver-cpu` configuration](https://github.com/kubernetes-sigs/dra-driver-cpu/blob/main/docs/user/configuration.md))
- **KubeVirt owns:**
  - synthesizing the CPU `ResourceClaim` from the VMI CPU topology and attaching it to the virt-launcher pod
  - applying the allocated exclusive CPUs to the libvirt domain XML via the existing dedicated-CPU cgroup cpuset path
- **User owns:**
  - requesting exclusive CPUs with the existing VMI CPU fields (`cpu.cores`, `dedicatedCpuPlacement`, and related topology / IO / emulator settings)

### External Dependencies

- A DRA CPU driver is an external dependency; it is selected and deployed outside KubeVirt, and is not delivered by this VEP.
- This VEP uses [`dra-driver-cpu`](https://github.com/kubernetes-sigs/dra-driver-cpu) CPU DRA driver implementation.
- Driver capability requirements:
  - Must publish CPU availability through Kubernetes `ResourceSlice` objects
  - Must support the grouped / consumable-capacity claim shape KubeVirt synthesizes
  - Must pin the virt-launcher compute container's cgroup to the exclusive CPUs allocated to the synthesized claim (NRI), the same isolation kubelet CPU Manager provides today
  - For claim-only accounting (no mirrored `resources.requests/limits.cpu`): must publish `nodeAllocatableResourceMappings` on `ResourceSlice` devices so claimed CPUs map into `node.status.allocatable` CPU (KEP-5517). Until `dra-driver-cpu` lands that, Alpha keeps request/limit mirroring as a workaround.
- **Grouped / consumable-capacity claims:** CPU grouped mode uses Kubernetes [DRA consumable capacity](https://kubernetes.io/docs/concepts/scheduling-eviction/dynamic-resource-allocation/#consumable-capacity) (`DRAConsumableCapacity`). That feature is **beta and enabled by default on Kubernetes v1.36+**. KubeVirt does not add a separate feature gate for it; `CPUsWithDRA` remains the only KubeVirt gate. On older clusters the Kubernetes gate must be enabled explicitly.
- **Alpha workaround:** Until the driver publishes node-allocatable mappings, `dra-driver-cpu` still expects the claimed CPU count mirrored in the pod's standard `resources.requests/limits.cpu` to avoid double-booking. Virt-controller derives mirrored requests/limits from the [CPU accounting](#cpu-accounting) host CPU total.

### CPU DRA driver

With CPU DRA, a driver runs on each node and publishes CPU availability through Kubernetes `ResourceSlice` objects.
[`dra-driver-cpu`](https://github.com/kubernetes-sigs/dra-driver-cpu) historically supported two modes via `--cpu-device-mode`: **grouped** (default, consumable capacity) and **individual** (one device per CPU). Individual mode is being **deprecated**. KubeVirt synthesizes grouped-mode claims only.

KubeVirt's synthesized claim uses **grouped mode** (the driver default). Individual mode remains a driver capability; this VEP does not synthesize per-CPU device claims or surface CEL selectors on the VMI.

#### Individual mode

Individual mode publishes each allocatable CPU as a separate DRA device.

Example:
```text
CPU 0
CPU 1
CPU 2
CPU 3
```

The scheduler can select exact CPUs based on attributes such as CPU ID, core, socket, NUMA node, or CPU type.
Individual mode is useful when a workload requires precise CPU placement. Expressing that from a VMI would need a user-authored claim API, which is out of scope here.

#### Grouped mode

In grouped mode, CPUs are requested as consumable capacity from a **group device**. Group granularity is **not** on the claim: the admin sets `driverConfig.groupBy` (`numanode` by default; also `socket` or `machine`). The driver publishes one consumable-capacity device per NUMA node or socket accordingly.

Example with the default `groupBy: numanode`:
```text
NUMA node 0: capacity 32 CPUs
NUMA node 1: capacity 32 CPUs
```

This claim shape depends on Kubernetes `DRAConsumableCapacity`, which is available by default on **v1.36+** clusters.

The synthesized claim is a **single** request for *N* CPUs (`dra.cpu/cpu: "<hostCPUs>"`) with **no CEL selector**. Kubernetes DRA allocates that request from **one** group device, so all of a VM’s exclusive CPUs come from one group. With default `groupBy: numanode`, they stay on a **single NUMA node** by construction. The driver then picks physical CPUs inside that group.

That NUMA confinement is the locality this VEP gets without a VMI NUMA API. It is **not** guest NUMA passthrough: Alpha does not combine CPU DRA with `numa.guestMappingPassthrough` (see [Mutual exclusivity with guest NUMA passthrough](#mutual-exclusivity-with-guest-numa-passthrough)). Memory binding and multi-cell guest maps remain [VEP #115](../115-pcie-numa-topology-awareness/pcie-numa-topology-awareness.md).

`groupBy: machine` (one machine-wide capacity device) is **unsupported** here. In that mode an external scheduler must inject opaque `cpuset` assignments into the claim allocation.

If finer per-claim narrowing is ever needed (a specific NUMA node or socket among several), a CEL selector on the published group-device attributes can constrain which group the single request binds to. This VEP does not add that to the synthesized claim; grouping stays the admin’s `groupBy` choice.

### Alpha VMI API

Exclusive CPU allocation stays on the existing CPU fields:

- `dedicatedCpuPlacement` — the user-facing request for exclusive host CPUs (unchanged YAML)
- `cpu.cores` / `sockets` / `threads` — guest topology, and the input virt-controller uses to size the claim
- `isolateEmulatorThread`, `ioThreads.supplementalPoolThreadCount` — additional host CPUs included in the claim (see [CPU accounting](#cpu-accounting))

When `CPUsWithDRA` is disabled, `dedicatedCpuPlacement` continues to use kubelet CPU Manager, as today.

When `CPUsWithDRA` is enabled, the same VMI spec is served by DRA: virt-controller creates the claim and attaches it to the virt-launcher pod — except when `numa.guestMappingPassthrough` is set; then CPU DRA is not used.

### CPU accounting

CPU DRA must account for guest vCPUs and any additional host CPUs used by emulator or IO threads:

```text
hostCPUs = guestVCPUs + supplementalPoolThreadCount + emulatorThreadCPUs
```

- **`guestVCPUs`**: `cores` × `sockets` × `threads`
- **`supplementalPoolThreadCount`**: from `ioThreads.supplementalPoolThreadCount` (`supplementalPool` policy)
- **`emulatorThreadCPUs`**: `1` (or `2` with even-parity) if `isolateEmulatorThread`; else `0`

Example: a VM with `cores: 8`, `isolateEmulatorThread: true`, and `ioThreads.supplementalPoolThreadCount: 2` needs a claim for **11** CPUs (`8 + 1 + 2`), not 8.
Undersizing leaves virt-launcher unable to pin emulator/IO threads; oversizing wastes exclusive CPUs.

Virt-controller sizes the synthesized claim to `hostCPUs`, so claim-size consistency is by construction.

### Alpha component changes

**virt-api**

- When `CPUsWithDRA` is on and `dedicatedCpuPlacement` is set, reject `numa.guestMappingPassthrough` at admission. See [Mutual exclusivity with guest NUMA passthrough](#mutual-exclusivity-with-guest-numa-passthrough).

**Virt-Controller**

When `CPUsWithDRA` is enabled and the VMI requests exclusive CPUs (`dedicatedCpuPlacement: true`) **and** `numa.guestMappingPassthrough` is unset:

- Computes `hostCPUs` from [CPU accounting](#cpu-accounting) (`cpu.cores` × `sockets` × `threads`, plus emulator / IO-thread extras).
- Creates a KubeVirt-owned `ResourceClaim` (owner-ref the VMI) for that many CPUs in grouped mode, using DeviceClass `dra.cpu`:

  ```yaml
  spec:
    devices:
      requests:
      - name: cpu
        exactly:
          deviceClassName: dra.cpu
          capacity:
            requests:
              dra.cpu/cpu: "<hostCPUs>"
  ```

- Attaches the claim to the virt-launcher pod via `spec.resourceClaims[]` (`resourceClaimName`) and `containers[].resources.claims[]`, merging with any user claims from `vmi.spec.resourceClaims` (GPUs, NICs, host devices from VEP #10). Alpha does **not** treat a user-authored CPU claim in `vmi.spec.resourceClaims` as the exclusive-CPU path.
- **Alpha:** the virt-launcher pod carries **both** the synthesized DRA claim and mirrored `resources.requests/limits.cpu` (from `hostCPUs`) while `dra-driver-cpu` still requires mirroring. Mirrored CPU request equals limit, and `dedicatedCpuPlacement` already requires matching memory request/limit, so the pod stays **Guaranteed QoS** — the same class as the CPU Manager path.
- **After driver support for KEP-5517 mappings:** drop mirrored CPU requests/limits and rely on claim-only allocation; kubelet (v1.37+) already applies `pod.status.nodeAllocatableResourceClaimStatuses` for cgroup and OOM accounting when `DRANodeAllocatableResources` is enabled. Whether that claim-only pod stays Guaranteed or becomes Burstable is a Beta decision (see [Open Issues](#open-issues)).
- Virt-controller fails pod creation only when it cannot create the ResourceClaim or render the virt-launcher pod. A missing dra.cpu DeviceClass is not that failure. In this case, the apiserver accepts the claim, the scheduler resolves the class at allocation time, and the launcher pod stays Pending. see [reference](https://github.com/kubernetes/kubernetes/pull/120213)

When `CPUsWithDRA` is disabled, or the VMI sets `numa.guestMappingPassthrough`, virt-controller does not create a CPU claim and keeps the existing dedicated-CPU / kubelet CPU Manager pod path.

**Virt-Launcher**

- Uses the existing dedicated-CPU path: read the compute container's cgroup cpuset and write libvirt `<cputune><vcpupin .../></cputune>`. Emulator and supplemental IO thread pins reuse that same path when those features are enabled.
- Does **not** parse `DRA_CPUSET_*` or other per-claim CPU env vars (see [Per-claim DRA_CPUSET environment variables](#per-claim-dra_cpuset-environment-variables)).
- The `dra-driver-cpu` NRI plugin pins the virt-launcher compute container's cgroup to the exclusive CPUs allocated to the synthesized claim. virt-launcher then sees the same isolated cpuset it sees today under kubelet CPU Manager.

## Alpha API Examples

The [`dra-driver-cpu`](https://github.com/kubernetes-sigs/dra-driver-cpu) grouped-mode `ResourceSlice` examples are published at
[dra-driver-cpu resourceslices examples](https://github.com/kubernetes-sigs/dra-driver-cpu/blob/main/docs/user/resourceslices-examples.md).

The user authors only the VMI. virt-controller creates the claim and pod.

```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachineInstance
metadata:
  name: vmi-with-cpu-dra
spec:
  domain:
    cpu:
      cores: 10
      threads: 1
      sockets: 1
      dedicatedCpuPlacement: true
    resources:
      requests:
        memory: 8Gi
```

With `CPUsWithDRA` enabled, virt-controller creates a `ResourceClaim` equivalent to:

```yaml
apiVersion: resource.k8s.io/v1
kind: ResourceClaim
metadata:
  name: vmi-with-cpu-dra-cpu
  ownerReferences:
  - name: vmi-with-cpu-dra
    # ...
spec:
  devices:
    requests:
    - name: cpu
      exactly:
        deviceClassName: dra.cpu
        capacity:
          requests:
            dra.cpu/cpu: "10"
```

and renders the virt-launcher pod:

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: virt-launcher-vmi-with-cpu-dra
spec:
  containers:
  - name: compute
    image: virt-launcher
    resources:
      requests:
        cpu: "10"
        memory: 8Gi
      limits:
        cpu: "10"
        memory: 8Gi
      claims:
      - name: cpu-dra
        request: cpu
  resourceClaims:
  - name: cpu-dra
    resourceClaimName: vmi-with-cpu-dra-cpu
status:
  nodeAllocatableResourceClaimStatuses:
  - resourceClaimName: vmi-with-cpu-dra-cpu
    containers:
    - compute
    direct:
    - name: cpu
      quantity: "10"
```

After the driver prepares the claim, NRI pins the compute container cgroup to the allocated exclusive CPUs (for example `0-9`). virt-launcher writes `<vcpupin>` from that cgroup cpuset, the same as today's `dedicatedCpuPlacement` path.

## Alternatives

### User-facing DRA API (`domain.cpu.dra` + authored `ResourceClaim`)

Expose DRA the way GPUs and host devices work: the user (or an admin) creates a CPU `ResourceClaim` / template, then wires it on the VMI with a ClaimRequest on the CPU object:

```yaml
domain:
  cpu:
    cores: 10
    dra:
    - claimName: cpu-claim
      requestName: req-cpu
```

or an inline `CPUSource` that treats `dedicatedCpuPlacement` and `dra` as mutually exclusive backends.

Rejected as the default exclusive-CPU path. `cpu.dra` only exists to point at a claim the user already wrote.

- It names the implementation (DRA) on the VM spec. `dedicatedCpuPlacement` already means “this VM needs exclusive host CPUs.” The later CPU Manager backing made that field *sound* like a kubelet mechanism; `cpu.dra` would leak the new mechanism in the other direction.
- The user would have to know whether the node runs CPU Manager or a DRA CPU driver and rewrite the VM when that changes. `dedicatedCpuPlacement: true` expresses the exclusive CPU request in both stages. The Beta backend choice leaves claim synthesis and node placement to KubeVirt and the scheduler.
- CPUs are a quantity plus exclusivity (and later, optional topology). GPUs and host devices are discrete attachments, so `claimName` / `requestName` on the device is natural. Copying that onto `domain.cpu` is the wrong shape.
- The host CPU count is already `cores × sockets × threads` plus emulator and IO threads. Restating that in a `ResourceClaim` is verbose, easy to undersize, and requires knowing KubeVirt’s [CPU accounting](#cpu-accounting) formula. Regular VM authors should not need to be aware of this.


`vmi.spec.resourceClaims` is the VEP #10 field for user-authored GPU/NIC/host-device claims. It is **not** an Alpha escape hatch for an already-authored CPU claim: exclusive CPUs come from `dedicatedCpuPlacement` and the synthesized claim. A later follow-up can wire a user-authored CPU claim there if needed; regular exclusive-CPU users never write it.

### Per-claim DRA_CPUSET environment variables

`dra-driver-cpu` inject `DRA_CPUSET_<claimUID>=<cpuset>` via CDI and have virt-launcher parse those env vars to write `<vcpupin>`.

Rejected. One exclusive synthesized claim looks unambiguous, but the virt-launcher pod can carry **multiple** CPU claims. A dedicated claim is the set virt-launcher must pin 1:1; a shared claim is a floating set. Each claim gets its own `DRA_CPUSET_<claimUID>`, and nothing in the env name says which is dedicated and which is shared. virt-launcher cannot choose the right pin set vs float set from env vars alone.

The same ambiguity shows up for mixed exclusive/shared guests in [Phase 3](#phase-3--advanced-use-cases-host-allocation-intent): domain XML needs host-allocation intent on the VMI, not a bag of per-claim cpusets.

Alpha therefore keeps the existing `dedicatedCpuPlacement` path: NRI isolates the compute container cgroup to the exclusive allocation, and virt-launcher pins from that cgroup. No new env-var parser in virt-launcher. In future, we can extend it to the env variable as a performance improvement in the future.

### Extend kubelet CPU Manager / Topology Manager

Keep exclusive CPUs on kubelet `static` CPU Manager and try to close the topology gap with Topology Manager.

This is the path `dedicatedCpuPlacement` uses today, and it remains supported when `CPUsWithDRA` is disabled. It does not solve the scheduling problem this VEP targets:

- The scheduler is blind to topology at placement time. The scheduler only sees aggregate `cpu` requests, so a pod can land on a node whose remaining topology cannot satisfy exclusive CPUs aligned with a GPU or NIC. 
- CPU Manager and Topology Manager both run inside the kubelet, after the scheduler has already bound the pod to a node.
- Topology Manager is node-local. So the scheduler picks a node against `Allocatable.cpu`, the kubelet's Topology Manager then tries to find a NUMA-aligned allocation, discovers it cannot, and rejects the pod with a `TopologyAffinityError`.
- Co-locating CPUs with DRA GPUs, SR-IOV NICs, or host devices needs a scheduler-visible claim, not a second kubelet-local policy.
- kubelet CPU Manager and `dra-driver-cpu` cannot own the same CPUs on one node. Extending CPU Manager would fight the driver rather than compose with the rest of DRA (VEP #10).

DRA is the Kubernetes API for scheduler-visible, topology-aware allocation. This VEP consumes it; it does not replace CPU Manager in-tree or require kubelet changes.


## Scalability

This integration follows the existing DRA scalability model used for other device types (for example, GPUs and HostDevices).
See [VEP #10](../10-dra-devices/vep.md#scalability) for details. virt-launcher does not watch `ResourceClaim` or `ResourceSlice`. It pins from the compute container's cgroup cpuset (the existing dedicated-CPU path).

Alpha creates one synthesized `ResourceClaim` per DRA-backed VMI. Beta adds a Pod-owned claim for each DRA migration target. A migration can hold a source and a target allocation during handoff. These objects scale with the number of VMIs and launchers. Virt-controller does not need to watch `ResourceSlice`.

Synthesized claims are grouped-mode (one consumable-capacity request per VM), so `ResourceSlice` size stays proportional to NUMA/socket groups rather than per-CPU devices.

## Update/Rollback Compatibility

### Alpha upgrade and rollback

Upgrade is compatible: there are no VMI API changes. With `CPUsWithDRA` disabled, `dedicatedCpuPlacement` keeps using kubelet CPU Manager.

Rollback: disable the feature gate. Restart (or delete) VMIs that used DRA CPUs so they recreate on the CPU Manager path before rolling KubeVirt back.

virt-controller synthesizes the `ResourceClaim`; virt-launcher pins from the container cgroup. A rolling upgrade can run those at different versions. The gate is off by default, so clusters that have not enabled it are unaffected.

Both old and new virt-launcher already use the dedicated-CPU cgroup path, so mixed versions do not change guest pinning.

| Controller | Launcher | Claim | Guest pinning |
| --- | --- | --- | --- |
| new | new | yes | cgroup cpuset (NRI isolated by DRA) |
| new | old | yes | cgroup cpuset (NRI isolated by DRA) |
| old | new | no | cgroup cpuset (CPU Manager if `dedicatedCpuPlacement`) |
| old | old | no | CPU Manager / existing `dedicatedCpuPlacement` |

**New controller / old launcher:** NRI still pins the container to the claimed exclusive CPUs. The old launcher already writes `<vcpupin>` from that cgroup.

**Old controller / new launcher:** no CPU claim is synthesized. The new launcher uses the same cgroup path under CPU Manager.

### Beta upgrade and rollback

#### Preserve CPU backends before switching defaults

1. Virt-operator records the pre-upgrade effective `CPUsWithDRA` setting and an upgrade-pending condition in KubeVirt status before rolling out the controllers that implement Beta defaulting. The compatibility stage preserves the old effective gate unless the administrator explicitly changes it. The upgraded API serves the new backend field and the controllers honor the pending condition before applying Beta defaulting. Old launchers keep their existing claims and pinning through the rollout.
2. Once the new field is served, the administrator records the observed backend in the VM template for each running dedicated-CPU VM. Use the active launcher for that VM's VMI and the reserved CPU claim reference to identify DRA. For stopped VMs and running VMs whose launcher is unavailable, the administrator supplies the intended backend. GitOps and other external owners add the choice to their source manifests, including templates that recreate standalone VMIs.
3. During the transition, virt-api requires an explicit backend on new dedicated-CPU VMs and VMIs. It leaves unset choices on existing VM templates for the administrator to fill. Virt-controller delays starts and automatic restarts of existing dedicated-CPU VMs until the template contains a recorded choice and reports the reason in VM status. A workload with a recorded backend can start subject to the effective gate and normal placement checks.
4. After checking the stored VM templates and confirming external sources have been updated, the administrator sets the intended cluster default in the KubeVirt CR, including `CPUManager` for a cluster keeping the baseline. Virt-operator verifies the in-cluster inventory before clearing the upgrade-pending condition. The new default then applies to new workload choices. Existing recorded choices also cover VMs restarted automatically after the transition.

#### Migrate a running Alpha workload

Enable DRA migration after the rollout has a controller that can render a template-backed target and source and destination nodes running the desired, migration-capable virt-handler version. Require the desired handler image hash on both sides for the initial Beta DRA path. Exclude target nodes without the DRA capability label or a compatible CPU driver, claim class and native accounting configuration. The scheduler must still find capacity compatible with the VM's CPU model, CPU features, affinity and volumes.

The original Alpha launcher can remain the source when its migration protocol and pinning behavior are supported by the upgraded components. Its VMI-owned named claim stays allocated on the source node. The upgraded controller synthesizes a fresh target claim using the same effective CPU request and a compatible driver and class. The VMI and guest CPU topology stay the same. After confirmed handoff, source Pod cleanup releases the Alpha allocation. The unallocated claim object can remain until VMI cleanup. If the upgrade changes the driver or class, preserve compatibility with the source's prepared allocation until it is released.

#### Disable the gate or roll back

Explicitly disabling the gate blocks new DRA launches and creation of new DRA migration targets. Running launchers retain their claims. Migration targets already created can complete or follow normal abort and cleanup. CPU Manager launches and migrations remain available. Keep the driver installed until its active allocations are released. To live evacuate DRA workers, leave the gate on and provide another compatible DRA worker with spare capacity. Moving a DRA VM back to CPU Manager for rollback requires an explicit backend change and a cold restart on a compatible worker.

## Functional Testing Approach

- **Unit tests (Alpha):** all KubeVirt-owned behavior, including the negatives the design already implies. `hostCPUs` accounting; synthesized grouped claim (DeviceClass `dra.cpu`); claim attach/merge with user GPU/NIC claims; virt-api reject of `numa.guestMappingPassthrough` when the gate is on; virt-launcher continues to pin from the compute container cgroup cpuset; missing `dra.cpu` DeviceClass → virt-controller still creates the claim and virt-launcher pod, and the pod stays Pending; virt-controller fails pod creation only when the ResourceClaim cannot be created or the pod cannot be rendered.
- **No mock e2e.** Allocation and NRI cgroup isolation require a DRA CPU driver. Without one the virt-launcher stays Pending on an unallocated claim. Claim rendering and the negatives above are unit-tested instead.
- **Manual / external (Alpha):** validation with [`dra-driver-cpu`](https://github.com/kubernetes-sigs/dra-driver-cpu). Not an in-tree CI-gating lane.
- **E2E (Beta):** in-tree CI-gating lane with real [`dra-driver-cpu`](https://github.com/kubernetes-sigs/dra-driver-cpu) (required for Beta and GA).
  - Migrate an Alpha DRA VM after an in-place upgrade without restarting its original launcher first. Verify distinct source and target claims, unchanged guest CPU topology, target-local pinning and release of source capacity. Repeat from the template-backed launcher.
  - Verify the supported upgrade with an Alpha source using mirrored CPU requests and a Beta target using native DRA accounting.
  - Exercise insufficient capacity, abort and retry. Inject failures immediately before target acknowledgement and after ownership transfers. Verify that recoverable failures retain the allocation needed by the authoritative launcher and that cleanup releases only the retired allocation.
  - Exercise `WaitForFirstConsumer` with native accounting on a node with capacity for one CPU claim. Verify sequential reservation, preserved volume topology, recovery through controller restart and a Pending launcher if the freed capacity is consumed.
  - Test both pools in one cluster. Verify legacy migration with the gate on and off, the configured DRA boot default and per-VM override, an upgrade-time automatic restart with and without a recorded backend, and explicit gate disable before and after target creation.
  - Exclude a worker running an older virt-handler, a worker with an incompatible driver or class, and a worker whose DRA capability label was removed. Verify that DRA CPU hotplug and post-copy are outside the supported path and that CPU Manager behavior is preserved.

## Implementation History

- 2026-07-31: Initial design/VEP proposal for DRA-backed CPU support

### KEP-5517 implementation history

- **Alpha (Kubernetes v1.36):**  
    - Feature gate `DRANodeAllocatableResources` introduced, disabled by default.
    - Core API changes — `Device.NodeAllocatableResourceMappings` and `PodStatus.NodeAllocatableResourceClaimStatuses`.
    - Scheduler uses ResourceClaim via `DynamicResources` plugin for node allocatable resource accounting.
    - Kubelet still uses spec.requests for cgroup enforcement.
    - In-Place Pod Resizing blocked for pods using DRA node allocatable resources (API validation restriction).

- **Alpha2 (Kubernetes v1.37):**
    - Kubelet cgroup enforcement — reads `pod.status.nodeAllocatableResourceClaimStatuses` for `cpu.max`, `cpu.weight`, `memory.max`, hugepage limits, OOM score adjustments.
    - Supports both mapping models — direct (exclusive CPUs, consumable capacity pools) and overhead (accelerator host memory dependencies).
    - In-Place Pod Resizing restriction lifted for standard spec resources on DRA pods.

- **Beta (Kubernetes v1.38):**
    - At least one DRA driver has integrated NodeAllocatableResourceMappings in ResourceSlice and validated end-to-end.

## Graduation Requirements

### Alpha

- Behavioral changes behind the `CPUsWithDRA` feature gate (no VMI API changes)
- virt-controller synthesizes grouped-mode CPU claims from `cpu.cores` / host-CPU accounting
- virt-launcher pins from the compute container cgroup cpuset (existing dedicated-CPU path); NRI isolates that cgroup to the synthesized claim
- Virt-launcher pod carries both `resources.requests/limits.cpu` and the synthesized DRA claim; pod remains **Guaranteed QoS**
- Unit tests
- Manual validation with `dra-driver-cpu`
- No in-tree CI e2e gate

### Beta

- Feature gate **on by default** (still disable-able)
- Preserve CPU Manager workloads, including in clusters without the CPU DRA driver. Verify same-backend live migration, coexistence and the Alpha upgrade and rollback paths.
- Depends on **`dra-driver-cpu`** publishing `nodeAllocatableResourceMappings` in `ResourceSlice` (KEP-5517 driver integration). Kubernetes kubelet/scheduler Alpha2 support already landed in **v1.37**.
- Once the driver lands mappings, use native DRA accounting on Beta launches and migration targets, drop mirrored CPU requests and limits, and verify the Alpha-to-Beta accounting and volume-binding handoff. Resolve Beta QoS with the supported Kubernetes and driver versions.
- In-tree **CI-gating e2e** with `dra-driver-cpu`
- User documentation

### GA

- CI-gating e2e lane remains required
- Upgrade/downgrade testing
- Scale testing on large nodes and large dedicated-CPU VMI counts

## References

- [Kubernetes Dynamic Resource Allocation](https://kubernetes.io/docs/concepts/scheduling-eviction/dynamic-resource-allocation/)
- [Kubernetes ResourceClaim API](https://kubernetes.io/docs/reference/kubernetes-api/resource/resource-claim-v1/)
- [KEP 4381 claim lifecycle](https://www.kubernetes.dev/resources/keps/4381/#ephemeral-vs-persistent-resourceclaims-lifecycle)
- [KEP-5517: DRA node allocatable resources](https://github.com/kubernetes/enhancements/issues/5517)
- [KubeVirt dedicated CPU resources](https://kubevirt.io/user-guide/compute/dedicated_cpu_resources/)
- [CPU DRA driver](https://github.com/kubernetes-sigs/dra-driver-cpu)
- [dra-driver-cpu how it works](https://github.com/kubernetes-sigs/dra-driver-cpu/blob/main/docs/user/how-it-works.md) (`DRA_CPUSET_*` via CDI, NRI cgroup pinning)
- [VEP #10 (DRA devices)](../10-dra-devices/vep.md)
- [VEP #115 (PCIe NUMA topology awareness)](../115-pcie-numa-topology-awareness/pcie-numa-topology-awareness.md)
- [KubeVirt migration target version filtering](https://github.com/kubevirt/kubevirt/blob/e5f733befa1d442b1055d89e13a51708b9d41021/pkg/virt-controller/watch/migration/migration.go#L1052-L1072)

## Appendix: Phased follow-ups

CPU DRA lands in three phases. Phase 1 derives a single exclusive claim from existing topology; Phase 2 lets the provisioner create an aligned claim. DRA (`ResourceClaim`, `DeviceClass`, `matchAttribute`) stays an implementation mechanism.

**Phase 3 (v1.11)** is the follow-up for advanced sharing: shared host CPUs **across VMIs**, and grouped sharing **within a domain** (not explicit co-pinning). That is what needs host-allocation intent on the VMI so virt-launcher can write domain XML. The API is TBD.

Phases 1 and 2 are targeted for **KubeVirt v1.10**. Phase 3 is a later follow-up in **KubeVirt v1.11**.

| Phase | VEP | Target | Who creates the claim | VMI API |
| --- | --- | --- | --- | --- |
| 1 | **This VEP (#152)** | **v1.10** (Alpha) | virt-controller: one exclusive CPU `ResourceClaim` from guest topology + extras. Beta migration targets use Pod-owned claims. | Existing fields in Alpha. Backend choice proposed for Beta. |
| 2 | **VEP #300** | **v1.10** | **Provisioner:** aligned claim when CPU must land with GPU, NIC, or other devices | Existing fields only |
| 3 | Follow-up | v1.11 | Advanced use cases. Examples include shared CPUs across VMIs and grouped sharing within a domain | Host-allocation intent on the VMI (API TBD); not DRA-shaped |

### Phase 1 — VEP #152: exclusive CPUs from existing topology

**v1.10.** In scope for this VEP. virt-controller generates a `ResourceClaim` when `dedicatedCpuPlacement: true`, sized from `cpu.cores` × `sockets` × `threads`, plus emulator thread and IO threads ([CPU accounting](#cpu-accounting)).

Users do not author DRA objects. Exclusive placement is requested with `dedicatedCpuPlacement`; virt-launcher can pin 1:1 from the allocated set without a per-vCPU host-allocation API.

```yaml
domain:
  cpu:
    cores: 4
    sockets: 1
    threads: 1
    dedicatedCpuPlacement: true
    isolateEmulatorThread: true
  ioThreads:
    policy: supplementalPool
    supplementalPoolThreadCount: 2
```

virt-controller turns that into one grouped exclusive claim (here `4 + 1 + 2` host CPUs). NRI isolates the compute container cgroup to that set; virt-launcher pins from the cgroup. Every domain vCPU is exclusive and 1:1 with a host CPU in the allocated set.

### Phase 2 — VEP #300: provisioner creates the claim when alignment is required

**v1.10**, in a separate VEP. When exclusive CPUs must be co-located with a GPU, SR-IOV NIC, or other DRA device (same PCIe root, NUMA node, and similar), the **provisioner** creates the aligned `ResourceClaim`. virt-controller does not synthesize that claim.

More details can be found in vep300

### Phase 3 — Advanced use cases: host-allocation intent

**v1.11.** This phase adds a VMI API for **host-allocation intent**: which domain vCPUs belong to which host CPU allocation groups, and whether those groups are exclusive or shared. Phases 1 and 2 do not have that. Leaving the mapping only in the provisioner would make virt-launcher unable to build domain XML.

One advanced example is mixed exclusive and shared host CPUs. Consider two VMIs, each with four domain vCPUs:

- **VMI1** needs four exclusive host CPUs, each domain vCPU pinned 1:1.
- **VMI2** needs three host CPUs: vCPU 0 pinned to one exclusive host CPU; vCPUs 1–3 floats across two shared host CPUs.

DRA can represent that. For this example the provisioner can create a claim with four exclusive CPU devices for VMI1, and a compound claim with one exclusive and two shareable CPU devices for VMI2. That compound claim is one illustration of an advanced usecases.

The gap is domain XML. Even if claim metadata distinguishes exclusive vs shared host CPUs, nothing in today's VMI spec says which domain vCPU belongs to which allocation, or how the shared vCPUs map onto that set. virt-launcher cannot infer that vCPU 0 needs an exclusive `vcpupin` while vCPUs 1–3 share a two-CPU set.

Phase 3 therefore puts that mapping on the VMI. The provisioner chooses how to satisfy each group (oversubscribe vs dedicate, including a compound claim when needed).

The YAML below is a **discussion example** of host-allocation intent, not an API this VEP graduates. Exact field names vs `dedicatedCpuPlacement` are left to the v1.11 follow-up.

```yaml
# Example only: vCPU 0 exclusive; vCPUs 1-3 share two host CPUs
domain:
  cpu:
    sockets: 1
    cores: 4
    threads: 1
    hostAllocation:
      groups:
      - name: exclusive
        targets:
          vcpus: "0"
        hostCPUs:
          count: 1
          # Exclusive prevents these host CPUs from being allocated
          # to another workload.
          accessMode: Exclusive
          # OneToOne pins each selected vCPU to a distinct host CPU.
          mappingPolicy: OneToOne
      - name: shared
        targets:
          vcpus: "1-3"
        hostCPUs:
          count: 2
          # Shared permits other workloads to use the same host CPUs.
          accessMode: Shared
          # SharedSet pins every selected vCPU to the complete allocated
          # host CPU set. Here, vCPUs 1-3 can run on either host CPU.
          mappingPolicy: SharedSet
```

`hostAllocation.groups` here is host-allocation intent (which vCPUs, how many host CPUs, exclusive vs shared). It is not a DRA claim reference. virt-launcher would write `vcpupin` / shared cpusets from the groups plus the allocated IDs.

```xml
<vcpu placement="static">4</vcpu>
<cpu>
  <topology sockets="1" cores="4" threads="1"/>
</cpu>
<cputune>
  <vcpupin vcpu="0" cpuset="2"/>
  <vcpupin vcpu="1" cpuset="6-7"/>
  <vcpupin vcpu="2" cpuset="6-7"/>
  <vcpupin vcpu="3" cpuset="6-7"/>
</cputune>
```

Exact field names and exclusivity vs `dedicatedCpuPlacement` are left to the v1.11 follow-up.

## Open Issues

1. **`dra-driver-cpu` + [KEP-5517](https://github.com/kubernetes/enhancements/issues/5517):** Kubernetes v1.37 already provides kubelet/scheduler Alpha2 support for `DRANodeAllocatableResources`. The claim-only Beta path is blocked on `dra-driver-cpu` publishing `nodeAllocatableResourceMappings`.
2. **Beta QoS after dropping CPU request/limit mirroring:** Alpha keeps **Guaranteed QoS** via mirrored `requests/limits.cpu`. Omitting those fields after mappings land avoids double-booking CPU against `Allocatable.cpu` but can make the pod Burstable. Decide in Beta whether claim-only VMs must stay Guaranteed or use Burstable with DRA cgroup accounting.
3. **Beta API review:** Confirm the proposed per-VM and cluster API names and review the staged upgrade with operators that manage VM and VMI manifests.
