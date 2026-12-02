# VEP #557: GPU-accelerated virtio-gpu (virgl / Venus) for VMs

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.11.0
- This VEP targets beta for version:
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [ ] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

Allow a VM to get a paravirtualized 3D GPU: a `virtio-gpu` device with OpenGL (virgl) and Vulkan (Venus)
acceleration, backed by a DRM render node on the host. The API is a new optional `acceleration` block under the
existing `spec.domain.devices.video` field introduced by VEP #35 (`VideoConfig`).

Many VMs can share one physical GPU: the guest driver sends graphics API calls over virtio-gpu, and the host executes
them on its own GPU driver through virglrenderer. This needs no passthrough, no SR-IOV, no mediated devices and no
vendor vGPU license. The render node reaches the `virt-launcher` pod through a device plugin resource that the VM
requests, like any other extended resource.

## Motivation

- Desktop, VDI and graphics CI workloads on KubeVirt need 3D: browsers, compositors, CAD viewers, games. Today the
  choices are:
  - GPU passthrough: one GPU per VM;
  - vendor vGPU: licensed, vendor-specific, fixed profiles;
  - software rendering: slow and expensive in CPU.
- The upstream stack already supports API remoting: QEMU `virtio-gpu-gl` (with `venus=on` since QEMU 9.2),
  virglrenderer (virgl and Venus) and Mesa in the guest (virgl for OpenGL, Venus for Vulkan, Zink for OpenGL on top of
  Venus). It works on AMD, Intel and NVIDIA hosts.
- Users who want it today do it out of tree: a hook sidecar (`Sidecar` feature gate) rewrites the domain on every
  define and points it at a custom QEMU build. That path rewrites the XML behind KubeVirt's back, skips all
  validation, needs a second QEMU in the pod and is not supportable.

We run that out-of-tree pattern on GKE with NVIDIA L4 GPUs: Windows and Linux guests, up to 12 VMs per L4 and 96 VMs
on a node with 8 L4. Measured against the same L4 on bare metal, Vulkan reaches about 90% or more of native
performance. This VEP proposes the part that belongs in KubeVirt so that nobody needs the hook.

## Goals

- An API to request a 3D-accelerated virtio-gpu (OpenGL, and optionally Vulkan) for a VM.
- Generate the matching libvirt domain XML for the accelerated device and its render node.
- Use a render node that a device plugin allocates to the pod. KubeVirt does not pick or share GPUs itself.
- Keep `virtctl vnc` and the VNC console working when acceleration is on.
- Report the VM as not live-migratable, with a clear reason, while live migration of accelerated virtio-gpu is not
  supported (a follow-up VEP).
- Validate the request in the webhook.

## Non Goals

- Live migration of VMs with an accelerated virtio-gpu. It depends on QEMU and virglrenderer upstream work (saving and
  restoring Venus contexts) and will be a separate VEP.
- Moving a running VM from one GPU to another.
- Direct3D in Windows guests through out-of-tree protocols. Guest drivers that speak virgl or Venus work; anything
  else is the guest's business.
- Writing or shipping a device plugin. A reference plugin is documented as an example.
- Exporting the display to other consumers (D-Bus display, encoders). Only the existing VNC path is in scope.
- Per-VM VRAM limits enforced by KubeVirt. They belong to the device plugin and the host stack.

## Definition of Users

- **VM owner:** creates VMs that need 3D, such as desktops, VDI or CI for graphics software.
- **Cluster admin:** installs the host GPU driver and a render-node device plugin, enables the feature gate, and
  decides how many VMs share a GPU.
- **KubeVirt developer:** maintains the domain generation and its tests.

## User Stories

- As a VM owner, I add `acceleration: {accel3d: true, vulkan: true}` to my VM's video device and get Vulkan and OpenGL
  in a Linux guest with Mesa Venus/Zink, without a dedicated GPU.
- As a VM owner, I keep using `virtctl vnc` to see the accelerated desktop.
- As a cluster admin, I run several such VMs on one physical GPU. The number is decided by the device plugin's
  resource count, and KubeVirt needs no vendor-specific configuration.
- As a cluster admin, I see on the VMI that it is not live-migratable because of the accelerated video, instead of
  finding out from a failed migration or drain.

## Repos

- `kubevirt/kubevirt`: API, webhook, virt-launcher domain conversion, migratability condition, functional tests.
- `kubevirt/user-guide`: user documentation, host requirements and an example render-node device plugin.

## Design

### API

A new optional struct under `spec.domain.devices.video`, behind a new feature gate (working name
`VideoAcceleration`), which requires `VideoConfig`:

```go
type VideoDevice struct {
    Type         string             `json:"type,omitempty"`         // from VEP #35
    Acceleration *VideoAcceleration `json:"acceleration,omitempty"` // new
}

type VideoAcceleration struct {
    // Accel3D enables virgl (OpenGL) 3D acceleration.
    Accel3D bool `json:"accel3d"`
    // Vulkan enables Venus. Requires Accel3D.
    Vulkan bool `json:"vulkan,omitempty"`
    // HostMemory is the size of the host-visible memory window for blob resources.
    // Required by Venus; a default applies when Vulkan is true.
    HostMemory *resource.Quantity `json:"hostMemory,omitempty"`
    // RenderNodeResource is the device plugin resource that provides the DRM render node.
    // The VM must also request it in its resources.
    RenderNodeResource string `json:"renderNodeResource"`
}
```

Webhook rules: `acceleration` requires `type: virtio`; `vulkan` requires `accel3d`; the architecture must be
supported (amd64 first); `renderNodeResource` must be requested by the VM.

### Domain conversion (virt-launcher)

1. **Video device.** `<video><model type='virtio' blob='on'><acceleration accel3d='yes'/></model></video>`, which makes
   libvirt pick `virtio-gpu-gl` / `virtio-vga-gl`.
2. **What libvirt cannot express today.** libvirt has `accel3d` (since 1.3.0) and `blob` (since 9.2.0) for QEMU, but no
   attribute for Venus (`venus=on`) or for the host-visible memory window (`hostmem=`), and `<acceleration
   rendernode=…>` only applies to the vhost-user driver. Alpha passes `venus` and `hostmem` as QEMU device properties
   through libvirt's `<qemu:override>` mechanism, which only touches properties of the device libvirt already
   generates. In parallel we propose the attributes to libvirt; beta requires them there.
3. **Render node.** `<graphics type='egl-headless'><gl rendernode='/dev/dri/renderDN'/></graphics>` next to the existing
   VNC graphics, so QEMU renders on the allocated GPU and the VNC console shows the GL scanout.
4. **Render node discovery.** The device plugin mounts exactly one render node into the `compute` container.
   virt-launcher resolves it from `/dev/dri/renderD*` inside the container; more than one, or none, is an error.
   Alternative for discussion: the plugin exports the path in an environment variable, as host-device plugins do for
   PCI addresses.
5. **Guest memory.** Blob resources with `hostmem` do not need shared guest RAM. Blobs backed by `udmabuf` (no
   `hostmem`) would need `memfd` memory backing; they are not in scope for alpha.
6. **Sandbox.** QEMU's `-sandbox spawn=deny` prevents virglrenderer from starting its render server process. With
   acceleration on, spawning must be allowed for that process. How to keep the seccomp profile tight is an open
   question for SIG Compute.
7. **Device permissions and SELinux.** The render node must be accessible to the `qemu` user (uid 107) in the
   `compute` container. The device plugin sets the permissions; the SELinux policy needs a rule for DRM render nodes.

### Migratability

virt-controller sets the `LiveMigratable` condition to `False` with reason `VideoAccelerationNotMigratable` when
`acceleration.accel3d` is true. Evictions follow the VM's existing `evictionStrategy`. A follow-up VEP replaces this
rule once QEMU and virglrenderer can migrate the accelerated device.

### Host requirements (documented, not enforced)

- A GPU driver with a DRM render node and a Vulkan driver with the external memory extensions that virglrenderer's
  Venus needs (dma-buf or opaque fd). Mesa RADV and ANV and the NVIDIA proprietary driver are known to work.
- A `virt-launcher` QEMU built with virglrenderer and Venus. The CentOS Stream / RHEL `qemu-kvm` that
  `virt-launcher` uses today is built without virglrenderer. **This is the main dependency of the VEP; see Open
  questions.**

## API Examples

```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachine
metadata:
  name: desktop-3d
spec:
  runStrategy: Always
  template:
    spec:
      domain:
        devices:
          video:
            type: virtio
            acceleration:
              accel3d: true
              vulkan: true
              hostMemory: 4Gi
              renderNodeResource: example.com/render-slot
        resources:
          limits:
            example.com/render-slot: "1"
        memory:
          guest: 8Gi
```

Example device plugin behaviour, documented in the user guide:
- it splits each GPU into N slots, for example one slot per 2 GiB of VRAM;
- each slot mounts the render node of its GPU;
- it refuses an allocation whose slots span two GPUs;
- it marks a GPU's slots `Unhealthy` after a fatal driver error.

## Alternatives

1. **Keep the hook sidecar plus custom emulator and only document it.** No core change, but the XML is rewritten on
   every define, nothing is validated and a second QEMU build lives in the pod. This is today's path, not a long-term
   answer.
2. **Passthrough, mediated devices or vendor vGPU.** Already in KubeVirt. One GPU or one fixed vendor profile per VM,
   vendor licensing, no cross-vendor story. This VEP complements them.
3. **Expose raw QEMU arguments.** Too broad and not supportable.
4. **A separate `gpu3d` device instead of extending `video`.** The accelerated device is the VM's display adapter, so it
   belongs in `video`, next to VEP #35.

## Does it belong to core KubeVirt?

The API field, the validation, the domain conversion and the migratability rule belong in core, because they generate
the libvirt domain. The render-node device plugin, the host GPU driver and any VRAM accounting stay outside core:
KubeVirt only consumes a resource name.

## Scalability

- One virglrenderer render server process per VM, plus one worker per guest GPU context, inside the VM's own pod.
  Nothing new in the control plane.
- GPU sharing is bounded by the device plugin's slot count. We run 12 VMs per 24 GB L4 and 96 VMs per 8-GPU node.
- The host executes the guest's API calls, so the cost shows up in the `compute` container's CPU. Admins size CPU
  requests for it.

## Update/Rollback Compatibility

- The field is new, optional and behind a feature gate. Existing VMs are unaffected.
- On rollback, VMs that use the field fail validation and do not start; running VMIs keep their domain until restart.
- No change to stored objects other than the new optional field.

## Functional Testing Approach

- **Unit:** the converter produces the expected video and graphics XML for each combination; the webhook rejects
  invalid combinations.
- **Functional without a GPU:** if the CI lanes can run Venus on a software Vulkan driver (Mesa lavapipe) with a
  virtual render node (vgem), boot a Linux guest with Mesa Venus, run `vulkaninfo` and a short `vkcube` render, and
  check over VNC that a non-black frame is shown.
- **Functional with a GPU (optional lane):** the same tests on a node with a real render node, plus the
  `LiveMigratable=False` condition and its reason.
- The checks come from our own gate: the guest application stays alive (same PIDs) across events, the frame is checked
  on the scanout, and errors are attributed per VM.

## Implementation History

- 2026-12-02: VEP proposed.

## Graduation Requirements

### Alpha

- [ ] Feature gate guards all code changes
- [ ] API, webhook validation and domain conversion
- [ ] `LiveMigratable=False` with its reason for accelerated VMs
- [ ] Unit tests
- [ ] Functional test of a Linux guest with Venus on at least one lane (software or GPU)
- [ ] Host requirements and an example device plugin documented

### Beta

- [ ] Functional tests on a GPU lane in CI
- [ ] seccomp and SELinux settled
- [ ] `venus` and `hostmem` expressed by libvirt instead of `<qemu:override>`
- [ ] `virt-launcher` ships a QEMU with virglrenderer and Venus, or a supported, documented way to provide one
- [ ] Feedback from at least two adopters

#### On-By-Default Readiness

- No impact on VMs that do not use the field.
- Known failure modes documented: missing render node, unsupported host Vulkan, out of VRAM.

### GA

- [ ] Stable for two releases
- [ ] Migratability defined: either live migration supported by a follow-up VEP, or the `LiveMigratable=False` rule
  declared permanent for this mode

## Future work

Live migration and GPU hot swap are not in this VEP, because they need features that QEMU and virglrenderer do not
have upstream yet. We already run both out of tree, with patches to QEMU and virglrenderer:

- **Live migration with the 3D device active.** The Venus contexts are saved on the source and rebuilt on the
  destination GPU by replaying the guest's recorded commands, while the guest keeps its virtio-gpu state. The guest
  application keeps running (same PIDs) and keeps drawing; we measure the pause on the scanout at about 1 second,
  for Windows and Linux guests, with Vulkan, OpenGL and D3D (through DXVK/vkd3d-proton) applications.
- **GPU hot swap.** The same save and rebuild, but onto another GPU of the same node, without migrating the VM; used to
  move VMs away from a GPU that reports errors, or to rebalance.

The order we propose:

1. Send the Venus save/restore support to virglrenderer and the migration of `virtio-gpu-gl` with Venus to QEMU,
   through their own review processes.
2. Once they are accepted, a follow-up VEP for live migration of VMs with an accelerated virtio-gpu. On the KubeVirt
   side it should be small: drop the `LiveMigratable=False` rule when the QEMU in `virt-launcher` supports it, and
   check that the destination node offers the same render node resource.
3. GPU hot swap after that, since it builds on the same save/restore.

## Open questions

1. `virt-launcher` uses the CentOS Stream / RHEL `qemu-kvm`, built without virglrenderer. Can KubeVirt ship, or allow,
   a QEMU with `virtio-gpu-gl` and Venus? Without that, the feature stays tied to a custom emulator.
2. Is `<qemu:override>` for `venus` and `hostmem` acceptable for alpha while the attributes go into libvirt?
3. Is a seccomp profile that allows the render server spawn acceptable?
4. Render node discovery: a path scan inside the container, or an environment variable from the device plugin?
5. Can CI run Venus on lavapipe with a virtual render node?
