# VEP 82: Plugin-based generalization of KubeVirt's virtualization stack #82

## Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [ ] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Target version is explicitly mentioned and approved
- [ ] (R) Graduation criteria filled

## Overview

At present KubeVirt can only be used to create and manage virtual machines (VMs) via Libvirt on the QEMU virtual-machine monitor (VMM), with only the hypervisor being configurable between KVM and MSHV. However, this design is limited and hard to maintain because in the wider industry, there are an increasing number of VMMs and hypervisors available - such as Cloud Hypervisor, OpenVMM (VMMs) and HyperV and Xen (hypervisor). Adding and maintaining support for so many backends in-tree in the core KubeVirt repository would make the code difficult to maintain. Furthermore, the dependence of KubeVirt on LibVirt forces any VMM that could be used to have a LibVirt driver, which is untenable.

Therefore, to maximize the adoption of alternative virtualization stacks within KubeVirt, the most preferable design is to decouple it entirely from the underlying virtualization stack (virt-stack) components - and make the virt-stack pluggable. Core KubeVirt would provide the orchestration-related functionalities and offload virtualization-related functionalities to the plugin.

This VEP builds on the Hypervisor Generalization VEP ([#98](https://github.com/kubevirt/enhancements/pull/98)) and continues the discussion carried out in [VEP #83](https://github.com/kubevirt/enhancements/pull/83).

## Motivation

There are multiple reasons to decouple KubeVirt from the underlying virtualization stack components, and **not mandate** the use of Libvirt as an intermediate layer between KubeVirt and the virt-stack.

- **Customer scenarios require different virtualization stack components**: Given the increasing number of virtualization stack components available today, different customers of KubeVirt would require specific components to cater to their unique needs. Decoupling KubeVirt from Libvirt/QEMU would allow them to use their preferred virtualization stack components. The existence of projects such as [kubeswift](https://github.com/kubeswift-io/kubeswift/) and [virtink](https://github.com/smartxworks/virtink) demonstrate that VMs on alternate virt-stacks are desirable in a K8s environment.

- **Maintaining multiple virtualization stacks in-tree is unmaintainable**: Implementing support for different virtualization stacks directly in the core KubeVirt repository would significantly increase code complexity, testing burden, and maintenance overhead. A plugin-based architecture allows each virtualization stack implementation to be developed and maintained independently, reducing the maintenance burden on the core KubeVirt project.

- **Limitations and overhead imposed by Libvirt**: Libvirt is a management wrapper which executes functions in its API by calling into the underlying VMM. Such functions can be directly invoked against the VMM by virt-launcher, thereby saving the overhead imposed by the Libvirt daemon. The use of Libvirt as the intermediate VM management layer restricts the virtualization stacks that can be used to only those that have a Libvirt driver. For example, OpenVMM does not have a Libvirt driver, and hence cannot be easily integrated into KubeVirt. Libvirt is implemented in C, and a programming language providing easier memory safety would reduce security risks. The plan for incorporating Rust into Libvirt has had relatively slow progress.
Furthermore, although libvirt provides a useful unified Domain definition across virtualization stacks, it is redundant in the presence of KubeVirt’s own VirtualMachineInstance definition.
Additionally, KubeVirt only utilizes around 20% (~57/292) of all the Libvirt APIs available –leaving Libvirt significantly underutilized while virt-launcher still incurs the overhead of running the Libvirt daemon.

### Areas of Tight Coupling Between KubeVirt and Libvirt/QEMU/KVM

- **Hardcoded Libvirt/QEMU in launcher pod rendering logic**: The launcher pod rendering logic in `virt-controller` assumes the presence of a Libvirt daemon and QEMU process in the virt-launcher. Additionally, it also adds fields to the pod spec that are refer to Libvirt and QEMU, e.g., volume `libvirt-runtime`.

- **Hardcoded Libvirt/QEMU in virt-handler**: `virt-handler`'s privileged operations on the `virt-launcher` container makes hardcoded assumptions about the virt-stack. E.g., to update the `memlock` limit of a VM's VMM process, the `virt-handler` logic explicitly looks for a `virtqemud` or `qemu-system-x86` process.

- **Libvirt/QEMU-specific guest agent status determination**: Virt-Handler checks the state of the Libvirt channel "org.qemu.guest_agent.0” to determine if the guest agent is connected. It also assumes that the guest agent is QEMU Guest Agent and compares the list of supported commands with the set of required commands to determine if the agent is supported.

- **KubeVirt’s virt-launcher is built for Libvirt/QEMU**: Although interaction with virt-launcher takes place through well-defined interfaces (Command and Notify API in handler-launcher-communication), it is not possible to build a virt-launcher component wherein the implementation of those interfaces can be backed by an alternative virtualization stack.

- **Node Labeling invokes Libvirt's QEMU driver**: During the initialization of KubeVirt’s virt-handler component on a given node, it generates labels for that node based on the node’s virtualization capabilities. The virt-handler component queries node’s virtualization capabilities by running a virt-launcher container and invoking multiple Libvirt APIs, which in turn query the QEMU VMM. In addition to virtualization capabilities, the node topology is also queried from Libvirt, although that is not tied to the virtualization stack nor used for node labeling.

- **KubeVirt's v1 API**: Libvirt/QEMU semantics are embedded throughout KubeVirt's CRDs and cluster configuration. For example, `Machine.Type` is documented as a "QEMU machine type", `CPU.Model` refers to the Libvirt CPU model map, `CPUFeature.Policy` uses Libvirt policy names verbatim, and `Disk.IO` specifies which QEMU disk I/O mode should be used. Cluster configuration also exposes `OVMFPath`, `EmulatedMachines`, and `MachineType` as first-class fields. Consequently, the KubeVirt v1 API is effectively a Libvirt/QEMU abstraction in several areas, rather than a virtualization-stack-neutral API.

- **Internal Libvirt domain XML’s mirror `api.Domain` data structure**: KubeVirt thoroughly uses the api.Domain data structure to internally represent a virtual machine instance. This definition is meant to mirror Libvirt’s domain definition.

## Relationship to KubeVirt Structured Plugins

KubeVirt Structured Plugins provide extension points for adding out-of-tree functionality to specific parts of KubeVirt. They augment the behavior of the core implementation rather than replace its virtualization stack. Virtualization stack plugins define a different boundary: they replace the Libvirt/QEMU-specific implementation across the relevant KubeVirt components with an implementation for another virtualization stack.

The mechanisms have different responsibilities, but share infrastructure. The new `VirtualizationStackPlugin` CRD registers the controller plugin. Runtime registration reuses the existing Structured Plugins `Plugin` CRD, as defined by the virt-handler child proposal.

## Goals

- Allow a cluster administrator to deploy KubeVirt core using upstream manifests and virtualization stack plugins and be able to launch and manage VMs.

- Define the `PluggableVirtualizationStack` feature gate and its integration with the component-specific child proposals.

- Introduce a dedicated `VirtualizationStackPlugin` CRD for selecting and configuring virtualization stack plugins.

- Define admission ownership and the installation and upgrade responsibilities for alternative virtualization stacks.

- Ensure backward compatibility with existing KubeVirt deployments. Cluster administrators must be able to upgrade to the latest version of KubeVirt incorporating the proposed changes, while retaining the ability to create virtual machines using the default Libvirt/QEMU/KVM-based architecture without requiring API modifications.

## Non Goals

- Heterogeneous virtualization stacks in the same cluster or same node is out of scope for this VEP. Supporting that would make the VEP much more complex.

- This VEP will not make changes to the KubeVirt API to make it virt-stack-agnostic. This VEP proposes to continue using the v1 API, even though it is heavily inspired by Libvirt, since it is general enough to express features provided by other virt-stacks.

- This VEP will not generalize the internal representation of a running VM, i.e., the `api.Domain` data structure. It is general enough to use for representing VMs in other virt-stacks. The plugin author would need to write an adapter to and from `api.Domain` to their stack's VM representation.

- Implementation of the proposed plugin components (e.g., virt-launcher and admission webhooks) for alternative virtualization stacks is not covered by this VEP.

- Controller rendering, handler runtime hooks, node labeling, device-plugin ownership, and handler-launcher protocol changes are covered by child proposals rather than specified here.

## Definition of Users

The proposed plugin-based virtualization stack architecture is intended for advanced users and integrators of KubeVirt who require flexibility beyond the default Libvirt/QEMU-based stack. This includes:

- Platform engineers and infrastructure teams deploying KubeVirt in environments where alternative virtualization stacks (e.g., Cloud Hypervisor, Firecracker) are preferred due to performance, security, or hardware compatibility requirements.

- Distributors and downstream projects that package KubeVirt as part of a larger platform and need to support custom hypervisor backends.

## User Stories

### The Platform Operator (Infrastructure Admin)

- User Story: "As a platform operator, I want to deploy lightweight microVMs (e.g., Cloud Hypervisor) alongside containerized workloads to increase tenant density and reduce resource overhead on my nodes."

- Benefit: Flexibility to choose the virtualization stack that best fits the hardware and performance requirements of the organization without maintaining multiple orchestration platforms.

### The Virtualization Stack Developer (Backend Provider)

- User Story: "As a developer of a new virtualization backend, I want to integrate my VMM into KubeVirt without having to modify the KubeVirt core codebase or upstream my VMM-specific logic to the main repository."

- Benefit: Accelerated development cycles and independent release cadences for backend plugins.

### The Infrastructure Developer (KubeVirt Core Maintainer)

- User Story: "As a KubeVirt maintainer, I want to reduce the complexity of the core codebase by offloading VMM-specific implementation details to external plugins, allowing the core to focus on Kubernetes-native orchestration."

- Benefit: Reduced technical debt and a more stable, maintainable core API that is not tightly coupled to libvirt/QEMU lifecycle quirks.

## Repos

- Core KubeVirt repo: [kubevirt/kubevirt](https://github.com/kubevirt/kubevirt)

- Additional repositories containing implementation of plugin components (e.g., virt-launcher and admission webhooks) for alternative virtualization stacks.

## Proposed Design

This VEP defines the top-level design direction for introducing a plugin-based virtualization stack model in KubeVirt. Because this effort requires a broad refactoring of tightly coupled areas in the KubeVirt codebase, it is not practical to capture all detailed design changes in a single document.

Therefore, this VEP serves as a tracking VEP for a set of smaller, focused VEPs. Each of those VEPs will propose and document the detailed design for one specific area of tight coupling in KubeVirt (for example, virt-launcher pod rendering, privileged operations against the VM, discovering node capabilities for label generation.).

The intent is to keep this document focused on overall architecture and coordination, while delegating implementation-level design details to targeted follow-up VEPs.

This proposed design does not alter the KubeVirt v1 API to remove its embedded Libvirt/QEMU semantics. Alternative virtualization stacks must interpret the existing fields where possible and define their behavior for unsupported or inapplicable values. Making the API virtualization-stack-neutral, or adding stack-specific API extensions, is deferred to future design work.

### Scope and Child Proposals

This VEP defines the feature gate, the `VirtualizationStackPlugin` registration CRD, virt-api admission ownership, and cross-component installation and compatibility responsibilities. It does not duplicate component implementation contracts:

| Child proposal | Owned design |
| --- | --- |
| [VEP 487: Pluggable virt-launcher Pod rendering in virt-controller](https://github.com/harshitgupta1337/kubevirt-enhancements/blob/13c93fe80ac2fa91451b4a78be8533136af69cd4/veps/sig-compute/487-virt-ctrl-plugin/vep.md) | Controller plugin API, rendering, pod assembly, validation, and component-specific failure handling. |
| [VEP 515: Virt-Handler Runtime Plugin](https://github.com/harshitgupta1337/kubevirt-enhancements/blob/plugin-virt-handler/veps/sig-compute/515-virt-handler-runtime-plugin/vep.md) | Runtime hooks, node labeling and topology, device-plugin ownership, and handler-launcher integration, including migration. |

### Feature Gate

During alpha, `PluggableVirtualizationStack` is configured through the `KubeVirt` CR:

- **Disabled:** preserve existing default-stack behavior and admission installation.
- **Enabled:** allow external stack plugins and omit the admission entries listed below. An unset external controller plugin still selects the in-tree implementation; a configured plugin's failure never triggers default-stack fallback.
- Alternate-stack runtime integration also requires the existing `Plugins` gate, as specified by VEP 515.

Admission exclusions depend on the feature gate, not on whether an external renderer has been configured. Administrators must therefore provide the required replacement admission even when the gate is enabled with the in-tree renderer.

### Pluggable Admission Webhooks

Admission webhooks are pluggable for the resources listed below. A cluster administrator supplies the mutating and validating admission webhooks or Kubernetes admission policies required by the custom virtualization stack for those resources.

#### Admission Ownership

`virt-operator` determines which admission webhook entries to install from the `PluggableVirtualizationStack` feature gate in the `KubeVirt` CR. With the gate disabled, existing admission installation behavior remains unchanged. With the gate enabled, `virt-operator` omits the admission webhook entries for the following resources/subresources, because their implementation assumes Libvirt/QEMU as the underlying virtualization components.

1. VirtualMachineInstance
2. VirtualMachine
3. VirtualMachine.Status
4. VirtualMachineInstanceReplicaSet
5. VirtualMachinePool
6. VirtualMachineInstancePreset
7. VirtualMachineSnapshot
8. VirtualMachineRestore
9. Launcher Pod mutation (`virt-launcher-pod-mutator.kubevirt.io` on Pod CREATE), even if `ContainerPathVolumes` is enabled.

Other admission webhook entries, including Structured Plugin admission, retain their existing installation behavior. This exclusion list defines the initial scope and may be revised as additional webhook dependencies are evaluated. Omitting admission entries does not omit the corresponding CRDs.

When `PluggableVirtualizationStack` FG is enabled, the cluster admin deploys and manages replacement admission resources for the above resources/subresources through the standard Kubernetes APIs - using either Admission Webhooks or Policies.

#### Installation and Administrative Responsibility

The operator installation provides the `KubeVirt` and `VirtualizationStackPlugin` CRDs during bootstrap, before a `KubeVirt` CR is created. Workload CRDs such as VM and VMI are installed when `virt-operator` reconciles a `KubeVirt` CR. Administrators may install custom admission webhooks and policies after KubeVirt is up; their readiness is not a prerequisite for KubeVirt core readiness.

The administrator is responsible for installing and verifying all required admission components before allowing VM/VMI workloads, and for maintaining that protection during upgrades. KubeVirt documentation must make clear that its readiness does not imply that a custom stack's admission is installed or ready.


## VirtualizationStackPlugin CRD

The cluster-scoped `VirtualizationStackPlugin` CRD registers the controller renderer for a virtualization stack. Runtime hooks are registered separately through the existing `Plugin` CRD.

```yaml
apiVersion: virstackplugin.kubevirt.io/v1alpha1
kind: VirtualizationStackPlugin
metadata:
  # The resource name identifies the virtualization stack.
  name: cloud-hypervisor-mshv
spec:
  controller:
    renderer:
      apiVersion: v1alpha1
      rpc:
        service:
          namespace: cloud-hypervisor-system
          name: cloud-hypervisor-controller-plugin
          port: 9443
        timeout: 5s
```

A cluster administrator creates the registration; it does not deploy or manage plugin workloads. The CRD records the controller Service reference, rendering API version, and timeout. The rendering API and registration CRD are versioned separately; the rendering contract belongs to VEP 487. Runtime registration and its relationship to the existing `Plugin` CRD belong to VEP 515.

The mechanism that selects a `VirtualizationStackPlugin` registration for workloads remains an open question of this parent VEP. It must coordinate the controller, runtime, and launcher choices without introducing heterogeneous-stack support into the initial scope.

### Deployment and Readiness Lifecycle

A typical custom-stack deployment proceeds as follows:

1. The cluster administrator installs `virt-operator` without creating a `KubeVirt` CR and waits for the bootstrap-installed `VirtualizationStackPlugin` CRD to become `Established=True`.
2. The administrator deploys stack components and makes the launcher image available according to the child proposals.
3. The administrator creates the `VirtualizationStackPlugin` registration and any runtime registrations required by VEP 515. Registrations do not transfer ownership of plugin workloads to virt-operator.
4. The administrator creates the `KubeVirt` CR with `PluggableVirtualizationStack` and the required dependent gates enabled. The operator installs core and workload CRDs while omitting the designated default-stack admission entries.
5. Before allowing workloads, the administrator installs and verifies replacement admission and verifies stack registration and component readiness using the child proposals' contracts. KubeVirt core readiness alone does not establish that the stack or its admission is ready.

## Testing Strategy

Parent-VEP coverage verifies:

- The registration CRD is available during operator bootstrap.
- With the feature gate disabled, existing installation and admission behavior is unchanged.
- With the gate enabled, the operator reconciles the exact retained and omitted admission entries, and Kubernetes does not invoke excluded entries.
- Reconciliation, upgrades, and certificate rotation preserve admission ownership and leave administrator-managed admission resources unchanged.
- KubeVirt core readiness does not depend on custom admission readiness.
- A custom stack and its admission components work together end to end.

Component-specific unit, conformance, failure-handling, and compatibility tests belong to the child proposals.

## Backward Compatibility

The design must preserve two invariants:

1. With the `PluggableVirtualizationStack` feature gate disabled, KubeVirt behavior must be identical to pre-VEP KubeVirt.
2. Upgrades must not disrupt already-running VMs.

Administrators are responsible for coordinating compatible KubeVirt, controller plugin, runtime, launcher, and admission versions. Component-specific version skew, protocol compatibility, and failure handling are defined by the child proposals rather than repeated here.

During upgrades, `virt-operator` must preserve the admission ownership selected by the feature gate: omitted default-stack webhook entries must not be recreated by reconciliation or certificate rotation, and administrator-managed admission resources must not be modified or removed. Administrators are responsible for upgrading their admission components to preserve the KubeVirt API contract. This separation avoids operator ownership conflicts, but does not by itself guarantee compatibility with every KubeVirt release or make switching operating modes safe.

Gate transitions, changes to a selected registration, and removal or rollback of a stack while its VMs exist require an explicit policy before they can be considered supported.

## Graduation Requirements

### Alpha

- [ ] Introduce the `PluggableVirtualizationStack` feature gate and coordinate its use with the child proposals and dependent feature gates.
- [ ] Install the `VirtualizationStackPlugin` CRD during operator bootstrap, before creation of the `KubeVirt` CR.
- [ ] Define registration schema validation, administrative access, and how workloads select a registration consistently across stack components.
- [ ] Verify through an explicit regression test that disabling the feature gate preserves pre-VEP behavior.
- [ ] Define the retained and omitted admission entries, including operations and subresources, and verify that the operator reconciles the correct set for the feature gate.
- [ ] Verify that excluded entries remain absent through operator reconciliation, upgrades, and certificate rotation, and that administrator-managed admission resources remain untouched.
- [ ] Document that administrators may install custom admission after KubeVirt becomes ready and are responsible for admission readiness before allowing VM/VMI workloads. Verify that core readiness does not depend on custom admission readiness.
- [ ] Define supported gate transitions, registration changes, stack removal, and rollback behavior.
- [ ] Complete the child proposals and verify one alternative stack with its admission components end to end.

### Beta

To be defined in a follow-up revision.

### GA

To be defined in a follow-up revision.

## Open Questions

- How is a `VirtualizationStackPlugin` registration selected for workloads, and how is that choice kept consistent with runtime and launcher selection? Is an initial cluster-wide selection sufficient, or is a workload reference needed before heterogeneous stacks are supported?

- Which registration fields require schema validation, and which administrative roles may create or modify registrations?

- Which feature-gate transitions and registration updates or deletions are permitted while VMs using the stack exist?

- What is the supported removal and rollback procedure for an alternative stack, including its administrator-managed admission resources?
