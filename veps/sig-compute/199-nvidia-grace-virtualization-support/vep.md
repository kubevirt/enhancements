# VEP 199: NVIDIA Grace and Vera GPU I/O Virtualization in KubeVirt

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.9
- This VEP targets beta for version:
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [x] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements](https://github.com/kubevirt/enhancements/issues/199) (not the initial VEP PR)
- [x] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

This VEP introduces a small, **inference-first** baseline that lets KubeVirt run NVIDIA Grace Hopper and Grace Blackwell (GB200/GB300) GPU passthrough VMs on ARM64.

The v1.9 Alpha baseline uses `GraceIOVirtualization`. The v1.11 update proposes a shared Grace/Vera contract, the canonical gate name `NVIDIAArmIOVirtualization` with a deprecated `GraceIOVirtualization` alias, configurable additional PCI IDs, SMMUv3 property auto-detection, and vCMDQ for Grace Blackwell and Vera Rubin. The v1.11 work remains Alpha and off by default; Beta is deferred, with v1.12 the earliest candidate subject to the dependency and qualification criteria below.

Below, “Phase 1” describes the original Alpha baseline; “Grace-class” device handling also applies to Vera Rubin under the shared contract unless a platform-specific difference is stated. Gate references in baseline sections denote the same logical feature after renaming; v1.9 history retains its original spelling.

The Phase 1 contract is:

- A new `GraceIOVirtualization` feature gate controlling all Grace-specific domain conversion behavior.
- Explicit dependency on `PCINUMAAwareTopology` ([VEP 115](https://github.com/kubevirt/enhancements/issues/115)) for NUMA-aware PCI placement.
- Explicit dependency on the generic IOMMUFD path defined by [VEP 266](https://github.com/kubevirt/enhancements/issues/266) ([design PR #267](https://github.com/kubevirt/enhancements/pull/267)) for host device binding and FD delivery.
- SMMUv3 IOMMU device emission per PCIe bus that hosts a passed-through Grace GPU.
- ACPI Generic Initiator (GI) guest NUMA topology derived from the host via ACPI/sysfs and remapped onto guest NUMA cell IDs.
- Automatic, platform-aware large-BAR `pcihole64` sizing from device BARs.
- Admission validation for the Grace-specific configuration constraints introduced by Phase 1.

EGM, PCIe link speed/width modeling, PCIe switch topology mirroring, general mixed GPU+NIC topology and qualification, and any per-GPU PXB isolation work that goes beyond the kubevirt-aie baseline are explicitly **out of scope** for this VEP and will be specified in follow-up VEPs or design documents.

## Motivation

NVIDIA Grace Hopper and Grace Blackwell systems are becoming a standard substrate for AI and HPC on ARM64. Running these workloads inside KubeVirt VMs gives operators multi-tenancy, security isolation, and a Kubernetes-native lifecycle, but Grace introduces Cache Coherent Interconnect via NVLink-C2C between CPU and GPU and ARM64-specific I/O virtualization requirements (SMMUv3, ACPI Generic Initiator NUMA cells, very large device BARs) that x86 passthrough does not have.

Without first-class support, operators must hand-craft QEMU command lines covering SMMUv3, GI NUMA cells, and 64-bit PCI hole sizing per VM. This VEP builds on the Grace baseline validated in [kubevirt-aie](https://github.com/kubevirt/kubevirt-aie) fork and defines the remaining Phase 1 guest-visible contract needed for upstream KubeVirt.

## Goals

- Extend the baseline to Vera Rubin, configurable compatible PCI IDs, and the shared feature gate, as Alpha work in v1.11.
- Make Grace GPU passthrough work on Grace Hopper and Grace Blackwell using the inference-first model already validated in kubevirt-aie.
- Confine all Grace-specific domain conversion behavior behind the `GraceIOVirtualization` feature gate.
- Reuse existing KubeVirt building blocks (VEP 115 NUMA-aware PCI placement, VEP 266 IOMMUFD) instead of duplicating them.
- Derive Grace-specific guest topology (GI NUMA cells, NUMA distances, MMIO aperture) from host ACPI/sysfs at domain conversion time.
- Reject statically invalid Grace VMI configurations at admission time, and fail fast with actionable errors for node-local discovery or runtime failures.

## Non Goals

- Defining a user-visible API for Grace topology (GI cell counts, NUMA distances, MMIO sizing, per-GPU PCI placement). All of these are inferred from the host.
- EGM (Extended GPU Memory) backing for guest memory.
- vCMDQ on platforms other than the qualified Grace Blackwell and Vera Rubin profiles.
- PCIe link speed and width modeling on guest root ports.
- PCIe switch topology mirroring (e.g. ConnectX/BlueField/NVMe behind a switch).
- Mixed GPU + SR-IOV NIC topologies with independent isolation policies.
- Per-GPU PXB isolation beyond what is already validated by the kubevirt-aie baseline.
- Generic large-BAR `pcihole64` API. This VEP does not introduce an override option to escape auto-configuration, see [Large-BAR MMIO Aperture (auto-sized)](#large-bar-mmio-aperture-auto-sized).
- vGPU or MIG orchestration. This VEP covers passthrough only.
- Live migration: no device-state transfer or destination reconstruction of node-local topology is defined.
- Multi-node NVLink / GB200 NVL topology modeling.
- x86 platforms or platforms outside Grace Hopper, Grace Blackwell, and Vera Rubin.
- Upstreaming the NVIDIA QEMU/libvirt patches; those are a platform prerequisite, not a KubeVirt code change.
- Packaging NVIDIA QEMU/Libvirt with specific support on Grace-system for KubeVirt.

## Definition of Users

Infrastructure administrators, cloud providers, and platform engineers deploying NVIDIA Grace Hopper or Grace Blackwell systems for AI and HPC workloads on ARM64 Kubernetes clusters.

## User Stories

- As a platform engineer, I want to assign one or more Grace GPUs to a VMI using `spec.domain.devices.gpus` or `spec.domain.devices.hostDevices` and have KubeVirt configure SMMUv3, GI NUMA cells, and the 64-bit PCI hole automatically.
- As an infrastructure administrator, I want KubeVirt to reject Grace VMIs that are statically incompatible with the Phase 1 baseline (for example missing feature gates or an unsupported architecture) at admission time rather than at VM boot.
- As a cluster operator, I want Grace-specific behavior to be off by default and opt-in through a single feature gate so existing non-Grace workloads are unaffected.

## Repos

- [kubevirt/kubevirt](https://github.com/kubevirt/kubevirt) upstream.
- [kubevirt/kubevirt-aie](https://github.com/kubevirt/kubevirt-aie) for the validated Grace baseline; see [release-1.8-aie-nv](https://github.com/kubevirt/kubevirt-aie/tree/release-1.8-aie-nv) and [NVIDIA fork branch](https://github.com/kubevirt/kubevirt-aie/tree/release-1.7-aie-nv)
- [kubevirt/user-guide](https://github.com/kubevirt/user-guide) for operator prerequisites, migration, and troubleshooting.

---

## Design

### Design Principles

This VEP follows an **inference-first** model.

Operators do not describe Grace topology in the VMI spec. They request Grace GPUs through `spec.domain.devices.gpus` or `spec.domain.devices.hostDevices`, and KubeVirt `virt-launcher` derives Grace-specific guest topology from host state at domain conversion time.

| Behavior | Source |
| --- | --- |
| Whether Grace handling applies | `GraceIOVirtualization` feature gate, a Grace-class GPU host-device request, and Grace host detection in `virt-launcher` |
| SMMUv3 device emission | VEP 199 guest contract, VEP 115 PCI bus placement, and host IOMMU capability discovery |
| GI NUMA cell count and grouping per GPU | Host ACPI/sysfs, with documented implementation fallback for incomplete platform data |
| Guest NUMA distance vectors involving GI cells | Host ACPI SLIT / `nodeX/distance` when available, remapped to guest cell IDs |
| Large-BAR `pcihole64` size | Assigned device BARs plus implementation-owned platform alignment/safety margins |
| Host device binding via IOMMUFD | Generic VEP 266 IOMMUFD path |
| NUMA-aware PCI placement of Grace GPUs | VEP 115 `PCINUMAAwareTopology`; VEP 199 consumes the resulting guest PCI buses |

This VEP defines the **required guest-visible behavior** for the Phase 1 baseline. It does not prescribe one exact discovery algorithm. An implementation is acceptable if it produces the same guest contract, fails closed when required platform support is missing, and remains compatible with VEP 115 and VEP 266.

### Feature Gates and Dependencies

Phase 1 introduces a single feature gate:

- **`GraceIOVirtualization`** (alpha, off by default) gates all Grace-specific domain conversion behavior described in this VEP. `GraceIOVirtualization` does not implicitly enable any other feature gate. Where Grace depends on existing KubeVirt functionality, those dependencies must be enabled explicitly:

- **`PCINUMAAwareTopology`** ([VEP 115](https://github.com/kubevirt/enhancements/issues/115)) must be enabled. Grace reuses the generic NUMA-aware PCI placement behavior and does not introduce a separate placement planner in Phase 1.

- **IOMMUFD** ([VEP 266](https://github.com/kubevirt/enhancements/issues/266)) must be available for Grace host-device binding. VEP 199 consumes native `virt-handler` IOMMUFD allocation, FD delivery, and domain-level `<iommufd>` behavior from VEP 266; it does not redefine those mechanisms.

Admission rejects statically invalid Grace VMIs, such as missing required feature gates or unsupported architecture. Node-local details, including actual GI ranges, distance vectors, BAR sizes, and IOMMUFD FD availability, are validated by `virt-launcher` during domain conversion and must fail fast with actionable errors when unavailable.

### Feature gate rename

`NVIDIAArmIOVirtualization` and legacy `GraceIOVirtualization` denote one logical feature. Admission, controller, handler, and launcher use the same evaluator; registering two independent gates does not implement aliasing.

Before GA, normalize both spellings and apply this precedence:

1. Either name in `featureGates` enables the feature, including conflicts with disables.
2. Otherwise, either name in `disabledFeatureGates` disables it.
3. Otherwise, use the stage default: Alpha off, Beta on.

The old spelling emits a rename warning, not a feature-retirement warning. Keep the alias through Beta and the supported upgrade/rollback window; its removal needs a later VEP update defining release boundaries. At GA the behavior is always active for eligible requests and retained gate names are redundant. The rename itself does not change the feature's default or maturity.

### Additional PCI IDs

`spec.configuration.nvidiaArmIOVirtualization` is an optional object containing optional, mutable `additionalPCIDeviceIDs: []string`, defaulting to an empty list. It is the sole proposed configuration spelling; gate aliasing creates no CR-field alias. If an earlier spelling exists in a released schema, a field migration must be defined before replacing it.

Each entry must match `^[0-9A-Fa-f]{4}:[0-9A-Fa-f]{4}$`, with NVIDIA vendor `10DE`. Compare normalized uppercase values. Reject malformed IDs, wildcards, whitespace, class/subsystem selectors, and duplicate normalized list entries. Accept entries already built in and deduplicate the effective union: an upstream ID addition must not invalidate an existing CR. Entries cannot remove/override built-in IDs. Stored configuration does not bypass a disabled gate.

Administrators must establish hardware compatibility before adding an ID. Matching an ID proves identity, not qualification or host capability. Additional IDs receive the same platform checks and guest contract as built-in devices.

### Admission and launch consistency

Admission validates architecture `arm64`, machine type `virt`, dedicated CPU placement, required gates, and permitted device mappings. Node-local BDF, GI, BAR, SMMUv3, and FD checks occur at launch. Missing prerequisites reject the request or fail launch with actionable events/logs; required topology must not be silently dropped.

To retain required classification after a configuration change, this revision proposes an internal `kubevirt.io/nvidia-arm-io-requirements` VMI annotation:

- Versioned JSON containing `configurationResourceVersion` and entries `{deviceName, resourceName, pciVendorDeviceID}` for classified requests.
- Creating admission computes/replaces it from authoritative configuration, idempotently on webhook reinvocation; validation verifies the result. It never trusts a client-supplied value. Clients cannot change/remove it on VMI updates.
- It is server-owned bookkeeping, not an opt-in/topology API. VM templates do not carry it; it contains no credentials/BDFs and must fit VMI metadata limits. Unknown/malformed versions fail launch. Platform-device hotplug is outside scope.

Before conversion, handler captures one initialized configuration-cache snapshot and sends its revision, effective IDs, permitted resource mappings, resolved gate state, and admission record to launcher over the launch RPC. Launcher uses this snapshot throughout classification and sysfs verification, without per-device API reads. Each recorded request must still be permitted, resolve to an allocated alias, and match its expected ID. ID removal cannot erase the recorded requirement and bypass verification. Do not skip verification of recognized allocated devices. Retaining Alpha VMIs across the Beta transition is unsupported; see the upgrade requirements below.

An ID absent from the launch snapshot fails a recorded request. Removal after capture affects the next launch, not the running/being-defined domain. Cache observation is asynchronous; ID removal is not a linearizable revocation barrier. For that operational effect, halt affected workloads and wait for updated configuration observation before restarting them. New admission after removal has no reservation of the old ID. Enable configurable IDs only after the whole admission-to-launch path can enforce this record; see rollback requirements.

### Activation Surface

#### Grace Device Classification

A **Grace-class GPU host device** is a PCI host device whose KubeVirt `permittedHostDevices` entry maps the requested `deviceName` to a recognized NVIDIA Grace/Vera GPU PCI vendor/device ID from the built-in table plus configured additional IDs. Resource names such as `nvidia.com/GB100_*` are operator-facing handles, but the classification is based on the underlying PCI vendor/device IDs, not on the resource name string alone.

Admission may use the KubeVirt host-device configuration to determine whether a requested `spec.domain.devices.gpus[].deviceName` or `spec.domain.devices.hostDevices[].deviceName` is Grace-class. During domain conversion, `virt-launcher` must verify the assigned BDF through sysfs, for example `/sys/bus/pci/devices/<bdf>/vendor` and `/sys/bus/pci/devices/<bdf>/device`, before applying Grace-specific topology.

Node labels are not the classification mechanism. They may help scheduling, but Grace activation depends on the feature gate, the requested host-device resource, and runtime verification of the assigned PCI device.

There is **no Grace-specific user-facing VMI API** in Phase 1. Grace handling is activated when all of the following are true:

1. `GraceIOVirtualization` is enabled and the required VEP 115 / VEP 266 prerequisites are configured.
2. The VMI requests one or more Grace-class PCI GPUs through `spec.domain.devices.gpus` or `spec.domain.devices.hostDevices`. Both paths use the same PCI-ID classification and platform checks.
3. `virt-launcher` detects a Grace-capable host and matching Grace GPU devices.

No annotation is required to opt a VMI into Grace handling. The previously proposed `alpha.kubevirt.io/graceVirtualization` annotation is removed from this VEP. EGM remains deferred; the v1.11 vCMDQ extension below is inferred from the qualified host profile.

### Phase 1 Guest Contract

When a Grace VMI is admitted, scheduled to a compatible Grace node, and Grace handling is active, KubeVirt provides the following guest-visible behavior:

- Each PCIe bus that carries a passed-through Grace GPU has an associated guest-visible SMMUv3 IOMMU device in the libvirt domain.
- Each passed-through Grace GPU is associated with a guest GI NUMA cell range, and the GPU `<hostdev>` references that range using `<acpi nodeset='...'>`.
- Guest NUMA distances are derived from host ACPI/sysfs data when available and remapped to guest cell IDs. Documented platform defaults may be used only as implementation fallback.
- The `pcie-root` controller has an auto-sized `<pcihole64>` value large enough for the aggregate 64-bit prefetchable BAR footprint plus KubeVirt-owned platform margins.
- Host-device binding uses the generic VEP 266 IOMMUFD path.

---

## SMMUv3 Emission

When Grace handling is active, KubeVirt emits one libvirt `<iommu model='smmuv3'>` element for each guest PCIe bus that carries a passed-through Grace GPU. The `pciBus` value is derived from the guest PCI bus or controller allocated by the VEP 115 NUMA-aware placement logic; VEP 199 does
not prescribe a numbering scheme.

```xml
<devices>
  <iommu model='smmuv3'>
    <driver pciBus='...' accel='on' ats='...' ril='...' ssidSize='...' oas='...'/>
  </iommu>
</devices>
```

`pciBus` is derived from the guest PCI bus/controller allocated by the VEP 115 placement logic. `accel='on'` is required for the Phase 1 Grace contract; VEP 199 does not define a non-accelerated SMMUv3 fallback.

The remaining SMMUv3 attributes are implementation-owned domain XML details. Where possible, KubeVirt should infer them from host IOMMU/device capabilities and the libvirt/QEMU platform defaults. The values used by the current kubevirt-aie baseline, such as `ats='on'`, `ril='off'`, `ssidSize='20'`, and `oas='48'`, may be used as alpha defaults for qualified Grace systems, but they are not user-visible API and are not stable VEP-level constants. If QEMU/libvirt grow reliable auto defaults for these attributes, KubeVirt may omit explicit values and let the lower layers select them.

Notes:

- VEP 199 owns the Grace guest-visible SMMUv3 topology.
- VEP 266 owns the generic IOMMUFD path: native allocation, FD delivery, per-`<hostdev>` IOMMUFD binding, and the domain-level `<iommufd>` association.
- `cmdqv` is not set in the original Phase 1 baseline. The v1.11 extension requires it for Grace Blackwell and Vera Rubin; see below.
- If the selected node cannot provide the required VEP 266 IOMMUFD transport, KubeVirt must fail closed with an actionable error. Phase 1 does not define a silent downgrade to non-accelerated SMMUv3 for Grace passthrough.

### SMMUv3 properties and vCMDQ (v1.11 extension)

The proposed auto-detection path sets `accel='on'` and `ats='on'` and omits `oas`, `ril`, and `ssidSize`, allowing the qualified lower stack to obtain supported host values. `QEMU_CAPS_ARM_SMMUV3_ACCEL` is a libvirt capability identifier, not a QEMU-version guarantee. Current upstream Alpha still emits explicit properties; removing them is upstream work demonstrated by [AIE #74](https://github.com/kubevirt/kubevirt-aie/pull/74). Capability detection targets the QEMU/libvirt packages consumed by upstream KubeVirt's CentOS Stream 9/10 launcher builds, not downstream vendor forks. Where required support cannot be established, fail with an actionable error.

Discovery and enforcement are separate: host SMMU discovery determines guest SSID width, while per-device IOMMUFD information determines PCI PASID exposure. Before Beta, document each supported GPU profile's PASID requirements and any minimum SSID/PASID widths, with their hardware/driver basis and the lower-stack checks enforcing them. Automatic selection alone does not prove sufficiency; the historical `ssidSize='20'` is not a universal minimum. Validate the resulting guest-visible capabilities and reject unsupported profiles.

The GB/VR profiles set `cmdqv='on'` for hardware command-queue virtualization.
[AIE #75](https://github.com/kubevirt/kubevirt-aie/pull/75) defaults CMDQV on; it implements no capability-dependent omission. This VEP requires the supporting stack and actionable failure for an unknown host profile, missing XML/device support, or failed QEMU realization. Preserve the lower-layer error and never retry GB/VR with CMDQV silently disabled. Hopper omission must not default to on. Profile selection uses host discovery/qualification, not a configured GPU ID. Do not apply Grace GI/distance constants to Vera without separate qualification. CMDQV remains mandatory for the proposed GB/VR profile pending evidence and agreement on a qualified CMDQV-disabled path. Off/Auto/On configuration and automatic capability-based fallback are outside this update.

CMDQV requires physically contiguous, correctly aligned command-queue memory. Before Beta, document the required size/alignment and supported backing configurations for the qualified stack, and define which layer validates the final per-VMI memory layout before enabling CMDQV. Validate each VMI rather than assuming the example's `512Mi` hugepages suffice. Unsupported backing or allocation/initialization failures must produce actionable errors; do not introduce a general retry without CMDQV.

---

## ACPI Generic Initiator Guest Topology

NVIDIA Grace GPU passthrough requires guest ACPI Generic Initiator (GI) NUMA topology for the assigned GPUs. Without the expected GI topology, the NVIDIA guest driver can fail to initialize the passed-through GPU or leave it unusable for CUDA.

### Sysfs-First Discovery Contract

Phase 1 uses a sysfs-first discovery model. KubeVirt derives the guest GI topology from the selected host devices and the host-visible NUMA topology instead of making fixed Grace constants part of the VEP contract.

The `release-1.8-aie-nv` already validated the core sysfs-first discovery primitive: it reads the GPU NUMA node, enumerates online host NUMA nodes, and identifies CPU-less, memory-less nodes from sysfs. VEP 199 builds the upstream contract around that host-discovered topology.

The guest GI cell IDs, GI grouping, and distance matrix are therefore derived from host state. Phase 1 does not define a fixed contract such as exactly 8 GI cells per GPU or a fixed 10/11/40/80/120 distance table, which was validated as an alternative in `release-1.7-aie-nv` branch.

### Guest NUMA Cell Layout

The resulting guest topology adds CPU-less, zero-memory GI cells after the CPU NUMA cells produced by `guestMappingPassthrough`, and references those cells from the corresponding GPU `<hostdev>`:

```xml
<cpu>
  <numa>
    <!-- CPU cells from guestMappingPassthrough (count varies) -->
    <cell id='0' cpus='0-N' memory='...' unit='KiB'/>
    <!-- ... -->

    <!-- GI cells for each passed-through Grace GPU. Count and grouping
         are derived from host ACPI/sysfs. -->
    <cell id='K'   memory='0' unit='KiB'/>
    <cell id='K+1' memory='0' unit='KiB'/>
    <!-- ... -->
  </numa>
</cpu>

<devices>
  <hostdev mode='subsystem' type='pci' managed='no'>
    <source>
      <address domain='0x0000' bus='0xNN' slot='0x00' function='0x0'/>
    </source>
    <acpi nodeset='K-K+M'/>
  </hostdev>
</devices>
```

The number of GI cells per GPU and the exact `nodeset` ranges depend on host ACPI data; they are not part of the VEP contract.

### NUMA Distance Matrix

The guest distance matrix for the synthesized topology is built by remapping host node IDs to guest cell IDs and reading the corresponding host distance vectors from `/sys/devices/system/node/nodeX/distance`. Because guest cells are renumbered (and a partial-passthrough VM may include only a subset of the host's GPUs), distances are projected through the host-to-guest mapping rather than copied verbatim.

If the host does not expose a distance vector for a synthesized cell (for example a GI cell that is not visible via sysfs), the implementation MAY fall back to the kubevirt-aie baseline distance pattern. This fallback is documented as an implementation detail; the VEP contract is "use host ACPI/sysfs distances, remapped to guest cells".

The schema impact (optional `<distances>` child on `<numa><cell>`, optional `cpus` attribute for CPU-less GI cells) is shared with VEP 115 and is not re-specified here.

---

## Large-BAR MMIO Aperture (auto-sized)

Grace GPUs expose large 64-bit prefetchable BARs that exceed default QEMU 64-bit PCI MMIO aperture. If the aperture is too small, guest firmware can fail to assign the GPU BARs, which can prevent the VM from booting or leave the GPU unusable in the guest.

Phase 1 **auto-sizes** `pcihole64` from the assigned PCI host devices. The value is not exposed as a VMI API.

1. For each passed-through PCI device, inspect `/sys/bus/pci/devices/<bdf>/resource`.
2. Sum the sizes of BARs marked as 64-bit prefetchable memory resources.
3. Round the total up using an implementation-defined alignment and safety margin based on the kubevirt-aie baseline.
4. Emit `<pcihole64 unit='KiB'>...</pcihole64>` on the `pcie-root` controller.

```xml
<controller type='pci' index='0' model='pcie-root'>
  <pcihole64 unit='KiB'>...</pcihole64>
</controller>
```

The Phase 1 implementation may use platform-aware safety margins or temporary Grace-specific floors while the generic sizing algorithm is refined. These details are intentionally implementation-owned and are not exposed to users as VMI fields or annotations.

If alpha users find a supported Grace topology where the inferred value is insufficient, the preferred fix is to improve KubeVirt's inference logic. A generic user override, if still required after alpha feedback, should be proposed in a follow-up large-BAR VEP rather than added to VEP 199.

---

## Admission Validation

When `GraceIOVirtualization` is enabled, the admission webhook applies the following Phase 1 checks to VMIs that request Grace-class GPU host devices:

| Check | Reason |
| --- | --- |
| `PCINUMAAwareTopology` feature gate is enabled | Grace placement reuses the VEP 115 planner; without it, NUMA-aware PCI topology is unavailable. |
| IOMMUFD prerequisites are configured at the cluster level | Grace passthrough requires the VEP 266 IOMMUFD path. |
| `spec.architecture` is `arm64` and `spec.domain.machine.type` is `virt` | Grace is ARM64-only and uses the `virt` machine type. |
| `dedicatedCpuPlacement` is `true` | Required so the planner can build deterministic guest NUMA cells. |
| Requested host-device resource names map to permitted Grace GPU PCI vendor/device IDs | Prevents Grace handling from silently applying to unrelated devices. |

EGM remains outside this VEP. Mixed GPU/NIC topology, independent isolation policies, and qualification are deferred to a focused follow-up; this scope exclusion introduces no blanket admission prohibition on coexistence and makes no support commitment for those combinations. Whole-GPU plus NIC-PF evidence must identify the allocation path (device plugins/Multus or DRA), exact stack, topology, and coverage before qualification. VF and shared-SMMU combinations remain unqualified by this VEP. GB/VR vCMDQ availability is checked on the selected node at launch, not inferred from an additional PCI ID.

Admission validation is intentionally limited to information available before the VMI is scheduled. Host-specific discovery failures (for example missing GI sysfs data on a selected node, unreadable BAR resources, or incomplete distance vectors) are reported by `virt-launcher` during domain conversion.
Those failures should be surfaced with actionable events and logs. Grace platform defaults may be used only for explicitly documented alpha fallback paths such as GI grouping or distance construction; IOMMUFD availability is not optional for the Phase 1 guest contract.

---

## API Examples

### KubeVirt Configuration

Enable the Grace baseline and its dependencies on the cluster:

```yaml
apiVersion: kubevirt.io/v1
kind: KubeVirt
metadata:
  name: kubevirt
spec:
  configuration:
    developerConfiguration:
      featureGates:
        - NVIDIAArmIOVirtualization
        - PCINUMAAwareTopology
        - IOMMUFD
    nvidiaArmIOVirtualization:
      additionalPCIDeviceIDs:
        - "10DE:3041" # Already built in; redundant entries are accepted.
```

### Grace Baseline VMI (single representative example)

A representative Grace Blackwell VMI requesting a physical GPU through `spec.domain.devices.gpus`. Physical PCI GPUs can also be requested through `hostDevices`; `gpus` is not limited to mediated vGPUs. Both paths produce libvirt `<hostdev>` devices, but this VEP covers PCI GPU passthrough only. No user activation annotation, EGM, or SR-IOV NICs are required. SMMUv3, GI cells, and the 64-bit PCI hole are populated by `virt-launcher`; the v1.11 extension also enables vCMDQ. The node must provide the requested hugepages and qualified host/launcher stack.

```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachineInstance
metadata:
  name: grace-baseline
spec:
  architecture: arm64
  domain:
    cpu:
      cores: 60
      model: host-passthrough
      dedicatedCpuPlacement: true
      numa:
        guestMappingPassthrough: {}
    devices:
      autoattachGraphicsDevice: false
      autoattachMemBalloon: false
      disks:
        - disk:
            bus: virtio
          name: rootdisk
      gpus:
        - deviceName: nvidia.com/GB100_HGX_GB200
          name: gpu1
    firmware:
      bootloader:
        efi:
          secureBoot: false
    machine:
      type: virt
    memory:
      guest: 16Gi
      hugepages:
        pageSize: 512Mi
    resources:
      requests:
        memory: 16Gi
  volumes:
    - name: rootdisk
      persistentVolumeClaim:
        claimName: pvc-rootdisk
```

The same inferred guest contract applies to Vera Rubin after separate platform qualification. EGM-backed and mixed GPU+NIC examples remain outside scope.

---

## Schema Changes

The v1.11 update adds the optional `spec.configuration.nvidiaArmIOVirtualization.additionalPCIDeviceIDs` configuration defined above. It adds no user-configurable VMI spec fields or activation annotations. The server-owned admission record is an internal, versioned compatibility surface; the gate alias does not introduce a CR-field alias.

The implementation emits or consumes the following libvirt domain XML as internal domain-generation behavior. These XML elements are not exposed as VMI API:

| Domain XML | Ownership | Purpose |
| --- | --- | --- |
| `<iommu model='smmuv3'>` with `<driver pciBus='...' .../>` | VEP 199; validated in the downstream kubevirt-aie baseline | Emits guest-visible SMMUv3 instances for PCIe buses carrying assigned Grace GPUs. |
| `<acpi nodeset='...'>` | VEP 199 | Binds each Grace GPU `<hostdev>` to the derived guest GI NUMA cell range. |
| `<pcihole64 unit='KiB'>` | VEP 199 behavior using existing domain XML support | Sets the auto-sized 64-bit PCI MMIO aperture for large GPU BARs. |
| `<distances>` and NUMA `<cell>` attributes | VEP 115, consumed and extended by VEP 199 for Grace GI cells. | Expresses guest NUMA cells and remapped distance vectors, including Grace GI cells. |
| `<iommufd enabled='yes' fdgroup='...'/>` | VEP 266 | Provides the generic IOMMUFD domain binding consumed by Grace host devices. |

If an upstream implementation lacks any required internal libvirt XML structs, those structs may be added to `virtwrap/api/schema.go` as implementation detail. They do not create a new VMI API surface.

---

## Alternatives

- **Hardcoded GI and distance constants in KubeVirt.** Earlier drafts encoded fixed values, such as 8 GI nodes per GPU and a fixed 10/11/40/80/120 NUMA distance pattern. As part of this VEP contract, Phase 1 treats host discovery as the source of truth. Any hardcoded Grace values are limited to implementation-owned fallback behavior for known platform gaps and are not part of the user-facing API or guest contract. see [ACPI Generic Initiator Guest Topology](#acpi-generic-initiator-guest-topology)

- **User-controlled `pcihole64` override as the Phase 1 API.** Earlier drafts exposed a VMI annotation to override the 64-bit PCI MMIO aperture. The AIE working group discussion favored an inference-first model: KubeVirt should own known Grace large-BAR sizing behavior instead of requiring users to discover and apply per-VM workarounds. VEP 199 therefore does not add a user-facing `pcihole64` field or annotation. If alpha feedback shows that a generic override is still required, it should be proposed in a follow-up large-BAR VEP rather than added to the Grace-specific Phase 1 contract.

- **Grace-specific IOMMUFD plumbing in this VEP.** Earlier drafts described IOMMUFD allocation, FD transport, and per-`<hostdev>` driver semantics. These mechanisms are generic host-device infrastructure and are now owned by [VEP 266](https://github.com/kubevirt/enhancements/issues/266). VEP 199 consumes the VEP 266 IOMMUFD path and limits itself to the Grace-specific guest platform contract built on top of it.

---

## Scalability

Phase 1 inherits most of its scalability profile from the building blocks it depends on: VEP 115 handles NUMA-aware PCI placement, and VEP 266 handles host device binding and IOMMUFD FD delivery.

For each VMI, Grace-specific work is local to the assigned host devices and the host NUMA/sysfs topology discovered by `virt-launcher`. Guest GI/NUMA cells scale with the discovered Grace GPU topology and host GI grouping. The auto-sized `pcihole64` value scales with the aggregate 64-bit prefetchable BAR footprint of the passed-through devices plus any implementation-owned platform margin.

VEP 199 does not introduce new control-plane or data-plane components. It adds admission checks and domain conversion behavior on top of the existing KubeVirt components and the VEP 115 / VEP 266 mechanisms.

The additional ID set costs O(P), the admission record O(D), and the launch snapshot O(P+D), for P effective IDs and D assigned devices. Reuse configuration caches; no per-device API calls or new polling loop. Measure discovery and metadata bounds at the maximum supported GPU/NUMA topology before Beta.

## Does it belong to core KubeVirt?

Admission, allocation, and domain generation enforce one device contract. External controllers would duplicate these checks and race launch; launcher-image plugins and vendor operators do not replace native enforcement.

## Update/Rollback Compatibility

- Gates/ID changes leave running domains unchanged; each new launch uses its captured configuration snapshot. A disabled logical gate rejects/fails eligible requests rather than silently dropping topology. Unrelated devices are unaffected.
- The Alpha-to-Beta transition does not support retaining Alpha VMIs or launchers. Stop affected VMs/VMIs before upgrading and recreate their VMIs only after the relevant admission, controller, handler, and launcher rollout is complete. A guest reboot is insufficient. No Alpha-contract negotiation or parallel Alpha behavior is introduced. Document this prerequisite in the upgrade procedure; compatibility guarantees apply from the first Beta release onward.
- During supported version skew use the old gate spelling for enables/disables until all relevant components support the canonical spelling. Gate/PCI-ID recognition alone does not establish support for the complete required profile. The Beta default transition is separate from renaming.
- Enable configurable IDs only after admission, controller, handler, launch RPC, and launcher support the record. Additional-ID workloads cannot use an old launcher that ignores it. The Alpha stop/recreation prerequisite applies to built-in IDs as well as additional IDs.
- Before rollback, remove the new CR object, restore the old gate spelling in enable/disable lists, and confirm workload IDs are built in on the target. Halt/recreate incompatible VMIs through supported admission; never strip the record to bypass enforcement. Unknown record versions fail closed.
- An alias does not confer hardware/stack support on an older release. Keep versioned metadata readers and do not rename/remove Beta configuration fields.

## Functional Testing Approach

### Unit tests

- SMMUv3 emission: one `<iommu model='smmuv3'>` per Grace GPU bus, with `accel='on'`; test GB/VR CMDQV, Hopper omission, SMMU auto-detection, and unsupported-stack failures without silent fallback. Cover required PASID/SSID capability enforcement and final CMDQV memory-backing validation, including insufficient widths, missing capabilities, and invalid backing.
- GI discovery from sysfs fixtures: per-GPU GI grouping, deterministic remapping onto guest cell IDs, behavior under partial GPU passthrough, and the documented fallback path.
- Distance matrix construction from host distance vectors and the host-to-guest cell mapping.
- `pcihole64` auto-sizing from synthetic `/sys/bus/pci/devices/<bdf>/resource` fixtures, including platform-aware alignment margins or floors.
- Admission webhook: each Phase 1 rule is exercised in both accept and reject directions for `gpus` and `hostDevices` requests; test equivalent PCI-ID classification and required platform handling through both paths.

- Gate aliases/defaults/conflicts, normalized ID validation and upgrade-safe deduplication, admission-record ownership/versioning, ID removal before/after launch snapshot capture, changed permissions, missing aliases, and uninitialized configuration.

### End-to-end tests

- On Grace hardware (Hopper and/or Blackwell): VMI boots, the in-guest NVIDIA driver initializes, and `nvidia-smi` reports the passed-through GPUs.
- With `GraceIOVirtualization` disabled, Grace VMIs are rejected by admission. The validated reference behavior is the kubevirt-aie test suite that landed with [kubevirt-aie#10](https://github.com/kubevirt/kubevirt-aie/pull/10).

- Independently qualify Hopper, GB200, GB300, and Vera: boot, BAR/NUMA/IOMMUFD, driver/CUDA workloads, partial/multi-GPU assignment, stop/start, reboot/recovery, maximum topology, and unaffected generic devices. Verify guest-visible SMMU SSID width and per-device PCI PASID capabilities against documented profile requirements. Exercise the documented Alpha stop/upgrade/recreation procedure, supported Beta version skew and rollback, and Beta defaults/opt-outs; record exact firmware/kernel/launcher/QEMU/libvirt/driver versions and exclusions.

## Implementation History

- v1.9 Alpha: original `GraceIOVirtualization` baseline; core PRs [#17886](https://github.com/kubevirt/kubevirt/pull/17886), [#17891](https://github.com/kubevirt/kubevirt/pull/17891), [#17998](https://github.com/kubevirt/kubevirt/pull/17998), [#18011](https://github.com/kubevirt/kubevirt/pull/18011), [#18299](https://github.com/kubevirt/kubevirt/pull/18299), [#18316](https://github.com/kubevirt/kubevirt/pull/18316), [#18474](https://github.com/kubevirt/kubevirt/pull/18474).
- 2026-08-18/20: AIE #74/#75 merged auto-SMMU/CMDQV into `release-1.9-aie-nv`; fork merges do not establish upstream consumption.
- 2026-09-15: upstream [#19070](https://github.com/kubevirt/kubevirt/pull/19070) merged Vera `10de:3041` recognition under the existing Alpha gate.
- 2026-12-03: shared Grace/Vera contract, generic names, launch consistency, alias semantics, and proposed v1.11 Beta criteria. Implementation remains follow-up work.
- 2026-12-15: defer Beta because IOMMUFD remains Alpha and v1.11 retains default CS9 launchers; keep the v1.11 extensions Alpha and opt-in. Reconsider no earlier than v1.12 after dependency graduation, launcher support, and qualification.

## Platform Prerequisites

Hosts must provide SMMUv3 nested translation, discoverable GI topology, and the required VFIO/IOMMUFD operations. Linux 6.2 and libvirt 12.2 are generic IOMMUFD floors, not sufficient platform-enablement versions. The launcher must provide per-bus SMMUv3, hostdev GI association, large apertures, and host SMMU property discovery; GB/VR additionally require working host/QEMU CMDQV and libvirt XML support. Qualified GB/VR deployments require prepared CPU/NUMA placement and hugepages matching the VMI request.

AIE #74/#75 reference QEMU `10.1.0-25.el10nv` and libvirt `12.5.0-1.el10nv`. These identify a fork stack, not support in every similarly versioned upstream build. Before Beta, required changes must be accepted and consumed by the upstream launcher, with an exact qualified stack matrix in operator documentation.

## Graduation Requirements

### Alpha (v1.9)

- `GraceIOVirtualization` feature gate implemented and off by default.
- Phase 1 guest contract emitted by `virt-launcher` for Grace VMIs as described in this VEP.
- Admission validation enforced as described in [Admission Validation](#admission-validation).
- Unit tests for each Phase 1 component.
- End-to-end tests on Grace hardware that boot a Grace VMI and validate the in-guest NVIDIA driver brings up the GPU.

### Beta (deferred; v1.12 earliest candidate)

- VEP 266 IOMMUFD must graduate to at least Beta, with compatible host and launcher support. VEP 210 retains CS9 support and default CS9 artifacts in v1.11; its planned v1.12 CS10 default switch and CS9 removal are prerequisites, not sufficient evidence of Grace/Vera readiness. See [VEP 210](../210-centos-stream-10/vep.md) and [the IOMMUFD deferral](https://github.com/kubevirt/enhancements/issues/266#issuecomment-7576235795).

- Contract implemented/merged upstream; lower-layer support accepted and consumed by the launcher. Record implementation, docs, CI, and evidence links in [tracker #199](https://github.com/kubevirt/enhancements/issues/199) before the code-stage bump. Alpha experimental coverage is not CI-gating.
- Shared gate evaluator, warnings, configuration/record ownership and transport, ID-change semantics, and supported upgrade/rollback boundaries validated.
- Independent Hopper/GB200/GB300/Vera qualification, required GB/VR CMDQV, lifecycle and negative coverage, and documented stack/topology limits. Reduced platform scope needs an explicit VEP update before promotion.
- Document profile-specific PASID/SSID requirements and enforcement, CMDQV command-queue memory size/alignment and supported backing, and positive/negative validation on the upstream launcher stack.
- Maintained CI-gating coverage and operator/user-guide documentation, including the Alpha-to-Beta stop/recreation prerequisite.

#### On-By-Default Readiness

Beta defaults the logical gate on while preserving explicit disables under either name unless explicitly enabled. Dependency gates retain their own lifecycles. Only eligible requests enter this path; missing prerequisites cause clear errors. Upgrade tests must cover Alpha opt-ins through the documented stop/recreation transition, Beta opt-outs/default transition, and supported Beta upgrades/rollback without losing required topology or record enforcement. Retaining Alpha launchers is not a supported transition.

### GA

The shared behavior is always active for eligible requests; gates no longer control it. Require stable Hopper/GB200/GB300/Vera operation, maintained CI, operational feedback and recovery/upgrade evidence, documented limits, and no critical unresolved regressions. Define alias-retirement/internal-metadata compatibility policy; no Beta configuration fields may be renamed or removed.
