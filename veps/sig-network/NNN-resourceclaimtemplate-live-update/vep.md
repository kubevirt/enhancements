---
title: Live Update ResourceClaimTemplate Reference
vep-number: NNN            # placeholder — set to the tracking issue number once created
creation-date: "2026-12-24"
status: provisional

authors:
  - "@nirdothan"

owning-sig: sig-network
participating-sigs:
  - sig-compute

reviewers:
  - "TBD"
approvers:
  - "TBD"

feature-gate: LiveUpdateResourceClaimTemplate
stage: alpha
latest-milestone: "v1.11"
milestone:
  alpha: "v1.11"

replaces: []
superseded-by: []
---

# VEP #NNN: Live Update ResourceClaimTemplate Reference

## Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [ ] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

VMs consuming DRA-allocated devices (e.g. DRA-backed network devices, VEP #183) reference a
`ResourceClaimTemplate` as part of their specification (`spec.template.spec.resourceClaims[].resourceClaimTemplateName`).
The template determines the allocation: device class, requests and constraints. Currently, if a user wishes to
change the template a VM is using, they modify the VM specification and must restart the VM.
This proposal introduces the ability to update the ResourceClaimTemplate reference of a running VM through live
migration. The new template only takes effect on the destination pod, so the workload keeps running on the old
allocation until the migration completes, without any reboot.

## Motivation

The ResourceClaimTemplate fully determines the allocation parameters of a claim — the device class, driver
configuration and selectors. Users may need to point a running VM at a different device class or driver
configuration; for example, to move a DRA-backed network interface to a different device pool or dataplane
configuration, without touching any other part of the VM specification.

Currently the only way to apply such a change is a VM restart, which impacts the workload.
This proposal would support it without a reboot and without a change in the guest device configuration.

## Goals

- Change the `resourceClaimTemplateName` of existing resource claim entries on a running VM, and by extension
  the pod's resource claims and DRA allocation, without a restart.

## Non Goals

- Adding, removing or renaming resource claim entries (still requires a restart)
- Changing the `resourceClaimName` of an entry, or switching an entry between `resourceClaimName` and
  `resourceClaimTemplateName` (still requires a restart)
- Live updating claims that reference a ResourceClaim directly (`resourceClaimName`): a direct ResourceClaim is
  bound to a node after allocation, while migration requires a separate allocation on the destination node
  (as stated in VEP #183)
- Changing the ResourceClaimTemplate reference on non-migratable VMs
- Hot-plug / hot-unplug of DRA devices
- In-place re-allocation of a running pod's devices (without migration)

## Definition of Users

- VM owners

## User Stories

- As a VM owner, I should be able to move my VM's DRA-backed network interface to a different device class,
  without having to reboot my VM.
- As a VM owner, I want to update the allocation parameters of the devices my VM consumes, without changing
  its guest-visible configuration.

## Repos

kubevirt/kubevirt

## Design

The VEP proposes to allow changing the `resourceClaimTemplateName` and trigger a migration as a result, rather
than requiring a restart of the VM. A new feature gate `LiveUpdateResourceClaimTemplate` will be introduced
to enable this feature. The flow follows the live update approach introduced by VEP #140 (NAD reference live
update), extended from network attachments to DRA resource claims.

### Adjusting when the RestartRequired condition is added
Currently, during the sync cycle, the VM controller in virt-controller checks if a `RestartRequired` condition
should be added, and any change to the `resourceClaims` array triggers it. This is updated so that a change
limited to the `resourceClaimTemplateName` of an existing entry does not require the `RestartRequired`
condition, as long as the VMI is migratable — on non-migratable VMIs a restart is still required, since a
migration is the only way to deliver the change. All other changes — added or removed entries, renamed
entries, a changed `resourceClaimName` — still require a restart, as they alter the claim structure the
running pod was created with rather than only its allocation source.

### Copying resource claims from VM to VMI
During the same sync cycle, when the `resourceClaimTemplateName` of an entry in the VM spec differs from the
VMI's, the VM controller patches the VMI's `spec.resourceClaims` with the VM's entries. As with the NAD
reference, the VMI spec is the source the target pod is rendered from.

### Adding the correct migration conditions
During the updateStatus cycle, the VMI controller in virt-controller evaluates the automatic migration
request. The network evaluator introduced by VEP #140 is complemented by a DRA evaluator that compares the
resource claims referenced by template name on the VMI spec against the pod spec: when the pod's claim
template differs from the VMI's — i.e. the running pod still uses the old template — the
`MigrationRequired` condition is set to True and an immediate migration is requested. Claims referencing a
`resourceClaimName` directly are ignored by the evaluator (see Non Goals).
Unlike network interface updates, there is no pending-migration state: DRA offers no in-place update path for
a running pod (analogous to the one the Dynamic Networks Controller provides for networks), so the evaluator
only produces immediate-migration or no-migration results.
In case the VMI is live-migratable, as before, the WorkloadUpdateController will initiate a migration
(requiring `LiveMigrate` in the workload update methods).

### Allocation on the target pod
Since the updated resource claims are now present on the VMI spec, the target pod is created with a
`resourceClaimTemplateName` reference to the new template. For a pod referencing a ResourceClaimTemplate,
Kubernetes creates a per-pod ResourceClaim from the template, and devices are allocated for it as part of
scheduling on the destination node. The source pod keeps its existing ResourceClaim (created from the old
template) until the migration completes and the pod is deleted, at which point the claim is released with it.
Once the pod's claims match the VMI's, the `MigrationRequired` condition is removed.

## API Examples

The user updates the `resourceClaimTemplateName` in the VirtualMachine spec.

### network-claim-template
```yaml
apiVersion: resource.k8s.io/v1
kind: ResourceClaimTemplate
metadata:
  name: network-claim-template
spec:
  spec:
    devices:
      requests:
      - name: netdev
        exactly:
          deviceClassName: my-device-class
```
### network-claim-template-premium
```yaml
apiVersion: resource.k8s.io/v1
kind: ResourceClaimTemplate
metadata:
  name: network-claim-template-premium
spec:
  spec:
    devices:
      requests:
      - name: netdev
        exactly:
          deviceClassName: my-premium-device-class
```
### Original VM
```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachine
metadata:
  name: test-vm
spec:
  template:
    spec:
      domain:
        devices:
          interfaces:
          - name: dra-net
            binding:
              name: my-binding-plugin
      networks:
      - name: dra-net
        resourceClaim:
          claimName: network-claim
          requestName: netdev
      resourceClaims:
      - name: network-claim
        resourceClaimTemplateName: network-claim-template
```
### Updated VM
```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachine
metadata:
  name: test-vm
spec:
  template:
    spec:
      domain:
        devices:
          interfaces:
          - name: dra-net
            binding:
              name: my-binding-plugin
      networks:
      - name: dra-net
        resourceClaim:
          claimName: network-claim
          requestName: netdev
      resourceClaims:
      - name: network-claim
        resourceClaimTemplateName: network-claim-template-premium
```

## Alternatives

- **Restart (status quo)**: changing the template requires a VM restart, impacting the workload's
  availability. Rejected for the same reasons as VEP #140.
- **In-place re-allocation**: mutate the resource claim reference of the running pod and have DRA
  re-allocate its devices. Not supported: a pod's resource claims are established when the pod is created,
  and DRA has no API to re-allocate a running pod's claims. Live migration is the only mechanism to move a
  workload to a new allocation.

## Does it belong to core KubeVirt?

Yes. The change extends core VM lifecycle flows owned by `kubevirt/kubevirt`: the `RestartRequired`
evaluation, the VM-to-VMI spec propagation and the automated migration (`MigrationRequired`) evaluation in
virt-controller, and the pod rendering of resource claims (established by VEP #10). An external controller
cannot participate in these flows — the VMI spec patching and the automated migration request are core
controller internals.

## Scalability

This enhancement relies on the existing KubeVirt capabilities and does not introduce new API interactions:
the VM controller already compares the last-seen VM spec during its sync cycle, and the VMI controller
already evaluates the pod against the VMI spec. The added evaluation is linear in the number of resource
claims per VM. Mass updates (e.g. rolling a fleet of VMs to a new device class) translate into automated
migrations, which are bounded by the existing workload update strategy batch eviction settings.

## Update/Rollback Compatibility

This enhancement relies on the existing KubeVirt capabilities and does not introduce new update/rollback
constraints:
- No new API fields: the resource claim entries and their fields already exist; only controller behavior
  changes, guarded by the feature gate.
- During a rolling upgrade, virt-controller instances that predate the change keep the existing behavior
  (any resource claim change requires a restart); the fields and conditions involved are already part of the
  API and remain understandable by older versions.
- Disabling the feature gate on a cluster where a VMI was already patched but not yet migrated: the source
  pod keeps running with its existing allocation, and the `RestartRequired` evaluation reverts to requiring a
  restart for any further claim change.

## Functional Testing Approach

- Unit tests: all claim-change categories in the `RestartRequired` evaluation (template swap is
  live-updatable; added, removed and renamed entries and `resourceClaimName` changes are not), the VM-to-VMI
  propagation patch, and the migration evaluator (template differs, matches, claim missing from the pod,
  `resourceClaimName`-backed claims).
- E2E: update the `resourceClaimTemplateName` on a VM with a DRA-backed network interface (binding plugin)
  and verify the `MigrationRequired` condition is added, the automated migration completes and the condition
  is removed, and the VM retains network connectivity.

## Implementation History

- 2026-12-24: Initial proposal, based on the POC in
  [kubevirt/kubevirt#20395](https://github.com/kubevirt/kubevirt/pull/20395).

## Graduation Requirements

### Alpha
- [ ] Feature gate guards all code changes
- [ ] Implementation of the `RestartRequired` adjustment, the VM-to-VMI propagation and the DRA migration
  evaluator
- [ ] E2E test for the DRA network binding plugin scenario

### Beta

#### On-By-Default Readiness
- [ ] The change is additive and guarded by the feature gate; with the gate disabled, any resource claim
  change keeps requiring a restart
- [ ] Disabling the feature gate reverts to restart-based behavior for in-flight updates
- [ ] Upstream documentation

### GA
- [ ] Positive feedback from the community
- [ ] Retire the feature gate
