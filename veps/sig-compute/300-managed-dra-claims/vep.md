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

- **Decided at admission:** virt-api's mutating webhook records the claim
  entry that owns the CPUs in the `kubevirt.io/managed-claim-cpu` VMI
  annotation. It sets the annotation on CREATE only if the VMI sets
  `dedicatedCpuPlacement: true`, `CPUsWithDRA` is enabled,
  `guestMappingPassthrough` is not set, and a claim entry's provisioner
  lists a `cpu` device type; it names that entry. Otherwise it removes
  the annotation. It replaces any value from the user or a VM template,
  and the annotation cannot be changed.
- **Generated:** the provisioner adds a request named `cpu`, sized as
  VEP-152 specifies, if and only if the annotation names this entry.
- **Checked:** virt-controller creates the pod only after every managed
  claim is valid (see Claim validity in Implementation Details), and:
  - If the annotation names an entry, that claim must have a `cpu`
    request matching the one VEP-152 would create: an `exactly` request
    with `allocationMode: ExactCount` and `count: 1` (the API defaults),
    the DeviceClass VEP-152 uses, `capacity.requests` containing only
    VEP-152's CPU capacity name set to `hostCPUs`, no `selectors`, and
    `adminAccess` unset or false. The compute container uses it, and
    virt-controller does not create its own claim.
  - If the annotation is not set, VEP-152 applies unchanged.
  - In either case, no other managed claim may have a `cpu` request.
  - If any of these checks fails, virt-controller emits a warning event
    and does not create the pod.

VMIs without managed claims are unaffected.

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

  # Namespaces whose VMIs may use this provisioner. Required; an empty
  # selector ({}) allows all namespaces.
  namespaceSelector:
    matchLabels:
      gpu-tenant: "true"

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

`namespaceSelector` limits which namespaces can use the provisioner, and
so which device policies a tenant can invoke. Quotas only limit how many
devices. Select on labels that tenants cannot set, such as
`kubernetes.io/metadata.name`, or limit who can update Namespaces.

Names are at most 63 characters (CRD rule
`self.metadata.name.size() <= 63`), so a name can be used unchanged as a
label value.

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
   DeviceClass for its type. It adds a `cpu` request if and only if the
   `kubevirt.io/managed-claim-cpu` annotation names this entry (see CPU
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

virt-controller derives the claim's name, waits until the claim is valid
(see Claim validity in Implementation Details), and references it in the
launcher pod. virt-launcher also derives the name, because it is part of
the path to the device metadata.

### Managed-Claim Provisioning Framework

KubeVirt's built-in controller for `policy.kubevirt.io/aligner` runs
separately from virt-controller. virt-operator deploys it only while
`ManagedDRAClaims` is enabled; removing it does not affect existing claims.
Third parties can install their own controllers under other names, without
changing KubeVirt. Each controller must:

- Create claims with the name, labels, owner reference, and annotations
  in Implementation Details, and only for VMIs whose recorded provisioner
  UID matches the current one (see Provisioner binding).
- Create one request, for exactly one device, per VMI device that
  references the claim, named by its `requestName`.
- Add the `cpu` request if and only if the `kubevirt.io/managed-claim-cpu`
  annotation names the entry, as described in CPU Claim Ownership.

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
	CPU         *v1.CPU // set iff managed-claim-cpu names this entry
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

Label values are limited to 63 characters. The provisioner name always
fits. A longer VMI or claim entry name becomes its first
57 characters, plus `-` and the first 5 characters of the lowercase hex
SHA-256 digest of the full name.

**Provisioner binding:** a provisioner can be deleted and re-created under
the same name with a different spec. When a VMI is created, virt-api
records the UID of each referenced provisioner in the immutable
`kubevirt.io/managed-claim-provisioner-uids` annotation, a JSON map from
claim entry name to UID. virt-api's mutating webhook sets it on every VMI
CREATE, replacing any value from the user or a VM template, and removes it
when the VMI has no managed claims. The validating webhook rejects any
UPDATE that changes it. A provisioner controller generates a claim only
if the provisioner's current UID matches, and copies it to the claim's
`kubevirt.io/managed-claim-provisioner-uid` annotation. Otherwise it emits
a warning event, and the VMI does not start. DeviceClasses, constraints,
and CPU inclusion therefore cannot change silently. A VMI keeps the policy
it was admitted with: a claim generated under the recorded UID stays
usable after the provisioner is re-created. If that claim is then deleted
before allocation, it cannot be generated again, so the VMI does not
start.

**Claim validity:** a name derived from the UID is predictable, so it does
not prove that a provisioner created the claim. virt-controller counts a
claim as valid only if:

- its controller owner reference is the VMI, by UID;
- its `kubevirt.io/managed-claim-provisioner` label and provisioner UID
  annotation match the VMI's entry and recorded UID.

A `ValidatingAdmissionPolicy`, deployed by virt-operator whenever KubeVirt
is installed, rejects any create or update of a ResourceClaim that sets
or changes these labels or annotations unless the requester has the
`provision` verb on that `ManagedClaimProvisioner`. On UPDATE it checks
only when a value differs from the old object, so finalizer, garbage
collection, and owner reference updates still pass. It does not match the
`status` subresource, and uses `failurePolicy: Fail`. virt-operator also
deploys its `ValidatingAdmissionPolicyBinding` with
`validationActions: [Deny]`. A claim that sets the UID annotation without
the provisioner label is rejected. Removing a label or changing an owner
reference only makes the claim invalid. A user can still create a claim
with the expected name, but it is never valid, so the VMI does not start
on it.

A user could also replace a valid claim after the pod is created but
before the scheduler allocates it. So virt-controller checks each managed
claim again before it sets the VMI to `Scheduled`: each claim must still
be valid and must list the launcher pod in `status.reservedFor`. If a
valid claim does not list it yet, virt-controller waits. If a claim is
not valid, or is reserved for another consumer, virt-controller emits a
warning event, deletes the pod, sets `ManagedClaimsReady` to false with
reason `ClaimInvalid`, and sets the VMI phase to `Failed`. Kubernetes
does not delete a claim while its `status.reservedFor` lists a pod (the
`resource.kubernetes.io/delete-protection` finalizer), so a claim cannot
be replaced after this check. A claim the provisioner re-created still
passes.

**Updates:** `ResourceClaim.spec` is immutable, so each claim is created
once and never updated. The `kubevirt.io/managed-claim-spec-hash`
annotation records a hash of the spec. If the spec would later be
generated differently, the controller emits one warning event on the VMI.
A re-created claim was never allocated, so it is the claim the VMI uses,
and its hash is current: there is no drift to warn about.
It never creates claims for a VMI that is being deleted.

**RBAC:**

- Provisioner controllers, built-in or third-party: `create`, `get`,
  `list`, and `watch` on `resourceclaims`; `get`, `list`, and `watch` on
  `virtualmachineinstances` and `managedclaimprovisioners`; `provision` on
  the `managedclaimprovisioners` they serve; and permission to emit
  events. RBAC grants `provision` per object name. The built-in
  controller is part of KubeVirt and gets it on all
  `managedclaimprovisioners`, but creates claims only for provisioners
  that name it. A third-party controller's role lists each object it
  serves, so admins update the role when they add one. Do not reuse a
  provisioner name for a different controller without first removing the
  old controller's `provision` grant. KubeVirt's aggregated user roles
  never include `provision`. The owner reference does not set
  `blockOwnerDeletion`, which would need more permissions on some
  clusters.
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
without permission to create ResourceClaims. Admins limit which
namespaces may use each provisioner with `namespaceSelector`, and how many
devices they get with namespace quotas. Users cannot forge a valid claim,
or replace one after pod creation (see Claim validity in Implementation
Details).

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
3. **Provisioner exists and is allowed:** the referenced
   `ManagedClaimProvisioner` must exist at VMI creation time, and its
   `namespaceSelector` must match the VMI's namespace. virt-api's
   mutating webhook records its UID (see Provisioner binding in
   Implementation Details), and the annotation cannot be changed.
   `namespaceSelector` is checked only at VMI creation: label changes
   take effect when the VM next starts.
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
   and only while `CPUsWithDRA` is enabled and `guestMappingPassthrough`
   is not set. The gate is checked only at admission: virt-controller
   follows the annotation even if `CPUsWithDRA` changes later. That provisioner's
   `cpu` `deviceClassName` must be the DeviceClass VEP-152 uses, and its
   CPU capacity name is the one VEP-152 uses. The
   `kubevirt.io/managed-claim-cpu` annotation cannot be changed.
9. **Reserved request name:** devices in a managed claim cannot use
   `requestName: cpu`.
10. **Provisioner immutability:** `ManagedClaimProvisioner.spec` cannot
    be changed.

### Error Handling

Provisioner controllers report failures as
`FailedManagedClaimProvisioning` events on the VMI. virt-controller sets
the VMI's `ManagedClaimsReady` condition to true once every managed claim
is valid. virt-controller creates the launcher pod only then. While the
condition is false, its reason is one of `ClaimNotGenerated`,
`ClaimInvalid`, `ProvisionerRecreated`, or `CPURequestMismatch`.

| Failure | Result |
| --- | --- |
| A claim cannot be generated, or no controller serves the provisioner | The VMI does not start. The controller, if any, retries. |
| A claim with the same name is not valid | The controller emits an event and does not touch it. The VMI does not start. Delete the claim, or restart the VM. |
| The provisioner was re-created before the VMI's claim was generated | The controller emits an event and creates no claim. The VMI does not start. Restart the VM to use the new provisioner. |
| A `cpu` request is missing, does not match VEP-152, or is on another claim | virt-controller emits a warning event. The VMI does not start. |
| A claim is replaced after pod creation | virt-controller deletes the pod, and the VMI fails. |
| A controller lacks `provision` on the provisioner | The admission policy rejects the claim. The controller retries. |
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
  namespaceSelector: {}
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
  annotations:
    # Set by virt-api, not by the user.
    kubevirt.io/managed-claim-cpu: all-devices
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
  annotations:
    kubevirt.io/managed-claim-provisioner-uid: <provisioner-uid>
    kubevirt.io/managed-claim-spec-hash: <hash>
  ownerReferences:
  - apiVersion: kubevirt.io/v1
    kind: VirtualMachineInstance
    name: full-topology-vm
    uid: <vmi-uid>
    controller: true
spec:
  devices:
    requests:
    - name: cpu
      exactly:
        deviceClassName: dra.cpu
        allocationMode: ExactCount
        count: 1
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
- Alpha changes can break earlier alpha state: a pending VMI created
  before provisioner binding has no UID annotation and never starts, so
  restart its VM. A pending VMI with dedicated CPUs whose claim was
  generated before the `kubevirt.io/managed-claim-cpu` annotation existed
  also never starts; restart its VM.
  Third-party controllers must follow the current contract.
- After a downgrade, delete KubeVirt's ResourceClaim
  `ValidatingAdmissionPolicy` and its binding, which an older
  virt-operator does not remove.
- Generated `ResourceClaim` objects are standard Kubernetes resources
  and are cleaned up by owner-reference GC.

## Functional Testing Approach

- Unit tests: claim generation, validation, CPU claim ownership
  (including missing and unexpected `cpu` requests, and ones with the
  wrong class, count, capacity, selectors, or `adminAccess`), claim
  naming and
  re-creation, namespace selection, and migration refusal
- Integration tests (envtest): successful and failed provisioning; a
  provisioner re-created before claim generation (VMI does not start) and
  after it (VMI starts); pre-created claims, and claims replaced while the
  pod is pending, that must not be used; the admission policy rejecting
  forged labels and annotations while allowing finalizer and owner
  reference updates; and the mutating webhook replacing a template's UID
  and CPU annotations
- Allocation tests with several devices in one claim: matching and
  mismatched `pcieRoot` values, CPU list attributes, and devices missing
  the attribute
- E2E: VMI with a managed GPU claim (requires a DRA driver in CI)

## Graduation Requirements

### Alpha

- `ManagedClaimProvisioner` CRD and `managedClaimProvisionerName` field,
  behind the `ManagedDRAClaims` feature gate (off by default)
- Provisioning framework, and the built-in provisioner with PCIe-root
  alignment
- GPU, host device, network, and exclusive CPU support
- Validation, the ResourceClaim admission policy, RBAC, and failure
  reporting
- Unit tests and mock e2e tests

### Beta

- Feature gate on by default
- User documentation
- Real-driver e2e testing

#### On-By-Default Readiness

- Lifecycle tests: VMI restart, provisioner re-creation, claim
  deletion, and claim replacement while the pod is pending
- Upgrade and downgrade tests with managed claims in use

### GA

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
