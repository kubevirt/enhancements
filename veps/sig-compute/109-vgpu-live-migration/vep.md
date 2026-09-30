# VEP #109: Implement vGPU Enabled Live Migration

## VEP Status Metadata

### Target releases

<!--
A PR must update this section during the planning phase of a given release in order to track it.
PRs that will not update the VEP during the planning phase will not be able to graduate the
VEP by creating a code PR to kubevirt/kubevirt to bump the phase in-code.

Please avoid targeting future releases in this section. Only capture the upcoming release.
For example, during the planning phase for version v1.123, do **not** target beta for v.124 in advance.
-->

- This VEP targets alpha for version: v1.9
- This VEP targets beta for version: v1.11
- This VEP targets GA for version: TBD

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [X] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [x] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

This is a proposal to allow live migrations in KubeVirt to work for VMs with NVIDIA vGPUs, exposed by mdev, between two nodes in the same cluster with identical GPUs, matching ECC memory configurations, and compatible GPU drivers.

Implementation and validation work is split across Alpha, Beta 1, Beta 2, and GA.

## Motivation

GPU usage is increasing with more and more companies running AI workloads, so companies are now requesting live migration to support GPU enabled VMs.

## Goals

* Address a common live migration problem where the target needs to update the destination Libvirt XML. In the case of mdevs, it needs to update the mdev UUID in the XML.
* Support single vGPU enabled live migrations for both nodes that are using the Nvidia GPU Operator and clusters that are using KubeVirt’s generic device plugin for mdev.
* Support single vGPU enabled live migrations with minimal data lost due to high dirty rates.

## Non Goals

* Do not want to change the live migration workflow for non vGPU enabled VMs.
* Do not support live migration for passthrough or SRIOV vGPU
* Do not support cross-cluster live migrations

## Definition of Users

* **KubeVirt Administrators:** Users who have cluster wide privileges to trigger APIs to manage a cluster.
* **KubeVirt Owner:** VM workload owners who want high availability for their VMs.

## User Stories

As a KubeVirt admin/owner, I want to be able to live migrate my VMs that have an NVIDIA vGPU.

## Repos

https://github.com/kubevirt/kubevirt

## Design

### KubeVirt migration checks

In Alpha, virt-handler requires exactly one GPU and no generic host devices for vGPU migration. The GPU's resource name must appear in `permittedHostDevices.mediatedDevices`. The migration monitor disables post-copy for VMIs with VFIO devices.

The source and target launcher pods both request the device resource referenced by `spec.domain.devices.gpus[].deviceName`. Kubernetes schedules the target only where that resource has capacity, so the target lands on a node that exposes a compatible device under the same resource name.

### NVIDIA vGPU Migration Requirements

NVIDIA documents GPU, vGPU Migration requirements across [RHEL with KVM release notes](https://docs.nvidia.com/vgpu/latest/grid-vgpu-release-notes-red-hat-el-kvm/validated-platforms.html#vgpu-migration-support), [Ubuntu release notes](https://docs.nvidia.com/vgpu/latest/grid-vgpu-release-notes-ubuntu/validated-platforms.html#vgpu-migration-support), [FAQ](https://docs.nvidia.com/vgpu/faq/latest/deployment.html), and more.

As of now, we found the following documented requirements:
* **Virtual GPU Manager:** Must be identical across source and destination on Ubuntu and RHEL KVM 9.4. From RHEL KVM 9.6 onward, different versions are supported unless NVIDIA excludes the migration direction in the release notes.
* **ECC Memory:** Must be configured identically (both enabled or disabled) on source and destination GPUs.
* **Guest Drivers:** Must be compatible with both the source and destination Virtual GPU Managers.
* Active **GPU System Processor (GSP) firmware** requires a driver release that supports GSP migration. [NVIDIA bug 5588139](https://docs.nvidia.com/vgpu/19.0/known-issues/bug-5588139-vgpu-migration-fails-for-gpus-with-gsp.html)
* **CUDA restrictions** depend on the deployed release. VM owners must check whether unified memory can be enabled and whether debugging, profiling or Compute Sanitizer can be active during migration. [NVIDIA vGPU feature support](https://docs.nvidia.com/knowledge-base/latest/vgpu-features.html)
* **GPU Topology:** Must be identical on source and destination hosts, including NVLink widths. [NVIDIA migration prerequisites](https://docs.nvidia.com/vgpu/latest/grid-vgpu-user-guide/modifying-vgpu-configuration.html#migrating-a-vm-configured-with-vgpu)

### Scheduling

In general, it is not feasible for KubeVirt to track and maintain vendor requirements for a migration to succeed as these requirements are constantly evolving. With this in mind, we propose the following design:

#### Device Plugins
With device plugins, cluster operators alone are responsible for restricting migration to compatible targets by creating and managing appropriate device pools for compatible devices or through other methods like cordoning nodes, using `spec.addedNodeSelector` on the migration, or modifying pod specs via `MutatingAdmissionPolicy`.

##### Limitations:
* In most deployments operators will create device pools using NVIDIA's GPU operator to automatically create and allocate mdev-based device plugins. Today however, this pooling is based only based on the vGPU model and profile. It does not, for example consider ECC status.
* For more advanced use cases, an operator may need to manually manage vGPU pools or use a custom operator. Even then:
  (a) it may not be feasible to create a separate device-plugin pool for each vGPU attribute.
  (b) these migration pools assume if host A can be migrated to host B, then the inverse is true as well.
* Device plugins cannot track evolving per-device state like "VM that owns this vGPU is running a workload that cannot be migrated".

#### DRA
In Beta 2, KubeVirt will use vendor-provided compatibility information to select targets through Dynamic Resource Allocation (DRA). Vendors define the scheduling rules for their hardware and software releases. The exact interface through which KubeVirt consumes these vendor defined scheduling rules is still actively under discussion.

### Migration target setup

vGPU live migration requires both `MDevVGPULiveMigration` (called `VGPULiveMigration` in earlier implementations) and `TargetSideMigrationHooks`. The generic mdev plugin passes the target's allocated UUID to `virt-launcher` in a resource-specific environment variable. The target uses `gpu.CreateHostDevices()` and the QEMU hook to write that UUID into the destination domain XML. [VEP 141](https://github.com/kubevirt/enhancements/issues/141)

Once the destination XML contains the correct fields, the live migration can begin. Libvirt/QEMU already support vGPU live migration for mdev (since Libvirt 8.6.0 and QEMU 8.1.0) and will do the actual migration, so no further work is needed by KubeVirt to migrate the vGPU. Some migration configs at the Libvirt/QEMU level, such as the migration method or downtime limit, may be necessary however.

### Example 
XML snippet before hook:
```
<hostdev mode='subsystem' type='mdev' managed='no' model='vfio-pci' display='on' ramfb='on'>
      <source>
        <address uuid='bb4a98d8-60c1-40c6-b39b-866b1e82bd8c'/>
      </source>
      <alias name='ua-gpu-gpu1'/>
      <address type='pci' domain='0x0000' bus='0x09' slot='0x00' function='0x0'/>
    </hostdev>
```

XML snippet after hook (address uuid updated):
```
<hostdev mode='subsystem' type='mdev' managed='no' model='vfio-pci' display='on' ramfb='on'>
      <source>
        <address uuid='05b59010-d19c-47d2-9477-33b4579edc90'/>
      </source>
      <alias name='ua-gpu-gpu1'/>
      <address type='pci' domain='0x0000' bus='0x09' slot='0x00' function='0x0'/>
    </hostdev>
```

**Failed migrations:** Cleanup will be performed by existing code and by code introduced in [16212](https://github.com/kubevirt/kubevirt/pull/16212).

## API Examples

N/A

## Alternatives

Instead of relying on a QEMU hook, a Libvirt API could be introduced to allow KubeVirt to update the destination XML at the start of migration via callbacks. However, previous discussions asking for this API haven’t made progress.

Exposing a node label such as `kubevirt.io/vgpu-host-driver-version` or `vgpu-host-driver-version.kubevirt.io/nvidia` for Beta 1 scheduling was also considered and rejected:
* KubeVirt would need to extract a vendor-specific driver version and maintain it as a permanent user-visible node label API, even though NVIDIA's DRA driver already exposes a semver `driverVersion` device attribute.
* Cross-version compatibility rules depend on the host OS and vendor release notes (e.g., supported on RHEL 9.6+, unsupported on Ubuntu), which KubeVirt should not own; requiring exact matches breaks rolling upgrades where cross-version migration is supported, while soft preferences still allow incompatible placements when same-version capacity is full.
* Even if we let the user own the compatability matrix, its unclear where it should go. On first though one would think it should go in the VM's node affinity. But that does not make sense because we don't know which live migration targets are compatible until after we already landed on the node! Other options will require users to mingle with implementation details (e.g. pod spec).
* Host driver version does not generalize to AMD or Intel vGPU migrations (for example, Intel's `xe` vGPU drivers are upstream in the mainline kernel and depend on per-GPU GuC firmware and stepping rather than a host vGPU manager version).

## Scalability

The unix socket used will be `/var/run/kubevirt/migration-hook-socket` introduced in PR [16212](https://github.com/kubevirt/kubevirt/pull/16212). A target `virt-launcher` pod will have at most one of this socket open at a time, so it should be possible to live migrate a large number of VMs concurrently without significant performance issues. KubeVirt also imposes its own limitations on the number of live migrations on a node and cluster-wide level.

## Update/Rollback Compatibility

* Needs TargetSideMigrationHooks feature gate from PR [16212](https://github.com/kubevirt/kubevirt/pull/16212) to be enabled
* Will be safe during upgrades as long as the newer node's mdev uuids don't change unexpectedly.

## Functional Testing Approach

* Unit tests: Verify that the VM is able to live migrate with the vGPU given the proper conditions.
* [Optional] Also verify that this works with the NVIDIA GPU Operator.

## Implementation History

N/A

## Graduation Requirements

### Alpha

* Implement basic functionality and testing.
* Limitations
    * Cluster operators must ensure eligible hosts meet the NVIDIA vGPU migration requirements above. VM owners must meet the guest driver and CUDA requirements.
    * AllowWorkloadDisruption is required for migration to succeed for most configurations.
* Figure out how to handle any data loss during the migration.

### Beta 1

* Allow migration for VMs with multiple vGPUs.
* End-to-end tests must pass for vGPU live migration using device plugins.
* Test migration with [VEP 248 stall detection](../248-migration-convergence/vep.md) on QEMU 11.1+. Without stall detection, the tested workloads could not meet QEMU's default 300 ms downtime target and migrated only with `allowWorkloadDisruption` enabled.
* Needs [VEP 141](https://github.com/kubevirt/enhancements/issues/141) to be in Beta.
* Documentation
  * Scheduling considerations operator is responsible for.
  * Relevant feature flags user should consider co-enabling (e.g. MigrationDowntimeTuning or MigrationStallDetection if QEMU 11.1 is available).

### Beta 2

* Implement DRA target selection using vendor rules (i.e. considering host driver, firmware and GPU ECC compatibility).
* End-to-end tests must pass for vGPU live migration using DRA. Cover both cases in the DRA tests: migration selects a compatible GPU when available and leaves the target unscheduled when only incompatible GPUs are available.
* Repeat the stall-detection test with DRA on QEMU 11.1+. Verify that the detector accounts for remaining VFIO device data. Earlier reports omitted it, which caused premature stall detection. [QEMU remaining-data change](https://gitlab.com/qemu-project/qemu/-/commit/468e507485c2c180371c9dafbd5e9ce65c10a4b9)

### GA

* Stability and user feedback from Beta 2.
* Needs [VEP 141](https://github.com/kubevirt/enhancements/issues/141) to be in GA.
