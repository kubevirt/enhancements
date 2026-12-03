# VEP 199: NVIDIA Grace and Vera GPU I/O Virtualization in KubeVirt

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.9
- This VEP targets beta for version: v1.11
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required prior to targeting a release.

- [x] (R) Enhancement issue created: [#199](https://github.com/kubevirt/enhancements/issues/199)
- [x] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

This VEP defines GPU passthrough on NVIDIA Grace Hopper, Grace Blackwell
(GB200/GB300), and Vera Rubin ARM64 platforms. KubeVirt derives the guest I/O
platform from assigned devices and host topology: accelerated SMMUv3, ACPI
Generic Initiator (GI) NUMA cells, NUMA distances, and a large-BAR MMIO aperture.

The v1.11 update proposes renaming `GraceIOVirtualization` to
`NVIDIAArmIOVirtualization`, configurable additional PCI IDs, SMMUv3 property
auto-detection, and vCMDQ for Grace Blackwell and Vera Rubin. The original v1.9
Alpha baseline retains its historical gate name; current upstream remains Alpha
until the implementation and graduation criteria below are met.

## Motivation

Grace and Vera GPU workloads require a guest I/O platform beyond conventional
PCI assignment. Missing SMMUv3/GI topology can prevent driver initialization;
an undersized MMIO aperture can leave GPU BARs unassigned. KubeVirt should
construct this platform from host information rather than require per-VM QEMU
arguments. A shared gate and configuration name reflect both processor families.

## Goals

- Support Grace Hopper, GB200/GB300, and Vera Rubin through existing host-device requests.
- Derive SMMUv3, GI topology, distances, and MMIO sizing from the host.
- Reuse NUMA-aware PCI placement and native IOMMUFD allocation/FD delivery.
- Extend device recognition to compatible additional PCI IDs without a code change.
- Define gate migration, launch consistency, actionable errors, and platform qualification.

## Non Goals

- User-controlled GI topology, PCI placement, or `pcihole64` overrides.
- EGM/vEGM, vGPU/MIG orchestration, mixed GPU/NIC isolation, PCIe switch or
  link-speed modeling, additional per-GPU PXB policies, or multi-node NVLink modeling.
- Live migration: this VEP defines neither device-state transfer nor destination
  reconstruction of node-local topology.
- x86/non-Grace/Vera platforms, or packaging/upstreaming the required QEMU/libvirt changes.

## Definition of Users

Infrastructure administrators and platform engineers running GPU workloads on
Grace or Vera ARM64 Kubernetes nodes.

## User Stories

- Request a GPU through the standard host-device API and receive its required guest platform.
- Reject invalid requests before boot and report node-local discovery failures clearly.
- Configure additional compatible PCI IDs and migrate gate names safely across releases.

## Repos

- [kubevirt/kubevirt](https://github.com/kubevirt/kubevirt): API, admission, allocation, conversion, and tests.
- [kubevirt/kubevirt-aie](https://github.com/kubevirt/kubevirt-aie): reference implementation and fork evidence.
- [kubevirt/user-guide](https://github.com/kubevirt/user-guide): prerequisites, migration, and troubleshooting.

## Design

### Shared platform contract and prerequisites

An eligible platform request maps an existing
`spec.domain.devices.hostDevices[].deviceName` through `permittedHostDevices`
to a recognized NVIDIA PCI vendor/device ID. Recognition uses the built-in table
plus configured additional IDs, never resource-name patterns or node labels.
The launcher verifies the allocated BDF's sysfs vendor/device and host platform.

| Platform | Guest contract | vCMDQ |
| --- | --- | --- |
| Grace Hopper | Accelerated SMMUv3, GI NUMA topology, distances, large-BAR aperture | No requirement in this revision; omit `cmdqv` |
| Grace Blackwell (GB200/GB300) | Same, with separately qualified host topology | Required: `cmdqv='on'` |
| Vera Rubin | Same, with separately qualified host topology | Required: `cmdqv='on'` |

All platforms require `PCINUMAAwareTopology`
([VEP 115](https://github.com/kubevirt/enhancements/issues/115)) and `IOMMUFD`
([VEP 266](https://github.com/kubevirt/enhancements/blob/main/veps/sig-compute/266-hostdev-iommufd/vep.md)).
IOMMUFD allocation and FD delivery are native to `virt-handler`; no standalone
IOMMUFD plugin is required. The platform gate does not enable dependency gates.

Hosts must provide SMMUv3 nested translation, discoverable GI topology, and the
required VFIO/IOMMUFD operations. Linux 6.2 and libvirt 12.2 are generic IOMMUFD
floors, not sufficient platform-enablement versions. The launcher must provide
per-bus SMMUv3, hostdev GI association, large apertures, and host SMMU property
discovery; GB/VR additionally require working host/QEMU CMDQV and libvirt XML support.
Qualified GB/VR deployments require prepared CPU/NUMA placement and hugepages
matching the VMI request.

AIE #74/#75 reference QEMU `10.1.0-25.el10nv` and libvirt `12.5.0-1.el10nv`.
These identify a fork stack, not support in every similarly versioned upstream
build. Before Beta, required changes must be accepted and consumed by the
upstream launcher, with an exact qualified stack matrix in operator documentation.

### Feature gate rename

`NVIDIAArmIOVirtualization` and legacy `GraceIOVirtualization` denote one logical
feature. Admission, controller, handler, and launcher use the same evaluator;
registering two independent gates does not implement aliasing.

Before GA, normalize both spellings and apply this precedence:

1. Either name in `featureGates` enables the feature, including conflicts with disables.
2. Otherwise, either name in `disabledFeatureGates` disables it.
3. Otherwise, use the stage default: Alpha off, Beta on.

The old spelling emits a rename warning, not a feature-retirement warning.
Keep the alias through Beta and the supported upgrade/rollback window; its
removal needs a later VEP update defining release boundaries. At GA the behavior
is always active for eligible requests and retained gate names are redundant.
The rename itself does not change the feature's default or maturity.

### Additional PCI IDs

`spec.configuration.nvidiaArmIOVirtualization` is an optional object containing
optional, mutable `additionalPCIDeviceIDs: []string`, defaulting to an empty list.
It is the sole proposed configuration spelling; gate aliasing creates no CR-field
alias. If an earlier spelling exists in a released schema, a field migration
must be defined before replacing it.

Each entry must match `^[0-9A-Fa-f]{4}:[0-9A-Fa-f]{4}$`, with NVIDIA vendor `10DE`.
Compare normalized uppercase values. Reject malformed IDs, wildcards, whitespace,
class/subsystem selectors, and duplicate normalized list entries. Accept entries
already built in and deduplicate the effective union: an upstream ID addition
must not invalidate an existing CR. Entries cannot remove/override built-in IDs.
Stored configuration does not bypass a disabled gate.

Administrators must establish hardware compatibility before adding an ID.
Matching an ID proves identity, not qualification or host capability. Additional
IDs receive the same platform checks and guest contract as built-in devices.

### Admission and launch consistency

Admission validates architecture `arm64`, machine type `virt`, dedicated CPU
placement, required gates, and permitted device mappings. Node-local BDF, GI,
BAR, SMMUv3, and FD checks occur at launch. Missing prerequisites reject the
request or fail launch with actionable events/logs; required topology must not
be silently dropped.

To retain required classification after a configuration change, this revision
proposes an internal `kubevirt.io/nvidia-arm-io-requirements` VMI annotation:

- Versioned JSON containing `configurationResourceVersion` and entries
  `{deviceName, resourceName, pciVendorDeviceID}` for classified requests.
- Creating admission computes/replaces it from authoritative configuration,
  idempotently on webhook reinvocation; validation verifies the result. It never
  trusts a client-supplied value. Clients cannot change/remove it on VMI updates.
- It is server-owned bookkeeping, not an opt-in/topology API. VM templates do not
  carry it; it contains no credentials/BDFs and must fit VMI metadata limits.
  Unknown/malformed versions fail launch. Platform-device hotplug is outside scope.

Before conversion, handler captures one initialized configuration-cache snapshot
and sends its revision, effective IDs, permitted resource mappings, resolved gate
state, and admission record to launcher over the launch RPC. Launcher uses this
snapshot throughout classification and sysfs verification, without per-device
API reads. Each recorded request must still be permitted, resolve to an allocated
alias, and match its expected ID. ID removal cannot erase the recorded requirement
and bypass verification. Reconstruct missing records for currently recognized
built-in Alpha requests; do not skip verification of recognized allocated devices.

An ID absent from the launch snapshot fails a recorded request. Removal after
capture affects the next launch, not the running/being-defined domain. Cache
observation is asynchronous; ID removal is not a linearizable revocation barrier.
For that operational effect, halt affected workloads and wait for updated
configuration observation before restarting them. New admission after removal
has no reservation of the old ID. Enable configurable IDs only after the whole
admission-to-launch path can enforce this record; see rollback requirements.

### Guest topology and MMIO

| Domain output | Derivation |
| --- | --- |
| One `<iommu model='smmuv3'>` per bus carrying an assigned platform GPU | Guest bus assigned by VEP 115; `accel='on'`, `ats='on'` |
| GPU `<hostdev><acpi nodeset='...'/></hostdev>` | Host GI nodes remapped to guest NUMA cell IDs |
| CPU-less, zero-memory GI cells after CPU cells | Host ACPI/sysfs, including partial GPU assignment |
| NUMA distances | Host distance vectors projected through host-to-guest node mapping |
| Root `<pcihole64 unit='KiB'>...</pcihole64>` | Sum assigned 64-bit prefetchable BARs, round with platform alignment/margin |
| Domain `<iommufd enabled='yes' fdgroup='...'/>` and hostdev binding | Generic VEP 266 allocation and FD delivery |

GI counts, distance constants, BAR floors, and bus numbering are not user API.
Prefer host discovery; qualified platform fallbacks for incomplete GI/distance
data must be documented. Never copy Grace constants onto Vera without evidence.
IOMMUFD and accelerated SMMUv3 are mandatory; no legacy-VFIO/nonaccelerated fallback.
If MMIO inference is insufficient, fix inference; a generic override needs a
separate proposal.

### SMMUv3 properties and vCMDQ

The proposed auto-detection path sets `accel='on'` and omits `oas`, `ril`, and
`ssidSize`, allowing the qualified lower stack to obtain supported host values.
`QEMU_CAPS_ARM_SMMUV3_ACCEL` is a libvirt capability identifier, not a QEMU-version
guarantee. Current upstream Alpha still emits explicit properties; removing
them is upstream work demonstrated by [AIE #74](https://github.com/kubevirt/kubevirt-aie/pull/74).

The GB/VR profiles set `cmdqv='on'` for hardware command-queue virtualization.
[AIE #75](https://github.com/kubevirt/kubevirt-aie/pull/75) defaults CMDQV on;
it implements no capability-dependent omission. This VEP requires the supporting
stack and actionable failure for an unknown host profile, missing XML/device
support, or failed QEMU realization. Preserve the lower-layer error and never
retry GB/VR with CMDQV silently disabled. Hopper omission must not default to on.
Profile selection uses host discovery/qualification, not a configured GPU ID.
Automatic capability-based fallback would require a separate documented design.

## API Examples

Explicit enablement is valid during Alpha and Beta. Both example IDs are already
built in; they demonstrate accepted redundancy, not a required configuration.
Only add other IDs for hardware whose compatibility you have established.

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
        - "10DE:3041"
        - "10DE:307F"
```

A Grace Blackwell VMI using an existing permitted GPU resource and PVC. The node
must have sufficient 512 MiB hugepages and the required launcher/host stack.
SMMUv3/CMDQV, GI topology, and MMIO sizing are inferred; no user annotation opts in.

```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachineInstance
metadata:
  name: nvidia-arm-example
spec:
  architecture: arm64
  domain:
    cpu:
      cores: 8
      model: host-passthrough
      dedicatedCpuPlacement: true
      numa:
        guestMappingPassthrough: {}
    devices:
      autoattachGraphicsDevice: false
      autoattachMemBalloon: false
      disks:
        - name: rootdisk
          disk:
            bus: virtio
      hostDevices:
        - name: gpu
          deviceName: nvidia.com/GB100_HGX_GB200
    firmware:
      bootloader:
        efi:
          secureBoot: false
    machine:
      type: virt
    memory:
      guest: 8Gi
      hugepages:
        pageSize: 512Mi
    resources:
      requests:
        memory: 8Gi
  volumes:
    - name: rootdisk
      persistentVolumeClaim:
        claimName: pvc-rootdisk
```

## Schema Changes

Add the optional KubeVirt configuration object/list defined above. No new
user-configurable VMI spec fields or activation annotations are introduced;
the server-owned admission record is an internal, versioned compatibility surface.
Libvirt XML structs are internal implementation details, not new VMI API.

## Alternatives

- Fixed GI/distance/MMIO constants: simpler but do not generalize across platforms;
  retain only documented, qualified discovery fallbacks.
- Per-VMI topology/MMIO overrides: expose implementation details and duplicate
  inference; a generic MMIO override can be considered separately if needed.
- Separate Grace/Vera gates: duplicate a shared guest contract. One logical gate
  with host-specific handling preserves a consistent operator surface.
- Separate IOMMUFD plumbing: duplicates VEP 266's native allocation/FD transport.

## Does it belong to core KubeVirt?

Admission, allocation, and domain generation must enforce one device contract.
An external controller would duplicate these checks and race the launch path.
Plugins can select launcher images, and HCO/vendor operators can prepare/configure
the stack; they do not replace native device and domain-consistency enforcement.

## Scalability

For P effective IDs, D assigned devices, H host NUMA nodes, and N guest cells:
cache an O(P) ID set; identity/BAR discovery uses O(D) groups of local reads;
GI correlation can cost O(D*H), and the distance matrix is O(N^2).
The persisted record is O(D); the launch snapshot/RPC is O(P+D).
Reuse existing config watches/caches with no per-device API calls, new controller,
or polling loop. Measure discovery/metadata bounds at the supported maximum
GPU/NUMA topology before Beta.

## Update/Rollback Compatibility

- Gates/ID changes leave running domains unchanged; each new launch uses its
  captured configuration snapshot. A disabled logical gate rejects/fails eligible
  requests rather than silently dropping topology. Unrelated devices are unaffected.
- During version skew use the old gate spelling for enables/disables; migrate to
  the canonical spelling only after all relevant components/retained launchers
  support it. The Beta default transition is separate from renaming.
- Enable configurable IDs only after admission, controller, handler, launch RPC,
  and launcher support the record. Existing built-in Alpha VMIs can be verified
  without it; additional-ID workloads cannot use an old launcher that ignores it.
  Stop/recreate affected VMIs on compatible launchers before enabling the API.
- Before rollback, remove the new CR object, restore the old gate spelling in
  enable/disable lists, and confirm workload IDs are built in on the target.
  Halt/recreate incompatible VMIs through supported admission; never strip the
  record to bypass enforcement. Unknown record versions fail closed.
- An alias does not confer hardware/stack support on an older release. Keep
  versioned metadata readers and do not rename/remove Beta configuration fields.

## Functional Testing Approach

Unit/integration coverage must exercise gate aliases/defaults/conflicts; ID
validation and built-in deduplication across upgrades; record ownership/versioning;
removal before classification and between classification/conversion; removal
after snapshot capture; changed permissions, missing aliases, and uninitialized
configuration. Cover GI remapping/partial assignment, distances, BAR overflow,
GB/VR CMDQV, Hopper omission, and preserved unsupported-stack errors without fallback.

Run boot/BAR/NUMA/IOMMUFD/GPU-driver/CUDA-context/workload checks independently on
Hopper, GB200, GB300, and Vera. Include supported multi-GPU/partial assignment,
stop/start, host reboot/recovery, maximum topology, and unaffected generic devices.
Exercise supported upgrade/rollback skew, retained launchers, the Beta default
transition, and missing-record Alpha VMIs. Record exact firmware, kernel, launcher,
QEMU/libvirt, and driver versions plus coverage exclusions.

Alpha experimental coverage is not CI-gating. Beta/GA require maintained CI-gating
coverage, hardware infrastructure/owners, and negative/upgrade cases. Engineering
sessions do not replace release qualification or CI.

## Implementation History

- v1.9 Alpha: original `GraceIOVirtualization` baseline; core PRs
  [#17886](https://github.com/kubevirt/kubevirt/pull/17886),
  [#17891](https://github.com/kubevirt/kubevirt/pull/17891),
  [#17998](https://github.com/kubevirt/kubevirt/pull/17998),
  [#18011](https://github.com/kubevirt/kubevirt/pull/18011),
  [#18299](https://github.com/kubevirt/kubevirt/pull/18299),
  [#18316](https://github.com/kubevirt/kubevirt/pull/18316),
  [#18474](https://github.com/kubevirt/kubevirt/pull/18474).
- 2026-08-18/20: AIE #74/#75 merged auto-SMMU/CMDQV into `release-1.9-aie-nv`;
  fork merges do not establish upstream consumption.
- 2026-09-10: this update initially proposed additional PCI IDs.
- 2026-09-15: upstream [#19070](https://github.com/kubevirt/kubevirt/pull/19070)
  merged Vera `10de:3041` recognition under the existing Alpha gate.
- 2026-11-23: this update added auto-SMMU/CMDQV proposals.
- 2026-12-03: shared Grace/Vera contract, generic names, launch consistency,
  alias semantics, and v1.11 Beta criteria. Implementation remains follow-up work.

## Graduation Requirements

### Alpha (v1.9 historical baseline)

Original `GraceIOVirtualization` gate off by default; baseline admission/conversion,
unit tests, and initial hardware coverage. New names/configuration/record and
auto-SMMU/CMDQV extensions are not retroactive v1.9 completion claims.

### Beta (v1.11)

- Contract implemented/merged upstream; lower-layer support accepted and consumed
  by the launcher. Record implementation, docs, CI, and evidence links in
  [tracker #199](https://github.com/kubevirt/enhancements/issues/199) before the code-stage bump.
- Shared gate evaluator, warnings, configuration/record ownership and transport,
  ID-change semantics, and supported upgrade/rollback boundaries validated.
- Independent Hopper/GB200/GB300/Vera qualification, required GB/VR CMDQV, lifecycle
  and negative coverage, and documented stack/topology limits. Reduced platform
  scope needs an explicit VEP update before promotion.
- Maintained CI-gating coverage and operator/user-guide documentation.

#### On-By-Default Readiness

Beta defaults the logical gate on while preserving explicit disables under either
name unless explicitly enabled. Dependency gates retain their own lifecycles.
Only eligible requests enter this path; missing prerequisites cause clear errors.
Upgrade tests must cover Alpha opt-ins, Beta opt-outs/default transition, retained
launchers, and rollback without losing required topology or record enforcement.

### GA

The shared behavior is always active for eligible requests; gates no longer
control it. Require stable Hopper/GB200/GB300/Vera operation, maintained CI,
operational feedback and recovery/upgrade evidence, documented limits, and no
critical unresolved regressions. Define alias-retirement/internal-metadata
compatibility policy; no Beta configuration fields may be renamed or removed.
