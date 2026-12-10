# VEP #571: Per-VM Storage QoS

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

This VEP lets cluster admins define storage QoS classes and lets VM owners select one for a VM. A class
sets an IOPS and bandwidth budget for the **whole VM**. The budget is shared by all of the VM's disks and
is enforced by the hypervisor using QEMU throttle groups. Adding a disk to a VM, at creation or through
hotplug, does not increase that VM's total storage allowance, and any disk can use the whole budget while
the others are idle.

Per-volume limits are not part of this proposal. Kubernetes already covers them with
[VolumeAttributesClass](https://kubernetes.io/docs/concepts/storage/volume-attributes-classes/) when the
CSI driver supports it. This VEP adds only what Kubernetes cannot express: one budget across all the disks
of one VM.

## Motivation

Admins of clusters with shared storage want to offer storage tiers with fixed limits per VM. For that to
mean anything, a VM's storage allowance must not grow with the number of disks it has. Kubernetes offers
no way to do this for VMs:

- **VolumeAttributesClass is per volume.** It is defined per CSI driver and enforced by the storage
  backend. A VM with five disks gets five independent limits, so it can use five times its intended
  share. Support also depends on the driver; many drivers have none.
- **Pods have no block I/O API.** There is no pod-level equivalent of CPU and memory limits for storage.
  The kernel's cgroup `io.max` limits individual block devices, does not apply to network filesystems,
  and has no primitive for a budget shared across devices.
- **VMs are different from containers here.** A VM is one workload that usually has several disks, and
  I/O to those disks passes through QEMU. KubeVirt owns that data path, so KubeVirt can enforce one shared
  ceiling across a VM's storage disks.

libvirt and QEMU already provide the mechanism. Throttle groups (libvirt 11.2+) define a budget once per
domain and attach any number of disks to it, including disks hotplugged later. A budget can also be changed
on a running domain. What is missing is a KubeVirt API to use them safely in a multi-tenant cluster.

Users and storage partners already work around this with out-of-tree hook sidecars that inject libvirt
`<iotune>` settings. Those prototypes show the demand and the approach, but also the limits of doing it
outside KubeVirt (see [Does it belong to core KubeVirt?](#does-it-belong-to-core-kubevirt)).

## Goals

- Let cluster admins define named storage QoS classes with IOPS and bandwidth limits.
- Let VM owners select a class for a VM, subject to RBAC.
- Enforce one shared budget across the VM's disks, at boot, after live migration, and for disks hotplugged
  while the VM runs.
- Allow moving a running VM from one class to another without a restart.
- Report the enforced limits and the disks they cover in VMI status.

## Non Goals

- **Per-disk limits.** For CSI volumes, VolumeAttributesClass may already cover these. Per-disk limits in
  KubeVirt, for example a `storageQoSClassName` on individual disks, are possible future work: libvirt can
  chain throttle filters, so a disk's own cap would nest inside the VM budget without changing this API.
- **QoS configured on the storage backend.** KubeVirt does not program storage arrays.
- **I/O that bypasses QEMU's block layer.** LUN disks use SCSI passthrough, which QEMU cannot throttle, so
  a VM with a QoS class and a LUN disk is rejected. virtiofs filesystems are not counted against the budget.
- **Budgets across VMs.** Each VM gets its own budget, so a tenant with several VMs gets several budgets.
  Limits per namespace or per tenant are out of scope.
- **Guaranteed minimums or priority between disks.** A class sets a ceiling only.
- **Exposing raw libvirt tuning (`<iotune>`) in the VM API.**

## Definition of Users

- **Cluster admin:** defines QoS classes and decides which namespaces may use them.
- **VM owner:** selects a class for a VM.

## User Stories

- As a cluster admin, I want to offer storage tiers (for example gold, silver, bronze) with fixed IOPS and
  bandwidth limits per VM, regardless of how many disks a VM has.
- As a cluster admin, I want to control which namespaces may use which tiers, so a tenant cannot pick an
  expensive tier it is not entitled to.
- As a cluster admin, I want to require limits on every VM, so no tenant can opt out of QoS.
- As a VM owner, I want to select a tier for my VM without knowing libvirt settings.
- As a VM owner, I want a disk I hotplug to count against my VM's budget, not bypass it.
- As a VM owner, I want to move my running VM to a different tier without restarting it.
- As a VM owner or admin, I want to see which limits apply to a running VM and which disks they cover.

## Repos

- kubevirt/kubevirt

## Design

### QoS class

A new cluster-scoped resource, `VirtualMachineStorageQoSClass` in a new `qos.kubevirt.io` API group, defines a
budget: total, or separate read and write, IOPS and bytes per second, with optional burst values. It mirrors
libvirt's throttle settings without exposing libvirt names. The budget covers all of the VM's storage disks,
including the root disk.

Like VolumeAttributesClass, a class's spec is immutable. To change limits, an admin creates a new class and
VMs move to it. This avoids the question of what happens to running VMs when a class is edited.

### Selecting a class

A VM selects a class by name in `spec.template.spec.storageQoSClassName`, next to `priorityClassName` and
following the Kubernetes `*ClassName` convention (`storageClassName`, `runtimeClassName`,
`volumeAttributesClassName`). Without a class, nothing changes: no limits apply.

### Authorization

The class is cluster-scoped so admins define tiers once, but access is granted per namespace. virt-api checks
that the requesting user has the `use` verb on the named class (a SubjectAccessReview), so admins grant tiers
with ordinary RBAC:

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

- It runs against the user making the request, when a VM is created with a class, when an update changes
  a VM's class, or when a standalone VMI is created with a class. Updates that leave the class unchanged
  are not checked.
- VMIs that virt-controller creates from a VM are not checked again. Likewise, when KubeVirt controllers
  create or update VMs on a user's behalf (VM pools, clones, restores), the check applies to the object the
  user created, not to the controller.
- Revoking access affects only later requests. Existing VMs keep their class.

The same policy holds however a workload is created:

- A clone or restore can select only a class the requester may use in the namespace where the new VM is
  created.
- Requirements that apply to VMs also apply to standalone VMIs.

### Requiring a class

Admins who want every VM to have limits can already enforce that in alpha with a standard
ValidatingAdmissionPolicy that rejects VMs and standalone VMIs without a class, cluster-wide or in selected
namespaces.

Rejecting VMs without a class breaks existing manifests and templates, so beta adds default classes, set
cluster-wide or per namespace and applied to VMs that select no class. Opting out of the default then means
selecting an unlimited class, which is gated by the same RBAC check. Running VMs are not affected when a
default changes.

### Admission

virt-api rejects a VM or VMI that selects a class when:

- the class does not exist or the user may not use it;
- the VM has a LUN disk, including through hotplug.

### Resolution and status

When the VMI starts, the class's limits are copied into VMI status. Status also lists which disks are
covered and which are excluded, with a reason (for example CD-ROMs and generated config disks such as
cloud-init).

### Class lifecycle

In alpha, the class is read each time the VMI starts:

- If the class no longer exists, the VMI does not start, and a condition names the missing class. A VM
  never starts without the limits it asked for.
- If a class is deleted and recreated with the same name, VMs get the new limits at their next start.
- Deleting or recreating a class has no effect on running VMs. The limits in force travel with the VM
  through live migration, which does not read the class again.

The two lookup models give admins different ways to roll out a tier change. Reading the class at each
start lets an admin recreate a class and have VMs pick it up as they restart. Capturing the class on the
VM, as instancetypes do, makes restarts independent of the class but requires changing each VM to move it.
Capturing is the leading candidate for beta, to be decided with alpha feedback. If adopted, a VM is
captured from its class on its first reconcile after the upgrade. A stopped alpha VM whose class is already
gone has nothing to capture, and behaves as in alpha: it does not start until it selects an existing class.

### Enforcement

virt-launcher defines one throttle group per VM from the resolved limits and attaches each covered disk
to it. Because KubeVirt generates the disk definitions itself, the same applies when it attaches a hotplugged
disk; nothing extra is needed. The throttle configuration is part of the domain definition, so it moves with
the VM during live migration.

### Changing the class of a running VM

Changing `storageQoSClassName` follows the existing live update flow used for CPU and memory. With the
`LiveUpdate` rollout strategy, a change from one class to another is applied in place: virt-launcher updates
the running VM's throttle group through libvirt. Assigning a first class to a running VM, or removing its
class, requires a restart, as does any class change without the `LiveUpdate` strategy. In those cases the VM
gets the `RestartRequired` condition.

### Feature gate

All of this is behind a new alpha feature gate, `VMStorageQoS`.

## API Examples

A class:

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
```

A VM selecting it:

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
      volumes:
      - name: rootdisk
        dataVolume: {name: db-root}
      - name: data
        persistentVolumeClaim: {claimName: db-data}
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
    - name: cloudinitdisk
      covered: false
      reason: GeneratedConfigDisk
```

## Alternatives

1. **VolumeAttributesClass / CSI.** The right tool for per-volume limits, and complementary to this VEP.
   It cannot express a budget shared by several volumes, and it depends on driver support.
2. **cgroup `io.max` on the virt-launcher pod.** Limits are per block device, do not cover network
   filesystems, have no Kubernetes API, and need a node agent to follow hotplugged devices.
3. **Raw `<iotune>` in the VM API.** Proposed before
   ([#5573](https://github.com/kubevirt/kubevirt/issues/5573),
   [#7605](https://github.com/kubevirt/kubevirt/issues/7605),
   [#13100](https://github.com/kubevirt/kubevirt/issues/13100)) and declined in favor of sidecars. That
   approach hands libvirt settings to VM owners, which does not work for multi-tenant limits. This VEP
   keeps limits admin-defined and exposes only a class name.
4. **Classic per-disk `<iotune>` with a shared group name.** An older libvirt mechanism for shared budgets.
   It is silently ignored where it cannot apply rather than failing, and libvirt applies it to hotplugged
   disks only after the disk is attached. Throttle groups avoid both problems.
5. **Several budgets per VM** (for example one per set of disks). This adds API surface without a clear use
   case, and without care it lets a VM exceed its tier. Left as a possible extension.
6. **Deletion protection for classes**, as Kubernetes does for VolumeAttributesClass with a finalizer that
   blocks deleting a class while it is referenced. This keeps per-start resolution but adds a protection
   controller, classes stuck in `Terminating`, and finalizer cleanup on uninstall. Capturing the class on
   the VM (the beta candidate) would make it unnecessary: deleting a class retires it for new VMs without affecting existing
   ones.

## Does it belong to core KubeVirt?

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
limit on the VM, and only the hypervisor layer can enforce it.

## Scalability

Each VM gets one throttle group, defined in its own virt-launcher. Enforcement happens locally in QEMU and
adds no API traffic per disk I/O. There is no new controller and no per-node or cluster-wide state. API
work is limited to admission checks when a VM's class is set or changed, resolving the class when a VM
starts, and reporting it in VMI status.

## Update/Rollback Compatibility

- The feature is opt-in per VM and gated. VMs without a class are unaffected.
- Throttle groups require libvirt 11.2 or later in virt-launcher.
- VMs started before an upgrade keep their old launcher, which has no QoS support. A class added to such a
  VM takes effect after a restart; this is reported through `RestartRequired`.
- On rollback, the field is ignored by older versions and running VMs keep their current limits until
  restarted.

## Functional Testing Approach

- A VM with two disks under one class: combined I/O stays within the budget, and either disk can use the
  whole budget when the other is idle.
- A disk hotplugged into a running VM is covered.
- Limits are still enforced after live migration.
- Changing the class of a running VM takes effect without a restart.
- A VM with a LUN disk and a class is rejected, as is a hotplugged LUN.
- A user without `use` on a class cannot select it.

## Implementation History

## Graduation Requirements

### Alpha

- [ ] Feature gate guards all code changes.
- [ ] QoS class API and the VM `storageQoSClassName` field.
- [ ] RBAC `use` check and LUN rejection at admission.
- [ ] Enforcement at boot, for hotplugged disks, and across live migration.
- [ ] Changing a running VM from one class to another with the `LiveUpdate` rollout strategy.
- [ ] Resolved limits and covered disks reported in VMI status.
- [ ] A VM whose class no longer exists does not start, and reports why.

### Beta

- [ ] Metrics: the enforced limits per VMI, plus guidance on measuring how close a VM is to its budget.
- [ ] Default classes (cluster or namespace), with opting out gated by RBAC, so admins can require limits
      rather than offer them.
- [ ] Selecting a class through instancetypes or preferences.
- [ ] Decide, based on alpha feedback, whether to capture the class on the VM so restarts do not depend on
      the class still existing.
- [ ] Feedback from alpha users on class fields, including burst settings.

#### On-By-Default Readiness

### GA

## Open Questions

- How the class is captured on the VM in beta: its values copied into VM status, or a ControllerRevision
  referenced from VM status as instancetypes do.
- Whether libvirt can attach throttle filters to a disk that is already attached. If it can, assigning a
  first class to a running VM could also be applied live.
- Exactly which volume types count against the budget (for example containerDisks and ephemeral volumes).
- For default classes (beta): whether the default is written to the VM at admission (visible, but shows
  as drift for GitOps) or resolved only when the VMI starts. This should follow what instancetypes do.
