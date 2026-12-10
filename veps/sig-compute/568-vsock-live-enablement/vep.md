# VEP #568: VSOCK live enablement on running VMs

## VEP Status Metadata

### Target releases

This VEP introduces `VSOCKHotplug`, an Alpha feature gate disabled by default.
It requires the existing `VSOCK` feature of
[VEP #222](../222-vsock-netns-vep/vep.md), but graduates independently.

- This VEP targets alpha for version: v1.11.0
- This VEP targets beta for version:
- This VEP targets GA for version:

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

VSOCK is attached to a VM only at boot. This VEP lets a VM owner enable VSOCK
on a running VM by setting `spec.template.spec.domain.devices.autoattachVSOCK`
to `true` on the `VirtualMachine`. KubeVirt live-migrates the VM to a Pod with
the VSOCK host device and attaches VSOCK, without rebooting the guest.

## Motivation

Enabling VSOCK on a running VM currently requires a restart. During an
incident, a VM owner may disconnect the VM from the network but still need a
collector to reach a diagnostic service in the guest. VSOCK provides that
path; VNC and the serial console only provide interactive access. A restart
would lose the guest state under investigation.

## Goals

- Enable VSOCK on eligible running VMs without rebooting the guest
- Report why a live enablement cannot complete and when a restart is needed

## Non Goals

- New API fields
- Live removal of VSOCK or changes to its CID
- In-place attachment to VMs that cannot be live updated
- User changes to standalone VMI specs or configuration of guest services

## Definition of Users

- **VM owners**: Users who want to enable VSOCK on running VMs
- **Cluster administrators**: Operators who use existing rollout and workload
  update policies to control whether VSOCK can be enabled live

## User Stories

- As a **VM owner**, I want to enable VSOCK on a running, live-updatable VM by
  changing `autoattachVSOCK`, without rebooting the guest. If this cannot
  complete, I want a clear pending or `RestartRequired` indication.

## Repos

- [kubevirt/kubevirt](https://github.com/kubevirt/kubevirt)

## Design

1. The owner sets `autoattachVSOCK: true` on the `VirtualMachine`.
2. If the request is [eligible](#eligibility), the VM controller *applies* it
   by setting `spec.domain.devices.autoattachVSOCK: true` on the running VMI.
   Otherwise, the VM reports `RestartRequired`.
3. The VMI reports `MigrationRequired` while its Pod lacks the VSOCK host
   device. The workload updater migrates the VMI to a new Pod that requests
   `devices.kubevirt.io/vhost-vsock`.
4. KubeVirt assigns `status.VSOCKCID` and attaches VSOCK to the guest. VSOCK
   connections return HTTP 409 until the device appears in the running domain.

Gates and policies only control whether a request is applied; changing them
later does not revert an applied request. Live enablement never changes an
existing VSOCK device or CID. CID handling, including legacy CID `3`
compatibility, follows
[enhancements#552](https://github.com/kubevirt/enhancements/pull/552) and
[kubevirt#20130](https://github.com/kubevirt/kubevirt/pull/20130).

### Eligibility

A new request is eligible when:

- the `VSOCK` and `VSOCKHotplug` feature gates are enabled;
- the cluster uses the `LiveUpdate` rollout strategy and the `LiveMigrate`
  workload update method;
- the VMI is running and migratable, with no other change requiring a restart;
- the VMI supports PCIe hotplug: `q35` on x86_64 or `virt` on aarch64, without
  the `kubevirt.io/placePCIDevicesOnRootComplex: "true"` annotation. s390x and
  ppc64le guests are not eligible.

The VM controller waits while KubeVirt is updating or the VMI has an
unfinished migration. Boot-time VSOCK still requires only the `VSOCK` gate.

### Failure handling

- **Withdrawal:** Removing the request before it is applied clears the restart
  requirement. Removing an applied request requires a restart.
- **Attachment errors:** KubeVirt emits a warning event, sets the VMI's
  `Synchronized` condition to `False` with reason `VSOCKHotplugFailed`, and
  retries.
- **Migration unavailable:** If the VMI becomes non-migratable or `LiveMigrate`
  is removed, attachment waits. If `Evict` is configured, the workload updater
  can evict the VMI instead.

## API Examples

No API changes are required. To request VSOCK on a running VM:

```bash
kubectl patch vm my-vm --type merge \
  -p '{"spec":{"template":{"spec":{"domain":{"devices":{"autoattachVSOCK":true}}}}}}'
```

If the request is not eligible, the VM reports `RestartRequired` with a reason
such as `VSOCKNotMigratable`. While an applied request waits for migration,
the VMI reports:

```yaml
status:
  conditions:
    - type: MigrationRequired
      status: "True"
      reason: AutoMigrationDueToLiveUpdate
```

After the migration, `MigrationRequired` is removed and `status.VSOCKCID` is
set. No condition marks a successful attachment; VSOCK connections stop
returning HTTP 409 instead. If attachment fails, the VMI reports
`Synchronized=False` with reason `VSOCKHotplugFailed` until a retry succeeds.

## Alternatives

### Reuse only the `VSOCK` gate

Rejected: the existing gate is Beta and enabled by default. A separate gate
allows live enablement to start as opt-in Alpha without changing boot-time
VSOCK, and to graduate independently.

### In-place VSOCK attachment

`LiveMigrate` is the existing live-update method and provisions the host
device through the target Pod. In-place provisioning is deferred.

## Does it belong to core KubeVirt?

Yes. Live enablement applies an existing core API field through
`virt-controller`, `virt-handler` and `virt-launcher`, using the core
live-update and migration machinery.

## Scalability

Live enablement adds no scalability concerns beyond those of existing live
updates and workload update migrations.

## Update/Rollback Compatibility

VMs that already have VSOCK are unaffected. VMs on older launchers are
migrated to a current launcher before attachment.

An upgrade with `VSOCKHotplug` disabled does not initiate live enablement.
Enabling the gate or satisfying other prerequisites can make previously
restart-required requests eligible without editing the VM again.

Older components cannot complete a pending VSOCK attachment; restarting the
VM applies the requested configuration after downgrade.

## Functional Testing Approach

- **Feature gates**: verify both gates are required for new requests,
  `VSOCKHotplug` defaults to disabled during Alpha, and disabling it preserves
  boot-time VSOCK and reconciliation of applied requests.
- **Live enablement**: verify automatic migration without a guest reboot,
  observed attachment, plain/TLS connectivity, later migrations and restart.
- **Policies and recovery**: cover ineligible requests, including VMs without
  PCIe hotplug support, policy changes while pending, `Evict` behavior,
  failed/unschedulable migrations and attachment failures.
- **Compatibility**: cover older launchers, requests made before the gate was
  enabled, downgrade recovery and migrations between `global` and `local`
  mode nodes.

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
- [ ] Idempotent attachment, observed readiness and error reporting implemented
- [ ] Policy, failure and compatibility coverage described above passes
- [ ] User guide and release notes cover migration and `Evict` behavior

### Beta

- [ ] Live enablement stable for at least one Alpha release
- [ ] User feedback and reported regressions addressed
- [ ] Gate, policy, failure and compatibility coverage passes

#### On-By-Default Readiness

`VSOCKHotplug` becomes enabled by default at Beta. Before graduation, verify
that boot-time VSOCK and applied requests remain unaffected when the gate
is disabled. Document that enabling it can apply requests made while it was
disabled.

### GA

- [ ] Live enablement stable for at least one Beta release
- [ ] No unresolved regressions in live enablement or existing VSOCK behavior
- [ ] `VSOCKHotplug` gate no longer controls live enablement after graduation
