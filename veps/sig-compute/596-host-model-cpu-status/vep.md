# VEP #596: Report host-model CPU in VMI status and drop per-feature host-model node labels

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version:
- This VEP targets beta for version:
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [ ] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

`host-model` is the default CPU mode for VMIs. To support migrating these VMIs,
the node labeller puts these labels on every node:

```
host-model-cpu.node.kubevirt.io/<Model>=true
host-model-required-features.node.kubevirt.io/<feature>=true   # one per feature
```

virt-controller reads them from the VMI's source node only when it creates a
migration target pod, and turns them into the pod's `nodeSelector`.

This VEP moves that information into the VMI status. virt-handler records the
host-model CPU (model, vendor, required features) when the VMI starts, and
virt-controller reads it from there. The two node labels above can then be
removed.

## Motivation

- **Too many node labels.** Each node carries one label per required feature.
  This makes Node objects larger for every watcher and harder to read.
- **Stale data.** The labels describe the node *now*, not the CPU the VMI got
  when it started. If the node's host model changes (libvirt, QEMU, kernel or
  microcode update), migration selectors are built for a CPU the VMI never had.
- **No visibility.** Users cannot see from the VMI which CPU it received.

## Goals

- Show the host-model CPU (model, vendor, required features) in the VMI status.
- Build migration target selectors from the VMI status instead of node labels.
- Remove the `host-model-cpu.*` and `host-model-required-features.*` node labels
  at GA.
- Keep migration target pod `nodeSelector`s exactly as they are today.

## Non Goals

- Removing `cpu-feature.*`, `cpu-model.*`, `cpu-model-migration.*` or
  `cpu-vendor.*` labels. The scheduler still needs them on candidate nodes.
- Changing other CPU modes (named models, `host-passthrough`).
- Reporting the guest's full CPUID feature set.

## Definition of Users

- **VM owners** who want to see which CPU their VM got.
- **Cluster admins** who want smaller Node objects.
- **KubeVirt developers** working on migration and CPU code.

## User Stories

- As a VM owner, I want `kubectl get vmi myvm -o yaml` to show my VM's CPU
  model and features, so I know where it can migrate.
- As a cluster admin, I want fewer KubeVirt labels on my nodes.
- As a cluster admin, after upgrading libvirt on a node, I want running VMs to
  migrate based on the CPU they started with, not the node's new host model.

## Repos

- kubevirt/kubevirt

## Design

### 1. New status field

Add an optional `hostModelCPU` field to `VirtualMachineInstanceStatus`, set only
for VMIs with `spec.domain.cpu.model: host-model`.

### 2. virt-handler sets it

When a `host-model` VMI starts and the field is empty, virt-handler fills it
from the node labeller's existing host-model data, the same data used for the
labels today.

The field is written once. It is never overwritten, and it stays the same after
migration, since the guest CPU does not change.

### 3. virt-controller uses it

When building the migration target pod
(`pkg/virt-controller/watch/migration/migration.go`):

1. If the source pod already has `cpu-feature.*` / `cpu-model-migration.*`
   selectors (the VMI migrated before), reuse them, as today.
2. Otherwise, if `status.hostModelCPU` is set, build the selectors from it.
3. Otherwise (older VMI), read the source node labels, as today.

The vendor check and decentralized migration (`decentralized.go`) are updated
the same way.

### 4. Backfill

Running `host-model` VMIs without the field get it filled in by virt-handler:

- From the current node host model, if the VMI never migrated.
- From the source pod's existing `nodeSelector`, if it did.

### 5. Label removal

At GA, the node labeller stops adding the two labels and removes existing ones.
This happens at least one release after backfill ships.

### Security

VMI status is writable only by KubeVirt components. The new field gets the same
protection as existing status fields.

## API Examples

```go
type VirtualMachineInstanceStatus struct {
    // ...

    // HostModelCPU is the CPU the VMI received in host-model mode.
    // Set once by virt-handler and kept across migrations.
    // +optional
    HostModelCPU *HostModelCPUStatus `json:"hostModelCPU,omitempty"`
}

type HostModelCPUStatus struct {
    // Model is the libvirt CPU model name.
    Model string `json:"model"`
    // Vendor is the CPU vendor.
    // +optional
    Vendor string `json:"vendor,omitempty"`
    // RequiredFeatures are the features libvirt added on top of Model
    // (policy="require"). Sorted.
    // +listType=set
    // +optional
    RequiredFeatures []string `json:"requiredFeatures,omitempty"`
}
```

Example:

```yaml
status:
  hostModelCPU:
    model: Skylake-Client-IBRS
    vendor: Intel
    requiredFeatures: [hypervisor, md-clear, spec-ctrl, ssbd, stibp, tsc_adjust]
```

Resulting target pod `nodeSelector` (same as today):

```yaml
nodeSelector:
  cpu-model-migration.node.kubevirt.io/Skylake-Client-IBRS: "true"
  cpu-feature.node.kubevirt.io/hypervisor: "true"
  # ... one per required feature
  cpu-vendor.node.kubevirt.io/Intel: "true"
```

## Alternatives

1. **ConfigMap written by virt-handler.** Needs new write permissions for a
   privileged component, a shared ConfigMap hits write conflicts and size
   limits, and it still describes the node, not the VMI.
2. **Node annotations instead of labels.** Node objects stay the same size, and
   the stale-data problem remains.

## Does it belong to core KubeVirt?

Yes. It changes the node labeller, VMI status and migration logic, all of which
are core KubeVirt.

## Scalability

- Removes one label per required feature, plus one model label, from every node.
- Adds a small write-once struct to `host-model` VMIs, written as part of an
  existing status update.
- virt-controller no longer needs a Node lookup for these selectors.

## Update/Rollback Compatibility

- **Upgrade:** older VMIs fall back to node labels until backfill fills the
  status. Labels are removed only after backfill has shipped.
- **Mixed versions:** virt-controller is upgraded before virt-handler, so the
  controller already reads status when labels disappear.
- **Decentralized migration:** `SourceState.NodeSelectors` format is unchanged.

## Functional Testing Approach

- **Unit tests:** the field is set once and kept across migration; selectors
  from status match selectors from labels; fallback works when status is
  missing.
- **Functional tests:** start, migrate and migrate back a `host-model` VMI and
  check the status and target `nodeSelector`; backfill restores a removed
  field; migration works with labels removed; decentralized migration works.

## Implementation History

<!--
For example:
01-02-1921: Implemented mechanism for doing great stuff. PR: <LINK>.
-->

## Graduation Requirements

### Alpha

- [ ] Feature gate `HostModelCPUStatus` guards all changes.
- [ ] virt-handler sets `status.hostModelCPU` for new `host-model` VMIs.
- [ ] virt-controller uses status, falling back to node labels.
- [ ] Node labels still published.

### Beta

- [ ] Backfill for running VMIs.
- [ ] Decentralized migration uses status.
- [ ] Node labels still published.

#### On-By-Default Readiness

- [ ] Functional tests pass on all architectures that support host-model.
- [ ] Selectors from status match selectors from labels in CI.

### GA

- [ ] Node labeller stops publishing and removes the two labels, at least one
  release after backfill shipped.
- [ ] Label fallback removed from virt-controller.
- [ ] User guide documents `status.hostModelCPU` and the removed labels.
