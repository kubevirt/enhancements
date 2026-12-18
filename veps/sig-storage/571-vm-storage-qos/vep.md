# VEP #571: VM Storage QoS

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.11
- This VEP targets beta for version:
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [x] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements](https://github.com/kubevirt/enhancements/issues/571) (not the initial VEP PR)
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

This VEP lets cluster admins define storage QoS classes with IOPS and bandwidth limits, and lets VM owners
apply them at two levels:

- **To the whole VM.** The budget is shared by all of the VM's disks. Adding a disk to a VM, at creation or
  through hotplug, does not increase that VM's total storage allowance, and any disk can use the whole
  budget while the others are idle.
- **To a single disk.** The disk gets its own cap, which applies inside the VM budget if there is one.

Limits are enforced by the hypervisor using QEMU throttle groups, so they work the same way on any storage
and stay with the VM when it, or its volumes, are live migrated.

## Motivation

Admins of clusters with shared storage want to offer storage tiers with fixed limits per VM. For that to
mean anything, a VM's storage allowance must not grow with the number of disks it has. VM owners and admins
also want to cap a specific disk, for example a scratch or log disk, so it cannot starve the others.
Kubernetes offers no good way to do either for VMs:

- **VolumeAttributesClass is per volume and depends on the driver.** It is defined per CSI driver and
  enforced by the storage backend. A VM with five disks gets five independent limits, so it can use five
  times its intended share. Many drivers do not support it, it does not cover disks that are not CSI
  volumes (such as containerDisks), and limits tied to one driver do not follow a volume that is migrated
  to a different storage class.
- **Pods have no block I/O API.** There is no pod-level equivalent of CPU and memory limits for storage.
  The kernel's cgroup `io.max` limits individual block devices, does not apply to network filesystems,
  and has no primitive for a budget shared across devices.
- **VMs are different from containers here.** A VM is one workload that usually has several disks, and
  I/O to those disks passes through QEMU. KubeVirt owns that data path, so KubeVirt can enforce limits per
  VM and per disk, independent of the storage behind them.

Per-VM storage limits are also a familiar model for VMs. Major cloud providers cap storage per instance as
well as per volume: EC2 instance types have maximum EBS bandwidth and IOPS, Azure VM sizes have maximum
uncached disk IOPS and throughput, and GCP persistent disk limits scale with machine type.

libvirt and QEMU already provide the mechanism. Throttle groups (libvirt 11.2+) define a budget once per
domain and attach any number of disks to it, including disks hotplugged later. A disk can pass through
several groups, so a per-disk cap can nest inside a VM budget. Limits can also be changed on a running
domain. What is missing is a KubeVirt API to use them safely in a multi-tenant cluster.

Users and storage partners already work around this with out-of-tree hook sidecars that inject libvirt
`<iotune>` settings. Those prototypes show the demand and the approach, but also the limits of doing it
outside KubeVirt (see [Does it belong to core KubeVirt?](#does-it-belong-to-core-kubevirt)).

## Goals

- Let cluster admins define named storage QoS classes with IOPS and bandwidth limits.
- Let VM owners select a class for a VM, for individual disks, or both, subject to RBAC.
- Let admins control which classes each namespace may use and, from beta, apply a default class to VMs
  that select none, so limits can be required rather than offered.
- Enforce one shared budget across the VM's disks, and per-disk caps where selected, at boot, for disks
  hotplugged while the VM runs, and across live migration, including volume migration.
- Allow moving a running VM or disk from one class to another without a restart.
- Report the enforced limits and the disks they cover in VMI status.

## Non Goals

- **QoS configured on the storage backend.** KubeVirt does not program storage arrays. Backend limits,
  such as those from VolumeAttributesClass, can still apply alongside this VEP; the lower limit wins.
- **I/O that bypasses QEMU's block layer.** LUN disks use SCSI passthrough, which QEMU cannot throttle, so
  a LUN disk cannot select a class and a VM with a VM-level class and a LUN disk is rejected. virtiofs
  filesystems are not counted against the budget.
- **Budgets across VMs.** Each VM gets its own budget, so a tenant with several VMs gets several budgets.
  Limits per namespace or per tenant are out of scope.
- **Guaranteed minimums or priority between disks.** A class sets a ceiling only.
- **Exposing raw libvirt tuning (`<iotune>`) in the VM API.**

## Definition of Users

- **Cluster admin:** defines QoS classes and decides which namespaces may use them.
- **VM owner:** selects classes for a VM and its disks.

## User Stories

- As a cluster admin, I want to offer storage tiers (for example gold, silver, bronze) with fixed IOPS and
  bandwidth limits per VM, regardless of how many disks a VM has.
- As a cluster admin, I want to control which namespaces may use which tiers, so a tenant cannot pick an
  expensive tier it is not entitled to.
- As a cluster admin, I want to require limits on every VM, so no tenant can opt out of QoS.
- As a VM owner, I want to select a tier for my VM without knowing libvirt settings.
- As a VM owner, I want to cap one disk, such as a scratch or log disk, so it cannot starve the VM's other
  disks.
- As a VM owner, I want a disk I hotplug to count against my VM's budget, not bypass it.
- As a VM owner, I want to move my running VM to a different tier without restarting it.
- As a cluster admin, I want limits to stay in force when a VM's volumes are migrated to other storage.
- As a VM owner or admin, I want to see which limits apply to a running VM and which disks they cover.

## Repos

- kubevirt/kubevirt

## Design

### QoS class

A new cluster-scoped resource, `VirtualMachineStorageQoSClass` in a new `qos.kubevirt.io` API group, defines
limits: total, or separate read and write, IOPS and bytes per second, with optional burst values. It mirrors
libvirt's throttle settings without exposing libvirt names. The same class can be used for a whole VM or for
a single disk.

Like VolumeAttributesClass, a class's spec is immutable. To change limits, an admin creates a new class and
VMs move to it. This avoids the question of what happens to running VMs when a class is edited.

### Selecting a class

A class can be selected at two levels, independently or together:

- **VM level:** `spec.template.spec.storageQoSClassName`, next to `priorityClassName` and following the
  Kubernetes `*ClassName` convention (`storageClassName`, `runtimeClassName`, `volumeAttributesClassName`).
  The class sets one budget shared by all of the VM's storage disks, including the root disk.
- **Disk level:** `storageQoSClassName` on an individual disk. The class sets that disk's own cap. Two
  disks that name the same class each get their own cap; they do not share it.

A disk with its own class must stay within both its cap and the VM budget, so it never gets more than the
VM budget allows. Without any class, nothing changes: no limits apply.

### Authorization

The class is cluster-scoped so admins define tiers once, but access is granted per namespace. virt-api checks
that the requesting user has the `use` verb on each class the VM names, at either level (a
SubjectAccessReview), so admins grant tiers with ordinary RBAC:

```yaml
kind: Role   # or ClusterRole bound with a RoleBinding
rules:
- apiGroups: ["qos.kubevirt.io"]
  resources: ["virtualmachinestorageqosclasses"]
  resourceNames: ["gold"]
  verbs: ["use"]
```

Kubernetes uses the same pattern for certificate signers (the `approve` verb on `signers` with
`resourceNames`), and OpenShift uses a `use` verb for SCCs.

The class is cluster-scoped, but the check is made in the VM's namespace, so a RoleBinding in that
namespace is enough to grant a tier there. For example, binding a tier to the group `system:authenticated`
in a namespace makes it available to anyone who can create VMs in that namespace; a ClusterRoleBinding
makes it available cluster-wide, which suits a baseline tier.

When the check runs:

- It runs against the user making the request, when a VM is created with a class, when an update adds or
  changes a class reference, or when a standalone VMI is created with a class. Updates that leave the class
  references unchanged are not checked.
- VMIs that virt-controller creates from a VM are not checked again. Likewise, when KubeVirt controllers
  create or update VMs on a user's behalf (VM pools, clones, restores), the check applies to the object the
  user created, not to the controller.
- Revoking access affects only later requests. Existing VMs keep their classes.

The same policy holds however a workload is created:

- A clone or restore can select only a class the requester may use in the namespace where the new VM is
  created.
- Requirements that apply to VMs also apply to standalone VMIs.

### Requiring a class

In beta, admins can set default classes, cluster-wide or per namespace, applied to VMs that select no
VM-level class. Combined with RBAC, this lets admins require limits rather than offer them: opting out of
the default means selecting an unlimited class, which is gated by the same `use` check. Running VMs are not
affected when a default changes.

Until then, the class is a plain field on the VM, so admins who need to require it in alpha can do so with
their own admission policies.

### Admission

virt-api rejects a VM or VMI when:

- a class it names does not exist or the user may not use it;
- a disk type that is excluded from QoS names a class: LUNs, CD-ROMs, and generated config disks such as
  cloud-init;
- it has a VM-level class and a LUN disk, including through hotplug.

### Resolution and status

When the VMI starts, the limits of each class it names are copied into VMI status. Status also lists each
disk, whether it is covered by the VM budget, the disk's own class and limits if it has one, and disks that
are excluded, with a reason (for example CD-ROMs and generated config disks such as cloud-init).

### Class lifecycle

In alpha, classes are read each time the VMI starts:

- If a class the VM names no longer exists, the VMI does not start, and a condition names the missing
  class. A VM never starts without the limits it asked for.
- If a class is deleted and recreated with the same name, VMs get the new limits at their next start.
- Deleting or recreating a class has no effect on running VMs. The limits in force travel with the VM
  through live migration, which does not read the class again.

The two lookup models give admins different ways to roll out a tier change. Reading the class at each
start lets an admin recreate a class and have VMs pick it up as they restart. Capturing the class on the
VM, as instancetypes do, makes restarts independent of the class but requires changing each VM to move it.
Capturing is the leading candidate for beta, to be decided with alpha feedback. If adopted, a VM is
captured from its classes on its first reconcile after the upgrade. A stopped alpha VM whose class is
already gone has nothing to capture, and behaves as in alpha: it does not start until it selects an
existing class.

### Enforcement

virt-launcher defines one throttle group for the VM budget and one for each disk with its own class. Each
covered disk passes through the VM group, and a disk with its own class also passes through its own group.
Because KubeVirt generates the disk definitions itself, the same applies when it attaches a hotplugged
disk; nothing extra is needed. The throttle configuration is part of the domain definition, so it moves with
the VM during live migration.

### Volume migration

When a VM's volumes are live migrated to other storage, libvirt currently copies each disk through its
throttle groups, so the copy counts against the VM's limits. This is the desired behavior: an unthrottled copy
would bypass the budget and load the same shared storage the limits protect. A VM with low limits therefore
migrates its volumes more slowly: copy time grows with disk size divided by the VM's limits, which admins
should account for when planning storage maintenance.

The copy must still finish when the guest is busy. If the guest writes close to its limit, a background
copy can fall behind the guest's writes, and the migration times out and is retried without completing.
For VMs with limits, KubeVirt mirrors guest writes to the destination as they happen (libvirt's
synchronous-writes mode), so the remaining work only shrinks and the migration converges. The cost is
higher guest write latency for the duration of the copy, since each write also waits for the destination.
VMs without limits keep today's behavior.

### Changing the class of a running VM

Changing a class reference follows the existing live update flow used for CPU and memory. With the
`LiveUpdate` rollout strategy, a change from one class to another, at the VM or disk level, is applied in
place: virt-launcher updates the running VM's throttle group through libvirt. Adding a class where there
was none, or removing one, requires a restart, as does any class change without the `LiveUpdate` strategy.
In those cases the VM gets the `RestartRequired` condition. A hotplugged disk can instead be unplugged and
plugged again with its new class.

### Feature gate

All of this is behind a new alpha feature gate, `VMStorageQoS`.

## API Examples

Two classes, one meant for VMs and one for single disks:

```yaml
apiVersion: qos.kubevirt.io/v1alpha1
kind: VirtualMachineStorageQoSClass
metadata:
  name: gold
spec:
  limits:
    iops: 10000
    bytesPerSecond: 250Mi
  burst:
    iops: 15000
    duration: 60s
---
apiVersion: qos.kubevirt.io/v1alpha1
kind: VirtualMachineStorageQoSClass
metadata:
  name: disk-capped
spec:
  limits:
    iops: 3000
    bytesPerSecond: 100Mi
```

A VM using both: the VM shares the gold budget across its disks, and the `logs` disk is also capped on its
own:

```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachine
metadata:
  name: db
spec:
  template:
    spec:
      storageQoSClassName: gold
      domain:
        devices:
          disks:
          - name: rootdisk
            disk: {bus: virtio}
          - name: data
            disk: {bus: virtio}
          - name: logs
            storageQoSClassName: disk-capped
            disk: {bus: virtio}
      volumes:
      - name: rootdisk
        dataVolume: {name: db-root}
      - name: data
        persistentVolumeClaim: {claimName: db-data}
      - name: logs
        persistentVolumeClaim: {claimName: db-logs}
```

The resulting VMI status:

```yaml
status:
  storageQoS:
    className: gold
    limits:
      iops: 10000
      bytesPerSecond: 250Mi
    burst:
      iops: 15000
      duration: 60s
    disks:
    - name: rootdisk
      covered: true
    - name: data
      covered: true
    - name: logs
      covered: true
      className: disk-capped
      limits:
        iops: 3000
        bytesPerSecond: 100Mi
    - name: cloudinitdisk
      covered: false
      reason: GeneratedConfigDisk
```

## Alternatives

1. **VolumeAttributesClass / CSI.** Complementary to this VEP where a driver supports it, and both can
   apply to the same volume. On its own it cannot express a budget shared by several volumes, depends on
   driver support, does not cover disks that are not CSI volumes, and does not follow a volume migrated to
   a different storage class.
2. **cgroup `io.max` on the virt-launcher pod.** Limits are per block device, do not cover network
   filesystems, have no Kubernetes API, and need a node agent to follow hotplugged devices.
3. **Raw `<iotune>` in the VM API.** Proposed before
   ([#5573](https://github.com/kubevirt/kubevirt/issues/5573),
   [#7605](https://github.com/kubevirt/kubevirt/issues/7605),
   [#13100](https://github.com/kubevirt/kubevirt/issues/13100)) and declined in favor of sidecars. That
   approach hands libvirt settings to VM owners, which does not work for multi-tenant limits. This VEP
   keeps limits admin-defined and exposes only class names.
4. **Classic per-disk `<iotune>` with a shared group name.** An older libvirt mechanism for shared budgets.
   It is silently ignored where it cannot apply rather than failing, libvirt applies it to hotplugged
   disks only after the disk is attached, and a disk can belong to only one group, so per-disk caps cannot
   nest inside a VM budget. Throttle groups avoid these problems.
5. **Shared budgets for a subset of a VM's disks** (for example two disks sharing one cap inside the VM
   budget). This adds API surface without a clear use case. Left as a possible extension.
6. **Deletion protection for classes**, as Kubernetes does for VolumeAttributesClass with a finalizer that
   blocks deleting a class while it is referenced. This keeps per-start resolution but adds a protection
   controller, classes stuck in `Terminating`, and finalizer cleanup on uninstall. Capturing the class on
   the VM (the beta candidate) would make it unnecessary: deleting a class retires it for new VMs without
   affecting existing ones.
7. **Not charging volume migration to the VM's limits**, by copying from below the throttle groups or
   lifting the limits during the copy. The migration would finish sooner, but the copy would put
   unthrottled load on shared storage, which is what the limits are meant to prevent.

## Does it belong to core KubeVirt?

KubeVirt's [razor](https://github.com/kubevirt/kubevirt/blob/main/docs/architecture.md#the-razor) says that if
something is useful for pods, it should not be implemented only for VMs. A shared I/O budget would be useful
for pods too, but there is no pod mechanism to reuse, and building one would need kernel work: cgroup `io.max`
limits individual block devices, cannot share a budget across them, and does not apply to network filesystems.
For VMs, QEMU already sits in the I/O path. KubeVirt made the same choice for incremental backup
([VEP 25](https://github.com/kubevirt/enhancements/tree/main/veps/sig-storage/25-incremental-backup)), using
QEMU's changed block tracking rather than CSI's because it works on any storage instead of depending on driver
support. If Kubernetes adds a pod-level I/O budget, KubeVirt should map onto it, as it does for CPU and
memory.

The VEP 190 plugin framework is the natural alternative to consider, and a plugin can do part of this:

- a `GuestDefinition` hook can add throttle settings when the domain is defined;
- the settings survive live migration;
- admission policies can restrict which tiers a user may choose.

That is roughly what today's out-of-tree prototypes do. It is not enough for a limit that tenants rely on:

- **Hotplug.** Plugin hooks run when the domain is defined. Disks KubeVirt hotplugs later are generated
  from KubeVirt's own domain model, which does not carry plugin changes (by design; see VEP 190). A disk
  hotplugged into a running VM is unthrottled until the VM restarts or is live migrated.
- **Changing the class of a running VM.** This is a libvirt call on the running domain, not a change to
  the domain definition. Plugins can only apply changes when a domain is defined or migrated, so changing
  a running VM's class would require a live migration, or a plugin with direct libvirt access, which would
  undercut the plugin security model.
- **Failing closed.** In each case above, and whenever the plugin is removed or disabled, the VM silently
  runs without limits. For noisy-neighbor protection, an unthrottled disk is worse than a rejected request.
- **Status.** Plugins cannot report which limits apply or which disks are covered, and KubeVirt itself
  cannot see the plugin's changes.
- **Knowing which disks count.** A plugin has to infer volume types from disk names and paths, which can
  change as KubeVirt evolves. KubeVirt already knows them.

This follows the path VEP 190 describes and other features have taken (for example
[VEP 422](https://github.com/kubevirt/enhancements/issues/422)): prototype out of tree, learn from real
users, then propose a core API. Storage QoS also fits next to the storage performance settings KubeVirt
already owns, such as `ioThreadsPolicy`, disk cache and I/O modes, and `blockMultiQueue`. It is a resource
limit on the VM and its disks, and only the hypervisor layer can enforce it the same way on all storage.

## Scalability

Each VM gets one throttle group, plus one per disk with its own class, defined in its own virt-launcher.
Enforcement happens locally in QEMU and adds no API traffic per disk I/O. There is no new controller and no
per-node or cluster-wide state. API work is limited to admission checks when a class reference is set or
changed, resolving classes when a VM starts, and reporting them in VMI status.

## Update/Rollback Compatibility

- The feature is opt-in per VM and gated. VMs without a class are unaffected.
- Throttle groups require libvirt 11.2 or later in virt-launcher.
- VMs started before an upgrade keep their old launcher, which has no QoS support. A class added to such a
  VM takes effect after a restart; this is reported through `RestartRequired`.
- On rollback, the fields are ignored by older versions and running VMs keep their current limits until
  restarted.

## Functional Testing Approach

- A VM with two disks under one class: combined I/O stays within the budget, and either disk can use the
  whole budget when the other is idle.
- A disk with its own class stays within its cap, and within the VM budget when the VM also has a class.
- Two disks naming the same class each get their own cap.
- A disk class works on a VM without a VM-level class.
- A disk hotplugged into a running VM is covered, including with its own class.
- Limits are still enforced after live migration.
- Volume migration of a VM writing at its limit completes, and limits still apply afterwards.
- Changing the class of a running VM or disk takes effect without a restart.
- A class on a disk type that is excluded from QoS (LUN, CD-ROM, cloud-init) is rejected, as is a VM with
  a VM-level class and a LUN disk, including a hotplugged LUN.
- A user without `use` on a class cannot select it, at either level.

## Implementation History

## Graduation Requirements

### Alpha

- [ ] Feature gate guards all code changes.
- [ ] QoS class API and the `storageQoSClassName` fields on the VM and on disks.
- [ ] RBAC `use` check, and rejection of classes on excluded disk types and LUNs at admission.
- [ ] Enforcement at boot, for hotplugged disks, and across live migration, including volume migration.
- [ ] Changing a running VM or disk from one class to another with the `LiveUpdate` rollout strategy.
- [ ] Resolved limits and covered disks reported in VMI status.
- [ ] A VM whose class no longer exists does not start, and reports why.

### Beta

- [ ] Metrics: the enforced limits per VMI, plus guidance on measuring how close a VM is to its budget.
- [ ] Default classes (cluster or namespace), with opting out gated by RBAC, so admins can require limits
      rather than offer them.
- [ ] Selecting a class through instancetypes or preferences.
- [ ] Decide, based on alpha feedback, whether to capture classes on the VM so restarts do not depend on
      the class still existing.
- [ ] Feedback from alpha users on class fields, including burst settings.

#### On-By-Default Readiness

### GA

## Open Questions

- How classes are captured on the VM in beta: their values copied into VM status, or a ControllerRevision
  referenced from VM status as instancetypes do.
- Whether admins need to offer a class for disks without also offering it as a VM tier. With one class
  kind and one `use` grant, a user allowed to cap a disk with a class could also select it as the VM
  budget. A scope field on the class (VM, disk, or both) would let admins restrict this while keeping one
  kind; separate kinds for VM and disk classes are the alternative.
- Whether libvirt can attach throttle filters to a disk that is already attached. If it can, adding a first
  class to a running VM or disk could also be applied live.
- Exactly which volume types count against the budget (for example containerDisks and ephemeral volumes).
- For default classes (beta): whether the default is written to the VM at admission (visible, but shows
  as drift for GitOps) or resolved only when the VMI starts. This should follow what instancetypes do.
