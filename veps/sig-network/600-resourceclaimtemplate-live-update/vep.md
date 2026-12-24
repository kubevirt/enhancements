---
title: Live Update ResourceClaimTemplate Reference for networks
vep-number: 600
creation-date: "2026-12-24"
status: provisional

authors:
  - "@nirdothan"

owning-sig: sig-network
participating-sigs:
  - sig-compute

reviewers:
  - "EdDev"
approvers:
  - "xpivarc"

feature-gate: LiveUpdateResourceClaimTemplate
stage: alpha
latest-milestone: "v1.11"
milestone:
  alpha: "v1.11"

replaces: []
superseded-by: []
---

# VEP #600: Live Update ResourceClaimTemplate Reference

## Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [x] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

A VM's DRA-backed network interface (VEP #183) is served by an allocation whose parameters are selected by the
`ResourceClaimTemplate` the VM references (`spec.template.spec.resourceClaims[].resourceClaimTemplateName`),
together with the `DeviceClass` it references.

Users need to change the network configuration backing a running VM's interface — for example, move it to a
different VLAN — without restarting the VM and without any change to its guest-visible configuration. Such a
change can require a *different device on a different node*: the bridge serving the VM on its current node may
not be configured to tag the target VLAN.

The template reference of a running VM cannot be changed today: a pod's resource claims are established when
the pod is created, so any change requires a VM restart. This proposal makes the change live-updatable through
live migration: the new template only takes effect on the destination pod, so the workload keeps running on the
old allocation until the migration completes, without any reboot.
The functionality is currently limited to networks with a `resourceClaim` source, in order to minimize risk
for other DRA resources that are not used for networking.

## Motivation

The `ResourceClaimTemplate`, together with the `DeviceClass` it references, selects the allocation parameters
of a claim — the device class, driver configuration and selectors. It is not necessarily the sole source of a
driver's configuration: a driver implementation may also consume configuration from other sources (e.g.
configuration read from a CRD it watches). This proposal only concerns the parameters selected through the
template.

Users may need to point a running VM at a different device class or driver
configuration; for example, to move a DRA-backed network interface to a different backend bridge that is configured with
different VLANs, without touching any other part of the VM specification.

A driver cannot simply reconfigure the existing device in place: a pod's resource claims are fixed when the
pod is created, and DRA offers no API to change the allocation of a running pod. Moreover, the desired
configuration may not be satisfiable by any device on the current node — in the VLAN example, the bridge on
the VM's node does not tag the target VLAN — so the change can require allocating a different device on
another node. Live migration is the only mechanism that can deliver such a change without a reboot.

Currently, the only way to apply such a change is a VM restart, which impacts the workload.
This proposal would support it without a reboot and without a change in the guest device configuration.

## Goals

- Enable changing the network configuration backing a running VM's DRA-backed interface (e.g. moving it to a
  different VLAN or backend bridge) without a restart and without changing the guest-visible configuration —
  the DRA counterpart of the NAD reference live update
  ([VEP #140](https://github.com/kubevirt/enhancements/blob/main/veps/sig-network/140-hotpluggable-nad-ref/vep.md)).

## Non Goals

- Adding or removing network devices (claim entries), including hot-plug / hot-unplug of DRA devices
- Live updating networks whose claims reference a ResourceClaim directly (`resourceClaimName`): a direct
  ResourceClaim is bound to a node after allocation, while migration requires a separate allocation on the
  destination node (as stated in VEP #183)
- Changes on non-migratable VMs — migration is the delivery mechanism
- In-place re-allocation of a running pod's devices — DRA offers no such API; the change is delivered only
  through migration
- Guest reconfiguration as a result of the change — the guest keeps the configuration it was started with.
  The domain is not reconstructed after migration: it retains the original domain, so the binding plugin
  code is not triggered again with metadata from the target node

## Definition of Users

- VM owners

## User Stories

- As a VM owner, I want to move my VM's network to a different VLAN (e.g. following a network policy change)
  without rebooting it.
- As a VM owner, I want to change how my VM's network is provisioned on the host (e.g. move it to a different
  backend bridge) without any change inside the guest.

## Repos

kubevirt/kubevirt

## Design

The VEP proposes to allow changing the `resourceClaimTemplateName` and trigger a migration as a result, rather
than requiring a restart of the VM. A new feature gate `LiveUpdateResourceClaimTemplate` will be introduced
to enable this feature. The flow follows the live update approach introduced by VEP #140 (NAD reference live
update), extended from network attachments to DRA resource claims.

### Adjusting when the RestartRequired condition is added
During the sync cycle, `syncRestartRequired` compares the VM template spec with the last-seen template spec
after accounting for fields already recognized as live-updatable. `resourceClaims` are not currently among
those fields, so a change to them remains in the comparison and causes the controller to set
`RestartRequired` with the generic non-live-updatable-field message. The controller does not currently
special-case changes to this array.

With this feature enabled, a change limited to the `resourceClaimTemplateName` of an existing entry referenced
by a network will be treated as live-updatable when the VMI is migratable. On non-migratable VMIs a restart is
still required, since migration is the only way to deliver the change. All other changes — added or removed
entries, renamed entries, a changed `resourceClaimName`, or a template reference change for an entry not
referenced by a network — will continue to require a restart.

### Copying resource claims from VM to VMI
To limit risk to other DRA use cases, this update is restricted to claims referenced by a network with a
`resourceClaim` source. A template may request additional devices besides the network device (e.g. a NIC and a
GPU sharing a PCIe root): the target pod is allocated the whole claim from the new template, as in any live
migration of a DRA VM (VEP #183) — only the template differs.
The VM controller matches each network's `resourceClaim.claimName` to `spec.resourceClaims[].name` and copies the
changed `resourceClaimTemplateName` to the VMI. The copy happens only when the change qualifies as
live-updatable (network-referenced entry, migratable VMI); otherwise the VMI keeps the current reference and
the change continues to require a restart, so a later migration cannot deliver an ineligible change.
The VMI spec then drives target pod rendering, as in NAD reference updates.

### Adding the correct migration conditions
During the updateStatus cycle, the VMI controller in virt-controller evaluates the automatic migration
request. The network evaluator introduced by VEP #140 is complemented by a DRA evaluator that compares the
network-referenced resource claims backed by a template on the VMI spec against the pod spec: when the pod's
claim template differs from the VMI's — i.e. the running pod still uses the old template — the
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
The `MigrationRequired` condition is shared with the other migration evaluators (e.g. the NAD-reference
evaluator of VEP #140); it is removed only once the pod's claims match the VMI's and no other evaluator
requires a migration.

> [!WARNING]
> The live update is intended for device-related changes only; it does not support domain updates or guest
> reconfiguration. The new template changes which devices back the workload, while the domain configuration
> and the guest keep their current state. Currently, both the DRA drivers and the domain configuration are
> handled by external components (DRA drivers, network binding plugins); in particular, users should not
> expect the binding plugin code to be triggered again with metadata from the target node as part of the
> update.

## API Examples

The VM moves its DRA-backed network from VLAN 100 to VLAN 200 by changing the template reference. In this
example, the device classes represent network devices attached to the same backend bridge on the respective
VLANs; the network and claim names in the VM stay the same.

### VLAN 100 ResourceClaimTemplate
```yaml
apiVersion: resource.k8s.io/v1
kind: ResourceClaimTemplate
metadata:
  name: network-vlan-100
spec:
  spec:
    devices:
      requests:
      - name: netdev
        exactly:
          deviceClassName: bridge-vlan-100
```
### VLAN 200 ResourceClaimTemplate
```yaml
apiVersion: resource.k8s.io/v1
kind: ResourceClaimTemplate
metadata:
  name: network-vlan-200
spec:
  spec:
    devices:
      requests:
      - name: netdev
        exactly:
          deviceClassName: bridge-vlan-200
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
        resourceClaimTemplateName: network-vlan-100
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
        resourceClaimTemplateName: network-vlan-200
```

## Alternatives

- **Restart (status quo)**: changing the template requires a VM restart, impacting the workload's
  availability. Rejected for the same reasons as VEP #140.
- **In-place re-allocation**: mutate the resource claim reference of the running pod and have DRA
  re-allocate its devices. Not supported: a pod's resource claims are established when the pod is created,
  and DRA has no API to re-allocate a running pod's claims. Live migration is the only mechanism to move a
  workload to a new allocation.
- **Add a new claim entry and re-point the network at it**: instead of changing the
  `resourceClaimTemplateName` of the entry the network references, the user adds a new `resourceClaims`
  entry referencing the new template and updates the network's `resourceClaim.claimName` to point at it;
  the previously referenced entry remains in the spec:
  ```yaml
  networks:
  - name: dra-net
    resourceClaim:
      claimName: network-claim-vlan-200   # was: network-claim
      requestName: netdev
  resourceClaims:
  - name: network-claim
    resourceClaimTemplateName: network-vlan-100
  - name: network-claim-vlan-200
    resourceClaimTemplateName: network-vlan-200
  ```
  The live-updatable change becomes a reference swap on the network — the same shape as the NAD-reference
  update of VEP #140 — and the `resourceClaims` list only ever changes by whole entries. Adding or removing
  an entry that no network references should be a no-op: no device backs the workload from it, so it
  should not require a restart (the current treatment of every `resourceClaims` change as restart-worthy
  needs to be fixed for this to hold). List add/remove is safer than editing an existing entry in place,
  since the entry backing the running interface is never mutated.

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

## Functional Testing Approach

- Unit tests: all claim-change categories in the `RestartRequired` evaluation (a template swap for a
  network-referenced claim is live-updatable; a template swap for an unreferenced claim, added, removed and
  renamed entries, and `resourceClaimName` changes are not), VM-to-VMI propagation only for network-referenced
  claims, and the migration evaluator (network-referenced template differs, matches, claim missing from the
  pod, and `resourceClaimName`-backed claims).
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
