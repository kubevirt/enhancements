# VEP #578: vmcoreinfo device for guest memory dumps

## VEP Status Metadata

### Target releases

- Alpha: v1.11 (`VMCoreInfo` feature gate, disabled by default)
- Beta: v1.12 (`VMCoreInfo` feature gate, disabled by default)
- GA: v1.13 (gate removed, device enabled by default)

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

- ELF dumps of Linux guests: the `VMCOREINFO` ELF note is embedded in the
  dump. On amd64 it contains `NUMBER(phys_base)`, so `crash` no longer has to
  guess the physical base of a KASLR-enabled kernel.
- Windows dumps (`win-dmp`, `virsh dump --format win-dmp`): QEMU's
  `dump/win_dump-x86.c` refuses to produce a Windows dump without the note
  (`win-dump: no vmcoreinfo note from the guest`). The note is written by the
  `fwcfg64` driver that ships with virtio-win. `win-dmp` is the only way to
  obtain a full guest memory dump from a Windows guest that does not depend on
  the guest being able to write `MEMORY.DMP` itself.

The device can be requested per VMI and disabled per VM or for the whole
cluster. Once the feature graduates, it is also enabled by default for newly
created VMIs; until then the `VMCoreInfo` feature gate controls it.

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
- Default to enabled for newly created VMIs at GA, because the device is only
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
- Validating Windows guests or `win-dmp` dumps. This can be covered together
  with VEP #555; it is not a graduation requirement for this VEP.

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
    // Vmcoreinfo enables the vmcoreinfo device...
    // +optional
    Vmcoreinfo *FeatureState `json:"vmcoreinfo,omitempty"`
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

The default is applied by the VMI admission defaults, which only run on CREATE,
and only while the `VMCoreInfo` feature gate is enabled (see Feature gate).
This is the key point for upgrade safety: the field is persisted in the new
VMI's spec, and VMIs created before the change never have it.

Upgrading leaves existing VMIs unchanged, and a guest reboot does not rerun
defaulting. A VM restart or stop/start creates a replacement VMI and applies
current defaults, even for an older VM. Setting
`spec.template.spec.domain.features.vmcoreinfo.enabled: false` preserves the
opt-out across VMI recreation.

| VMI | device |
|---|---|
| created before the upgrade | absent for the life of that VMI, including guest reboots and live migrations |
| VM stopped and started after the upgrade (new VMI) | present |
| newly created | present |
| newly created with `enabled: false` | absent |
| created while `disableVMCoreInfo` is set | absent, even if it asks for it |
| s390x | absent |

### Cluster setting

`disableVMCoreInfo` is enforced by the VMI admission defaulting, next to the
default itself: when it is set, a new VMI is stored with
`features.vmcoreinfo.enabled: false` even if it asks for the device, so the
decision is visible in the VMI spec.

Applying the setting at admission, and not in virt-launcher, is what keeps a
running VMI's domain definition stable: virt-launcher always derives the device
from the VMI spec, so the domain generated on a migration target matches the
source. As a consequence, the switch applies to VMIs created after it is set;
VMIs that already have the device keep it until they are recreated, which is
the same lifetime rule as the default.

The cluster opt-out is written while the feature gate is enabled, including on
s390x where the VMI records the opt-out even though no device can be created.
When the gate is disabled, no vmcoreinfo defaulting or cluster-policy field is
written; explicit requests are rejected by validation.

### Architecture support

The device needs fw_cfg. amd64 and arm64 support it; s390x does not, and a
request is dropped there instead of failing the domain definition.

QEMU only realizes the device when fw_cfg has DMA enabled. This depends on the
QEMU machine configuration; the libvirt `<vmcoreinfo>` element does not imply
it. Guest support is separate:

- Linux writes a `VMCOREINFO` ELF note through the `qemu_fw_cfg` driver. The
  kernel needs `CONFIG_FW_CFG_SYSFS` and `CONFIG_VMCORE_INFO`; the driver
  publishes the note when it enumerates `etc/vmcoreinfo` during a normal boot,
  provided fw_cfg DMA is available.
- Windows writes the note through the `fwcfg64` driver shipped with
  virtio-win.

The supported machine types, guest systems and guest drivers must be documented
in the user guide. Domain XML checks alone do not prove that a guest can
publish the note.

### Conversion

The domain converter maps the field to
`<features><vmcoreinfo state='on'/></features>`, which libvirt turns into
`-device vmcoreinfo`. The device is not hotpluggable, so it only appears when a
domain is defined, at start and on the migration target. Both ends derive the
device from the same VMI spec, so the domain definition matches.

### Feature gate

The feature is guarded by the `VMCoreInfo` feature gate. The gate controls
both the API and the default, and follows the usual lifecycle:

| Stage | Gate | Behaviour |
|---|---|---|
| Alpha (v1.11) | off by default | when enabled, newly created VMIs get the device by default; the per-VM and cluster switches apply |
| Beta (v1.12) | off by default | same behaviour, API stable |
| GA (v1.13) | removed | the default is always applied |

The API fields exist in all stages. When the gate is disabled, the default is
not applied and the validating webhook rejects a VMI or VM template that asks
for the device (`VMCoreInfo feature gate is not enabled in kubevirt-config`).
An explicit `enabled: false` is accepted, it does not request anything.

A gate is warranted even though the device is cheap, because its state is
migrated: turning the default on changes which domains can be migrated to
older KubeVirt versions (see Update/Rollback Compatibility). Alpha and Beta
leave time to validate guest support, dump formats and migration before the
default reaches every cluster.

Enabling the gate does not have to wait for a crash: the administrator turns it
on before creating the VMIs that may need a dump, which is what Alpha is for.

The gate is not a replacement for `disableVMCoreInfo`: the gate disappears at
GA, the cluster switch stays as a policy opt-out.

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

Negligible: one 16-byte fw_cfg entry, no PCI device, no host resource. The
device has a small migratable state (host and guest note format, note size and
guest physical address), a few bytes in the migration stream.

## Update/Rollback Compatibility

- Upgrading does not modify existing VMIs or running domains.
- VMIs created after the upgrade with the device enabled carry
  `features.vmcoreinfo.enabled: true` in their spec.
- QEMU migrates the vmcoreinfo state, so source and target must both define
  the device:
  - same-version live migration works in both directions;
  - migrating a VMI that has the device to a virt-launcher that does not know
    the field (a downgrade, or a node that has not been upgraded yet) fails the
    incoming migration with an unknown vmstate section error;
  - a guest reboot is harmless: the guest rewrites the note and QEMU records
    the new address in the same state.
- During the release that turns the default on, VMIs created on an upgraded
  node cannot be migrated to a node still running the previous version.
  Administrators can set `disableVMCoreInfo` for the duration of the rollout;
  VMIs that already carry the device keep it until they are recreated.
- After a downgrade, existing VMIs cannot be live-migrated to the older
  version; once recreated, the field is unknown to it and the device is absent.
- Guests without vmcoreinfo support never publish a note. The device stays
  present and idle, and dumps fall back to the current behaviour.

## Functional Testing Approach

- Unit tests for the admission defaulting (default, cluster-disabled, s390x,
  gate disabled, explicit setting preserved, explicit request overridden by the
  cluster switch), for the validation of a request with the gate disabled and
  with the gate enabled, for the converter mapping and the architecture gate,
  and for the cluster switch being persisted in the VMI spec.
- Functional test asserting the presence/absence of `<vmcoreinfo>` in the
  running domain XML for: a new VMI, a VMI with `enabled: false`, a VMI created
  while the gate is disabled, a VMI created while `disableVMCoreInfo` is set,
  and a VMI asking for the device while the cluster disables it, plus the
  rejection of an explicit request with the gate disabled.
- End-to-end Linux test on the default KubeVirt machine type of each supported
  architecture (amd64 and arm64), using a supported guest and fw_cfg DMA. Boot
  the guest, take an ELF dump, and verify that it contains the guest's
  `VMCOREINFO` note, including `NUMBER(phys_base)` on amd64. Record the guest
  OS, kernel, QEMU and libvirt versions. Additional machine types must pass the
  same test before they are documented as supported. The XML checks above
  remain necessary for the API and domain mapping, but do not cover this path.
- Upgrade test: create a VM before the upgrade and verify that its existing VMI
  and domain stay unchanged after the upgrade and after enabling the gate. With
  the gate enabled, verify that new VMIs get the device, that stopping and
  starting the VM gives the replacement VMI the device, and that an explicit
  `enabled: false` in the VM template survives recreation.
- Migration test: same-version live migration succeeds with the device and a
  guest that has published its note. Migration from an upgraded virt-launcher
  to an older one that does not support the device fails with the documented
  unknown vmstate section error.
- Cluster-disable test: set `disableVMCoreInfo` while a VMI with the device is
  running. Verify that its spec, domain and same-version migration target keep
  the device, while newly created VMIs are stored with `enabled: false` and no
  device.

The Linux end-to-end test can be implemented together with VEP #555. It covers
the KubeVirt integration and does not need to duplicate QEMU or libvirt unit
tests.

## Implementation History

- 09-12-2026: VEP opened ([issue #578](https://github.com/kubevirt/enhancements/issues/578)).
- 09-12-2026: `kubevirt/kubevirt` PR <link> implements the API, defaulting,
  cluster setting and tests.
- 12-2026: VEP review: the feature is gated (`VMCoreInfo`, Alpha and Beta), the
  migrated device state is documented, the cluster switch moved to admission
  defaulting, the defaulting table now separates guest reboot from VM restart,
  and Linux real-guest dump validation covers the fw_cfg DMA and kernel
  requirements; Windows dump validation is left to VEP #555, and upgrade and
  migration tests cover version skew and cluster-disable changes.
- 12-2026: `VMCoreInfo` feature gate implemented (Alpha, disabled by default);
  explicit requests are rejected while it is disabled.

## Graduation Requirements

### Alpha (v1.11)

- [ ] `VMCoreInfo` feature gate, API, admission defaulting and cluster setting
  merged in `kubevirt/kubevirt`
- [ ] Functional tests for the gate, the default, the per-VMI opt-out, the
  cluster switch and the s390x architecture gate

### Beta (v1.12)

- [ ] Linux ELF dumps verified end-to-end with a supported guest on each
  supported architecture, including the `VMCOREINFO` note and, on amd64,
  `NUMBER(phys_base)` in the dump, with the tested machine, guest, kernel, QEMU
  and libvirt versions documented
- [ ] No regression reported for Linux guests
- [ ] Upgrade behavior verified: existing VMIs unchanged, replacement VMIs get
  current defaults, explicit opt-out preserved
- [ ] Live migration verified with the device and a published note, including
  cluster-disable changes and the documented version-skew failure
- [ ] Documentation in `kubevirt/user-guide`, including the fw_cfg DMA machine
  requirement, supported Linux kernel options and the Windows `fwcfg64` driver

### GA (v1.13)

- [ ] Gate removed and the default applied unconditionally
- [ ] No field changes requested by users or reviewers during Beta
