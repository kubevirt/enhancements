# VEP #578: vmcoreinfo device for guest memory dumps

## VEP Status Metadata

### Target releases

This VEP does not have graduation phases guarded by a feature gate.
- Ship target version: v1.11

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [x] (R) Enhancement issue created, which links to VEP dir in
  [kubevirt/enhancements](https://github.com/kubevirt/enhancements/issues/578)
  (not the initial VEP PR)

## Overview

Expose QEMU's vmcoreinfo device through the VMI API.

The device adds an `etc/vmcoreinfo` fw_cfg entry to the guest. The guest
publishes a small note there with information about its own state, and QEMU
consumes it when producing a memory dump. Two dump formats benefit:

- ELF dumps of Linux guests: the `VMCOREINFO` ELF note contains
  `NUMBER(phys_base)`, so `crash` no longer has to guess the physical base of a
  KASLR-enabled kernel, and the note is embedded in the dump itself.
- Windows dumps (`win-dmp`, `virsh dump --format win-dmp`): QEMU's
  `dump/win_dump-x86.c` refuses to produce a Windows dump without the note
  (`win-dump: no vmcoreinfo note from the guest`). The note is written by the
  `fwcfg64` driver that ships with virtio-win. `win-dmp` is the only way to
  obtain a full guest memory dump from a Windows guest that does not depend on
  the guest being able to write `MEMORY.DMP` itself.

The feature is enabled by default for newly created VMIs and can be turned off
per VM or for the whole cluster.

## Motivation

KubeVirt can already take memory dumps (`virtctl memory-dump`, `virsh dump`),
and VEP #555 proposes doing it automatically on guest crashes. Both are much
less useful without the device:

- Linux dumps of KASLR kernels need manual fixups to locate the kernel.
- Windows dumps in `win-dmp` format are impossible today. KubeVirt can only
  rely on the guest writing `MEMORY.DMP` through the Hyper-V panic device,
  which depends on the guest's crash configuration, free disk space, a usable
  page file, and does not work when the crash happens in the storage stack.

VEP #555 (guest crash memory dump, [PR #556](https://github.com/kubevirt/enhancements/pull/556))
lists this as a prerequisite it does not implement:

> Dump formats other than libvirt's default (ELF). A Windows `win-dmp` format
> would also need a `vmcoreinfo` device, which KubeVirt does not expose today.

The device is generic and cheap: one fw_cfg entry, no PCI device, no new
resource, nothing hotpluggable.

## Goals

- Add `spec.domain.features.vmcoreinfo` to request the device per VMI.
- Enable it by default for newly created VMIs, because the device is only
  useful when it is already present at dump time; a dump cannot be re-run with
  a different domain configuration.
- Allow disabling it per VM, and forbid it cluster-wide for administrators that
  do not want the guest to publish this information.
- Keep existing VMIs unchanged.

## Non Goals

- Taking dumps, scheduling them, storing them on PVCs or reporting their
  results. This is the subject of VEP #555 and of `virtctl memory-dump`.
- Parsing dumps on the KubeVirt side.
- Enabling `win-dmp` as a dump format in the KubeVirt API. This VEP only makes
  the prerequisite device available; a future change can expose the format.

## Definition of Users

- VM owners who need to analyse guest crashes, especially Windows guests,
  where no in-guest dump is available.
- Support engineers and kernel/OS developers consuming the dumps.
- Cluster administrators who decide whether guests may publish vmcoreinfo.

## User Stories

- As a VM owner running a Linux guest with KASLR, I want the vmcoreinfo note in
  the dump, so that `crash` can open it without me patching the dump or
  reconstructing the kernel load address.
- As a VM owner running Windows, I want a full memory dump I can open in a
  debugger, even when the guest could not write `MEMORY.DMP`.
- As an administrator, I want to be sure that no guest of the cluster exposes
  vmcoreinfo, by setting a single option in the KubeVirt CR.

## Repos

- kubevirt/kubevirt
- kubevirt/user-guide (documentation for the new API and for dump analysis)
- kubevirt/enhancements (this VEP)

## Design

### API

Two new optional fields:

```go
type Features struct {
    ...
    // VMCoreInfo enables the vmcoreinfo device...
    // +optional
    VMCoreInfo *FeatureState `json:"vmcoreinfo,omitempty"`
}

type VirtualMachineOptions struct {
    ...
    // DisableVMCoreInfo disables the vmcoreinfo device for all VMs...
    // +optional
    DisableVMCoreInfo *DisableVMCoreInfo `json:"disableVMCoreInfo,omitempty"`
}
```

`FeatureState` already exists, so the per-VM field follows `pvspinlock` and
`smm`: absent means "not requested", `enabled` defaults to `true` when the
object is present.

### Defaulting

The default is applied by the VMI admission defaults, which only run on CREATE.
This is the key point for upgrade safety: the field is persisted in the new
VMI's spec, and VMIs created before the change never have it.

| VMI | device |
|---|---|
| created before this VEP | absent, including after restart/migration |
| newly created | present |
| newly created with `enabled: false` | absent |
| any VMI with `disableVMCoreInfo` set | absent, even if it asks for it |
| s390x | absent |

### Cluster setting

`disableVMCoreInfo` is passed to virt-launcher through the existing
`ClusterConfig` gRPC message, following `DisableFreePageReporting` and
`DisableSerialConsoleLog`. The setting wins over the per-VM request, so it is a
policy switch and not just a default.

### Architecture support

The device needs fw_cfg. amd64 and arm64 support it; s390x does not, and a
request is dropped there instead of failing the domain definition.

### Conversion

The domain converter maps the field to
`<features><vmcoreinfo state='on'/></features>`, which libvirt turns into
`-device vmcoreinfo`. The device is not hotpluggable, so it only appears when a
domain is defined (start or migration target).

### Feature gate

No new feature gate is proposed:

- the change is an optional, cheap device with no resource or migration impact;
- existing VMIs are untouched by construction (see defaulting);
- administrators get a cluster-wide off switch, users get a per-VM off switch;
- a gate would make the feature ineffective for the release it was enabled in,
  because dumps need the device to be present before the dump happens.

If SIG Compute prefers a gate, the natural shape is `VMCoreInfo` guarding the
default (API field always available, default only applied when the gate is on).

## API Examples

```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachine
metadata:
  name: win2022
spec:
  template:
    spec:
      domain:
        features:
          vmcoreinfo:
            enabled: true
```

```yaml
apiVersion: kubevirt.io/v1
kind: KubeVirt
metadata:
  name: kubevirt
  namespace: kubevirt
spec:
  configuration:
    virtualMachineOptions:
      disableVMCoreInfo: {}
```

## Alternatives

- **Compute the default in the domain converter**: simpler, but it would also
  add the device to VMIs created before the upgrade, on their next restart or
  migration. Rejected because it changes existing guests.
- **Default in the VM template only**: does not cover VMIs created directly or
  by `virtctl`, and leaves the VM and the VMI it spawns inconsistent.
- **Only an opt-in per-VM field**: leaves the feature effectively unused, since
  it must be set before the crash happens and users have no reason to set it.
- **Inject the device with a launcher hook plugin (VEP #190)**: possible for a
  specific VM, but not a supported default, has no cluster policy, and requires
  every user to write a plugin.

## Does it belong to core KubeVirt?

Yes. The device is part of the libvirt domain definition produced by
virt-launcher, and the feature is a prerequisite for dump support that KubeVirt
already exposes (`virtctl memory-dump`) and plans to extend (VEP #555). A
plugin cannot provide a cluster-wide policy or a default for all VMIs.

## Scalability

Negligible: one 16-byte fw_cfg entry and no device state beyond it. Nothing is
added to the domain that affects scheduling, memory, or migration streams.

## Update/Rollback Compatibility

- Upgrading does not modify existing VMIs or running domains.
- VMIs created after the upgrade carry `features.vmcoreinfo.enabled: true` in
  their spec. Downgrading to a KubeVirt that does not know the field ignores it
  (unknown fields are preserved but not acted upon), so the device simply
  disappears on the next start.
- Live migration keeps working in both directions: the device is not migrated
  state, the target defines its own fw_cfg entry if it knows the field.
- Guests without vmcoreinfo support ignore the entry.

## Functional Testing Approach

- Unit tests for the admission defaulting (default, cluster-disabled, s390x,
  explicit setting preserved), for the converter mapping and the architecture
  gate, and for the cluster setting precedence.
- Functional test asserting the presence/absence of `<vmcoreinfo>` in the
  running domain XML for: a new VMI, a VMI with `enabled: false`, a VMI created
  while `disableVMCoreInfo` is set, and a VMI asking for the device while the
  cluster disables it.
- Follow-up, together with VEP #555: take a `win-dmp` dump of a Windows guest
  and an ELF dump of a Linux guest and verify the notes are present.

## Implementation History

- 09-12-2026: VEP opened ([issue #578](https://github.com/kubevirt/enhancements/issues/578)).
- 09-12-2026: `kubevirt/kubevirt` PR <link> implements the API, defaulting,
  cluster setting and tests.

## Graduation Requirements

This VEP does not have graduation phases guarded by a feature gate.

The following must be true before the ship target:

- [ ] API, defaulting, cluster setting and functional tests merged in
  `kubevirt/kubevirt`
- [ ] Documentation in `kubevirt/user-guide`
- [ ] Windows `win-dmp` dumps verified with a real guest, together with VEP #555
- [ ] No regression reported for Linux guests
