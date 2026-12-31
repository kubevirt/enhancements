# VEP #568: VSOCK live enablement on running VMs

## VEP Status Metadata

### Target releases

This VEP introduces `VSOCKHotplug`, an Alpha feature gate disabled by default.
It requires the existing `VSOCK` feature of
[VEP #222](../222-vsock-netns-vep/vep.md), but graduates independently.

- This VEP targets alpha for version: v1.11.0
- This VEP targets beta for version: TBD
- This VEP targets GA for version: TBD

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone /
release*.

- [ ] (R) Enhancement issue created, which links to VEP dir
  in [kubevirt/enhancements](https://github.com/kubevirt/enhancements):
  [#568](https://github.com/kubevirt/enhancements/issues/568)
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

Today KubeVirt attaches VSOCK only when it creates a `VirtualMachineInstance`.
This VEP lets a VM owner enable it on a running `VirtualMachine` without
rebooting the guest VM.

## Motivation

VM owners need to expose and access guest services such as `sshd` or a GPU
metrics exporter over VSOCK without stopping the workload. VMs created or
imported on an older release may lack the device. Pre-attaching it to new VMs
does not help those already running. Staging it for the next start scales
poorly: owners must coordinate a restart for each affected VM.

## Goals

- Enable VSOCK on eligible running VMs without rebooting the guest VM.
- Report why live enablement is blocked. On unsupported architectures or with
  `kubevirt.io/placePCIDevicesOnRootComplex: "true"`, report `RestartRequired`
  on the VM and leave the change for its next boot.

## Non Goals

- New API fields: `autoattachVSOCK` already expresses the request.
- Live removal of VSOCK or CID changes: PCIe eject depends on the guest, so
  removal cannot be guaranteed, and the Pod keeps the host device until another
  migration. A restart removes it reliably. Live unplug can follow later.
- Live enablement on VMs that cannot be migrated or lack PCIe hotplug: a running
  Pod cannot gain the host device, and the guest needs a hotpluggable PCIe slot.
- Standalone VMIs have no owning `VirtualMachine` on which to request VSOCK.
- Guest service configuration is the guest owner's responsibility.

## Definition of Users

- **VM owners**: Users who create and edit `VirtualMachine` objects

## User Stories

- As a **VM owner**, I want to enable VSOCK on a running, live-updatable VM by
  changing `autoattachVSOCK`, without rebooting the guest VM. If the change must
  wait for the next boot, I want the VM to report `RestartRequired`.

## Repos

- [kubevirt/kubevirt](https://github.com/kubevirt/kubevirt)

## Design

1. The owner sets `spec.template.spec.domain.devices.autoattachVSOCK: true` on
   the `VirtualMachine` that owns the running `VirtualMachineInstance` (VMI).
2. If the request is [eligible](#eligibility), KubeVirt *applies* it by
   setting `spec.domain.devices.autoattachVSOCK: true` on the running VMI.
   Otherwise, the VM reports `RestartRequired` and the VMI stays unchanged.
3. The launcher Pod was created with VSOCK off, so it lacks
   `devices.kubevirt.io/vhost-vsock` and cannot gain it in place. The VMI
   reports `MigrationRequired`; live migration recreates the Pod with the
   device.
4. KubeVirt sets `status.VSOCKCID` only after the migration, because setting
   it attaches the device and the source Pod cannot provide one.

Withdrawing the request before the VMI patch clears any VSOCK restart
requirement. The patch survives later changes to the feature gates, rollout
strategy or workload update methods. If the owner then requests removal, the
VM reports `RestartRequired` with reason `VSOCKRemovalRequiresRestart`.

VMIs that booted with VSOCK keep their device and CID. `status.VSOCKCID` is
stable across migrations. Live attachment uses the existing allocator and does
not depend on [#552](https://github.com/kubevirt/enhancements/pull/552), which
addresses migrations between VSOCK namespace modes and legacy CID `3`.

### Eligibility

For a new request, the VMI must be running with no other change requiring
a restart. If any check below fails, the VM reports `RestartRequired=True`
with the reason for the first failed check:

| Requirement | Reason |
| --- | --- |
| `VSOCK` gate enabled | `VSOCKGateDisabled` |
| `VSOCKHotplug` gate enabled | `VSOCKHotplugGateDisabled` |
| `LiveUpdate` rollout strategy | `VSOCKRolloutStrategyIneligible` |
| `LiveMigrate` workload update method | `VSOCKLiveMigrateMissing` |
| VMI reports `LiveMigratable=True` | `VSOCKNotMigratable` |
| PCIe hotplug supported | `VSOCKPCIeHotplugUnsupported` |

PCIe hotplug requires `q35` on x86_64 or `virt` on aarch64, without the
`kubevirt.io/placePCIDevicesOnRootComplex: "true"` annotation. Unsupported
architectures (including s390x and ppc64le) and the annotation both yield
`VSOCKPCIeHotplugUnsupported`.

During a KubeVirt rollout or an unfinished migration of the VMI, KubeVirt
defers eligible requests. Boot-time VSOCK requires only the `VSOCK` gate.

### Failure handling

- **Attachment errors:** KubeVirt emits a warning event, sets the VMI's
  `Synchronized` condition to `False` with reason `VSOCKHotplugFailed`, and
  retries.
- **Migration unavailable after the patch:** `MigrationRequired` still reports
  the missing host device. If the VMI becomes non-migratable or `LiveMigrate`
  is removed from `spec.workloadUpdateStrategy.workloadUpdateMethods`, the
  workload updater starts no new migration; it can still evict the VMI when
  `Evict` is configured, otherwise the request stays pending.

### Risks and mitigations

- **Access:** Editing a VM can enable VSOCK. Connecting through the API requires
  separate permission on `virtualmachineinstances/vsock`.
- **Pod isolation:** At boot or after live enablement, `global` mode lets any
  Pod on the same node reach guest VSOCK services without API permission.
  Migration creates a launcher Pod with the target node's `child_ns_mode`.
  `local` isolates only new Pods ([VEP #222](../222-vsock-netns-vep/vep.md)).
- **Disruption:** A VM edit can trigger a migration only when the cluster's
  [live-update policies](#eligibility) allow it.

## API Examples

To request VSOCK on a running VM:

```bash
kubectl patch vm my-vm --type merge \
  -p '{"spec":{"template":{"spec":{"domain":{"devices":{"autoattachVSOCK":true}}}}}}'
```

For an applied request waiting for migration, the **VMI** reports:

```yaml
status:
  conditions:
    - type: MigrationRequired
      status: "True"
      reason: AutoMigrationDueToLiveUpdate
```

The VMI controller clears `MigrationRequired` only after handoff to a Pod
with the device, provided no other update needs migration. If migration
fails before handoff, the condition stays set so KubeVirt can retry.

The VMI has no dedicated VSOCK readiness condition. Neither `status.VSOCKCID`
nor `Synchronized=True` confirms guest attachment.

To verify readiness, connect to a listening guest service through the VSOCK
API. It returns HTTP 409 until the CID is set and KubeVirt observes the device
in the running domain. A response from the service confirms VSOCK is usable.

## Alternatives

### Hotplug a NIC on an isolated network

An isolated network works if the VM and collector can both join it. The owner
hotplugs a NIC backed by a `NetworkAttachmentDefinition` and configures it in
the guest, for example via the console. VSOCK lets the collector reach a guest
VSOCK listener through the KubeVirt API while all guest NICs stay disconnected.

### Reuse only the `VSOCK` gate

Rejected: the existing gate is Beta and enabled by default. A separate gate
allows live enablement to start as opt-in Alpha without changing boot-time
VSOCK, and to graduate independently.

### In-place VSOCK attachment

Kubernetes [resizes only CPU and memory in place][resize]. Provisioning
`/dev/vhost-vsock` in a running launcher would need a separate mechanism;
migration lets the target Pod request the device at creation.

[resize]: https://kubernetes.io/docs/tasks/configure-pod-container/resize-container-resources/#limitations

## Does it belong to core KubeVirt?

Yes. Live enablement applies an existing core API field through
`virt-controller`, `virt-handler` and `virt-launcher`, using the core
live-update and migration machinery.

## Scalability

The VM controller patches the VMI once per applied request and records an
event. The workload updater normally creates one migration for first-time
enablement; failed migrations can be retried. `parallelMigrationsPerCluster`
limits concurrent migrations.

KubeVirt emits `VSOCKLiveUpdateDeferred` on the VM only when it first defers
a request. It suppresses repeats until the deferral ends.

There is no new API list or watch. Migration completion or deletion requeues
the owning VM. Changes to VSOCK gates, live-update policy or rollout readiness
scan the VM cache and requeue VMs requesting VSOCK.

## Update/Rollback Compatibility

Existing VSOCK devices are unaffected. During a rolling upgrade, eligible
requests wait for the rollout to finish. A VMI on an older launcher can then
pick up the device by migrating to a current launcher.

- With only `VSOCKHotplug` disabled, the VM reports `RestartRequired` with
  reason `VSOCKHotplugGateDisabled` for a new request. The edit applies at
  boot. Turning off the gate does not undo an applied VMI patch.
- Disabling `VSOCK` stops nodes from offering the host device. A request that
  still needs a Pod with the device can remain pending.
- Enabling `VSOCKHotplug` can apply earlier requests without another VM edit.
  An upgrade to Beta can therefore start migrations unless the gate is
  explicitly disabled.

## Functional Testing Approach

- **Live enablement (e2e):** After automatic migration, verify the boot ID is
  unchanged, the guest sees the device and its CID, and VSOCK connections work
  with and without TLS. Verify the CID survives a later migration.
- **Policy (e2e):** Check boot-time VSOCK with `VSOCKHotplug` off, activation
  without another edit when enabled, and `RestartRequired` for ineligible
  requests. While migration is pending, changing policy or withdrawing the
  request must leave the VMI patch intact.
- **Unit:** Cover gate defaults, VMI admission, eligibility reasons, CID timing,
  migration retries, eviction, pending connections and attachment failures.
  Verify that repeated reconciliations emit only one event per deferral.
- **Upgrade (planned e2e):** Request VSOCK on a VM with an older launcher;
  verify connectivity after migration without a guest reboot.

## Implementation History

- 2026-12-01: Implementation proposed in
  [kubevirt/kubevirt#20138](https://github.com/kubevirt/kubevirt/pull/20138)

## Graduation Requirements

### Alpha

Live enablement targets v1.11.0 under the new `VSOCKHotplug` gate.

- [ ] `VSOCKHotplug` gate implemented as Alpha, disabled by default
- [ ] Both gates required for new requests without changing boot-time VSOCK
- [ ] Eligibility checks, including PCIe hotplug support, implemented
- [ ] Migration provisioning and CID assignment after target handoff implemented
- [ ] Attachment is idempotent and failures are reported
- [ ] The VSOCK API rejects connections while attachment is pending and passes
  an echo test against a guest listener after attachment
- [ ] Policy, failure and compatibility coverage described above passes
- [ ] User guide and release notes cover migration and `Evict` behavior

### Beta

- [ ] VSOCK hotplug tests pass without flakes for at least one Alpha release
- [ ] No open bugs against live enablement
- [ ] Functional, security and monitoring gaps found during Alpha are closed

#### On-By-Default Readiness

`VSOCKHotplug` becomes enabled by default at Beta. Before that:

- e2e tests verify that disabling the gate preserves boot-time VSOCK and
  applied requests while blocking new live enablement.
- The user guide explains how an upgrade can apply earlier requests and how to
  prevent those migrations.
- VM and VMI conditions and events show deferred, pending and failed requests.

### GA

- [ ] VSOCK hotplug tests pass without flakes for at least one Beta release
- [ ] No open bugs against live enablement or existing VSOCK behavior
- [ ] `VSOCKHotplug` gate no longer controls live enablement after graduation
