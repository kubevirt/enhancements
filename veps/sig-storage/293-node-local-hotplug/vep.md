# VEP #293: Extend Hotplug APIs and add NodeLocalVolume hotplug

## VEP Status Metadata

### Target releases

-  This VEP targets alpha for version: v1.11
-  This VEP targets beta for version: TBD
-  This VEP targets GA for version: TBD

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [x] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [x] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

This VEP extends volume hotplug by splitting the current monolithic flow into three steps that can be driven independently: **volume delivery**, **volume attach**, and **volume detach**. It adds a second, node-local delivery option next to the existing attachment pod. Attach and detach are shared by both. The VEP does not propose a general delivery plug-in interface. In alpha, the choice between the two options is a fixed branch on the volume source.

Volume delivery is the step the user selects. KubeVirt ships two optional delivery options, and the same attach and detach steps run after either of them:

1. **Attachment pod.** The existing virt-controller path for a hotpluggable PVC or DataVolume. The user opts into it. Turning on node-local hotplug leaves this path in place for volumes that ask for it.
2. **Node-local discover volume.** Optional, behind the `NodeLocalHotplug` feature gate. The empty `discover: {}` slot is added to the VMI spec when it is created. virt-handler watches `/var/lib/kubevirt/discover/<namespace>/<vmi-name>/<vmi-uid>/<volume>` and, as soon as that file is there, publishes it and updates the volume. The publisher detaches it by removing the file from the discover directory (while keeping the backing storage usable) and waits for `status.volumeStatus` to reach `Detached` before tearing down the backing storage. No attachment pod is created.

`AddVolume` and `RemoveVolume` stay. They remain the way a user selects the attachment-pod option.

## Motivation

KubeVirt hotplug today works but is monolithic and Pod-heavy for PVC-backed volumes. The mechanism works by:

1. **Launching an attachment Pod** on the target node, which mounts the PVC so the volume is available on the host.
2. **Manipulating bind mounts on the host** to expose that volume into the `virt-launcher` Pod's mount namespace, since Kubernetes does not allow mutating a Pod's `volumes` spec after creation.
3. **Hotplugging the disk into the VM** via libvirt/QEMU once the volume is visible inside `virt-launcher`.

While this design successfully leverages standard Kubernetes components and reuses as many Kubernetes apis as possible to limit the burden on kubevirt to maintain custom code, the end-to-end flow is hard-wired inside KubeVirt and exposed through a single API surface. Every step — volume delivery, attachment into the VM, and detachment — is driven by the same built-in controllers, which makes it difficult to customize or replace any individual stage for workloads that have specialized requirements.

This VEP proposes an extension of the hotplug APIs that decomposes the current monolithic flow into discrete, independently replaceable stages. Some callers need the attachment pod. Others add an empty discover slot when the VMI is created and let an on-node publisher write a file. virt-handler watches that path and updates the volume as soon as the file is there. The user chooses the delivery option per volume. Attach into `virt-launcher` and the libvirt hotplug stay shared.

## Goals

- Decompose hotplug into three steps: volume delivery, volume attach, and volume detach. A new delivery option reuses attach and detach.
- Let the user choose the delivery option on the volume.
- Keep the attachment-pod flow as an optional delivery option for hotpluggable PVCs and DataVolumes.
- Add an optional node-local discover volume. The empty slot is added when the VMI is created. virt-handler watches the discover path and updates the volume as soon as the file is there.
- Leave the VMI spec free of host paths. A path on the spec remains a `HostDisk`.
- Keep libvirt attach and detach on the existing `syncDisks` path.
- Give node-local publishers a clear detach trigger and an API completion signal (`status.volumeStatus`), so they know when the backing storage is safe to release.

## Non Goals

- Removing the attachment pod for volumes whose delivery option is a hotpluggable PVC or DataVolume.
- Replacing the `AddVolume` / `RemoveVolume` subresources.
- Changing libvirt attach and detach semantics.
- Migrating a VMI that has a discover volume attached. The VMI is non-migratable while any of its discover volumes is not `Pending` or `Detached`. See [Migration](#migration).
- A gRPC API on virt-handler in alpha. See [Alternative B2](#alternative-b2--detach-through-a-node-local-rpc-only).
- Teaching virt-controller how to provision discover disks. Whoever writes the file on the node owns delivery.
- Image formats other than raw. A discover entry is one raw block device or one raw image file. See [Entry format](#entry-format).
- Layered images: qcow2 or any other format with a backing file, a backing chain, or overlays. virt-handler publishes exactly one entry per volume and does not stage any other file into `virt-launcher`.
- Dynamic slots. The number of discover slots is fixed by the VMI spec. A pool of slots is planned for a future release. Until then, bus, serial, cache mode, boot order and the other disk options come only from the slot's `disks:` entry.
- A new API trigger for detach on a discover volume. The spec only declares the slot and never records the attachment, so there is no spec field that means "detach". In alpha the volume owner manages the lifecycle, including repeated attach and detach on the same slot, by adding and removing the file in the discover directory and watching `status.volumeStatus`. Whether an API trigger or explicit detach interface on `virt-handler` is needed is left for beta, together with the edge cases of lifecycling the volume, and this VEP will be revised in the next release.

## Definition of Users

- **Cluster administrators** who hotplug a PVC or DataVolume with today's attachment pod, and who also declare a discover slot on the same VM.
- **On-node publishers** (CSI sidecars, vendor agents, debug tooling) that write a file under the discover path and expect virt-handler to attach it without an attachment pod.
- **Operators** who add an empty discover slot when the VMI is created and let a node-local agent fill it.

## User Stories

* As a user hotplugging a PVC, I want the attachment pod to keep working when node-local hotplug is enabled, so that existing `addvolume` clients stay on the delivery option I selected.
* As an operator, I want to put an empty discover volume and its matching disk on the VM template so they are on the VMI at creation, and have a privileged on-node publisher write a file that virt-handler attaches without an attachment pod.
* As that publisher, I want to trigger detach by removing the discover entry and be told via `status.volumeStatus` when libvirt detach and cleanup have finished, so I never tear down the backing storage while the guest still has it, and the same slot stays ready for the next file.
* As a cluster administrator, I want a VMI to be non-migratable while a discover volume is attached, because the backing disk is managed locally outside KubeVirt and cannot be safely live-migrated without dirty-block synchronization or coordinated target-node staging. An empty slot does not block migration.
* As a KubeVirt developer, I want a new delivery option to plug in at Step 1 (volume delivery) only, so attach and detach do not grow a new code path per volume type.

# Repos

[KubeVirt](https://github.com/kubevirt/kubevirt)

# Design
## High-level Approach

Volume hotplug today is a single, KubeVirt-managed pipeline exposed through one API. Conceptually, however, it breaks down into three independent steps:

1. **Volume delivery** — making the underlying storage available on the target node (today, by launching an attachment Pod that binds the PVC and exposes it on the host).
2. **Volume attach (hot plug)** — surfacing the delivered volume inside the running `virt-launcher` Pod and hotplugging the corresponding disk into the VM via libvirt/QEMU.
3. **Volume detach (hot unplug)** — reversing the above: detaching the disk from the VM, removing it from the `virt-launcher` Pod, and tearing down any delivery resources.

This VEP decomposes that flow into three steps — volume delivery, volume attach, and volume detach — so a delivery option can change on its own and still use the same attach and detach paths. The user selects the delivery option on the volume. The attachment pod stays an optional delivery option for a hotpluggable PVC or DataVolume. A discover volume is the other optional option. The empty `discover: {}` slot is added when the VMI is created. virt-handler watches `/var/lib/kubevirt/discover/<namespace>/<vmi-name>/<vmi-uid>/<volume>` and, as soon as that file is there, updates the volume through the shared attach path. Removing the file from the discover directory runs the shared detach path, and `status.volumeStatus` reports `Detached` once it is safe to release the backing storage. No attachment pod is created for that volume.

### Phase Pipeline

The end-to-end flow is modeled as a three-phase pipeline. Phase 1 (Delivery) is pluggable and may run off-node or on-node; Phases 2 and 3 (Attach / Detach) are the node-local surface introduced by this VEP and run inside `virt-handler`:

```text
+-------------------------------+     +-------------------------------+     +-------------------------------+
| 1. Volume delivery            |     | 2. Volume attach              |     | 3. Volume detach              |
| user-selected, optional       | --> | shared                        | --> | shared core + delivery cleanup|
|                               |     |                               |     |                               |
| Option A: attachment pod      |     | publish into virt-launcher    |     | shared detach:                |
|   hotpluggable PVC / DV       |     | hotplug-disks                 |     |   drop disk from launcher sync|
|   virt-controller             |     |   block: mknod + cgroup       |     |   libvirt DetachDevice        |
|                               |     |   file: bind-mount            |     |   unmount / unlink in launcher|
| Option B: discover volume     |     | overlay into launcher sync    |     |                               |
|   virt-handler watches the    |     | syncDisks -> libvirt attach   |     | delivery-specific cleanup:    |
|   discover path and updates   |     |                               |     |   Option A: delete attach pod |
|   as soon as the file is there|     |                               |     |   Option B: remove entry ->   |
|                               |     |                               |     |     volumeStatus Detached ->  |
|                               |     |                               |     |     publisher releases disk   |
+-------------------------------+     +-------------------------------+     +-------------------------------+
```

In Step 3, detaching the disk from libvirt and cleaning up `virt-launcher` are shared across delivery options, while the detach trigger and backing-storage cleanup mirror the delivery option chosen in Step 1 (Option A deletes the attachment pod; Option B removes the discover entry and releases the backing storage once `status.volumeStatus` reaches `Detached`).

Enabling `NodeLocalHotplug` does not switch every volume onto option B. virt-controller still creates attachment pods for hotpluggable PVCs and DataVolumes. It skips the attachment pod only for volumes the user marked node-local (`discover: {}`, or `hotplugVolume.nodeLocal: true`).

A future delivery option is another way to produce a host path. If that option must skip the attachment pod, it sets `hotplugVolume.nodeLocal`. Attach and detach stay as they are.

### Step 1 — delivery

#### Option A — attachment pod

The user selects this option by hotplugging a PVC or DataVolume, through `AddVolume`, declarative volume hotplug, or `hotpluggable: true` on the volume. virt-controller creates the attachment pod, virt-handler bind-mounts it into `virt-launcher`, and `syncDisks` hotplugs the disk. That sequence is unchanged.

`volumesForAttachmentPod` filters the hotplug list before any pod is created:

- a volume with `discover: {}` is left out
- a volume whose status has `hotplugVolume.nodeLocal: true` is left out
- every other hotplug volume is passed through

With the `NodeLocalHotplug` feature gate off, the filter is a no-op and `discover` volumes are rejected at admission. In alpha, `discover: {}` is only used for node-local hotplug and cannot be used without `NodeLocalHotplug` enabled, because `virt-handler` only runs the discover watcher and node-local catalog when the gate is on.

#### Option B — node-local volume

The user selects this option by adding an empty discover slot to the VM template, so it is on the VMI spec at creation time. The slot is a volume plus a matching disk under `domain.devices.disks`, with the same name. Admission already requires every volume to map to a disk, and that rule covers `discover` too. Bus, serial, and boot order are set on that disk when the VMI is created. The spec never gains a host path.

`AddVolume`, `RemoveVolume`, and declarative volume hotplug apply to hotpluggable PVCs and DataVolumes. They do not add a discover slot to a VMI that is already running. While the VM is running, the publisher creates the file on the node to attach and removes (or moves) it from the discover directory to detach. See [Step 3 — detach](#step-3--detach).

```yaml
domain:
  devices:
    disks:
    - name: nodelocalhotplugvolumes
      disk:
        bus: scsi
volumes:
- name: nodelocalhotplugvolumes
  discover: {}
```

`DiscoverVolumeSource` is empty. virt-handler computes one path and watches it. Until the file is there, the launcher sync omits this disk, so the guest domain does not contain it. As soon as the file is there, virt-handler publishes it into `virt-launcher` and includes that same disk in the sync. The disk on the VMI spec is the one the guest receives.

```text
/var/lib/kubevirt/discover/<namespace>/<vmi-name>/<vmi-uid>/<volume>
/var/lib/kubevirt/discover/<namespace>/<vmi-name>/<vmi-uid>/<volume>.img
```

The virt-handler DaemonSet mounts that directory from the host (`HostPathDirectoryOrCreate`). A publisher writes the data entry to attach and removes (or moves) it from the directory to detach. The publisher does not call virt-handler, and it does not patch the VMI. It does read the VMI: detach completion and failure reasons are in `status.volumeStatus`, so a publisher that tears down backing storage needs `get` on VMIs. See [Step 3 — detach](#step-3--detach).

virt-handler watches that path and updates the volume as soon as it finds the file:

1. On startup it watches the tree and attaches every file it finds.
2. On each VMI reconcile it creates `<namespace>/<vmi-name>/<vmi-uid>/` for the VMI running on this node, and attaches any file it finds there.
3. On `fsnotify` create or rename-in of a matching name (see [Entry format](#entry-format)) it attaches and updates the volume. Staging is owned entirely by the publisher: the volume delivery layer must ensure the entry is complete before it appears at the watched path (for example by preparing it elsewhere or under a dot-prefixed name and renaming it into place) so virt-handler does not need staging or partial-write heuristics in core.
4. On `fsnotify` remove or rename-out of the data entry, it waits a short debounce, then marks the catalog entry detaching and enqueues the VMI. This is the detach trigger. See [Step 3 — detach](#step-3--detach).

The path must be exactly those three components. `.`, `..`, empty segments, and names starting with `.` are ignored. The lookup uses the local VMI cache. A file for an unknown VMI is retried for a short window and then dropped.

##### Entry format

**Which names are requests.** Not every file in the directory is a hotplug request. virt-handler acts only on these names, and only when `<volume>` is declared as a `discover` volume on that VMI:

- `<volume>` or `<volume>.img` — the data entry, which attaches the volume when present and detaches it when removed

Every other name is ignored. It is not attached, not published into `virt-launcher`, and not deleted, and virt-handler logs it once. A file that does not match a declared volume therefore never triggers a hotplug, whether or not its name starts with a dot.

Names starting with `.` are reserved for publisher staging. A publisher writes a file under a dot-prefixed name and renames it into place. This is a documented contract, and virt-handler never publishes a dot-prefixed file.

**Format.** The data entry is raw:

- a block device node, or
- a regular file holding a raw disk image.

The overlay hands the entry to the existing converter as a hotplug volume, and the converter always gives libvirt `driver type='raw'` for it. virt-handler does not detect the format, and it does not read or parse image headers. Bytes in the entry are what the guest sees, one-to-one.

A qcow2 file, or any other image format, is therefore not interpreted. It would show up in the guest as raw bytes with the qcow2 header on it. To catch that mistake, virt-handler rejects a regular file whose first four bytes are the qcow2 magic (`QFI\xfb`). The volume stays `Pending`, nothing is published, and the message carries `reason: UnsupportedImageFormat`. This reads four bytes and trusts nothing else in the file.

**Layered images are not supported in alpha.** A qcow2 backing file path is stored in the image header and is resolved inside the `virt-launcher` mount namespace. virt-handler publishes one entry per volume, so no other layer would be visible to QEMU. Files placed in the discover directory as layers either match a volume name and each become their own hotplug request, or do not match and are ignored and never reach `virt-launcher`. Either way the chain cannot be opened. Nothing in this VEP exposes backing files to `virt-launcher`, so nothing has to clean them up on detach.

A publisher that needs layering does it before publishing, in one of two ways:

- flatten the chain into one raw file (`qemu-img convert -O raw`), or
- present a flat view from the storage layer, for example a thin snapshot, a clone, or a `dm` snapshot, as a raw block device.

While no file has been published yet, status stays `Pending` with message `Waiting for volume <name> to be published on the node`. After a volume is detached, status stays `Detached` until the next file is published. Both `Pending` and `Detached` mean the slot is free for a new file and do not block VMI startup or migration. See [Step 3 — detach](#step-3--detach). The disk is omitted from the launcher sync, so the guest does not see an empty device. A discover volume is not a hotpluggable PVC, so `Pending` does not block VMI startup. The guest boots with that disk left out.

On each reconcile, virt-handler scans the discover path before the domain sync. A file that is already in the VMI's `<vmi-uid>` directory when the VMI starts is published and included in that first sync. A publisher can stage a file once the directory exists, which is after the VMI is scheduled to this node.

A discover volume sets `status.volumeStatus[].hotplugVolume.nodeLocal: true` and leaves `attachPodName` / `attachPodUID` empty. virt-controller does not invent an attachment-pod phase for it. virt-handler owns the phase.

The on-node record of a delivered disk is a `NodeLocalVolume` in a catalog virt-handler keeps at `/var/run/kubevirt-private/node-local-hotplug/<vmi-uid>.json`:

- `name` — volume name on the VMI
- `hostPath` — the discover path virt-handler found
- `identity` — what the data entry was when it was published: file type, device and inode for a regular file, or `rdev` for a block device. virt-handler compares the data entry on disk against it on every scan and event. See [Entry identity](#entry-identity).
- `originalLabel` — the SELinux label the data entry had before virt-handler relabeled it for `virt-launcher`. Restored on detach if the host path is still present; skipped if unlinked.
- `disk` / `volume` — what the launcher sync should see
- `detaching` — set when the data entry has been removed or replaced and the guest disk is not gone yet

The catalog is node-local state. It is not a CRD and it is not written back onto the VMI spec. A host path on the VMI spec is a `HostDisk`.

### Step 2 — attach

Attach starts once delivery has a host path.

For an attachment-pod volume, virt-handler keeps using `hotplugVolumeMounter`: the pod's volume is bind-mounted into the launcher, then `syncDisks` calls libvirt.

For a node-local volume, virt-handler publishes the host path into the launcher Pod's `hotplug-disks` directory. The publisher does not need mount or mknod rights.

| Source | Action inside virt-launcher |
|---|---|
| Block device | `mknod` with the host major/minor, cgroup allow, chown |
| Regular file | bind-mount as `<volume>.img`, chown |

Any other file type, including a directory, a symlink, or a character device, is rejected and never published. See [Entry format](#entry-format).

The VMI object in the API is left as `discover: {}`. virt-handler deep-copies it for the launcher sync and overlays the catalog entry onto that copy only:

- the volume source on the copy becomes a synthetic hotpluggable PVC whose claim name is the volume name, so the existing converter looks in the launcher `hotplug-disks` directory
- that claim is not a PVC in the cluster and is never written back to the API
- the disk from the VMI spec is included
- volumes still waiting, and volumes marked detaching, are left out of the copy

`SyncVirtualMachine` then runs the existing converter and `syncDisks` path. libvirt attach is unchanged.

```mermaid
sequenceDiagram
    participant pub as Publisher
    participant wh as virt-handler watch
    participant cat as node-local catalog
    participant api as apiserver
    participant lh as virt-launcher
    participant lv as libvirt

    pub->>wh: create /var/lib/kubevirt/discover/ns/vmi/uid/nodelocalvolume
    wh->>wh: allowlist check, VMI has discover slot
    wh->>lh: mknod or bind-mount into hotplug-disks
    wh->>cat: Put(hostPath)
    wh->>wh: enqueue VMI
    wh->>lh: SyncVirtualMachine(overlay, spec stays discover)
    lh->>lv: AttachDevice
    wh->>api: volumeStatus phase=Mounted, then Ready
```

A catalog entry with the same host path and the same `identity` that is not detaching is left alone. A second publish of the same file does not stage the device again. A data entry at the same path with a different `identity` is a replacement, not a second publish. See [Entry identity](#entry-identity).

### Step 3 — detach

**Attachment pod.** `RemoveVolume` (or deleting the hotpluggable volume from the VM spec) follows today's flow: virt-controller deletes the attachment pod, virt-handler unmounts the launcher, libvirt detaches the disk, and the volume status is removed once the phase reaches `UnMountedFromPod`.

**Discover.** A discover volume can be detached in two ways:

- **Remove the discover entry (reusable slot).** The slot stays on the spec. Detach starts when the publisher removes the data entry `<volume>` or `<volume>.img`, and `status.volumeStatus` moves to `Detached` so the same slot can be reused for a later file.
- **Delete the discover volume from the VMI spec (plug-once).** When a slot is only expected to be plugged once, removing the `discover` volume (and its matching disk) from the VMI spec is also a valid approach: virt-handler runs the same libvirt detach and launcher cleanup, and virt-controller drops the status entry once the phase reaches `UnMountedFromPod`.

When detaching by removing the discover entry, removing the entry is separate from tearing down the backing storage:

- **Regular file (bind-mounted):** Unlinking the discover entry only removes the directory entry. `virt-launcher`'s bind mount and QEMU's open fd keep the inode alive in the kernel until libvirt detaches and virt-handler unmounts it. An owner that wants to keep the image file after detach moves it out of the discover directory or maintains another hard link.
- **Block device (`mknod`):** Unlinking the discover device node only removes that host-side node. `virt-launcher` has its own independent `mknod` with the same major/minor, so QEMU and libvirt are unaffected as long as the backing block device stays connected.
- **Ordering across multiple volumes:** If multiple discover volumes are attached, the owner controls detach order by the order in which it removes their entries.

1. The publisher removes the discover entry `<volume>` (or `<volume>.img`), while keeping the backing storage usable.
2. virt-handler watching the directory confirms the entry is missing, marks the catalog entry `detaching`, and sets the volume phase to `Detaching` in `volumeStatus`, with `reason: DetachRequested`.
3. The launcher sync copy omits that disk. `syncDisks` issues libvirt `DetachDevice`.
4. After the domain no longer reports the disk, virt-handler removes the mount or device node from `virt-launcher`, revokes the device-cgroup allow rule for a block device, restores the SELinux label if the host path still exists (skipped if unlinked), and deletes the catalog entry.
5. virt-handler writes `volumeStatus`: phase `Detached`.
6. The publisher sees `status.volumeStatus` reach `Detached` and now safely tears down the backing storage (`dmsetup remove`, `nvme disconnect`, `rbd unmap`, or `umount`).

The flow for one volume is `Pending` → `MountedToPod` → `Ready` → `Detaching` → `Detached` → (next file) `MountedToPod` → `Ready`.

**Completion guarantee.** When `status.volumeStatus` reaches `Detached`, libvirt no longer reports the disk, the launcher mount or device node is gone, the cgroup allow is revoked, and nothing in KubeVirt references the backing resource. Only then is it safe to tear down the backing storage (unmap, `dmsetup remove`, disconnect, or unmount). While the phase is `Detaching`, the disk may still be in use.

#### Entry identity

The catalog records the `identity` of the data entry at publish time, and virt-handler checks it after the debounce whenever the discover entry changes or disappears:

| On disk | Meaning | virt-handler action |
|---|---|---|
| Same `identity` | Nothing changed. A second event for the same file. | None. |
| Missing | The publisher removed or moved the entry out to detach. | Start detach (`reason: DetachRequested`). |
| Different `identity` | The entry was replaced in place, for example by a rename-over or a delete and recreate whose events were coalesced. | Detach the old entry (`reason: EntryReplaced`, Warning event), then publish the new entry as a fresh attach once detach completes. |

virt-handler never swaps the backing resource under an attached disk in place. A regular file that was replaced would otherwise stay mounted from the old inode while the publisher believes the new content is attached. A publisher that wants to replace an entry cleanly removes the old entry, waits for `status.volumeStatus` to reach `Detached`, and then publishes the new entry.

#### Edge cases and directory safety

- **Missing parent directory.** A missing discover root directory, or a missing `<vmi-uid>` directory, is not treated as removal of its entries. virt-handler logs it and does nothing, so a remount or a wiped directory cannot detach every disk at once.
- **Removed while attaching (`MountedToPod`).** If the entry is removed after virt-handler published it into `virt-launcher` but before libvirt reports a target, virt-handler runs the same detach and cleanup and moves the phase to `Detached`.
- **Removed before publish (`Pending`).** If the entry is removed before virt-handler has published it, nothing is attached and the phase stays `Pending`.
- **Accidental removal.** Because file removal is the detach trigger, virt-handler cannot distinguish a planned removal from an accidental `rm` or cleanup job. The volume owner owns the directory lifecycle and any intermediate states before removal.

**Failure and timeout.** The detach timeout is an internal constant, **120 seconds** in alpha. It is measured from when virt-handler starts the libvirt detach. It only decides how soon a stuck detach is reported. A cooperating guest finishes in a few seconds, and a false alarm is cheap because the reason is cleared when the detach completes.

If libvirt detach has not completed when it expires:

- virt-handler sets `reason: DetachTimeout` on the `volumeStatus` entry and raises one Warning event. The phase stays `Detaching`.
- The disk stays attached and virt-handler never forces the detach. The phase stays `Detaching`, and virt-handler keeps retrying on every reconcile.
- There is no terminal failure state. Detach stays in progress until the guest releases the device or the VMI is deleted. A guest that refuses the unplug stays in this state.
- After the timeout the publisher keeps the backing storage usable and keeps waiting. It alerts or escalates (for example by stopping the VM or investigating the guest). It never tears down the backing storage while the phase is `Detaching`.

**Error classes.** A timeout is one of four failure classes. More can be added when found during the implementation. All of them keep the phase in `Detaching` and keep retrying. None of them is safe to release on. virt-handler writes the class as `reason` on the `volumeStatus` entry, with the underlying error in `message`, and raises one Warning event per reason per detach.

| `reason` | Cause | What virt-handler does | Safe to release? |
|---|---|---|---|
| `DetachTimeout` | libvirt accepted the unplug, and the device is still in the domain after the timeout. The guest refused or is slow. | Keeps retrying on every reconcile. | No. The guest may still use the disk. |
| `DetachFailed` | libvirt returned an error: device busy, operation refused, domain locked. | Retries with the controller's work-queue backoff. `message` carries the libvirt error. | No. |
| `CleanupFailed` | The guest no longer has the disk, but a cleanup step failed: removing the mount or device node, or revoking the cgroup rule. | Retries that step. `message` names the step. | No. KubeVirt still holds a reference, such as a mount in the launcher. |
| Phase `Detached`, message `domain not running` | The domain is gone, for example the VM is stopping. | Completes the cleanup and writes `Detached`. No retry. | Yes. QEMU no longer holds the disk. |

Each retry that fails again updates `message` and does not raise a new event. When a retry succeeds, the reason is cleared and the detach continues to `Detached`.

**Reading the result.** `status.volumeStatus` on the VMI is the completion signal. After the publisher has seen `Ready` and removed the discover entry, `volumeStatus` moves `Ready` → `Detaching` → `Detached`. Reaching `Detached` means libvirt detach and launcher cleanup are complete and tearing down the backing storage is safe. Because the completion signal lives on the VMI, a publisher that tears down backing storage needs `get` on VMIs (which most publishers already need to read `metadata.uid` for the `<vmi-uid>` path). Explicit detach or API-free options are revisited in beta; see [Alternative B2](#alternative-b2--detach-through-a-node-local-rpc-only).

**VMI deletion.** When the VMI goes away, a publisher releases a volume once the VMI object is gone. virt-controller clears the VMI finalizer only after all of the VMI's launcher pods are gone, so QEMU no longer holds the disk. During cleanup virt-handler removes `/var/run/kubevirt-private/node-local-hotplug/<vmi-uid>.json`. The `virt-launcher` Pod going away drops the mounts and device nodes inside that Pod. virt-handler also removes the VMI's `<vmi-uid>/` directory, and then `<namespace>/<vmi-name>/` if it is empty, but only when the directory holds no data entry. It never deletes a data entry.

```mermaid
sequenceDiagram
    participant pub as Publisher
    participant wh as virt-handler watch
    participant cat as node-local catalog
    participant api as apiserver
    participant lh as virt-launcher
    participant lv as libvirt

    pub->>wh: remove discover/ns/vmi/uid/nodelocalvolume
    wh->>cat: MarkDetaching (after debounce)
    wh->>api: volumeStatus phase=Detaching
    wh->>lh: SyncVirtualMachine without the disk
    lh->>lv: DetachDevice
    lv-->>wh: disk absent from domain
    wh->>lh: unmount or unlink hotplug-disks entry, revoke cgroup allow
    wh->>cat: Delete(volume)
    wh->>api: volumeStatus phase=Detached
    pub->>pub: tear down backing storage
```

### Status

`VolumeStatus` keeps its current fields. Node-local volumes add `hotplugVolume.nodeLocal: true`. They do not use `attachPodName` or `attachPodUID`.

Discover volumes move through these phases. virt-handler writes them. virt-controller preserves them.

| Phase | Meaning |
|---|---|
| `Pending` | Slot is declared. Nothing has been published on the node yet. |
| `MountedToPod` (`HotplugVolumeMounted`) | The host path is published into `virt-launcher`. libvirt has not reported a target. |
| `Ready` | The domain XML has a target for the disk. |
| `Detaching` | The discover entry was removed (or replaced). The catalog entry is kept until the guest disk is gone and launcher cleanup finishes. |
| `Detached` | The guest disk is gone and launcher cleanup finished. The publisher can safely tear down the backing storage, and the slot is free for the next file. Nothing is attached, so this phase does not block migration. |

If libvirt detach does not complete in time, the phase stays `Detaching`, the entry carries `reason: DetachTimeout`, and virt-handler keeps retrying.

`Ready` is set only when the domain reports a target. `Pending`, `Detaching` and `Detached` clear `target` so a stale target cannot flip the phase back to `Ready`.

Attachment-pod volumes keep today's phases (`Pending`, `Bound`, `AttachedToNode`, `MountedToPod`, `Ready`, `Detaching`, `UnMountedFromPod`). virt-controller still fills those. A node-local phase is not overwritten by that logic.

If a node-local status entry no longer has a matching spec volume, virt-controller keeps it until the phase is `UnMountedFromPod`, then drops it. Discover slots stay on the spec, so a detach moves them to `Detached` (ready for the next file) rather than deleting the status.

### Migration

A discover volume is backed by a node-local file or block device delivered outside KubeVirt, so a VMI cannot live-migrate while one is attached. Even if an administrator copied or pre-staged the file on a target node (for example with `scp`), an attached disk may be actively written by the guest and cannot be safely switched to another host without coordinated target-node staging and dirty-block synchronization (block migration) or shared backing storage, all of which are out of scope for alpha. To migrate a VMI that has a discover volume attached, the publisher first detaches the volume (waiting for `Detached`), migrates the VMI, and re-publishes on the destination node if needed.

**Rule.** A VMI is non-migratable while at least one of its discover volumes has a phase other than `Pending` or `Detached`. That is `MountedToPod`, `Ready`, or `Detaching`. An empty slot (`Pending`) or a detached one (`Detached`) does not block migration. The `LiveMigratable` condition is false with `reason: DiscoverVolumeAttached` for as long as the rule holds. Migration of an attached discover volume stays a non-goal, and the VMI is not sent down the block-migration path that other local disks use.

**No publish during migration.** virt-handler acts on a VMI's discover directory only when `status.nodeName` is its own node and no migration of that VMI is in progress. It does not publish for a migration target node. A file that appears during a migration is picked up by the next reconcile scan after the migration finishes, on whichever node then runs the VMI. This closes the race between a publish and the migratable check.

### Feature gate and admission

`NodeLocalHotplug` is an alpha feature gate, off by default. When it is on, virt-handler creates the catalog, watches `/var/lib/kubevirt/discover`, and runs the node-local publish and release steps.

Admission counts `discover` as a volume source, so a volume still has exactly one source. A `discover` volume is rejected while the feature gate is off.

### Restart

On virt-handler start the catalog is reloaded from disk and the discover tree is scanned again. A `<vmi-uid>` directory that does not match a VMI running on this node is ignored and logged. A file that is still present is attached if the catalog does not already record it. A detaching entry finishes libvirt detach and cleanup. At startup, an attached catalog entry whose data entry is missing starts or resumes detach, and one whose data entry has a different `identity` is treated as replaced, as in [Entry identity](#entry-identity). A missing discover directory or `<vmi-uid>` directory is not treated as removal. If `volumeStatus` on the VMI is already `Detached` and no file is present, virt-handler preserves `Detached`.

Recreating the `virt-launcher` Pod drops the `hotplug-disks` mounts inside that Pod. Re-publishing into a new launcher Pod after the catalog already has the entry is outside alpha. The caller can remove the data entry, wait for `Detached`, and publish the file again, which attaches it cleanly.

### Security

virt-handler creates `/var/lib/kubevirt/discover` mode `0700`, owned by root, and the virt-handler DaemonSet mounts that host path. A publisher has to be a privileged on-node process that can create and remove a file in that directory.

The directory is the allowlist. virt-handler attaches a file only when the path is `/var/lib/kubevirt/discover/<namespace>/<vmi-name>/<vmi-uid>/<volume>` and the VMI on that node has that volume as `discover` and `<vmi-uid>` is that VMI's current UID. Symlinks are rejected. The entry is always raw, and virt-handler never follows paths found inside an image header, because the converter uses the raw driver and no backing file is opened. virt-handler never deletes any file in the discover directory; the publisher owns creating and removing entries.

Privileged work (`mknod`, bind-mount, cgroup, chown) stays in virt-handler. The publisher does not get a socket that can name an arbitrary host path.

## API Examples

Attachment pod and node-local volumes can sit on the same VM. Each volume names its own delivery option.

```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachine
metadata:
  name: vm
spec:
  template:
    spec:
      domain:
        devices:
          disks:
          - name: root
            disk:
              bus: virtio
          - name: data
            disk:
              bus: scsi
          - name: nodelocalvolume
            disk:
              bus: scsi
            serial: nodelocalvolume-1
      volumes:
      - name: root
        dataVolume:
          name: root-disk
      # Option A — attachment pod. Selected by a hotpluggable PVC.
      - name: data
        persistentVolumeClaim:
          claimName: data-pvc
          hotpluggable: true
      # Option B — discover. The empty volume and its matching disk are
      # added when the VMI is created. virt-handler watches the discover
      # path and includes this disk in the guest domain as soon as the
      # file is there.
      - name: nodelocalvolume
        discover: {}
```

Enable the gate before using `discover`:

```yaml
apiVersion: kubevirt.io/v1
kind: KubeVirt
metadata:
  name: kubevirt
spec:
  configuration:
    developerConfiguration:
      featureGates:
      - NodeLocalHotplug
```

A discover volume that is waiting:

```yaml
status:
  volumeStatus:
  - name: nodelocalvolume
    phase: Pending
    reason: VolumePending
    message: Waiting for nodelocalvolume to be published on the node
    hotplugVolume:
      nodeLocal: true
```

The same volume after the file is published and libvirt has attached it:

```yaml
status:
  volumeStatus:
  - name: nodelocalvolume
    phase: Ready
    reason: VolumeReady
    message: Successfully attach hotplugged volume nodelocalvolume to VM
    target: sdb
    hotplugVolume:
      nodeLocal: true
```

API additions:

```go
// DiscoverVolumeSource is an empty node-local slot.
// The spec stays discover: {}. virt-handler computes
// /var/lib/kubevirt/discover/<namespace>/<vmi-name>/<vmi-uid>/<volume>
// and attaches the file published there.
// A path on the spec is a HostDisk.
type DiscoverVolumeSource struct{}

type VolumeSource struct {
    // Discover is an empty node-local volume.
    // virt-handler attaches a disk when a file for it appears on the node.
    // +optional
    Discover *DiscoverVolumeSource `json:"discover,omitempty"`
}

type HotplugVolumeStatus struct {
    AttachPodName string `json:"attachPodName,omitempty"`
    AttachPodUID  types.UID `json:"attachPodUID,omitempty"`
    // NodeLocal means virt-handler delivered this volume on the node.
    // virt-controller does not create an attachment pod for it.
    NodeLocal bool `json:"nodeLocal,omitempty"`
}
```

## Alternatives

### Alternative A — One API that always runs all three steps

Leave hotplug as it is today. `AddVolume` and the virt-controller hotplug loop own delivery, attach, and detach together. Every hotpluggable volume gets an attachment pod, a bind-mount into `virt-launcher`, and a libvirt attach.

* **Pros:** One code path. Callers already know `AddVolume` and `RemoveVolume`. PVC and DataVolume semantics stay as they are. No new volume source, feature gate, or on-node directory.
* **Cons:** Delivery cannot be swapped. A file a publisher writes on the node still pays for an attachment pod and a virt-controller reconcile. An on-node publisher has no way to hand virt-handler that file. The three steps stay fused, so a new delivery option means editing the same controllers that own attach and detach.
* **Conclusion:** Rejected as the only path. The attachment pod stays as an optional delivery option for callers who select a hotpluggable PVC or DataVolume. It is no longer the path every volume must take.

### Alternative B - Drive attach through a node-local gRPC service

Run a privileged Unix socket on virt-handler, for example `/var/lib/kubelet/plugins/node-local-hotplug/grpc.sock`, with `AttachVolume` and `RemoveVolume`. The caller passes a PVC, a DataVolume, or a host path. virt-handler resolves the on-node path, publishes it into `virt-launcher` with `mknod` or a bind-mount, and patches the VMI so the usual reconcile performs the libvirt attach.

* **Pros:** The caller stays on the node and avoids creating an attachment pod. virt-handler still performs the privileged publish. Detach is an explicit RPC, so the caller controls the lifetime, and the call can return once libvirt detach and unmount are done. A PVC can be resolved to a host path inside the handler.
* **Cons:** The socket is a new trust boundary. A successful call can name a host path and have virt-handler bind it into a running VMI, so the caller must already be root on the node. The caller has to know when the disk is ready and must retry the RPC itself. A publisher that only wants to create a file now has to speak gRPC. The volume and disk land on the VMI at call time, so the empty slot is no longer part of VMI creation. If the RPC called libvirt itself, virt-handler would have two writers to the same domain.
* **Conclusion:** Rejected for attach. The empty `discover: {}` slot and its disk are added when the VMI is created. virt-handler watches the discover path and updates that volume as soon as the file is there. Callers that want a PVC keep the attachment pod.

### Alternative B2 — Detach through a node-local RPC only

Keep the discover directory for attach, and add a small socket on virt-handler with a single `DetachVolume(namespace, vmi, volume)` call. virt-handler then drives `syncDisks` → libvirt detach, launcher cleanup, and `volumeStatus`. (External owners must go through virt-handler rather than speaking directly to libvirt, to avoid two writers to the domain, keep launcher unmount/cgroup cleanup in virt-handler, and avoid exposing the libvirt socket.)

* **Pros:** Detach is an explicit call rather than file removal, and the caller can get a synchronous error or completion signal. The call names only a volume that is already attached and never a host path, so it widens the trust boundary far less than a general attach RPC.
* **Cons:** Detach through a guest-cooperative hot-unplug can be slow or time out, so the call becomes a request followed by status polling anyway. A request in flight is lost if virt-handler restarts, so callers must retry idempotently. A publisher has to implement two channels, a file for attach and a socket for detach, and a shell-script publisher cannot use the socket. Authorization has to be added for the socket, where the directory permission already covers the file.
* **Conclusion:** Not chosen for alpha. Removing the discover entry and reading `status.volumeStatus` keeps one mechanism and one trust boundary. See [Step 3 — detach](#step-3--detach). This stays the leading beta candidate for explicit detach in advanced lifecycle cases.

### Alternative B3 — Separate `<volume>.detach` request file

Keep the data entry on disk for the whole detach and trigger detach by creating a second `<volume>.detach` file next to it, which virt-handler removes as an acknowledgement once detach completes.

* **Pros:** Separates detach intent from removing the discover entry, so an accidental `rm` is distinguishable from a planned detach, and a regular image file stays linked at its discover path during detach.
* **Cons:** Adds a second file protocol on top of the directory: ack-by-removal ordering against `volumeStatus`, a `detached` catalog state to prevent re-attaching the leftover entry on rescan, and stale/ignored request handling (`DetachRequestIgnored`). Because the kernel keeps an unlinked regular file's inode alive through `virt-launcher`'s bind mount and `virt-launcher` holds its own `mknod` for block devices, leaving the discover entry on disk is not needed to protect QEMU during detach.
* **Conclusion:** Not chosen for alpha. Removing (or moving) the discover entry as the trigger, with `status.volumeStatus` as the completion signal, avoids the extra file handshake while keeping backing storage safe as long as the owner waits for `Detached` before tearing it down.

### Put the host path on the VMI spec

Use `HostDisk`, or a new volume source that carries `path`, and set that path to the file on the node. virt-handler would read the path from the spec and attach it.

```yaml
volumes:
- name: inbox
  hostDisk:
    path: /var/lib/kubevirt/discover/default/vm/inbox
    type: Disk
```

* **Pros:** No watch directory and no node-local catalog. The path is visible to anyone who can read the VMI. Existing `HostDisk` machinery already turns a path into a libvirt source. A publisher that can patch the VMI can point the volume at a new file by editing the spec.
* **Cons:** The path is node-local layout stored in the API. It changes if the VMI is recreated on another node, and it records host filesystem details in etcd. Every publish and every removal is a spec write. `HostDisk` is attached for the life of the VMI. It does not stay out of the guest until a file appears, and it does not drop out of the guest when the file is removed. A discover slot has to exist before the file does.
* **Conclusion:** Rejected. The spec stays `discover: {}` plus the matching disk added at VMI creation. The host path is recorded only in the node-local catalog, and only after virt-handler has found the file.

### A CRD per hotplug

Define a namespaced request, for example `NodeLocalDiskRequest`, that names the VMI, the volume, and the host path. virt-handler watches requests for VMIs on its node, publishes the path, and writes status back on the CR. Detach is deletion of the CR.

* **Pros:** Kubernetes RBAC decides who may attach. The request and its status survive virt-handler restarts because they live in etcd. Audit logs show who created the request. There is no new socket and no host directory convention.
* **Cons:** Every attach is a create plus status updates, and every detach is a delete. That is apiserver and etcd load for a file that is already on the node. The publisher waits on CR status instead of creating a file. The empty slot on the VMI is still required, so the CR has to stay in sync with `discover: {}` and with `volumeStatus`. Crash recovery then has two stores, the CR and the VMI, beside the catalog file.
* **Conclusion:** Rejected. The VMI spec holds the slot from creation. The catalog under `/var/run/kubevirt-private/node-local-hotplug/` holds the host path virt-handler found. `volumeStatus` is the user-visible signal.

### Extend `AddVolume` with a node-local source

Keep a single subresource. Add a source such as `nodeLocalDevice` to `AddVolumeOptions`. virt-controller either creates an attachment pod, for a PVC or DataVolume, or skips the pod and signals virt-handler to attach a host path.

* **Pros:** `virtctl addvolume` gains one flag. Clients that already hotplug PVCs keep their call. The volume and the disk are added together at hotplug time, which matches the current hotplug API. There is no discover directory and no slot reserved at VMI creation.
* **Cons:** The subresource runs in virt-api, off the node. It cannot see the host path, classify block versus file, or publish into `virt-launcher`. It would still hand the work to virt-handler by writing the VMI and waiting for a reconcile, or by calling a node-local RPC, which brings back the gRPC and CRD options above. The publisher must be allowed to update the VMI. A file that appears on the node does not attach until someone calls `AddVolume`. Deleting the file would leave the disk in the guest until a later `RemoveVolume`.
* **Conclusion:** Rejected for the node-local option. `AddVolume` and `RemoveVolume` stay the way a user selects the attachment-pod option. The discover slot is part of the VMI spec from creation, and the file on the discover path is what starts attach and detach.

### Call libvirt directly from the discover watch

When the file appears, virt-handler builds a disk element and calls `AttachDeviceFlags` on the live domain. On removal it calls `DetachDeviceFlags`. The VMI spec stays `discover: {}`, and `syncDisks` is not the writer for this disk.

* **Pros:** The attach does not wait for a VMI reconcile. There is no overlay copy and no catalog entry for the launcher sync to consume. The watch is the only component that has just seen the file.
* **Cons:** The domain then has two writers. The discover watch attaches the disk, and the existing reconcile builds the domain from the VMI spec. A later sync drops the disk because the spec still says `discover: {}` and the overlay is absent, or it attaches a second copy. Detach races the same way. Crash recovery has to inspect the live domain instead of the catalog and `volumeStatus`. Attachment-pod volumes would keep using `syncDisks`, so the two delivery options would no longer share attach and detach.
* **Conclusion:** Rejected. The watch publishes the file into `virt-launcher` and records a catalog entry. The launcher sync overlays that entry onto a copy of the VMI, and the existing `syncDisks` path attaches and detaches the disk.

## Upgrade/Rollback Compatibility

This VEP introduces:

1. A `discover` volume source on `VolumeSource`.
2. `hotplugVolume.nodeLocal` on `HotplugVolumeStatus`.
3. The `NodeLocalHotplug` feature gate, off by default.

**Upgrade.**

`discover` and `hotplugVolume.nodeLocal` ship behind `NodeLocalHotplug`. Existing hotpluggable PVCs and DataVolumes keep using attachment pods whether or not the gate is on. A VMI created before the gate is enabled has no discover slot. Adding one means recreating the VMI from a template that includes it.

**Rollback.**

Remove discover volumes from VM templates and restart those VMIs before downgrading to a release that does not know `discover`. An older virt-handler does not watch the discover directory and does not overlay the catalog. The attachment-pod path is unchanged on downgrade.

**API compatibility.**

`DiscoverVolumeSource` and `hotplugVolume.nodeLocal` are added behind the alpha gate. New fields are `+optional`. No existing field is renamed or removed, and the JSON tags stay stable from alpha onward.

## Functional testing

* Unit tests
* Integration tests (in-tree, no real cluster)
* End-to-end tests

## Graduation Requirements

### Alpha

- [ ] `NodeLocalHotplug` feature gate, disabled by default.
- [ ] `discover` volume source, rejected while the gate is off.
- [ ] `hotplugVolume.nodeLocal` set by virt-handler and preserved by virt-controller.
- [ ] Attachment-pod hotplug still runs for hotpluggable PVCs and DataVolumes when the gate is on.
- [ ] Discover directory watch: virt-handler updates the volume as soon as it finds the file.
- [ ] Detach by removing the discover entry: debounced, `volumeStatus` reports `Detaching` and then `Detached`, the launcher mount/device node is removed and the cgroup allow is revoked, the kernel keeps the inode/launcher device alive during detach, and a missing discover or VMI directory does not detach anything.
- [ ] In-place replacement: replacing an attached entry with a different `identity` detaches with `EntryReplaced` and attaches the new entry.
- [ ] `DetachTimeout` leaves the disk attached in `Detaching` and raises a Warning event.
- [ ] Migration: a VMI is non-migratable (`LiveMigratable` false, `DiscoverVolumeAttached`) while any discover volume is not `Pending` or `Detached`, and migratable when every slot is `Pending` or `Detached`. virt-handler does not publish for a VMI that is a migration target or has a migration in progress.
- [ ] Catalog reload on virt-handler restart, and catalog removal when the VMI is deleted.
- [ ] Unit and integration coverage from [Functional testing](#functional-testing).

### Beta

- [ ] End-to-end coverage for attachment-pod and discover volumes on the same VM.
- [ ] Metrics
- [ ] Add another potential delivery mechanisms.
- [ ] Evaluate an explicit detach interface on `virt-handler` (or an API trigger) for advanced volume-lifecycle cases.
- [ ] dynamic slots (several named entries in one slot, or a pool in the spec) and on disk parameters supplied with the hotplug request.

### GA

- [ ] User-facing documentation.
- [ ] Operational guidance for the discover directory permissions and for detaching node-local volumes before downgrade.
