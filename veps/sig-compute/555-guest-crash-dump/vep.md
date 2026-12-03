# VEP #555: Guest crash memory dump

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.12 (needs libvirt changes)
- This VEP targets beta for version:
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [x] (R) Enhancement issue created, which links to VEP dir in
  [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

KubeVirt reports guest crashes through panic devices
(`spec.domain.devices.panicDevices`), but it gives no way to collect the guest
memory at the time of the crash.

This VEP adds a `crashPolicy` field to the VMI domain spec. With the
`CoreDumpRestart` action, libvirt writes a memory-only dump of the guest to a
user-provided PVC when a panic device reports a crash, then resets the guest in
the same QEMU process. This maps to the libvirt
`<on_crash>coredump-restart</on_crash>` lifecycle action.

## Motivation

When a guest kernel panics or Windows bugchecks, the only information KubeVirt
surfaces today is the `GuestPanicked` event and the
`kubevirt_vmi_guest_os_panic_total` metric, with the bugcheck code and
parameters when the panic device provides them. This is usually not enough to
find the root cause.

The current behavior depends on the panic device model:

- `isa`, `pvpanic`: libvirt uses its default `destroy` action. QEMU is killed,
  the VMI goes to `Failed`, and the guest memory is lost.
- `hyperv`: KubeVirt sets `preserve-running` so that Windows can write its own
  dump to the guest disk (`MEMORY.DMP`). This depends on the guest crash dump
  configuration, needs enough free space on the system disk, and does not work
  when the crash is in the storage stack or when the page file is not usable.

A dump taken by the hypervisor does not depend on the guest state. It is the
standard way to debug guest crashes on libvirt, oVirt and other virtualization
platforms, and is commonly requested by OS vendors' support.

## Goals

- Allow a VM owner to request a guest memory dump when a panic device reports a
  crash.
- Store the dump on a PVC chosen by the VM owner, so it outlives the
  virt-launcher pod and can be retrieved with standard tools.
- Keep the VMI running: the guest is reset after the dump, without recreating
  the pod.
- Allow several VMs in a namespace to share one dump PVC.

## Non Goals

- Exposing all libvirt `on_crash` actions. Only `CoreDumpRestart` is proposed;
  the API is an enum so other actions can be added later.
- Dump formats other than libvirt's default (ELF). A Windows `win-dmp` format
  would also need a `vmcoreinfo` device, which KubeVirt does not expose today.
- Dump retention, rotation or quota management.
- Dumps on demand. This is covered by the existing `virtctl memory-dump`
  feature.
- Detecting guest hangs. Only crashes reported through a panic device are
  handled.

## Definition of Users

- VM owners running guests whose crashes need to be analyzed (kernel
  developers, support engineers, ISVs certifying their OS on KubeVirt).
- Cluster administrators who need to collect crash data for their users' VMs.

## User Stories

- As a VM owner running Windows, I want a full memory dump when the guest
  bugchecks, even if Windows cannot write `MEMORY.DMP`, so I can open it with a
  debugger.
- As a VM owner running Linux, I want a vmcore when the kernel panics, without
  configuring kdump in each guest and reserving memory for it.
- As a VM owner, I want the VM to come back automatically after the dump, as it
  would with a guest-initiated reboot.
- As a VM owner with many VMs, I want them to share one dump volume.

## Repos

- kubevirt/kubevirt
- libvirt: job completion event for memory-only dumps, with the dump file and
  reason (proposed for 13.0.0)
- libvirt-go-module: `DumpFile` and `DumpReason` in `DomainJobInfo` (needs a
  release covering libvirt 13.0.0)

## Design

### API

A new optional field on `DomainSpec`, guarded by the `CrashPolicy` feature
gate:

```go
// +kubebuilder:validation:Enum=CoreDumpRestart
type CrashAction string

const CrashActionCoreDumpRestart CrashAction = "CoreDumpRestart"

type CrashPolicy struct {
    Action         CrashAction `json:"action"`
    DumpVolumeName string      `json:"dumpVolumeName"`
}

type DomainSpec struct {
    ...
    CrashPolicy *CrashPolicy `json:"crashPolicy,omitempty"`
}
```

`dumpVolumeName` refers to a volume in `spec.volumes`.

### Validation

The VMI admission webhook rejects a crash policy when:

- the `CrashPolicy` feature gate is disabled;
- the action is unknown;
- no panic device is defined;
- the volume does not exist, is not a `persistentVolumeClaim` or `dataVolume`,
  is hotpluggable or read-only, or is used by a disk or a filesystem.

The dump volume is exempted from the rule that every volume must be used by a
disk or a filesystem.

The volume mode and access modes cannot be checked by the webhook.
virt-launcher fails to start with an explicit error when the volume is not a
directory (Block volume mode).

### Volume and libvirt configuration

virt-controller already mounts every non-hotplugged PVC volume in the
virt-launcher pod at `/var/run/kubevirt-private/vmi-disks/<volume>`. Several
places assume such a volume backs a disk, and skip the dump volume instead:

- the VMI defaulting (`SetDefaultVolumeDisk`), which adds a disk for every
  volume without a disk or a filesystem;
- virt-handler, which creates a `disk.img` sized to the PVC in every filesystem
  PVC volume.

The libvirt configuration is then:

- virt-controller passes the dump directory to the compute container with an
  environment variable:
  `/var/run/kubevirt-private/vmi-disks/<volume>/<namespace>_<name>`.
- virt-launcher creates this directory at startup and sets `auto_dump_path` in
  its private `qemu.conf` before starting virtqemud, as it already does for
  `shared_filesystems`.
- The domain converter sets `<on_crash>coredump-restart</on_crash>`. This takes
  precedence over the `preserve-running` action set for the `hyperv` panic
  device. As a consequence, Windows no longer writes `MEMORY.DMP` nor logs the
  bugcheck (event 1001) on reboot: the guest is reset right after the host
  dump. The host dump contains the whole guest memory, so it replaces the
  in-guest dump.

The per-VM directory is needed because libvirt names dumps `<id>-<first 20
chars of domain name>-<timestamp>`, opens them with `O_TRUNC`, and the domain
id is the same in every virt-launcher. Without it, two VMs with a long common
name prefix sharing a PVC could overwrite each other's dumps.

virt-launcher runs as a non-root user and creates the per-VM directory itself.
This relies on the pod `fsGroup`, already set for non-root VMIs, to make the
volume writable.

### Sharing a dump volume

Several VMs can use the same dump PVC:

- the PVC must be `ReadWriteMany`, unless all the VMs run on the same node; a
  PVC that is not `ReadWriteMany` also blocks live migration, as for any PVC
  volume;
- the volume is namespaced, so it can only be shared between VMs of the same
  namespace.

### Security considerations

A dump contains the whole guest memory, including credentials, keys and disk
encryption secrets. libvirt creates dump files with mode 0600, but with the pod
`fsGroup` the files may become readable by the group when the volume is mounted
again. Anyone who can mount the dump PVC can read the dumps of every VM using
it. The documentation should recommend sharing a dump volume only between VMs
with the same owner, and treating dumps as sensitive data.

### Crash handling

On a guest panic, libvirt:

1. sets the domain state to `crashed/panicked` and emits the crash event;
2. writes a memory-only dump to `auto_dump_path`;
3. resets the guest in the same QEMU process (fake reboot).

virt-handler currently turns a `crashed` domain into a `Failed` VMI and deletes
the domain. With `coredump-restart`, it treats the `crashed` state as a dump in
progress: the VMI stays `Running` and the domain is not deleted. The
`GuestPanicked` event and the panic metric are emitted as today.

### Reporting the dump result

libvirt currently lacks events for dumps.

This proposal relies on a memory-only dump emitting
`VIR_DOMAIN_EVENT_ID_JOB_COMPLETED` with:

- `VIR_DOMAIN_JOB_SUCCESS`: whether the dump succeeded;
- `VIR_DOMAIN_JOB_ERRMSG`: the error, on failure;
- `VIR_DOMAIN_JOB_DUMP_FILE`: the dump file path;
- `VIR_DOMAIN_JOB_DUMP_REASON`: `VIR_DOMAIN_JOB_DUMP_REASON_CRASH` for dumps
  started by the `on_crash` action, which tells them apart from `virtctl
  memory-dump`.

virt-launcher already subscribes to job completion events. For crash dumps, it
sends a VMI event:

- `GuestCrashDumpCompleted` (Normal), with the dump path relative to the dump
  volume, for example `default_win2022/1-default_win2022-2026-11-30-14:02:11 on
  volume crashdumps`;
- `GuestCrashDumpFailed` (Warning), with the libvirt error.

If the dump fails (for example, the PVC is full), libvirt does not reset the
guest and the domain stays `crashed`. KubeVirt leaves it in this state so it
can be inspected: the VMI stays `Running` and the VM owner restarts the VM when
done.

With an older libvirt, no job event is emitted for these dumps. The dump and
the guest reset still happen, but the result is only visible in the
virt-launcher log.

## API Examples

```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachine
metadata:
  name: win2022
spec:
  runStrategy: Always
  template:
    spec:
      domain:
        crashPolicy:
          action: CoreDumpRestart
          dumpVolumeName: crashdumps
        devices:
          panicDevices:
          - model: hyperv
          disks:
          - name: rootdisk
            disk: {}
      volumes:
      - name: rootdisk
        persistentVolumeClaim:
          claimName: win2022-disk
      - name: crashdumps
        persistentVolumeClaim:
          claimName: crashdumps
```

After a crash, the dump is available on the `crashdumps` PVC as
`default_win2022/1-default_win2022-<timestamp>`.

## Alternatives

### Expose all libvirt on_crash actions

`destroy`, `restart`, `preserve`, `rename-restart`, `coredump-destroy` and
`preserve-running` could be exposed with the same field. Most of them either
duplicate existing KubeVirt behavior (`destroy` with the run strategy) or do
not fit the one-domain-per-pod model (`rename-restart`, `preserve`). They can
be added later if there are use cases.

### Ephemeral storage

libvirt's default dump directory is in the virt-launcher container. Dumps are
the size of the guest memory, so they would count against the pod ephemeral
storage limit, risk eviction, and be lost when the pod is deleted.

### Utility volumes

Utility volumes (used by `virtctl memory-dump`) are hotplugged through an
attachment pod. The dump directory must be configured in libvirt before the
crash happens, so the volume would have to stay attached for the lifetime of
the VMI. A regular volume is simpler.

### Volume reference on the panic device

`dumpVolumeName` could be a field of `PanicDevice`. `on_crash` is a domain-wide
setting in libvirt and a VM can have several panic devices, so a domain-level
field is a better fit.

### Sidecar hook

A sidecar can modify the domain XML, but it cannot configure `qemu.conf`, mount
the dump volume, or change the virt-handler crash handling.

## Does it belong to core KubeVirt?

Yes. It extends the existing panic device feature, and it needs changes in the
domain converter, the virt-launcher libvirt configuration and the virt-handler
VMI phase handling, none of which can be done from a plugin or an external
controller.

## Scalability

There is no overhead when the field is not used. On a crash, writing the dump
takes I/O bandwidth and space on the PVC proportional to the guest memory size.
Nothing limits the number of dumps; a guest crashing in a loop can fill the
volume, after which dumps fail.

## Update/Rollback Compatibility

The field is optional and feature gated. Existing VMs are not affected. Running
VMIs keep their configuration until they are restarted. On rollback to a
version without the field, VMs using it lose the crash policy and get the
previous behavior.

During an update, a VMI using the field could run with a new virt-launcher,
which sets `coredump-restart`, next to an old virt-handler, which marks a
crashed domain as `Failed` and deletes it. A crash in this window would lose
the dump and stop the VMI, as with the default `destroy` action. The feature
gate should only be enabled once the update is complete.

## Functional Testing Approach

- Create a Linux VM with an `isa` panic device, a crash policy and a dump PVC.
  The QEMU build shipped in virt-launcher does not provide the PCI pvpanic
  device, so the `pvpanic` model cannot be used.
- Trigger a kernel panic in the guest (`echo c > /proc/sysrq-trigger`, with
  `kernel.panic=0` and `panic_on_oops=1`).
- Check that the `GuestPanicked` and `GuestCrashDumpCompleted` events are
  emitted, that the VMI stays `Running` in the same pod, and that the guest
  boots again.
- Check that a dump file of about the guest memory size exists in the
  `<namespace>_<name>` directory of the PVC, using a pod mounting the PVC.
- Check that a failed dump, on a full or too small PVC, emits
  `GuestCrashDumpFailed` and leaves the VMI `Running` with the domain crashed.
- Negative tests for the webhook validations.

For Windows guests, a bugcheck can be triggered with the `hyperv` panic device
by injecting an NMI (`virsh inject-nmi`), which Windows Server handles with
bugcheck 0x80 (`NMI_HARDWARE_FAILURE`) by default.

## Implementation History

2026-12-01: Prototype tested on kubevirtci with a Windows Server 2022 guest,
the `hyperv` panic device and an NMI. libvirt wrote a 2 GiB ELF dump about 1 s
after the panic, the guest was reset 3 s after the panic in the same pod, the
VMI stayed `Running`, and the `GuestCrashDumpCompleted` event reported the dump
path on the volume.

## Graduation Requirements

### Alpha

- [ ] Feature gate `CrashPolicy` guards all code changes
- [ ] `CoreDumpRestart` action with a PVC or DataVolume dump volume
- [ ] `GuestCrashDumpCompleted` and `GuestCrashDumpFailed` events with libvirt
  >= 13.0.0, using a libvirt-go-module release that reports the dump file and
  reason
- [ ] Unit tests and functional tests

### Beta

- [ ] virt-launcher ships libvirt >= 13.0.0, so dump results are always
  reported
- [ ] User documentation, including how to retrieve and analyze dumps
- [ ] Feedback from users on the API and the dump location layout

#### On-By-Default Readiness

The feature has no effect unless the field is set, so enabling the gate by
default only makes the field available. Before Beta, the shipped libvirt must
report the dump result, so that a guest left in the crashed state after a
failed dump is visible to the VM owner.

### GA

- [ ] API available without a feature gate
- [ ] No open issues on the dump path or the VMI phase handling
