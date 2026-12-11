# VEP #300: Managed DRA Claims

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.11

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [x] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

This proposal adds managed DRA claims: users list devices in the VMI and
name a `ManagedClaimProvisioner`, and the `ResourceClaim` is generated for
them. It extends
[VEP-10 Appendix C](../10-dra-devices/vep.md#c-managed-resource-claims).

How it works:

1. An admin creates a `ManagedClaimProvisioner`, which maps device types
   to DeviceClasses and names the controller that generates claims.
2. A user references it in the VMI and lists devices as they do today.
3. The provisioner controller generates a `ResourceClaim` with the device
   requests and topology constraints.
4. virt-controller references that claim in the launcher pod.
5. The scheduler allocates the devices together.

## Motivation

To place a GPU and a NIC on the same PCIe root today, a user must know the
cluster's DeviceClass and topology attribute names, author a
`ResourceClaim` with requests and constraints, and reference it from each
device. The VMI already lists the devices. The user should only need to
ask for them to be placed together, and the admin should supply the rest.

## Goals

- Let users express topology-aligned multi-device claims without
  hand-authoring `ResourceClaim` objects
- Separate admin concerns (provisioner selection and DeviceClass
  mappings) from user concerns (device declarations) via the
  provisioner CRD
- Support extensibility via independent provisioner controllers
- Reuse existing device declaration patterns (`gpus[]`, `hostDevices[]`,
  `networks[]`, `cpu.dedicatedCpuPlacement`) as the source of truth for
  claim generation

## Non Goals

- Replace explicit `resourceClaimName` or `resourceClaimTemplateName`
  references (these remain as power-user escape hatches)
- Support shared CPUs, or mixed shared and exclusive CPUs; managed claims
  request exclusive CPUs only
- Define guest NUMA topology construction (owned by VEP-115)
- Support live migration of DRA-backed devices
- Align memory, or align devices by NUMA node (see Future Extensions)

## Definition of Users

- **User:** a person who wants DRA devices in a VM.
- **Admin:** a person who deploys DRA drivers, creates DeviceClass
  resources, and creates `ManagedClaimProvisioner` objects
- **Developer:** a person building custom provisioner controllers or
  automation on top of KubeVirt DRA APIs

## User Stories

- As a user, I want to request a GPU and NIC co-placed on the same PCIe
  root without learning DRA claim syntax or knowing DeviceClass names
- As a user, I want to request GPUs, NICs, and CPUs on the same PCIe
  root (or, when a memory DRA driver is available, the same NUMA node)
  with a single provisioner reference
- As an admin, I want to define DeviceClass mappings once and have all
  users reference them by name
- As a developer, I want to implement a custom provisioner
  with my own claim generation logic

## Repos

[KubeVirt](https://github.com/kubevirt/kubevirt)

## Design

### Feature Gate

All changes are gated behind `ManagedDRAClaims` (alpha, off by default).
Each device type also needs its existing gate: `GPUsWithDRA`,
`HostDevicesWithDRA`, `NetworkDevicesWithDRA`, or `CPUsWithDRA`.

### CPU Claim Ownership

[VEP-152](../152-cpu-dra/vep.md) has virt-controller create a claim for a
VMI's dedicated CPUs. To align CPUs with other devices, the managed claim
must include them instead, so exactly one claim must provide them:

- The provisioner adds a request named `cpu`, sized as VEP-152 specifies,
  if the VMI sets `dedicatedCpuPlacement: true` and the
  `ManagedClaimProvisioner` lists a `cpu` device type.
- If a VMI has dedicated CPUs and managed claims, virt-controller waits
  for those claims to exist and be owned by the VMI before it creates the
  pod. The claims then decide, because their specs cannot change:
  - **One has a `cpu` request:** the compute container uses it, and
    virt-controller does not create its own claim.
  - **None does:** VEP-152 applies unchanged.
  - **Several do:** virt-controller emits a warning event and does not
    create the pod.

When a managed claim provides the CPUs, KubeVirt must treat the launcher
pod as a VEP-152 CPU pod, even though it lacks VEP-152's generated claim.

There is no fallback to an unaligned CPU claim, because that would
silently drop the alignment the user asked for.

### External Dependencies

- `DRAConsumableCapacity`
  ([KEP-5075](https://github.com/kubernetes/enhancements/issues/5075)),
  on by default in Kubernetes 1.36: needed for CPU requests.
- `DRAListTypeAttributes`
  ([KEP-5491](https://github.com/kubernetes/enhancements/issues/5491)),
  alpha in Kubernetes 1.36 and on by default in 1.38: needed to align CPUs
  by `pcieRoot`, because a CPU group is local to several PCIe roots.
- [dra-driver-cpu](https://github.com/kubernetes-sigs/dra-driver-cpu)
  v0.3.1+: needed for CPU requests. Aligning CPUs also needs
  `--expose-pcie-roots` and the default `groupBy: numanode`.

### API Changes

#### New CRD: `ManagedClaimProvisioner`

A cluster-scoped resource that encodes DeviceClass mappings and the
provisioner controller name:

```yaml
apiVersion: kubevirt.io/v1alpha1
kind: ManagedClaimProvisioner
metadata:
  name: example-all-types
spec:
  # Identifies the controller responsible for claim generation.
  # Built-in: policy.kubevirt.io/aligner
  # Third-party controllers use their own name.
  provisioner: policy.kubevirt.io/aligner

  # DeviceClass mappings and optional DRA configuration.
  # Each name is one of cpu, gpu, hostDevice, or network.
  deviceTypes:
  - name: cpu
    deviceClassName: dra.cpu
  - name: gpu
    deviceClassName: gpu.example.com
    opaque:
      driver: gpu.example.com
      parameters:
        apiVersion: gpu.example.com/v1alpha1
        kind: GPUConfig
        iommu:
          backendPolicy: LegacyOnly
          enableAPIDevice: true
  - name: hostDevice
    deviceClassName: pci.example.com
  - name: network
    deviceClassName: sriov.example.com
```

Each `deviceTypes` entry sets the DeviceClass for one kind of device:

| `name` | VMI field |
| --- | --- |
| `cpu` | `domain.cpu.dedicatedCpuPlacement` |
| `gpu` | `domain.devices.gpus[]` |
| `hostDevice` | `domain.devices.hostDevices[]` |
| `network` | `spec.networks[].resourceClaim` |

`opaque` is optional driver configuration, of type
`resourcev1.OpaqueDeviceConfiguration`, copied into the generated claim.
The API has no constraint settings: each provisioner controller chooses
its own constraints.

`spec` is immutable: to change it, create a new `ManagedClaimProvisioner`.
Users can discover these objects with `kubectl get
managedclaimprovisioners`, as they do StorageClasses.

#### Modified: `VirtualMachineInstanceResourceClaim`

```go
type VirtualMachineInstanceResourceClaim struct {
	// ... existing fields ...

	// ManagedClaimProvisionerName references the cluster-scoped
	// ManagedClaimProvisioner used to generate the ResourceClaim.
	// Exactly one of ResourceClaimName, ResourceClaimTemplateName, or
	// ManagedClaimProvisionerName must be set.
	// +optional
	ManagedClaimProvisionerName *string `json:"managedClaimProvisionerName,omitempty"`
}
```

A VMI can have several entries, and can mix managed and direct claims.
Devices refer to them with the existing `claimName` and `requestName`
fields.

### Claim Generation

For each managed claim entry whose provisioner it serves, a provisioner
controller:

1. Collects the VMI devices whose `claimName` matches the entry.
2. Creates one request per device, named by its `requestName`, with the
   DeviceClass for its type. It adds a `cpu` request if required (see CPU
   Claim Ownership).
3. Adds each `opaque` configuration, applied to that device type's
   requests.
4. Adds constraints. If there are two or more requests, the built-in
   provisioner puts them all under one `resource.kubernetes.io/pcieRoot`
   `matchAttribute` constraint.
5. Creates the `ResourceClaim`, and retries on errors.

With the built-in provisioner, a device that does not publish `pcieRoot`
cannot be in a claim with other devices. To use separate PCIe roots, users
put devices in separate claims.

virt-controller derives the claim's name and references it in the launcher
pod. Except as described in CPU Claim Ownership, it does not wait for the
claim: the pod stays pending until the claim is allocated. virt-launcher
also derives the name, because it is part of the path to the device
metadata.

### Managed-Claim Provisioning Framework

KubeVirt's built-in controller for `policy.kubevirt.io/aligner` runs
separately from virt-controller. virt-operator deploys it only while
`ManagedDRAClaims` is enabled; removing it does not affect existing claims.
Third parties can install their own controllers under other names, without
changing KubeVirt. Each controller must:

- Create claims with the name, labels, owner reference, and annotation in
  Implementation Details.
- Create one request, for exactly one device, per VMI device that
  references the claim, named by its `requestName`.
- Add the `cpu` request as described in CPU Claim Ownership.

A Go package implements everything except the claim spec, which a
provisioner supplies through this interface. The package has no
compatibility guarantee; the requirements above are the stable contract.

```go
type ClaimProvisioner interface {
	GenerateClaim(ctx *ManagedClaimContext) (*resourcev1.ResourceClaimSpec, error)
}

type ManagedClaimContext struct {
	VMI         *v1.VirtualMachineInstance
	Claim       *v1.VirtualMachineInstanceResourceClaim
	Provisioner *v1alpha1.ManagedClaimProvisioner
	Devices     ManagedClaimDevices
}

type ManagedClaimDevices struct {
	GPUs        []v1.GPU
	HostDevices []v1.HostDevice
	Networks    []ManagedClaimNetwork
	CPU         *v1.CPU // set only when this claim owns the CPUs
}

type ManagedClaimNetwork struct {
	Network   v1.Network
	Interface *v1.Interface
}
```

`Devices` contains every device that references the claim, plus the CPUs
if required, so constraints can span devices.

### Implementation Details

**Claim naming:** the generated claim is named
`<vmi-name>-<claim-name>-<hash>`, where `<hash>` is the first 8 characters
of the lowercase hex SHA-256 digest of `<vmi-uid>/<claim-name>`. Only the first 121
characters of each name are used, with trailing non-alphanumerics trimmed,
so the result is a valid name of at most 253 characters.

The UID makes the name unique to one VMI instance. Without it, the
launcher pod of a restarted VM could be scheduled against the previous
VMI's claim, because the scheduler does not check the owner of a claim
that a pod references by name.

**Labels and ownership:** every generated ResourceClaim has the VMI as its
controller owner reference, so garbage collection removes it with the VMI,
and these labels:

```yaml
kubevirt.io/managed-claim: <claim-entry-name>
kubevirt.io/managed-claim-provisioner: <ManagedClaimProvisioner-name>
kubevirt.io/managed-claim-vmi: <vmi-name>
```

Label values are limited to 63 characters. A longer name becomes its first
57 characters, plus `-` and the first 5 characters of the lowercase hex
SHA-256 digest of the full name.

**Updates:** `ResourceClaim.spec` is immutable, so each claim is created
once and never updated. The `kubevirt.io/managed-claim-spec-hash`
annotation records a hash of the spec. If the spec would later be
generated differently, the controller emits one warning event on the VMI.
It never creates claims for a VMI that is being deleted.

**RBAC:**

- Provisioner controllers, built-in or third-party: `create`, `get`,
  `list`, and `watch` on `resourceclaims`; `get`, `list`, and `watch` on
  `virtualmachineinstances` and `managedclaimprovisioners`; and permission
  to emit events. The owner reference does not set `blockOwnerDeletion`,
  which would need more permissions on some clusters.
- virt-controller: `get`, `list`, and `watch` on `resourceclaims`, to read
  claim ownership and the `cpu` request.
- virt-api: `get`, `list`, and `watch` on `managedclaimprovisioners`, for
  validation.
- All authenticated users: `get` and `list` on `managedclaimprovisioners`,
  so that they can discover them.

Provisioner controllers do not write VMI status: they report failures as
events, and virt-controller owns the aggregated VMI condition.

**Security:** a provisioner controller can read every VMI, including inline
cloud-init secrets, and create claims in every namespace, so admins should
install only ones they trust. Users can get devices through a provisioner
without permission to create ResourceClaims. Admins limit this with
namespace quotas.

**Migration:** a VMI with managed claims is not live-migratable, because
the target pod would reference claims already allocated to the source.
virt-handler must report this in the `LiveMigratable` condition, so that
node drains do not wait on a target pod that cannot be scheduled, and
virt-controller must not create a migration target pod.

### Validation

The validating webhook enforces:

1. **Mutual exclusion:** exactly one of `resourceClaimName`,
   `resourceClaimTemplateName`, or `managedClaimProvisionerName` must
   be set per `resourceClaims[]` entry.
2. **Feature gate:** `ManagedDRAClaims` must be enabled when
   `managedClaimProvisionerName` is used.
3. **Provisioner exists:** the referenced `ManagedClaimProvisioner`
   must exist at VMI creation time.
4. **Immutability:** `managedClaimProvisionerName` cannot be changed
   after VMI creation.
5. **Device coverage:** at least one device declaration must reference
   each managed claim entry (no empty claims). CPUs do not count.
6. **Device type configuration:** `deviceTypes[].name` must be unique
   and one of `cpu`, `gpu`, `hostDevice`, or `network`. Every device type
   referenced by devices in the managed claim must have a non-empty
   `deviceClassName`. When `opaque` is set, its `driver` must be set.
7. **Unique request names:** no duplicate `requestName` values within
   a managed claim.
8. **CPU claim ownership:** if the VMI sets `dedicatedCpuPlacement`, at
   most one managed claim entry may use a provisioner that lists `cpu`,
   and only while `CPUsWithDRA` is enabled.
9. **Reserved request name:** devices in a managed claim cannot use
   `requestName: cpu`.
10. **Provisioner immutability:** `ManagedClaimProvisioner.spec` cannot
    be changed.

### Error Handling

Provisioner controllers report failures as
`FailedManagedClaimProvisioning` events on the VMI. virt-controller sets
the VMI's `ManagedClaimsReady` condition to true once every managed claim
exists and is owned by the VMI. The condition is diagnostic only.

| Failure | Result |
| --- | --- |
| A claim cannot be generated, or no controller serves the provisioner | The VMI does not start. The controller, if any, retries. |
| A claim with the same name is not owned by the VMI | The controller emits an event and does not touch it. A VMI without dedicated CPUs could still start on it, but the UID in the name makes this unlikely. |
| An allocated claim is deleted | Kubernetes keeps it until the launcher pod finishes, so a running VMI is unaffected and KubeVirt needs no finalizer of its own. |
| An unallocated claim is deleted | The controller re-creates it, unless the VMI is being deleted or has finished. |
| Two controllers use the same provisioner name | The first to create the claim wins, and the other reports a spec mismatch. Admins must use distinct names. |

## API Examples

### GPU + NIC + CPU on Same PCIe Root

Admin creates provisioner:

```yaml
apiVersion: kubevirt.io/v1alpha1
kind: ManagedClaimProvisioner
metadata:
  name: pcie-aligned-cpu
spec:
  provisioner: policy.kubevirt.io/aligner
  deviceTypes:
  - name: cpu
    deviceClassName: dra.cpu
  - name: gpu
    deviceClassName: gpu.example.com
  - name: network
    deviceClassName: sriov.example.com
```

User creates VMI:

```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachineInstance
metadata:
  name: full-topology-vm
spec:
  resourceClaims:
  - name: all-devices
    managedClaimProvisionerName: pcie-aligned-cpu
  domain:
    cpu:
      cores: 16
      dedicatedCpuPlacement: true
    devices:
      gpus:
      - name: gpu0
        claimName: all-devices
        requestName: gpu
      interfaces:
      - name: rdma-nic
        binding:
          name: my-binding-plugin
    resources:
      requests:
        memory: 64Gi
  networks:
  - name: rdma-nic
    resourceClaim:
      claimName: all-devices
      requestName: nic
```

Generated `ResourceClaim`:

```yaml
apiVersion: resource.k8s.io/v1
kind: ResourceClaim
metadata:
  name: full-topology-vm-all-devices-9c3be714
  labels:
    kubevirt.io/managed-claim: all-devices
    kubevirt.io/managed-claim-provisioner: pcie-aligned-cpu
    kubevirt.io/managed-claim-vmi: full-topology-vm
  ownerReferences:
  - apiVersion: kubevirt.io/v1
    kind: VirtualMachineInstance
    name: full-topology-vm
    controller: true
spec:
  devices:
    requests:
    - name: cpu
      exactly:
        deviceClassName: dra.cpu
        capacity:
          requests:
            dra.cpu/cpu: "16"
    - name: gpu
      exactly:
        deviceClassName: gpu.example.com
        count: 1
    - name: nic
      exactly:
        deviceClassName: sriov.example.com
        count: 1
    constraints:
    - matchAttribute: resource.kubernetes.io/pcieRoot
      requests: [cpu, gpu, nic]
```

The CPU request is for 16 CPUs: 16 guest vCPUs, with no emulator or IO
thread CPUs to add. The user never writes that quantity.

## Alternatives

### Alternative 1: Inline `managedClaim` on VMI spec

[VEP-10 Appendix C](../10-dra-devices/vep.md#c-managed-resource-claims)
puts DeviceClass names and constraints in the VMI, with defaults in the
KubeVirt CR. Rejected because it exposes admin concerns to users, allows
only one set of defaults per cluster, and cannot select an independent
controller.

### Alternative 2: Webhook-based claim generation

A mutating webhook creates the claim during VMI admission. Rejected
because it cannot retry, and it leaks claims when the VMI is later
rejected.

### Alternative 3: No KubeVirt managed-claim framework

An external controller watches VMIs and generates claims, with no KubeVirt
API. Rejected because every controller would have to invent its own naming,
ownership, and pod integration.

### Alternative 4: Label-selector provisioner with implicit claim routing

A policy CRD similar to MigrationPolicy selects VMIs by label. The
provisioner decides which claims to generate and passes their names to
virt-controller through VMI status. Rejected because:

- A VMI could match a policy and also have explicit claims, so precedence
  is unclear. A policy match also allows only one provisioner per VMI.
- Users could not control which devices share a claim, or see in the VMI
  which provisioner was chosen.
- virt-launcher needs claim names in the VMI spec, because it finds device
  metadata by them and has no Kubernetes API access.
- Deprecating direct references, as a variant of this would, requires a
  running provisioner controller even for a single-device claim.

## Implementation History

- 2026-08-05: Initial VEP draft based on VEP-10 Appendix C design
- 2026-08-11: Redesigned with the ManagedClaimProvisioner CRD, based on
  feedback from Alay Patel (VEP owner)
- 2026-12-11: Aligned with the merged VEP-152, and simplified

## Scalability

Each managed claim adds one `ResourceClaim` CREATE per VMI, as in
[VEP-10](../10-dra-devices/vep.md#scalability).

## Update/Rollback Compatibility

- API changes are additive and gated by `ManagedDRAClaims`. With the
  gate disabled, existing behavior is unchanged.
- Rollback: disable the feature gate and delete VMIs using managed
  claims before downgrading.
- Generated `ResourceClaim` objects are standard Kubernetes resources
  and are cleaned up by owner-reference GC.

## Functional Testing Approach

- Unit tests: claim generation, validation, CPU claim ownership, claim
  naming and re-creation, and migration refusal
- Integration tests (envtest): successful and failed provisioning, and a
  provisioner recreated before pod creation
- E2E: VMI with a managed GPU claim (requires a DRA driver in CI)

## Graduation Requirements

### Alpha

- `ManagedClaimProvisioner` CRD and `managedClaimProvisionerName` field,
  behind the `ManagedDRAClaims` feature gate (off by default)
- Provisioning framework, and the built-in provisioner with PCIe-root
  alignment
- GPU, host device, network, and exclusive CPU support
- Validation, RBAC, and failure reporting
- Unit tests and mock e2e tests

### Beta

- Feature gate on by default
- User documentation
- Real-driver e2e testing

### GA

- Upgrade/downgrade testing
- Scale testing on large nodes

## Future Extensions

- **Partition mode:** the provisioner defines the devices, and users
  reference it without declaring any.
- **Multiple DeviceClasses per device type:** devices select one by name.
- **Memory and hugepages:** included once a DRA driver can allocate memory.
- **NUMA alignment:** also requires a memory DRA driver, because memory
  cannot otherwise be guaranteed to be on the same node as the devices.
- **Configurable alignment:** a StorageClass-style `parameters` field on
  `ManagedClaimProvisioner`, so admins can choose one or more match
  attributes and the device types each applies to. For example, GPUs and
  NICs could share a `pcieRoot` while CPUs, GPUs, and NICs share a
  `numaNode`. Deferred because alpha supports only `pcieRoot`.
- **Passthrough provisioner:** generates no constraints, for clusters where
  an external policy engine sets the alignment. Possible today as a
  third-party controller.

## References

- [VEP-10: Support GPUs with DRA](../10-dra-devices/vep.md) (Appendix C:
  Managed Resource Claims)
- [VEP-115: PCIe NUMA Topology Awareness](../115-pcie-numa-topology-awareness/vep.md)
- [VEP-152: Support CPUs with DRA](../152-cpu-dra/vep.md)
- [VEP-183: DRA for Network Devices](../../sig-network/183-dra-network/vep.md)
- [ResourceClaim DeviceConstraint](https://kubernetes.io/docs/reference/kubernetes-api/resource/resource-claim-v1/#DeviceConstraint)
- [KEP-5491: List Types for Attributes](https://github.com/kubernetes/enhancements/issues/5491)
- [KEP-5304: DRA Device Attributes Downward API](https://github.com/kubernetes/enhancements/tree/master/keps/sig-node/5304-dra-attributes-downward-api)
- [dra-driver-cpu#114: NIC/CPU alignment](https://github.com/kubernetes-sigs/dra-driver-cpu/issues/114)
