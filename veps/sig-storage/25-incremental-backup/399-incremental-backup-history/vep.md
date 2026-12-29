---
title: Incremental backup from any earlier checkpoint
vep-number: 399
creation-date: "2026-07-19"
status: implementable

authors:
  - "@Acedus"

owning-sig: sig-storage
participating-sigs:
  - sig-compute

reviewers:
  - "@alromeros"
  - "@awels"
approvers: []

feature-gate: IncrementalBackupHistory
stage: alpha
latest-milestone: "v1.11"
milestone:
  alpha: "v1.11"

replaces: []
superseded-by: []
---

# VEP #399: Incremental backup from any earlier checkpoint

## Overview

Extends [VEP 25](../vep.md) so that an incremental backup can be based on any earlier backup of the VM, not only on the most recent one. The storage this requires in the cluster depends only on the number and size of the disks.

## Motivation

A `VirtualMachineBackupTracker` retains one checkpoint, so the only possible base for an incremental backup is the most recent backup. When a vendor loses that backup for reasons outside KubeVirt (e.g., a failed upload or a corrupted object store), the next backup has to be full, which is an expensive way to recover on a multi-terabyte VM. It also rules out schedules that reuse an older base, such as a monthly full backup with daily differentials.

VMware CBT and Hyper-V RCT let backup applications query the changes since any earlier point, a capability that is also [requested for KubeVirt](https://github.com/kubevirt/enhancements/pull/400#discussion_r4021191114). Retaining more checkpoints the way VEP 25 does is not enough for that, because every checkpoint adds a dirty bitmap to every disk, and the VM state PVC would have to be sized for the number of checkpoints that all vendors retain together.

## Goals

- Incremental backups from any earlier successful backup, in push and pull mode, for running and stopped VMs.
- Storage overhead that depends only on the number and size of the disks.
- Constant cost for guest writes, regardless of the number of backups.
- Change history that survives VM restarts and migrations.
- Per-volume fallback to full, with a reason, when the history does not reach back to the requested base.

## Non Goals

- Selecting a different base for each volume. All volumes of a backup are captured together, and a volume that cannot use the base falls back to full on its own.
- Querying the changes between two earlier checkpoints. The content of a disk at an earlier checkpoint is not available, so there would be no data to read for them.
- Listing the available checkpoints in the API. Vendors record the checkpoint of every backup they store, and only they know which backups still exist.

## Definition of Users

- Backup vendors
- Cluster admins

## User Stories

- As a backup vendor, I want to base the next backup on an older one when my latest backup is lost, instead of falling back to full.
- As a backup vendor, I want to take a full backup once a month and base every daily backup on it, so that a restore needs only two backups.
- As a cluster admin, I want to know how much storage the change history of a VM requires before I enable it.

## Repos

- [KubeVirt](https://github.com/kubevirt/kubevirt)
- [User guide](https://github.com/kubevirt/user-guide)

## Design

### Change map

VEP 25 records the changes since a checkpoint in a dirty bitmap on each disk. This VEP adds a change map for each disk, a file on the VM state PVC that records when a block last changed instead of whether it changed.

The checkpoints of a disk are numbered in the order they were taken. This number is the *generation* of a checkpoint. For every 64 KiB block, the map stores the generation of the first checkpoint taken after the block was last written. The blocks that changed since a checkpoint are those with a later generation.

For example, with checkpoints `C1`, `C2` and `C3`, a block that was last written between `C1` and `C2` has generation 2. A backup based on `C1` includes it, a backup based on `C2` does not.

### Updating the map

QEMU continues to record new writes in a dirty bitmap. During a backup, virt-launcher merges this bitmap into the map by assigning the generation of the new checkpoint to every block set in it. The bitmap of the new checkpoint becomes the *live bitmap*, which records the writes that the map does not cover yet. Older bitmaps are then deleted, see [Cleanup](#cleanup).

A backup starts a libvirt pull job, which creates the new checkpoint and exposes a frozen copy of the live bitmap over NBD. virt-launcher reads this copy and merges it while the guest is running.

If a merge fails, the map only records the name of the new checkpoint. The live bitmap is retained and merged by the next backup. A backup based on such a checkpoint can include blocks that have not changed since, but never misses any.

If the live bitmap is lost, the writes it recorded are unknown. The map is discarded, and the backup creates a new one. The same applies if a failed backup is started again after its merge completed, because its checkpoint is then created a second time with an empty bitmap.

### Selecting the base

`VirtualMachineBackup` gains `spec.fromCheckpoint`, which names the checkpoint to use as the base. It accepts the `status.checkpointName` of any earlier successful backup of the VM, regardless of which tracker created it, and can also be used without a tracker. If it is unset, the `latestCheckpoint` of the tracker is used. It is mutually exclusive with `forceFullBackup`.

As in VEP 25, the backup type is determined per disk.

1. If the map contains the base and the live bitmap is usable, the disk is incremental and the changes are taken from both.
2. Otherwise, if the base still has a usable bitmap of its own, the disk is incremental and the changes are taken from that bitmap. The job only exposes one bitmap per disk, so the live bitmap is not merged and an existing map only records the name of the new checkpoint.
3. Otherwise, the disk is full.

If the base is older than the live bitmap, virt-launcher passes the list of changed blocks to virt-exportserver, which serves it in the format of VEP 25.

A disk that does not know the base, for example because it was hotplugged later, does not fail the backup. `status.includedVolumes[]` gains a `reason` field for volumes that are full although the backup had a base.

| Reason | Meaning |
| --- | --- |
| `UnknownCheckpoint` | The history of the disk does not contain the base. Further backups from this base are full as well. |
| `UnusableBitmap` | The live bitmap was lost, for example because QEMU was killed. Earlier checkpoints can no longer be used. |
| `NoSpace` | The change map does not fit on the VM state PVC. This repeats until the PVC is expanded. |
| `MapUpdateFailed` | The merge failed and the base is older than the live bitmap. The base can still be used by the next backup. |

More reasons may be added later.

The tracker advances to the new checkpoint when the backup completes, regardless of which base was used. After a failed upload, the vendor has to set `fromCheckpoint` to the checkpoint of the last backup it still holds.

### Cleanup

virt-launcher deletes bitmaps at backup start and again after the merge. The following bitmaps are retained.

- The live bitmap of each disk.
- The bitmaps of the base and of the new checkpoint of the current backup.
- The bitmap of a tracker's `latestCheckpoint`, if the map of any disk cannot serve it.

Once all trackers can be served from the maps, a single bitmap per disk remains.

The map of a disk is deleted when the disk is removed from the VM, and all maps are deleted when CBT is disabled.

### Change map layout

The map is stored next to the overlay it belongs to.

```
cbt/
└── volumes/
    └── <volume>/
        └── <claim>/
            ├── overlay.qcow2   # QCOW2 metadata and dirty bitmaps
            └── overlay.map     # change map
```

It is a binary file with three regions.

| Offset | Size | Content |
| --- | --- | --- |
| 0 | 4 KiB | Header |
| 4 KiB | 2 MiB | Checkpoint names, stored as one SHA-256 hash per generation |
| 2 MiB + 4 KiB | 2 bytes per 64 KiB of disk | Block generations, stored as one little-endian 16-bit integer per block (0 if the block has not been written since the first checkpoint) |

The header contains the format version, the size of the disk, the block size, the number of checkpoints taken so far and the name of the checkpoint that the live bitmap belongs to.

To resolve a base, virt-launcher looks up the hash of its name in the second region, and its position is the generation. If the base is not older than the live bitmap, that bitmap already contains all changes. For an older base, virt-launcher also reads the block generations once and collects all blocks with a later generation. They take 32 MiB per TiB of disk, so the map of a 1 TiB disk is 34 MiB.

The file is created by the first backup of the disk and allocated in full. The block generations are the last region so that the file can grow when the disk is expanded. The space for that is reserved before the backup job starts, and the added blocks are recorded as changed. A map is only created or expanded if enough space remains for QEMU to store the bitmaps at shutdown and for the TPM state.

The header is written last during a merge, after the generations are flushed to storage. An interrupted merge leaves a valid map, because the blocks that were already updated are also set in the live bitmap.

Generations are reused after 65,535 checkpoints (i.e., roughly seven years of hourly backups, or 45 days with a backup every minute). The oldest checkpoint is then replaced and can no longer be used as a base. Generations are compared by how many checkpoints ago they were assigned, not by their number, so a reused number still counts as later than the ones before it. A block that was last written more than 65,535 checkpoints ago can be reported as changed again, which makes a backup larger but never incomplete.

Every format version released since beta remains readable. A map with an unknown version, or with a header that does not match the size of the file, is discarded and created again by the next backup.

### Push mode

libvirt only exposes the frozen bitmap in pull mode. Push backups therefore also run as a pull job, with virt-launcher reading the data over NBD and writing the QCOW2 images to the target PVC. This also allows push backups from a base that no longer has a bitmap, which libvirt's push job does not support. The images have the format described in VEP 25, except that incremental images do not reference a backing file. Changed blocks that read as zero are stored as zeroes, since older data would otherwise reappear after a rebase.

A pull job needs scratch space for blocks that the guest overwrites during the backup. In push mode, this space is taken from the target PVC. A backup therefore needs room for its images and for all blocks that are overwritten in the meantime, which is up to twice the size of the disks for a full backup. For push backups, the default of `targetPvcSizePercent` for [automatically provisioned PVCs](../auto_provision_pvc.md) is raised to 220. virt-launcher monitors the free space and cancels the backup before the PVC is full. If the guest fills the remaining space first, the VM is paused with an I/O error.

### Offline backup

The export pod of an offline backup ([VEP 401](../401-offline-incremental-backup/offline-incremental-backup.md)) mounts the VM state PVC and applies the same logic to the persisted bitmaps. Offline backups differ from VEP 401 in two ways.

- Any number of incremental backups can be taken while the VM is stopped, and each creates a checkpoint, with or without a tracker.
- The live bitmap is retained, even if no tracker refers to its checkpoint.

### Migration

QEMU transfers the dirty bitmaps during live migration, but not the change maps. If the VM state PVC is shared, the target uses the same maps. Otherwise, virt-launcher sends them to the target before the migration starts, over an additional channel of the migration proxy with the same TLS settings as the existing ones. The maps cannot change in the meantime, because the migration only starts once a running backup and its merge have ended. The target only uses maps that it received completely. If the transfer fails or stalls, the migration proceeds and the next backup creates new maps.

The state PVC of the target is created at least as large as that of the source, so that the maps fit even if the source was expanded.

During volume migration, the bitmaps and the change map of a volume are transferred together with its data. If the map cannot be transferred, it is discarded and created again by the next backup.

### Known limitations

- QEMU only persists bitmaps on a clean shutdown. If it is killed, for example by a node failure, the writes since the last merge are unknown. No earlier checkpoint can serve as a base anymore, and the next backup is full.
- Restoring a disk underneath its VM, as with an instant restore or a `VirtualMachineRestore` with the `InPlace` policy, invalidates all earlier checkpoints. Until this is handled by KubeVirt (see [Beta](#beta)), disks have to be restored to a PVC with a new name, which starts a new history.
- A disk whose map does not fit on the VM state PVC behaves as in VEP 25, and an event is emitted. If the map of an expanded disk no longer fits, its history is retained but cannot be used until the PVC is expanded.

### Risks and mitigations

| Risk | Mitigation |
| --- | --- |
| A push backup to slow storage exceeds the memory limit of the compute container, which kills the VM. | The images are written with direct I/O and a fixed amount of buffer memory, which is part of the memory overhead of virt-launcher. |
| The transfer of the maps delays a node drain. | The transfer is limited in time, and the migration proceeds without the maps. |
| A compromised virt-launcher provides a manipulated map to the export pod or the migration target. | The sizes in the header are checked before the map is used. A migration target only accepts maps of its own disks, up to their expected size. |

## API Examples

```go
type VirtualMachineBackupSpec struct {
	// FromCheckpoint is the checkpoint of an earlier successful backup of the same VM to base this backup on.
	// Defaults to the latest checkpoint of the source tracker. A volume whose
	// changes since that checkpoint are not known is backed up in full.
	// +optional
	// +kubebuilder:validation:MinLength=1
	FromCheckpoint *string `json:"fromCheckpoint,omitempty"`
}

type BackupVolumeInfo struct {
	// Reason explains why the volume was backed up in full although the backup had a base.
	// +optional
	Reason string `json:"reason,omitempty"`
}
```

The backup of March 3 was lost, so the next backup is based on March 2. `datadisk` was hotplugged on March 3 and falls back to full.

```yaml
apiVersion: backup.kubevirt.io/v1beta1
kind: VirtualMachineBackup
metadata:
  name: daily-0304
  namespace: ns1
spec:
  source:
    apiGroup: backup.kubevirt.io
    kind: VirtualMachineBackupTracker
    name: my-tracker
  mode: Pull
  pvcName: backup-scratch-pvc
  tokenSecretRef: my-token
  fromCheckpoint: daily-0302-2027-03-02_01-00-00
status:
  checkpointName: daily-0304-2027-03-04_01-00-00
  includedVolumes:
    - volumeName: rootdisk
      type: Incremental
    - volumeName: datadisk
      type: Full
      reason: UnknownCheckpoint
```

## Alternatives

### Retain a bitmap per checkpoint

This requires no new file format and uses less space for a small number of checkpoints (about 10 on a 1 TiB disk). Rejected because the number of bitmaps adds up across trackers, so the VM state PVC cannot be sized in advance, and QEMU loses bitmaps that it has no space to store at shutdown. Every bitmap also consumes memory and is updated on guest writes. Limiting the number of checkpoints per VM would bound the cost, but brings back the full backups that this VEP is meant to avoid.

### Combine the changes in the backup software

A vendor can store the changed blocks of every backup and combine them. Rejected because every vendor would have to implement it, losing one list breaks the history, and it is not possible in push mode.

### Manage the bitmaps through libvirt or QEMU

libvirt has no API to export or import bitmaps. Using QMP directly would taint the domain.

### Keep libvirt's push job for the latest checkpoint

This would avoid the additional space on the target PVC. Rejected because the map cannot be updated from a push job, and backups from older checkpoints would need a second implementation anyway.

## Does it belong to core KubeVirt?

Yes. The maps are updated as part of every backup, are stored on the VM state PVC, and have to follow the VM across restarts and migrations. An external controller has no access to the VM state PVC of a running VM. A plugin ([VEP 190](../../../sig-compute/190-kubevirt-structured-plugins/vep.md)) would need hooks into the backup, cleanup and migration flows.

## Scalability

### Storage overhead

The VM state PVC needs up to 75 MiB per TiB of disk. This consists of 33 MiB of overlay metadata, a 32 MiB change map, up to 8 MiB of bitmaps (including the second copy that QEMU needs while storing them) and up to 2 MiB for the list of changed blocks. Another 5 MiB are needed for each disk, and 10 MiB for the TPM and EFI state. The default PVC of 522 MiB fits five disks of 500 GiB, which require about 220 MiB, or a single disk of about 5.5 TiB. Larger VMs need a larger PVC, see [VEP 312](../../312-declarative-vmstate/vep.md).

### Performance

Between backups, QEMU maintains a single bitmap per disk, regardless of the number of trackers and earlier backups. A backup rewrites only the parts of the map that changed.

If a node is drained, each of its VMs with a non-shared VM state PVC also transfers its maps, which is 34 MiB for a 1 TiB disk and small compared to the memory of the guest.

There are no additional watches or periodic API calls. An event is emitted when a map does not fit.

## Update/Rollback Compatibility

Trackers remain incremental after an update, because their `latestCheckpoint` still has a bitmap. VMs that were started before the update keep running with the older virt-launcher, which does not create change maps. `fromCheckpoint` then only works for checkpoints that still have a bitmap, and no `reason` is reported. The maps are created by the first backup after the VM was restarted or migrated to the updated virt-launcher. A live migration to an older virt-launcher discards them.

An older virt-controller, which can still be active during an update, ignores `fromCheckpoint`. It uses the `latestCheckpoint` of the tracker, which is the wrong base, or performs a full backup if there is no tracker. The field should therefore only be used once the update is complete. Vendors that support multiple KubeVirt versions should create backups with `fieldValidation=Strict`, so that versions without the field reject them.

Push backups require more space on the target PVC once the feature gate is enabled, see [Push mode](#push-mode).

If the feature gate is disabled, backups with `fromCheckpoint` are rejected and the maps are no longer updated. Trackers whose bitmap was already deleted get one full backup.

## Functional Testing Approach

Unit tests cover the format of the map, the selection of the base, the cleanup, and interrupted merges and transfers. Integration tests cover the validation of `fromCheckpoint`.

Functional tests verify that an earlier backup combined with the changes of the new one matches the current content of the disk, in the following scenarios.

- Backups from the first, an intermediate and the latest checkpoint, in push and pull mode.
- Backups after a VM restart, of a stopped VM, and alternating between online and offline.
- Multiple trackers on the same VM, and backups without a tracker.
- Live migration with a shared and a non-shared VM state PVC, and volume migration.
- Backup from an older base after a failed backup and after a failed merge.
- Fallback to full with the correct reason after QEMU was killed, with an unreadable map, and for a hotplugged disk.
- Insufficient space on the VM state PVC, including for an expanded disk, and recovery after the PVC is expanded.
- Cancellation of a push backup when the target PVC runs out of space.
- Disabling and re-enabling the feature gate.

## Implementation History

- 2026-09-10: VEP merged ([#400](https://github.com/kubevirt/enhancements/pull/400)).
- 2026-12-29: VEP updated to use change maps.

## Graduation Requirements

### Alpha

- [ ] `IncrementalBackupHistory` feature gate, which depends on `IncrementalBackup` and, for stopped VMs, on `OfflineIncrementalBackup`
- [ ] `fromCheckpoint` for push and pull backups of running and stopped VMs
- [ ] Fallback reason per volume
- [ ] Transfer of the change maps during live migration and volume migration
- [ ] Cleanup of bitmaps that are covered by the change maps
- [ ] Bounded memory usage of push backups, included in the memory overhead of virt-launcher

### Beta

- [ ] Support for instant and in-place restore, where restoring a disk or the VM state PVC resets the changed block tracking
- [ ] Push throughput of at least 90% of libvirt's push job on the same storage
- [ ] User guide documentation, including the sizing of the VM state PVC and of the target PVC in push mode
- [ ] Feedback from at least one backup vendor

#### On-By-Default Readiness

- [ ] No known data consistency issues
- [ ] Update test that verifies that existing trackers remain incremental
- [ ] Metric for disks without a change history

### GA

- [ ] One release in beta without incompatible changes to the API or the format of the change map
- [ ] Removal of the feature gate
