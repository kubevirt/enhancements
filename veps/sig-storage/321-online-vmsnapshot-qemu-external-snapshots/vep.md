# VEP #321: Online VMSnapshot Using QEMU External Snapshots

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.10
- This VEP targets beta for version: v1.11
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [x] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements]: https://github.com/kubevirt/enhancements/issues/321
- [x] (R) Alpha target version is explicitly mentioned and approved
- [x] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved


## Overview

This VEP introduces a new VMSnapshot flow that uses a QEMU external snapshot
transaction to atomically establish the snapshot point at the libvirt level in
sub-millisecond time, unfreeze the guest immediately, then take CSI
VolumeSnapshots of the now-read-only base images asynchronously while the VM
runs normally. After CSI snapshots are complete, block-commit the overlays back
into the base images and clean up. The existing VMSnapshot flow remains
unchanged and serves as the default.

The current online VMSnapshot flow keeps the VM frozen while CSI snapshots are
taken, making the freeze duration entirely dependent on CSI driver speed and
Kubernetes snapshot infrastructure throughput. This new flow makes the freeze
duration independent of CSI driver speed, disk count, or Kubernetes API
throughput.


## Motivation

The online VMSnapshot flow freezes the guest filesystem and creates
CSI VolumeSnapshots for each of the VM's disks. The VM stays frozen until all
snapshots have their `CreationTime` set, meaning the freeze duration depends
entirely on how fast the CSI driver and the Kubernetes snapshot infrastructure
can process the requests. Even for a single disk, a slow CSI driver can exceed
acceptable freeze times. For VMs with multiple disks, tuning the
external-snapshotter's `--kube-api-qps`/`--kube-api-burst`/`--worker-threads` can
reduce the Kubernetes API throttling overhead, but even with optimal settings the
bottleneck moves to the CSI driver and storage layer, which KubeVirt has no control
over. This creates several problems:

### 1. Windows VSS hard timeout

Windows has a [non-configurable 10-second limit](https://learn.microsoft.com/en-us/windows/win32/vss/overview-of-processing-a-backup-under-vss)
on how long the filesystem can be held frozen during shadow copy creation. When
this limit is exceeded, the VSS provider returns
[`VSS_E_HOLD_WRITES_TIMEOUT` (0x80042314)](https://support.microsoft.com/en-us/topic/time-out-errors-occur-in-volume-shadow-copy-service-writers-and-shadow-copies-are-lost-during-backup-and-during-times-when-there-are-high-levels-of-input-output-69abf5d3-eadd-9a9a-416a-d1a5752dbef4),
VSS writers enter Failed state, and the snapshot is crash-consistent rather
than application-consistent. If the CSI
driver or Kubernetes snapshot infrastructure takes more than 10 seconds to
process the snapshots, the freeze window exceeds this limit.

### 2. Long freeze is dangerous on any OS

Even without the Windows 10-second limit, keeping a filesystem frozen for
extended periods is harmful on Linux as well:

- **`fsfreeze` is designed for brief use**: intended for the short window
  needed to take a storage-level
  snapshot (typically <100ms for LVM/dm snapshots). Holding it for extended
  periods while waiting for CSI round-trips is far outside the intended use case.
- **Application disruption**: applications running inside the VM (databases,
  web servers, etc.) experience blocked I/O during the freeze. This
  can cause client disconnects, replication lag, and service interruptions,
  especially for latency-sensitive workloads commonly migrated to KubeVirt.

A snapshot operation should not keep the guest frozen while waiting for
external infrastructure (CSI drivers, Kubernetes controllers) to respond.
The freeze should only last as long as the hypervisor-level snapshot point
needs to be established.


## Goals

- Reduce the VM freeze window during snapshot to sub-second, regardless of
  CSI driver latency or number of disks
- Make VMSnapshot work reliably for Windows VMs without exceeding the
  VSS 10-second limit
- Restore from snapshots taken with the new flow works identically to today -
  the VolumeSnapshot CRs produced are the same, no changes to the restore path

## Non Goals

- Replacing CSI VolumeSnapshots with a different snapshot mechanism. We still
  use CSI VolumeSnapshots for the actual storage-level snapshot
- Offline VM snapshots. This VEP focuses on online (running) VM snapshots
- Incremental backup integration. CBT/incremental backup is a separate feature
  ([VEP #25](https://github.com/kubevirt/enhancements/blob/main/veps/sig-storage/25-incremental-backup/vep.md))
  that coexists with this proposal
- Backup vendor integration. External backup providers (Velero, Kasten) that
  manage their own CSI snapshots currently use freeze/unfreeze hooks. Exposing
  the libvirt-level snapshot to these vendors via a dedicated CRD
  (e.g. `VirtualMachineSnapshotRequest`) could be addressed in a follow-up VEP
- Memory state capture. QEMU external snapshots can also save the full VM
  state (memory, CPU, devices) alongside disk snapshots, enabling exact
  restore to the running state. This could also be addressed in a follow-up VEP


## Definition of Users

- **VM owners:** Users who create VMSnapshots of their running VMs, especially
  VMs where the CSI driver or disk count causes the freeze to exceed acceptable
  durations
- **Cluster administrators:** Operators who manage KubeVirt and need to
  understand the new snapshot flow for troubleshooting


## User Stories

As a Windows VM owner, I want to take a VMSnapshot without VSS writers failing
so that my backups are application-consistent and I can migrate from VMware
to KubeVirt

As a Linux VM owner running a database, I want the snapshot freeze window to
be as short as possible so that my database connections don't time out and my
application doesn't experience visible hangs during snapshot

As a VM owner who snapshots regularly, I want VMSnapshot to work reliably
regardless of how many disks the VM has or how fast the CSI driver is so that
I can take snapshots without worrying about freeze timeouts or guest application
disruption


## Repos

- [kubevirt/kubevirt](https://github.com/kubevirt/kubevirt)


## Design

### Current flow (what changes)

```
Phase 1: Freeze guest filesystem (QEMU guest agent)
Phase 2: Create N VolumeSnapshot CRs
Phase 3: Wait for all CreationTime to be set - VM stays frozen
Phase 4: Unfreeze guest filesystem
```

### New flow

The new flow is enabled by setting `spec.snapshotMode: External` on the
VMSnapshot. If not set, the default is `Direct` (current flow). See
[API Examples](#api-examples) for all new fields.

```
Phase 0: Create scratch PVC, hotplug as UtilityVolume
Phase 1: Freeze -> QEMU transaction (all disks, atomic, ~20ms) -> Unfreeze
Phase 2: Create N VolumeSnapshot CRs (VM is unfrozen, no time pressure)
Phase 3: Block-commit overlays back to base images
Phase 4: Cleanup scratch volume
```

Freeze duration is sub-second regardless of disk count.

External mode needs a running VM. A VM with a `lun` disk or a writable
`shareable` disk is rejected, since libvirt cannot put an overlay on those.

### Phase 0: Scratch volume setup

Before taking the snapshot, the snapshot controller:

1. Creates a PVC (`snap-scratch-{content-uid}`) sized to hold qcow2 overlay files
   for all disks during the overlay window. The scratch PVC inherits the
   storage class from the VM's first disk. The size can be set explicitly
   via `spec.overlayScratchSize`
   on the VMSnapshot. If not configured, a default size is used
   (see [Scalability](#scalability) for details).
2. Hotplugs the PVC as a UtilityVolume to the VMI via JSON patch on
   `spec.utilityVolumes` (same mechanism as [VEP #90 Utility Volumes](https://github.com/kubevirt/enhancements/blob/main/veps/sig-storage/90-utility-volumes/vep.md),
   same pattern as the incremental backup push-target PVC in [VEP #25](https://github.com/kubevirt/enhancements/blob/main/veps/sig-storage/25-incremental-backup/vep.md)).
3. Adds a Kubernetes finalizer `snapshot.kubevirt.io/overlay-protection`
   on the scratch PVC to prevent its deletion while overlays are active.
4. Waits for the volume to reach `VolumeReady` or `HotplugVolumeMounted` status.

### Phase 1: QEMU atomic snapshot (overlay creation)

Once the scratch volume is mounted, the snapshot controller calls a new
`ExternalSnapshot` RPC on the VMI. The call is idempotent (on retry,
detects existing overlays and returns success). Inside virt-launcher:

```go
dom.FSFreeze(nil, 0)
dom.CreateSnapshotXML(snapshotXML,
    DOMAIN_SNAPSHOT_CREATE_DISK_ONLY |
    DOMAIN_SNAPSHOT_CREATE_ATOMIC |
    DOMAIN_SNAPSHOT_CREATE_NO_METADATA)
dom.FSThaw(nil, 0)
```

This is a single [`virDomainSnapshotCreateXML`](https://libvirt.org/html/libvirt-libvirt-domain-snapshot.html#virDomainSnapshotCreateXML)
call that sends one QEMU `transaction` QMP command
containing a [`blockdev-snapshot`](https://qemu-project.gitlab.io/qemu/interop/live-block-operations.html)
action for every snapshotable disk. QEMU executes them all atomically in
sub-millisecond time. Non-snapshotable disks (cloud-init, ephemeral) are
marked with `snapshot='no'` in the XML.

Without a guest agent, External mode skips the freeze. The snapshot is
crash-consistent, with all disks at the same point in time (`NoGuestAgent`).

After this call:
- The original disk images (disk.img / block devices) are **read-only** - the
  snapshot point
- New VM writes go to qcow2 overlay files on the scratch volume
- The VM is unfrozen and running normally

On Windows, VSS signals applications that the backup is complete on thaw.
Since the guest is now unfrozen before Phase 2, this may happen before the
CSI snapshot is taken.


### Phase 2: CSI VolumeSnapshots

The snapshot controller creates VolumeSnapshot CRs for each PVC - exactly
the same as today. The only difference is that the VM is **unfrozen** during
this phase. The CSI snapshots capture the read-only base images, which contain
the exact frozen-point-in-time data regardless of how long the CSI processing
takes.

**Safety mechanisms:** While the VM is unfrozen during this phase, the overlay
files on the scratch PVC continue to grow with every write. Two mechanisms
prevent the scratch PVC from filling up:

- **Overlay usage monitoring:** virt-launcher monitors the scratch PVC
  in the background. If usage crosses a certain threshold (for example 70%),
  it triggers block-commit to merge all overlays back to base. The snapshot
  controller always marks the VMSnapshot as Failed in this case.
  A snapshot counts as taken only after virt-launcher confirms that the
  overlays were still in place.

  If QEMU hits ENOSPC before the monitor reacts, the VM pauses with an I/O
  error. The block-commit still succeeds since it reads from overlay and
  writes to base. The VM experiences no I/O during the pause window but
  resumes once disks are back on base with no data loss.

- **Timeout:** Phase 2 is bounded by the VMSnapshot's existing
  `FailureDeadline` (default: 5 minutes, configurable per-snapshot). If any
  VolumeSnapshot has not received its `CreationTime` within this deadline,
  the same abort flow is triggered.

### Phase 3: Block-commit

After all VolumeSnapshots have `CreationTime` set, the snapshot controller
calls a new asynchronous `CommitSnapshot` RPC on the VMI. Inside
virt-launcher, for each disk:

1. **Check state**: Is the VM writing to the snapshot overlay for this disk?
   If already back on the base image, skip (idempotent). Is there an
   existing block job? Resume waiting instead of starting a new one.
2. **Start commit**: `dom.BlockCommit(disk, "", "", 0, ACTIVE)` ([ref](https://libvirt.org/kbase/merging_disk_image_chains.html))
3. **Wait for READY**: libvirt's block job event reports it, after QEMU's
   [`BLOCK_JOB_READY`](https://libvir-list.redhat.narkive.com/KKDmcDw5/libvirt-rfc-exposing-ready-bool-of-query-block-jobs-or-qmp-block-job-ready-event) event.
   If the commit does not converge within 4 minutes (guest writes outpacing
   the commit), the VM is paused to let it reach READY, then resumed after
   the pivot. A disk that is not ready after 5 minutes fails the commit.
4. **Pivot**: The overlay is retired (renamed) first, then
   `dom.BlockJobAbort(disk, PIVOT)`. The retired file is removed after the
   pivot.
5. **Verify**: Read domain XML and confirm the disk source is back on the
   original base image. If still on overlay, return error - do NOT proceed
   to cleanup.

After ALL disks are committed and verified, a final check reads the full
domain XML and confirms every disk source is back on the base image.

The block-commit is idempotent and resumable: already committed disks are
skipped, active block jobs from a previous attempt are resumed. After all
disks are committed, the domain XML is verified to confirm every disk is
back on the base image before proceeding to cleanup. If commit fails, the
scratch PVC is preserved (finalizer prevents deletion) and the controller
requeues for retry.

### Phase 4: Cleanup

Once all disks are back on their base images:
- Detach the utility volume via JSON patch
- Remove the finalizer from the scratch PVC
- Delete the scratch PVC

### New flow sequence diagram

```mermaid
sequenceDiagram
    actor User
    participant SC as Snapshot Controller
    participant VH as virt-handler
    participant VL as virt-launcher
    participant QEMU
    participant CSI

    User->>SC: Create VMSnapshot

    Note over SC,VL: Phase 0: Scratch Volume Setup
    SC->>SC: Create scratch PVC + finalizer
    SC->>VH: Hotplug as UtilityVolume
    VH->>VL: Mount scratch volume
    VL-->>SC: Volume Ready

    Note over SC,QEMU: Phase 1: Atomic Snapshot
    SC->>VH: ExternalSnapshot RPC
    VH->>VL: gRPC
    VL->>QEMU: FSFreeze
    QEMU-->>VL: OK
    Note over VL,QEMU: FS FROZEN
    VL->>QEMU: CreateSnapshotXML (DISK_ONLY | ATOMIC)
    Note over QEMU: QEMU transaction:<br/>all disks switched to<br/>overlay in ~20ms
    QEMU-->>VL: OK
    VL->>QEMU: FSThaw
    QEMU-->>VL: OK
    VL-->>SC: OverlaySnapshotActive=True (disk.img read-only, overlays active)

    Note over SC,CSI: Phase 2: CSI VolumeSnapshots (VM unfrozen)
    Note over VL: VM running normally,<br/>writes go to overlays
    SC->>CSI: Create VolumeSnapshot per PVC
    Note over CSI: disk.img is read-only,<br/>content frozen in time
    CSI-->>SC: All VolumeSnapshot CreationTimes set

    Note over SC,QEMU: Phase 3: Block-Commit
    SC->>VH: CommitSnapshot RPC
    VH->>VL: gRPC

    loop For each disk
        VL->>QEMU: BlockCommit (overlay to base)
        Note over QEMU: Sync overlay data<br/>into base image
        QEMU-->>VL: BLOCK_JOB_READY
        VL->>QEMU: BlockJobAbort(PIVOT)
        QEMU-->>VL: OK
        VL->>VL: Verify disk back on base
    end

    VL->>VL: verifyAllDisksOnBase()
    VL-->>SC: OverlaySnapshotActive=False (all disks back on base images)

    Note over SC,VH: Phase 4: Cleanup
    SC->>VH: Detach UtilityVolume
    SC->>SC: Remove finalizer, delete scratch PVC

    SC-->>User: Snapshot Ready
    Note over User,CSI: VolumeSnapshot CRs identical to current flow
```

### Overlay state tracking

Virt-launcher reports the state of the overlays on the VMI as the
`OverlaySnapshotActive` condition. It is `True` from Phase 1 until every disk
is back on its base image (Phase 3). Only set during external snapshots, the
existing flow is unaffected. The condition is checked by:

- **Migration**: blocks `startMigration()` - the overlay references the
  base image on the source node which would not exist on the target
- **Backup**: blocks `BackupVirtualMachine()` - concurrent backup and
  snapshot overlay operations would conflict
- **Volume unplug**: blocks `removeVolumeRequestHandler()` - unplugging a
  disk with an active overlay would orphan the overlay
- **Volume migration**: blocks live storage migration - both operations
  freeze the backing chain and cannot run concurrently on the same disk
- **Disk resize**: skips resize in `syncDisks()` - resizing during overlay
  could cause size mismatch between overlay and base

When the VM or the VMSnapshot goes away while the condition is `True`:

- **VM stop or restart**: the overlays are committed during the graceful
  shutdown. What is left is recovered when the VM starts again (see
  [Crash recovery](#crash-recovery))
- **VM deletion**: the overlays are committed during the graceful shutdown,
  as on stop. What is left is discarded, with a
  `SnapshotOverlayDataDiscarded` warning event, since PVCs that outlive the
  VM can then miss the latest writes
- **VMSnapshot deletion**: the overlays are committed first

A VMSnapshot fails when its VM stops or is deleted before all VolumeSnapshots
have `CreationTime` set.

### Persistent VM state (TPM and EFI)

The VM state PVC holds the TPM and EFI NVRAM state and is part of the
snapshot. In External mode the guest is unfrozen right after the QEMU
transaction, before the VolumeSnapshots are taken. The disks stay still
because of their overlays, but the state PVC is not a disk and has no
overlay. It can still change while it is snapshotted, so its snapshot can be
from a later moment than the disks.

To capture it at the freeze point as well:

1. In Phase 1, together with the QEMU transaction, virt-launcher copies the
   state to a per-snapshot directory on the same volume.
2. The VolumeSnapshot of the state PVC is taken in Phase 2 like any other,
   and contains that copy.
3. Once all VolumeSnapshots have `CreationTime` set, the copy is removed
   from the live volume.
4. A VM restored from the snapshot starts from the copy, which virt-launcher
   moves into place before the domain starts. A copy is never used on the
   volume it was taken on.

The mechanism may change during implementation.

### Crash recovery

If the VMI crashes or the pod is evicted while overlays are active (Phase 1
through Phase 3), the latest guest writes exist only in the overlays on the
scratch PVC, and a commit that was running may have updated only some base
images. A snapshot operation should not cause data loss beyond what a normal
crash would cause, so the VM does not start on its base images. The scratch
PVC stays protected by its finalizer, and the VM gets the
`ManualRecoveryRequired` condition with reason `UncommittedOverlays`.

Starting the VM recovers the overlays:

1. The VM controller finds the protected scratch PVC of the VM and checks
   that every volume still uses the PVC its overlay was taken of. It creates
   the VMI, then patches the scratch PVC onto it as a utility volume.
2. Virt-handler gates domain creation on `hotplugVolumesReady()` until
   the scratch PVC is mounted.
3. Virt-launcher validates every overlay on the scratch volume against its
   base image and starts the domain on the overlays. After a crash in the
   middle of the commit, some disks are already back on their base image.
   Their overlays were retired (renamed) before the switch, so those disks
   start on their base image.
4. The overlays that remain are committed with the block-commit of Phase 3,
   while the VM runs. The snapshot controller then cleans up as in Phase 4
   and clears the condition.

If the check in step 1 fails (the scratch PVC is gone or being deleted, or a
volume of the VM now uses another PVC), the VM stays stopped. The ways out
are to restore a completed snapshot, or to commit the overlays manually with
`qemu-img commit` and set the `snapshot.kubevirt.io/overlays-committed`
annotation on the VM to the UID of the scratch PVC.

If a crash happens during Phase 2, the snapshot controller checks if all
VolumeSnapshots have `status.creationTime`, and fails the VMSnapshot if any
are incomplete. A crash during Phase 3 does not require failing the snapshot
since all CSI snapshots are already complete by that point.
If the VMSnapshot completed successfully, a VMRestore can recover the VM to
the snapshot point.

### Restore (unchanged)

The VolumeSnapshot CRs produced by the new flow are identical to what the
current flow produces - they capture the same disk.img content at the same
frozen point-in-time. The restore controller creates PVCs from these
VolumeSnapshots the same way it does today. No changes to the restore path.

## API Examples

### VMSnapshot with external snapshot enabled

```yaml
apiVersion: snapshot.kubevirt.io/v1beta1
kind: VirtualMachineSnapshot
metadata:
  name: my-snapshot
spec:
  source:
    apiGroup: kubevirt.io
    kind: VirtualMachine
    name: my-windows-vm
  snapshotMode: External        # optional, defaults to Direct (current flow)
  overlayScratchSize: "8Gi"       # optional, overrides default scratch size
```

### VMI condition during overlay snapshot

```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachineInstance
metadata:
  name: my-windows-vm
status:
  conditions:
  - type: OverlaySnapshotActive
    status: "True"
    reason: OverlaysReady
    lastTransitionTime: "2026-05-28T12:00:00Z"
```

### VMSnapshotContent status after external snapshot

```yaml
apiVersion: snapshot.kubevirt.io/v1beta1
kind: VirtualMachineSnapshotContent
metadata:
  name: vmsnapshot-content-my-snapshot
status:
  snapshotMode: External          # new field, set at creation
  readyToUse: false
  volumeSnapshotStatus:
  - volumeSnapshotName: vmsnapshot-my-snapshot-disk-0
```

The `snapshotMode` field indicates how the snapshot was taken. `"External"`
means QEMU external snapshots were used (overlay-based flow). `"Direct"` means
the standard CSI-only flow was used (freeze and snapshot the active disk).

### Scratch PVC with finalizer

```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: snap-scratch-a1b2c3d4
  finalizers:
  - snapshot.kubevirt.io/overlay-protection
spec:
  accessModes: [ReadWriteOnce]
  resources:
    requests:
      storage: 6Gi
```

The scratch PVC name includes the VMSnapshotContent UID to avoid
collisions on delete and recreate of the same VMSnapshot name.


## Alternatives

### Push-mode backup to separate PVC

Instead of switching VM disks to overlays, use KubeVirt's existing push-mode
backup API (which uses `virDomainBackupBegin` under the hood) to copy
consistent point-in-time disk data to separate target PVCs. QEMU preserves
old blocks before overwriting them while a background job copies the data
out. The snapshot controller would then take CSI VolumeSnapshots of those
target PVCs and attach them to the VMSnapshot.

If the target PVCs are kept persistently and combined with CBT (Changed Block
Tracking), the first VMSnapshot of a VM performs a full copy of every disk to
the target PVCs, but any subsequent VMSnapshot of the same VM only copies the
blocks that changed since the last snapshot.

**Pros:**
- No overlays on the live disk chain, no block-commit, no live merge risk
- Avoids the complexity of managing overlay lifecycle entirely
- If target PVCs are kept persistently and combined with CBT, subsequent
  snapshots only push the delta (changed blocks), making them fast

**Cons:**
- Without persistent target PVCs, every snapshot requires a full data copy
  of every disk, which can be heavy I/O for large VMs and take minutes to
  hours
- With persistent target PVCs, the full copy only happens once, but requires
  2x permanent storage (a full-size target PVC per disk for the lifetime of
  the VM)
- Additional PVC management complexity (sizing, lifecycle, storage class)
- Uses the backup API (`virDomainBackupBegin`) for snapshot purposes,
  conflating two APIs that are intentionally kept separate in libvirt/QEMU

### Tuning external-snapshotter parameters

Increase `--kube-api-qps`, `--kube-api-burst`, and `--worker-threads` on
the external-snapshotter sidecar to reduce Kubernetes API throttling during
multi-disk snapshot creation.

**Pros:**
- No code changes in KubeVirt
- Can meaningfully reduce the freeze window for multi-disk VMs where API
  throttling is the bottleneck

**Cons:**
- Only addresses the Kubernetes API overhead, not the CSI driver latency.
  Once throttling is eliminated, the bottleneck moves to the storage layer
  which KubeVirt has no control over
- A single slow CSI driver can still exceed the VSS 10-second limit
  regardless of tuning
- Requires cluster-level configuration changes that may not be feasible
  in all environments
- Does not solve the fundamental problem: the VM stays frozen while
  waiting for external infrastructure


## Scalability

- **Scratch PVC sizing.** Users can set `spec.overlayScratchSize` on the
  VMSnapshot to control the scratch PVC size directly. If not set, the
  following default calculation is used:

  ```
  min(FailureDeadline × 125Mi/s × 2, total_disk_size × 1.1)
  ```

  The calculation is based on two bounds:

  1. **Write-rate estimate** (`FailureDeadline × 125Mi/s × 2`): the qcow2
     overlay only stores blocks that the VM actually writes during the
     overlay window (new writes are redirected to the overlay, the base
     image is untouched). `FailureDeadline` is the VMSnapshot's existing
     `spec.failureDeadline` (default: 5 minutes, configurable per-snapshot).
     125Mi/s is a conservative estimate of maximum sustained write throughput,
     and `× 2` is a safety margin to account for write bursts.

  2. **Disk capacity cap** (`total_disk_size × 1.1`): `total_disk_size` is the
     sum of all snapshotable disk virtual sizes. The overlay can never exceed
     this, since writes are bounded by the guest's addressable space, plus
     extra 10% for metadata.

  For example, a VM with 10 × 10Gi disks and default 5-minute deadline:
  `min(5min × 125Mi/s × 2, 100Gi × 1.1) = min(~73Gi, 110Gi) = ~73Gi`.
  A small VM with 2 × 5Gi disks: `min(~73Gi, 11Gi) = 11Gi` (capped by
  total disk size + metadata).

- The QEMU transaction takes the same amount of time regardless of disk
  count (sub-millisecond).
- Block-commit time scales with overlay data size, not disk count. Overlay
  size depends on guest I/O activity during the snapshot window.
- All overlay files reside on a single scratch PVC. For VMs with multiple
  disks under heavy parallel I/O (for example database log + data disks), the
  scratch PVC's I/O throughput could become a bottleneck during the overlay
  window. The impact is bounded by the short duration of the overlay window
  and can be mitigated by using a storage class with higher throughput for
  the scratch PVC.


## Update/Rollback Compatibility

The feature is additive. `snapshotMode` defaults to `Direct`, so the existing
VMSnapshot flow is unchanged with the `ExternalVMSnapshot` feature gate on or
off. With the gate off, an External VMSnapshot is rejected at admission. No
data migration is needed. Completed snapshots are
restorable by any version, since the VolumeSnapshot CRs produced are
standard Kubernetes objects with no format changes. If an external snapshot
is in progress, it should be allowed to finish before rollback. A VM with
uncommitted overlays has to be recovered first (see
[Crash recovery](#crash-recovery)).


## Functional Testing Approach

- End-to-end VMSnapshot with varying disk configurations (root only,
  root + multiple hotplug disks), verifying the full lifecycle: scratch
  volume creation, external snapshot, CSI VolumeSnapshots, block-commit,
  cleanup, and successful restore
- Windows VM testing to verify VSS writers remain stable after snapshot
- Edge case coverage: pod kill during overlay window and during commit,
  concurrent snapshot requests, migration and backup blocked during
  overlay window
- A guest without a guest agent
- TPM and EFI state of the freeze point after a restore


## Implementation History

- v1.10 (Alpha): `ExternalVMSnapshot` feature gate, `snapshotMode` and
  `overlayScratchSize`, scratch volume lifecycle, `ExternalSnapshot` and
  `CommitSnapshot` RPCs, `OverlaySnapshotActive` condition and guards, crash
  recovery.
  [kubevirt/kubevirt#19360](https://github.com/kubevirt/kubevirt/pull/19360),
  [kubevirt/kubevirt#19574](https://github.com/kubevirt/kubevirt/pull/19574)


## Implementation Phases

- External snapshot and block-commit RPCs on VMI, including gRPC
  and virt-launcher implementation
- Scratch volume lifecycle in the snapshot controller (creation, hotplug,
  sizing, finalizer, cleanup)
- Snapshot controller integration
- Edge case guards and overlay state tracking (migration, backup, unplug,
  resize, destroy)
- Testing and hardening (unit, integration, Windows VSS, crash recovery)
- Upstream QEMU RFE for write-blocking mode on block-commit
  ([RHEL-178640](https://issues.redhat.com/browse/RHEL-178640))


## Graduation Requirements

### Alpha

- [x] Behind `ExternalVMSnapshot` feature gate, disabled by default

### Beta

- [ ] Persistent TPM and EFI state is captured at the freeze point
- [ ] Virt-launcher confirms that the overlays were in place before the
      snapshot counts as taken
- [ ] A guest without a guest agent gets a crash-consistent External
      snapshot, without the freeze
- [ ] PVCs that outlive a deleted VM are annotated when its overlays were
      discarded

Revisited after Alpha, unchanged:

- API naming: `snapshotMode` with `Direct` and `External`, and the
  `OverlaySnapshotActive` condition
- One scratch PVC for all overlays, revisited for GA with user feedback
  (see [Scalability](#scalability))
- The `snapshot.kubevirt.io/overlays-committed` annotation as the last step
  of a manual recovery
- On Windows, VSS signals that the backup is complete on thaw, before the
  CSI snapshots are taken (see Phase 1)

#### On-By-Default Readiness

- [ ] With the feature gate on, the Direct flow is unchanged: `snapshotMode`
      defaults to `Direct`, and the existing snapshot and restore tests pass
- [ ] The External functional tests run in a gating lane, none quarantined
- [ ] Freeze window and commit duration measured for multi-disk VMs, and
      recorded in this VEP

### GA

- [ ] Remove feature gate once stable in production with no regressions in
      existing snapshot/restore functionality


