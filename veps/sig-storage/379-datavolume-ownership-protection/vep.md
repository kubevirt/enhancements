# VEP #379: DataVolume Ownership Protection Against Name Collisions

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.11.0
- This VEP targets beta for version:
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [ ] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

This VEP proposes strict isolation of DataVolume (DV) ownership between standalone DataVolume and template-based DataVolume.
Currently KubeVirt has no prevention against conflict of these two usages on a single DataVolume,
which could result in data loss and/or VM corruption.  The VEP address this issue.

## Motivation

Consider that you create a standalone DV and then create a VM with template-based DV for the same name, the standalone DV is overwritten by the template-based one.
Moreover when you delete the VM, the standalone DV is removed by cascading deletion.
So if the standalone DV has some business related data, it's critical data loss.

Consider another case where two VMs both have template-based DV for the same name, the DV will be overwritten when the second VM initializes the DV.
So the first VM sees data lost, leading to some random results including VM destruction (for example if the shared DV is used as system drive).

The two types of usages of DVs are very different from the lifecycle's viewpoint and not designed to be used in any combined manner.
Although this issue seems to happen only due to operational errors or within sandbox environments, it can be seen as critical by enterprise users running mission-critical workloads, and potentially raising concerns about KubeVirt's quality.

## Goals

Free us from the risk of data loss and any random results caused by the issue, by preventing DataVolume Overwrite and Deletion caused by the issue.

## Non Goals

- Supporting workflows that create DataVolumes outside of KubeVirt and rely on the VM controller adopting them via `dataVolumeTemplates`, such as:
  - restoring DataVolumes and VMs with backup tools like Velero/OADP,
  - pre-creating DataVolumes with GitOps tools before the VM that references them in `dataVolumeTemplates`.

  These DataVolumes are created without a controller reference to the VM, so they cannot be distinguished from a conflicting standalone DataVolume.
  With the feature gate enabled, such VMs fail to start with the DataVolume name collision status.
  Users of these workflows need to keep the feature gate disabled.
  Supporting them is out of scope of this VEP and may be revisited before Beta.

## Definition of Users

- **VM administrator**: Create/Delete VMs and DataVolumes
- **VM user**: Use and store their data in DataVolume

## User Stories

- As a VM administrator, I want to manage VMs and DataVolumes safely without accidentally overwriting/deleting existing DataVolumes, even when I reuse YAML files for VM creation and fail to change DataVolume name in the old YAML files.
- As a VM user, I want to use DataVolumes reliably, without losing data by misoperation of VM administrator.

## Repos

- https://github.com/kubevirt/kubevirt

## Design

### API change

No API change

### Behavior change

There are two points to consider about current implementation.

1. The usages of DataVolumes (standalone and template-based) are meant to be distinguished by their controller reference (`ownerReferences` entry with `controller: true`), which is absent for a standalone DataVolume and points to the managing VM for a template-based DataVolume.
   However, the controller reference is not always set by the component that creates the DataVolume:
   - The VM controller (`CreateDataVolumeManifest()`) sets the VM controller reference, together with the `kubevirt.io/created-by` label, at creation time.
   - The snapshot/restore path (`vmRestoreTarget.createDataVolume()`, also used by VM clone) creates DataVolumes without any controller reference.
     When restoring to a new VM, the DataVolumes are created before the VM exists, so there is no VM UID to point at yet.
     These DataVolumes rely on being adopted later by the VM controller.

   The adoption is done by `ClaimMatchedDataVolumes()` in the VM reconciliation loop, which adopts any orphan DataVolume whose name matches one of the VM's `dataVolumeTemplates`.
   It cannot tell whether a given orphan DataVolume is a standalone one or one created for the VM, so a standalone DataVolume with a conflicting name is wrongly adopted by the claiming VM, which is the root cause of the issue.

2. Reconciliation loop of VM controller also lacks the check to detect the name collisions of DataVolume, so no one prevents the VM from starting and initializing.

In this VEP, when the `DataVolumeOwnershipProtection` feature gate is enabled, we make every component that creates a DataVolume for a VM set the VM controller reference itself, so that the VM controller no longer needs to adopt orphan DataVolumes:

- **VM controller** (for point 1): `ClaimMatchedDataVolumes()` never adopts an orphan DataVolume.
  A DataVolume whose controller reference already points to the VM (matched by UID, not by name) is kept as is, including DataVolumes adopted before the feature gate was enabled.
- **Snapshot/restore** (for point 1): after the restore controller creates or updates the target VM (`reconcileSpec()`), it sets the VM controller reference and the `kubevirt.io/created-by` label on the DataVolumes created by that restore, in the same way as it already does for restored PVCs (`updateRestorePVCOwnership()`).
  The DataVolumes created by the restore are identified by the `restore.kubevirt.io/name` annotation and the absence of a controller reference.
  As a result, restored DataVolumes have the same ownership metadata as DataVolumes created by the VM controller.
  VM clone is covered by this change because it is implemented on top of snapshot/restore.
- **VM controller** (for point 2): `handleDataVolumes()` fails with a new status message when a DataVolume referenced by the VM's `dataVolumeTemplates` has no controller reference (standalone DataVolume) or has a controller reference to another object (for example a different VM, including a previous incarnation of a VM with the same name).
  This check is evaluated on every reconciliation, so it is not a terminal failure: once the collision is resolved, the VM proceeds and the failure condition is removed.

The additional logic for 2 can work reliably by adding logic for 1 together.

This updated ownership semantics enables reliable, owner-based validation, effectively identifying conflicts with both standalone DataVolumes and template-based DataVolumes owned by other VMs.
Since cascading deletion during VM termination relies on `ownerReferences`, this fix also eliminates the critical issue where pre-existing DataVolumes can be accidentally destroyed alongside the VM.

It is important to note that this behavior fix is following the same pattern kubernetes uses for Pods that use inline (or ephemeral) PVCs. If there's a name collision the Pod will refuse to start.
See the KEP that introduced this https://github.com/kubernetes/enhancements/blob/master/keps/sig-storage/1698-generic-ephemeral-volumes/README.md#troubleshooting.

## API Examples

N/A

## Alternatives

### Adopting orphan DataVolumes based on the `kubevirt.io/created-by` label

Instead of setting the controller reference in the snapshot/restore path, the restore controller could set only the `kubevirt.io/created-by` label (the VM UID) on restored DataVolumes, and the VM controller could keep adopting orphan DataVolumes whose label matches the VM UID.

This alternative was not chosen because:
- Anyone who can create a DataVolume can set the label on a standalone DataVolume, which would then be adopted automatically and deleted together with the VM, the very issue this VEP is trying to prevent.
  Setting a controller reference, on the other hand, is an explicit, standard Kubernetes declaration of ownership.
- It keeps adoption of orphan DataVolumes, the root cause of the issue, as part of the normal flow, while the chosen design removes it entirely.
- It requires two API writes per restored DataVolume (the label by the restore controller and the controller reference by the VM controller) instead of one.

## Scalability

Scalability impact is minimal because the change just slightly reduces unnecessary API Update/Patch requests.

## Update/Rollback Compatibility

If race with upgrade, the risk of data loss still remains, but that's not worse than staying in the old version.
If race with rollback, a DataVolume created in the new version can be affected by the issue when running in the old version, but no additional issue due to the rollback.
There is no significant issue with coexistance of new versioned nodes and old versioned nodes, because the whole workflow of creating/deleting VMs is independent across nodes.

Enabling the feature gate on a running cluster does not affect existing VMs, because DataVolumes already owned by a VM (including the ones adopted under the previous behavior) are kept.
Disabling the feature gate restores the previous behavior.

Known limitation for Alpha: a restore (or VM clone) that is in flight when the feature gate is enabled or KubeVirt is upgraded can leave restored DataVolumes without a controller reference.
This happens when the target VM has already been updated by the restore before the restore controller starts setting the controller reference, and also when setting the controller reference fails after the target VM has been updated, because the restore is not reconciled again once the target VM has been updated.
In that case the VM reports the DataVolume name collision status instead of starting.
Since the collision is re-evaluated on every reconciliation, the VM recovers once the DataVolume gets the controller reference, either by temporarily disabling the feature gate (the VM controller then adopts the DataVolume as before) or by setting the controller reference manually.

## Functional Testing Approach

E2E tests covering the following scenarios, with the feature gate enabled, to ensure the feature gate functions as expected:

- Verify that a pre-existing, standalone DataVolume is not adopted by a newly created VirtualMachine
  even if its name matches a template in the VM's dataVolumeTemplates, and that the VM does not start.
  When the VM is subsequently deleted, ensure the standalone DataVolume is NOT removed by the Kubernetes Garbage Collector.
- Verify that a DataVolume already owned by an existing VirtualMachine does not have its ownership modified
  when another VirtualMachine attempts to use the same name in its dataVolumeTemplates.
  When the second VM is deleted, ensure the original DataVolume remains intact and attached to its rightful owner.
- Verify that a VM restored from a snapshot to the same VM starts, and that its restored DataVolumes are owned by the VM.
- Verify that a VM restored from a snapshot to a new VM starts, and that its restored DataVolumes are owned by the new VM.
- Verify that a VM created by VM clone starts, and that its DataVolumes are owned by the cloned VM.
- Verify that a standalone DataVolume conflicting with a DataVolume to be created by a VM clone is not adopted by the cloned VM.

Unit tests additionally cover the cases that are hard to reproduce in E2E tests, such as enabling the feature gate with a DataVolume that is already owned by the VM but lacks the `kubevirt.io/created-by` label, a DataVolume owned by a previous VM with the same name but a different UID, and a DataVolume with multiple owner references.

## Implementation History

06-22-2026: Initial implementation PR for review. PR: https://github.com/kubevirt/kubevirt/pull/18219

## Graduation Requirements

### Alpha
- [ ] DataVolume checking logic for ownership protection.
- [ ] Snapshot/restore (and VM clone) sets the VM controller reference on restored DataVolumes.
- [ ] Unit tests for the changed code
- [ ] e2e tests for the new logic.
- [ ] Feature gate `DataVolumeOwnershipProtection` guards all code changes (disabled by default)

### Beta
- [ ] Set feature gate `DataVolumeOwnershipProtection` enabled by default.

### GA
- [ ] Feature gate removed.
