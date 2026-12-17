# VEP #489: Disk Serial Number Assignment and Visibility

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.11
- This VEP targets beta for version:
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [x] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [x] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

Disk serial numbers are the primary mechanism by which operating systems reliably identify and track storage devices across reboots, hot-plug cycles, and migrations. However, there are currently three main gaps that exist today:

1. The device ordering reported in the VMI object is often an unreliable way to track disk-to-device mapping and is not idempotent after hot-plug and reboots
2. Emulated disks are not assigned a deterministic, spec-visible `disks[].serial`
   when omitted. `virtio-blk` exposes no default serial, while SATA/SCSI disks fall
   back to recieving QEMU/libvirt default device identifiers. However, these defaults are only guest-visibile values
   that are not surfaced in the VM/VMI spec.
3. The guest-visible physical serial for raw LUN passthrough disks is not exposed

This VEP aims to provide reliable disk serial number handling and visibility for VM operators to ensure serial numbers are consistently set, preserved, and visible throughout VM lifecycle operations.

## Motivation

When running workloads where a stable disk-to-device mapping is critical, the `VolumeStatus.target` that is reported for each disk in the VMI is not a reliable signal to use for this purpose. This target device name is generated prior to guest creation and is directly tied to the disk ordering found in the spec. However if the disk ordering is altered by hotplug/unplug operations, this reported mapping could become invalid.

The recommended solution to this problem has been to provide a serial number when defining the disks in a VM so regardless of the disk ordering throughout the lifecycle, users can always use the predefined serial numbers to maintain this mapping for their workloads. Linux machines expose them by `/dev/disk/by-id/` and Windows via the `Get-Disk` powershell command. In order to guarantee this mapping across all disks, a new mechanism is required to automatically assign predictable serial numbers for disks if one is not provided by the user.

For SCSI LUN disks, KubeVirt currently allows a serial number to be defined however, libvirt explicitly does not support serial overrides for this disk type and will be silently ignored without warning. The secondary part of this VEP will be to stop accepting `serial` for LUN disks to allign with libvirt's current behavior. In Alpha, this disk configuration will trigger a Warning during admission time and as the feature matues, **newly introduced** LUN `serial` values will be rejected (while grandfathering ones already present on existing VMs).

Since LUN serials cannot be set/overriden at the KubeVirt level, this VEP aims to surface the **guest-visible** physical serial (which `lsblk -o SERIAL`, `/dev/disk/by-id/`, and `Get-Disk` use) so operators can correlate VMI volumes to devices inside the guest the same way they do for emulated disks. By extending the `VolumeStatus` API, a new `serial` field can be used to report this for each disk in the VM.

## Goals

- Add a `serial` field to `VolumeStatus` populated with the disk serial as seen
  by the guest for emulated disks (`device: disk` on `virtio`, `scsi`, and
  `sata` buses) and for SCSI LUN passthrough disks.
- Newly created VM's with emulated disks (`device: disk` on `virtio`, `scsi`, and `sata`) 
  that do not define a `serial` will be automatically assigned one. Existing
  disks with an empty `serial` retain their current guest-visible identity. (SCSI and SATA disks recieve guest level device identifiers from libvirt/QEMU respectively even
  when `serial` is not defined).
- Disk serials that are auto assigned need to be stable and reliable across attach and detach cycles
- Add admission Warning for LUN passthrough disks that define `serial` in Alpha; at Beta/GA
  reject newly introduced LUN `serial` values while grandfathering ones already
  present on existing VMs.
- Surface the guest-visible physical LUN serial from the host block device after attach

## Non Goals

- Overriding the physical serial of a SCSI LUN passthrough device in the guest.
- Reading LUN serials from PVC/PV metadata (`volumeHandle`, `volumeAttributes`, or vendor annotations).
- Serial number management for virtual media (CD-ROM, ISO images attached as removable media).
- Serial number auto-assignment for USB-bus disks (`device: disk`, `bus: usb`).
- Serial number management for non-disk attachments (USB passthrough, GPU, network interfaces).
- Adding new default `Disk` entries to volume-only VMs specs so they can receive
  auto-assigned serials.
- Enforcement of globally unique serial numbers across a cluster.
- Guaranteeing stable disk ordering across hot-plug and reboot (serial numbers provide stable identity independent of ordering).
- Modifying serials that have already been explicitly set by the user.

## Definition of Users

- **VM Owners**: Users running VMs who benefit from improved disk serial visibility
- **Cluster Administrator**: Users managing the Kubernetes cluster and its resources

## User Stories

1. As a VM Owner, I want a better way to maintain a stable disk-to-device mapping after VM reboots
   and hotplug operations.

2. As a VM Owner, I want the guest-visible physical serial for LUN disks on
   the VMI resource so I can correlate a volume to the device inside the guest

3. As a Cluster Administrator, I want serial numbers to be automatically assigned to VM 
   disks only when I have not explicitly provided them, so that disks have identifiers 
   without overwriting my serial assignments.

4. As a VM Owner, I want to retain the ability to define a custom serial number for VM disks
   even after an auto-generated serial was previously assigned.

## Repos

- `kubevirt/kubevirt`

## Design

### Automatic serial assignment

Mutating webhooks assign a deterministic serial when a new emulated disk is
introduced without one. This includes disks in a newly created VM or standalone
VMI, and disks newly added to an existing VM/VMI. On VM/VMI updates, disks
already present with an empty `serial` remain empty. This preserves the
guest-visible identity that QEMU/libvirt currently provides for existing SATA
and SCSI disks, and avoids changing their spec or requiring a restart during
upgrade.
- VM create and update via the VM mutating webhook
  (`pkg/virt-api/webhooks/mutating-webhook/mutators/vm-mutator.go`): assign on
  create and only for disks newly added by an update.
- Standalone VMI create and update via the VMI mutating webhook
  (`pkg/virt-api/webhooks/mutating-webhook/mutators/vmi-mutator.go`): assign on
  create and only for disks newly added by an update. VM-owned VMIs preserve
  empty serials from an existing VM template.
- Hotplug paths that add a disk: declarative hotplug volumes on the VM,
  `VirtualMachineInstance` volume add APIs, and `virtctl addvolume` (including
  when `--serial` is omitted)

**Exceptions:** automatic serial assignment should be bypassed if it is expected
that the newly created VM will be inheriting existing data (including disk serials) from a source VM.
These cases include cloning and restoring to a new VM or performing a Decentralized Live Migration
where a VM is migrated to a new receiver VM in a separate cluster or namespace. For the same reasons
outlined above, empty disk serials copied over from a pre-existing source VM will *not* prompt a new
serial generation in the target VM.

The following signals will be used to determine if the mutator will skip generating new serials for a given VM.

- **Restore / clone to a new VM**: target VM will contain `restore.kubevirt.io/lastRestoreUID` annotation
- **Decentralized Live Migration**: target VM will be created with `spec.runStrategy: WaitAsReceiver`

For any newly introduced emulated disk without a user-specified `serial`, a
deterministic serial is generated from the VM/VMI namespace, name, and volume
name:

```go
serial = hex(sha256(fmt.Sprintf("%s/%s:%s", namespace, vmName, volumeName)))[:20]
```

Note: the 20-character limit is chosen here to adhere to QEMU's current restriction of serial lengths for `virtio-blk` disks but will be applied for each bus type for consistency.

The key properties of this approach are:

- **Cross-VM uniqueness**: two VMs with identical volume names
  (e.g. both have a `rootdisk`) receive different serials because the VM name
  is part of the key.
- **VMI Replica Sets / `generateName`**: when `metadata.name` is empty at
  admission, the `generateName` prefix is used instead. Replicas that share
  the same namespace, prefix, and volume names receive the **same**
  auto-assigned serials. Per-guest sees no impact however,
  tooling that assumes cluster-wide unique serials can see collisions. The
  same currenty exists when a user-defined `serial` is provided in the VMIRS template.
- **Stable across unplug/replug and hotplug cycles**: re-attaching or
  re-hotplugging the same named volume to the same VM always produces the same
  serial, regardless of what happened in between (same name key as at
  assignment time).
- **No API calls required**: namespace, name/`generateName`, and volume name are
  all present in the object at admission time, so the webhook can compute the
  serial without hitting the API server.
- **Stable across VM restarts and VM object recreation**: the serial does not
  depend on the VM UID, so recreating a VM with the same name key and volume
  names restores the original serials.
- **Shareable volumes**: each VM’s emulated `disks[].serial` is independent
  even when VMs share a PVC. Differing serials across sharers are expected. Enforcing
  cluster-global uniqueness is a non-goal.

Note that this auto-assigned serial hash is only computed once during **initial** defaulting when `serial` is empty. 
Renaming a volume/disk does not trigger a new serial generation since that would break the existing
disk-to-device mapping between the spec and the running guest.  

LUN passthrough disks are excluded — the serial is owned by the physical
device and cannot be set via libvirt. Specifying `serial` on a LUN
(permanent disk or hotplug) produces an admission **warning** in Alpha. At
Beta/GA, admission **rejects** LUN `serial` on VM **create**  and
on **update** when the field is newly introduced or changed relative to the
old VM/VMI object. VM updates that leave an already-present LUN `serial` unchanged
are grandfathered so existing VMs can still restart and sync. VM-owned VMI
creates that carry a LUN `serial` matching the owning VM template are likewise
allowed (restart/sync path).

Explicitly set serials are never overwritten. Existing disks whose serial is
empty are also left unchanged on update. Only newly introduced disks receive
an automatic serial assignment.

### `VolumeStatus.Serial`

A new `serial` field is added to `VolumeStatus`:

```go
type VolumeStatus struct {
    // existing fields ...
    // Serial is the serial number of the disk as seen by the guest OS,
    // used to correlate a VMI volume to a device inside the guest
    // (e.g. lsblk -o SERIAL, /dev/disk/by-id/, Get-Disk).
    // For emulated disks this reflects the auto assigned or user-defined
    // serial (truncated to 20 chars for virtio/SATA to match what is 
    // exposed in the guest).
    // For LUN passthrough disks this reflects the guest-visible
    // physical SCSI serial read from the host block device after attach.
    // +optional
    Serial string `json:"serial,omitempty"`
}
```

The virt-handler populates this field in `updateVolumeStatusesFromDomain`
for both permanent and hotplugged volumes:

- **Emulated disks:** when serials are within their per-bus 
  character limit, this status field will match to what is defined in the spec. Status field is left empty for disks that fail to attach. 
  - **virtio/SATA** have a 20 character maximum, QEMU accepts serials that
    exceed this length however the provided serial will be truncated so that
    only 20 characters are exposed to the guest. This new status field will mirror this as to report exactly what appears in the guest.
  - **SCSI** has a 36 character maximum, QEMU currently rejects serials that
    exceed this limit. `VolumeStatus.serial` will report serials for SCSI disks that are within this limit. Note that [kubevirt/kubevirt#19903](https://github.com/kubevirt/kubevirt/pull/19903) adds a new disk validation step for SCSI disks to check for serial lengths at admission.
- **LUN:** host block serial after attach (see below); empty if unresolved.

#### LUN serial source

Once the PVC is attached (permanent or hotplug) and the domain disk source is
known, virt-handler resolves that source to the host kernel block device
(via the device's major:minor on the host) and reads the guest-visible SCSI
unit serial. Lookup order for a given block device name:

1. `/sys/block/<dev>/device/serial` (preferred when present)
2. `/sys/block/<dev>/serial`
3. VPD page 0x80 via `/sys/block/<dev>/device/vpd_pg80`

**VPD page 0x80 decoding:** the sysfs `vpd_pg80` blob is the raw SCSI Unit
Serial Number page: a 4-byte header followed by an ASCII serial. virt-handler
skips the first 4 bytes and trims surrounding whitespace from the remainder.
If the file is missing, unreadable, or `len(data) <= 4`, no serial will be reported.

**Missing serial:** if none of the paths above contain a serial value,
`VolumeStatus.serial` will be left empty.

**Device-mapper / multipath:** if the resolved deivce is a device-mapper/multipath `dm-*`,
the serial attributes are typically empty on the multipath device itself and instead live 
on the underlying SCSI devices. The lookup walks `/sys/block/<dev>/slaves/*` and applies the
same lookup order described above.

- If one or more devices agree on the same non-empty serial, surface this value.
- If devices return **different** non-empty serials, log the inconsistency and
  intentionally leave `VolumeStatus.serial` empty

For a consistent single-path or multipath LUN this matches what the guest
sees via `lsblk` / `Get-Disk`. Available as soon as the volume is Ready; no
guest agent involved.


### Feature gate

No feature gate is proposed.

- **`VolumeStatus.serial`** is additive, observational status. It does not
  change VM scheduling, migration, or guest behavior.
- **LUN `serial` handling** corrects a field libvirt already ignores. Alpha
  only triggers an admission time Warning. Beta/GA only reject **newly** introduced LUN `serial` values
  while grandfathering existing ones so upgrades/restarts are not blocked.
- **Auto-assignment** only occurs for **new** VMs/VMIs and newly added disks.
  Existing VMs see no changes as to maintain a disk's already defined 
  bus-specific guest identity. This avoids changing SATA/SCSI identities or
  mutating existing VM templates during upgrade. A user-defined or previously
  assigned serial is always preserved.

## API Examples

### Auto-assigned serial

User submits a VM without a serial on the data disk:
```yaml
domain:
  devices:
    disks:
    - name: rootdisk
      bootOrder: 1
      disk:
        bus: virtio
    - name: datadisk
      disk:
        bus: virtio
```

After admission, the VM spec contains:
```yaml
domain:
  devices:
    disks:
    - name: rootdisk
      bootOrder: 1
      disk:
        bus: virtio
      serial: 9f3a1c8b2d4e7f0a5b6c   # auto-assigned, stable
    - name: datadisk
      disk:
        bus: virtio
      serial: a3f1c2e8b4d07195e6f0   # auto-assigned, stable
```

### Reading serial from VMI status

```yaml
status:
  volumeStatus:
  - name: rootdisk
    target: vda
    serial: 9f3a1c8b2d4e7f0a5b6c   # auto-assigned at admission
  - name: datadisk
    target: vdb
    serial: a3f1c2e8b4d07195e6f0   # auto-assigned at admission
  - name: san-lun-01
    target: sda
    serial: S1ZKNXAG822493         # guest-visible physical SCSI serial
```

### LUN serial warning (Alpha) / rejection (Beta+)

Submitting a **new** VM (or newly adding `serial` on a LUN disk):
```yaml
domain:
  devices:
    disks:
    - name: san-lun-01
      lun:
        bus: scsi
      serial: my-custom-serial
```

In Alpha, admission **succeeds with a warning**:
```
disk "san-lun-01": serial is not supported for LUN passthrough devices.
Libvirt does not forward this value to the guest for bus=scsi device=lun.
The guest-visible physical serial is available in status.volumeStatus[].serial
once the volume is attached on the node.
```

At Beta/GA that request is **rejected** with the same message when there is no
old object (create) or when update comparison shows the LUN `serial` is new or
changed. An update that retains the same LUN `serial` already present on the
old VM/VMI continues to admit (optionally still warned) so pre-existing
configurations keep working.

## Alternatives

### Surface serial via annotation rather than a status field

Rejected. Annotations are untyped, have no defined lifecycle, and require
manual management. A structured status field is discoverable, typed, and
automatically populated without operator action.

### Use a random UUID per disk

Rejected. A random serial generated at admission cannot be reconstructed if the
VM object is deleted and recreated. It also breaks the unplug/replug case: a
re-added volume would receive a new serial, losing the stable identity it had
before unplug.

### Use the backing PVC UID as the serial source

Considered for auto-assignment. The PVC UID is globally unique and stable even
across VM object deletion. However, resolving the PVC UID at admission time
requires a live API call to the Kubernetes API server, adding latency and a
potential failure mode to the webhook. It also does not generalise to volumes
without a backing PVC (cloudInitNoCloud, containerDisk, emptyDisk). The
namespace/vmName:volumeName hash provides equivalent stability for normal
lifecycle operations without these drawbacks.

### Use only the volume name as the serial source

Rejected. Volume names are only unique within a single VM. Two VMs with a
volume both named `rootdisk` (a common pattern) would receive identical serials,
making cross-VM tooling and storage-array correlation ambiguous. Including the
VM namespace and name in the hash key eliminates this collision.

### Read LUN serial from PVC/PV (`volumeHandle` / `volumeAttributes`)

Rejected. There is no portable Kubernetes or CSI field for a guest-visible
SCSI serial. `volumeHandle` and `volumeAttributes` are driver-defined: some
SAN drivers may embed a WWN or serial-like key, but formats are not
standardized, and many backends (RBD, cloud block) expose none.


## Does it belong to core KubeVirt?

Yes. Auto-assignment belongs in the VM mutating webhook, which already handles
similar defaulting (e.g. firmware serial). Populating `VolumeStatus` fields is
already done by virt-handler. Host block-device inspection for the LUN serial
fits existing virt-handler node-local patterns (device-manager sysfs reads,
hotplug major:minor resolution via isolation). All changes are contained
within the core repository.

## Scalability

Auto-assignment runs once at admission and writes a single string field into the
VM spec; there is no per-reconcile cost. The domain XML path for
`VolumeStatus.Serial` (emulated disks) adds one field read per status update,
which is negligible. The LUN path reads local sysfs once the volume path is
known. The status field is a single string per volume.

## Update/Rollback Compatibility

**Auto-assignment**: only new VMs/standalone VMIs receive auto assinged disk serials
at creation time. If a VM is updated, the mutator compares the old and new disk sets only assigns new serial defaults to newly introduced disks (that don't have a `serial` defined).
Existing VM/VMI disks with an empty spec serial remain empty, preserving
their current guest-visible identity (including SATA and SCSI defaults) across
upgrade, update, restart, and migration. VM-owned VMIs must preserve empty
serials inherited from an existing VM template rather than defaulting them
again. Existing explicit or previously auto-assigned serials remain unchanged.


On rollback to a build without auto-assignment, serials already written into
the spec remain there and continue to function as ordinary disk serials.

**`VolumeStatus.Serial`**: new optional field. Existing consumers that do not
read it are unaffected. On rollback, the field is absent from status but this
does not affect VM operation.

**LUN `serial` admission**: Alpha emits a warning on VM/VMI create/update and
hotplug add when `serial` is set on a LUN disk, without failing admission.
Beta/GA reject on create and when an update newly introduces or changes a LUN
`serial` relative to the old object; unchanged existing LUN `serial` values are
grandfathered. VM-owned VMI creates matching the VM template follow the same
grandfathering so restarts are not blocked.

## Live Migration and Storage Migration

### Compute live migration

Auto-assigned serials are part of the VM spec and travel with the VM object.
The domain XML generated on the destination node is derived from the same spec,
so the guest sees identical serials before and after migration. No special
handling is required.

`VolumeStatus.Serial` for emulated disks is repopulated from the domain XML on
the destination after migration completes. For LUN passthrough disks it is
repopulated from the host block device serial on the destination after attach.
There may be a brief window during the migration handoff where the field is
stale, but the serial visible inside the guest is unchanged throughout for the
same physical LUN.

### Storage live migration

The behaviour intentionally differs between disk types:

- **Emulated disks**: the serial is derived from the VM namespace, VM name,
  and volume name — not from the underlying storage. When the data is
  migrated to a different PV, the volume name in the spec is unchanged, so
  the serial is unchanged. From the guest's perspective the same logical
  disk kept working, which is the correct behaviour.

- **LUN passthrough disks**: the serial is owned by the physical device. If
  storage migration results in the guest being pointed at a different physical
  LUN (different guest-visible serial), `VolumeStatus.Serial` will update to
  the new host-resolved serial after the destination volume is attached. If
  the destination preserves the original LUN identity, the serial remains the
  same. In either case the value in `VolumeStatus.Serial` reflects the
  guest-visible device serial, which is the intended behaviour for passthrough
  devices.

### Decentralized live migration

Disk serials from the source VM (whether populated or empty) will be 
copied onto the target VM. When the target VM receiver is created with
`spec.runStrategy: WaitAsReceiver`, mutator will intentionally skip
generating new serials.

LUN passthrough disks have no emulated `serial` to copy;
`VolumeStatus.Serial` is filled from the host device after attach.

Since target VM name and/or namespace differs from the source, serials
that are copied over will no longer match `hash(namespace/targetName:volumeName)`.

## Snapshot, restore and VM clone

When restoring to a new VM, serials from source VM are already carried over 
to the target since the resulting VM is a spec copy of the source.

If the source VM contains empty disk serials, the restore target VM will
receive these and not generate new serials during VM creation since mutator
is configured to skip on VMs containing `restore.kubevirt.io/lastRestoreUID`.
In-place restores are unaffected since it is considered a VM update and new serials
are only generated on initial create.

If the target VM name differs from the source, preserved non-empty serials
may no longer match `hash(namespace/targetName:volumeName)`.

Disk serials are **not** cleared on clone the way **SMBIOS / firmware
serial** is (`NewSMBiosSerial`).

LUN passthrough disks have no emulated `serial` to copy; after restore/clone,
`VolumeStatus.serial` is filled from the attached host device as usual.

## VirtualMachinePool

When a VirtualMachinePool is updated, each member VM Spec is overwritten
to match the new pool template. Today only firmware UUID/Serial are kept via
`preserveVMIdentityFields`. Disk serials must be preserved the same way by
copying each existing `disks[].serial` from the current VM onto the
new VM spec (matching on disk/volume name) prior to Update. Without this, any template label/annotation change can inadvertently wipe (user or auto) assigned serials. 

New disks (without serial) introduced by a template change still trigger 
serial auto-assignment on update.

## Functional Testing Approach

- Create a new VM with emulated disks and no explicit serials; verify serials
  are present in the spec after admission and deterministic (same VM name and
  disk names produce the same serials).
- Create a VMI (or VM) with `metadata.generateName` set and `metadata.name`
  empty; verify auto-assign uses the `generateName` prefix and that two
  objects with the same prefix and volume names receive the same serials.
- VirtualMachinePool: after member VMs receive auto-assigned serials, update
  the pool template with a label/annotation-only change; verify update preserves each member’s `disks[].serial`. Add a disk via the template;
  verify only the new disk receives a serial.
- Upgrade with an existing VM that has unset serials on SATA and SCSI disks;
  verify admission/update does not write serials into those disks and restart
  preserves their existing guest-visible identifiers.
- Add an emulated disk to an existing VM; verify the new disk receives a
  deterministic serial while existing disks with empty serials remain empty.
- Verify serials on newly added disks remain unchanged after a subsequent VM
  update or unplug/replug cycle.
- Guest-side comparison for emulated disks, `VolumeStatus.serial` matches
  guest `lsblk` / `Get-Disk` (including truncated status for virtio/SATA). 
- Create a VM with an explicit serial on a disk; verify the admission webhook
  does not overwrite it.
- Hotplug an emulated disk without `--serial` / disk serial (declarative
  hotplug and `virtctl addvolume`); verify the same deterministic serial is
  assigned and appears in `VolumeStatus.serial` after attach.
- Create a VM with emulated disks; verify `VolumeStatus.serial` matches the
  spec values (auto-assigned or user-specified) after the VM starts.
- Create a VM with a SCSI LUN disk (node-local `scsi_debug` / existing
  `CreateSCSIDisk` helpers are sufficient; no physical array required); verify
  `VolumeStatus.serial` matches the host SCSI serial for the attached block
  device (e.g. sysfs `device/serial` / VPD 0x80), and that the same string can
  be used to find the device in the guest via `lsblk -o NAME,SERIAL`.
- Verify that when the LUN block path is a multipath/dm device, 
  `VolumeStatus.serial` is read from an underlying SCSI device and matches the guest-visible serial.
- Verify `VolumeStatus.serial` is populated for a hotplugged LUN disk once the
  volume is attached on the node.
- Verify `VolumeStatus.serial` remains empty when the host block device
  exposes no SCSI serial.
- Attempt to create or hotplug a LUN disk with `serial` set; verify Alpha warns
  without failing, and Beta/GA rejects create / newly introduced LUN `serial`.
  Update a VM that already has a LUN `serial` unchanged; verify Beta/GA still
  admits (grandfathered).
- Verify that after a decentralized live migration, the newly created VM retains
  `disks[].serial` values from the source VM.
- Verify that pre-existing VMs (without `disks[].serial` set) retain empty serials
  in new target VM after a decentralized live migration.
- Snapshot restore (in-place and to a new VM name): verify `disks[].serial`
  values from the snapshot are preserved and not rewritten by admission.
- VM clone: verify target retains source `disks[].serial` values (unlike
  firmware/SMBIOS serial, which clone clears by default).
- Verify that pre-existing VMs (without `disks[].serial` set) retain empty serials
  in new target VM after restoring to a new VM.

## Implementation History

TBD

## Graduation Requirements

### Alpha
- [ ] Automatic serial assignment for emulated disks on VM/VMI admission and
      hotplug add paths
- [ ] `VolumeStatus.Serial` populated for emulated disks which represents 
      the auto assigned or user-defined serial, matching the guest-visible
      serial (accounting for possible truncation for virtio/SATA)
- [ ] `VolumeStatus.Serial` populated for LUN passthrough disks from host
      guest-visible SCSI serial after attach (host-only; permanent and
      hotplugged), including dm/multipath
- [ ] Admission **warning** (non-blocking) for `serial` on LUN disks
      (VM/VMI and hotplug add paths)
- [ ] Unit and functional tests for assignment, status, hotplug, LUN warn,
      and multipath resolution helper

### Beta
- [ ] Harden LUN `serial` admission from warning to **rejection** for creates
      and newly introduced/changed values; grandfather unchanged existing ones
      via old-vs-new comparison
- [ ] Functional test coverage for LUN serial via host SCSI serial across
      storage backends, including guest-side multipath comparison where
      applicable

#### On-By-Default Readiness

No feature gate (see Feature gate section): auto-assignment only for new
VMs/disks; `VolumeStatus.Serial` is observational; Alpha LUN handling warns
only, with create/new-value reject and grandfathering at Beta/GA.

### GA
- [ ] No regressions over one full beta release cycle
- [ ] E2E coverage for all user stories
