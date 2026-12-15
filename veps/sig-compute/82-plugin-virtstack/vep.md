# VEP 82: Plugin-based generalization of KubeVirt's virtualization stack #82

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: `1.11`
- This VEP targets beta for version: `1.12`
- This VEP targets GA for version: `1.13`

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [ ] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Target version is explicitly mentioned and approved
- [ ] (R) Graduation criteria filled

## Overview

At present KubeVirt can only be used to create and manage virtual machines (VMs) via Libvirt on the QEMU virtual-machine monitor (VMM), with only the hypervisor being configurable between KVM and MSHV. However, this design is limited and hard to maintain because in the wider industry, there are an increasing number of VMMs and hypervisors available - such as Cloud Hypervisor, OpenVMM (VMMs) and HyperV and Xen (hypervisor). Adding and maintaining support for so many backends in-tree in the core KubeVirt repository would make the code difficult to maintain. Furthermore, the dependence of KubeVirt on LibVirt forces any VMM that could be used to have a LibVirt driver, which is untenable.

Therefore, to maximize the adoption of alternative virtualization stacks within KubeVirt, the most preferable design is to decouple it entirely from the underlying virtualization stack (virt-stack) components - and make the virt-stack pluggable. Core KubeVirt would provide the orchestration-related functionalities and offload virtualization-related functionalities to the plugin.

This VEP builds on the Hypervisor Generalization VEP ([#97](https://github.com/kubevirt/enhancements/issues/97)) and continues the discussion carried out in an earlier PR for this VEP: [VEP-PR 83](https://github.com/kubevirt/enhancements/pull/83).

## Motivation

There are multiple reasons to decouple KubeVirt from the underlying virtualization stack components, and **not mandate** the use of Libvirt as an intermediate layer between KubeVirt and the virt-stack.

- **Minimal VMMs enable higher VM density and faster boot times**: For workloads where the Libvirt/QEMU footprint limits VM density or boot time, minimal VMMs such as Cloud Hypervisor and Firecracker offer lightweight alternatives. Decoupling KubeVirt from Libvirt/QEMU would allow these workloads to use a smaller virtualization stack optimized for density and fast startup. Projects such as [kubeswift](https://github.com/kubeswift-io/kubeswift/) demonstrate demand for alternative virtualization stacks in Kubernetes.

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

The mechanisms have different responsibilities, but share infrastructure. The new `VirtualizationStackPlugin` CRD references the controller renderer Service and Structured Plugins `Plugin` CRs for runtime hooks and stack-specific admission. Runtime hook contracts are defined by the virt-handler child proposal ([#487](https://github.com/kubevirt/enhancements/issues/487)).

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

This VEP defines the top-level design for introducing a plugin-based virtualization stack model in KubeVirt. Because this effort requires a broad refactoring of tightly coupled areas in the KubeVirt codebase, it is not practical to capture all detailed design changes in a single document.

Therefore, this VEP captures the overall design, while delegating per-component designs to a set of smaller, focused VEPs. Each of those VEPs will propose and document the detailed design for one specific area of tight coupling in KubeVirt (for example, virt-launcher pod rendering, privileged operations against the VM, discovering node capabilities for label generation.).

The intent is to keep this document focused on overall architecture and coordination, while delegating implementation-level design details to targeted follow-up VEPs.

This proposed design does not alter the KubeVirt v1 API to remove its embedded Libvirt/QEMU semantics. Alternative virtualization stacks must interpret the existing fields where possible and define their behavior for unsupported or inapplicable values. Making the API virtualization-stack-neutral, or adding stack-specific API extensions, is deferred to future design work.

### Scope and Child Proposals

This VEP defines the feature gate, the `VirtualizationStackPlugin` registration CRD, virt-api admission ownership, and cross-component installation and compatibility responsibilities. It does not duplicate component implementation contracts:

| Child proposal | Owned design |
| --- | --- |
| [VEP 487: Pluggable virt-launcher Pod rendering in virt-controller](https://github.com/kubevirt/enhancements/issues/487) | Controller plugin API, rendering, pod assembly, validation, and component-specific failure handling. |
| [VEP 515: Virt-Handler Runtime Plugin](https://github.com/kubevirt/enhancements/issues/515) | Runtime hooks, node labeling and topology, device-plugin ownership, and handler-launcher integration, including migration. |

### Feature Gate

`PluggableVirtualizationStack` is configured through the `KubeVirt` CR:

- **Disabled:** preserve existing default-stack behavior and admission installation. No change in KubeVirt's behavior.
- **Enabled:**
  - Case 1: No `VirtualizationStackPlugin` CR is registered: preserves KubeVirt's original functionality.
  - Case 2: If a `VirtualizationStackPlugin` CR is registered, its status is reported/maintained by KubeVirt. The default stack-specific admission webhooks/policies are not installed. VM/VMI admission is blocked until the `VirtualizationStackPlugin` CR's status is Ready.
- Alternate-stack runtime and admission integration also requires the existing `Plugins` gate.

### Pluggable Admission Wehbooks/Policies

A cluster administrator supplies stack-specific validation and mutation through [Structured Plugins admission references](https://github.com/kubevirt/user-guide/blob/main/docs/cluster_admin/plugins.md#admission-references). The `VirtualizationStackPlugin` registration references `Plugin` CRs whose admission fields identify the required validating/mutating admission policies or webhooks. Admission resource references (i.e., exact policy/webhook names) are not duplicated in the `VirtualizationStackPlugin` CR.

#### Ownership of Stack-Agnostic Admission

The current admission webhooks run both stack-agnostic and Libvirt/QEMU-stack-specific logic. This VEP proposes to decouple them into stack-agnostic component (which holds for all stacks) and default-stack-specific (which holds only for the default Libvirt/QEMU stack).

`virt-operator` will not install the default-stack-specific admission webhooks/policies if `PluggableVirtualizationStack` FG is enabled and a `VirtualizationStackPlugin` CR is registered.

The above admission logic components will be organized as follows:

- Stack-agnostic admission logic will be incorporated into CRD CELs (see kubevirt/kubevirt#20370) and continue to reside in the `virt-api` webhooks.

- The Default-stack-specific admission logic will be moved into Validating and Mutating Admission Policies installed by the `virt-operator`. An example of such a VAP is in kubevirt/kubevirt#20314.

#### Installation and Administrative Responsibility

The `virt-operator` installation provides the `KubeVirt` and `VirtualizationStackPlugin` CRDs during bootstrap, before a `KubeVirt` CR is created. However, the existing Structured Plugins' `Plugin` CRD is installed when `virt-operator` reconciles a `KubeVirt` CR. So, it could happen that a `VirtualizationStackPlugin` CR references a Plugin before the Plugin CRD has been created - in which case the `VirtualizationStackPlugin` CR's status will be Not Ready.

Once the referenced plugins and admissions components are installed and available, the status of the `VirtualizationStackPlugin` will be updated to Ready.

The administrator is responsible for installing compatible stack components and maintaining admission protection during upgrades. KubeVirt enforces the stack readiness gate described below before accepting VM/VMI creation; KubeVirt core readiness alone does not establish stack readiness.


## VirtualizationStackPlugin CRD

The cluster-scoped `VirtualizationStackPlugin` CRD registers the dependencies of a virtualization stack: its controller renderer Service and Structured `Plugin` CRs for runtime/node hooks and admission. A single `Plugin` CR may supply both hooks and admission references.

```yaml
apiVersion: virstackplugin.kubevirt.io/v1alpha1
kind: VirtualizationStackPlugin
metadata:
  # The resource name identifies the virtualization stack.
  name: cloud-hypervisor-mshv
spec:
  pluginRefs:
    - name: clh-mshv-admissions-plugin
    - name: clh-mshv-node-hooks-plugin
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

A cluster administrator creates the registration; the deployment and management of the actual plugins is handled independently by the admin. The CRD records the required `Plugin` references, controller Service reference, rendering API version, and timeout. References may precede the referenced resources. The rendering API and registration CRD are versioned separately; the rendering contract belongs to VEP 487. Runtime hook registration belongs to VEP 515.

If a CR of the `VirtualizationStackPlugin` exists and the `PluggableVirtualizationStack` FG is enabled, that indicates that this KubeVirt cluster runs on an alternate virtualization stack. So all the plugins listed in the above CR would be invoked. Per-VMI stack selection and multiple stacks in the same cluster are out of scope for this VEP.


### Readiness Status

A controller in `virt-operator` maintains the registration's `status`, including a `Ready` condition with `observedGeneration`, reason, message, and transition time. It continuously monitors:

- Existence of every referenced `Plugin` CR.
- Existence of the admission policies/webhook configurations referenced by those plugins and the required policy bindings.
- Existence of the controller renderer Service and referenced port, with ready EndpointSlice endpoints.

Missing or deleting dependencies, unavailable dependency APIs, or unavailable renderer endpoints keep the stack non-ready, with reasons identifying unmet requirements. `Ready=True` requires all checks to pass for the current spec generation. VM/VMI creation is rejected while the cluster's `VirtualizationStackPlugin` registration lacks a current `Ready=True` condition. Loss of readiness blocks new creations without disrupting already-running VMs.

This does not require new status reporting on `Plugin` CRs. Readiness of the `VirtualizationStackPlugin` CR implies that all the plugins for the custom virtualization stack are installed, but it doesn't guarantee functional correctness (that is the responsibility of plugin authors and cluster admin). The exact status schema and creation-gate enforcement mechanism remain to be defined.

### Deployment and Readiness Lifecycle

A typical custom-stack deployment proceeds as follows:

1. The cluster administrator installs `virt-operator` without creating a `KubeVirt` CR and waits for the bootstrap-installed `VirtualizationStackPlugin` CRD to become `Established=True`.
2. The administrator creates the `VirtualizationStackPlugin` registration. Missing dependencies leave it non-ready.
3. The administrator creates the `KubeVirt` CR with `PluggableVirtualizationStack` and `Plugins` enabled. The operator installs core components, the `Plugin` CRD, and workload CRDs, retaining stack-agnostic admission but excluding default-stack-specific admission for the alternative stack.
4. The administrator deploys stack components and creates the referenced `Plugin` CRs and admission resources and bindings.
5. The readiness controller sets `Ready=True` once all dependency checks pass, allowing VM/VMI creation.

## Testing Strategy

Parent-VEP coverage verifies:

- The registration CRD is available during operator bootstrap.
- With the feature gate disabled, existing installation and admission behavior is unchanged.
- With the gate enabled, stack-agnostic admission remains active and stack-specific admission is invoked if `VirtualizationStackPlugin`  CR is registered. Otherwise, the default-stack behavior is retained.
- Reconciliation, upgrades, and certificate rotation preserve admission ownership and leave administrator-managed admission resources unchanged.
- KubeVirt core readiness does not depend on custom admission readiness.
- Missing dependencies, unavailable APIs, and renderer endpoint loss keep stack readiness false and block VM/VMI creation; dependency recovery restores readiness without affecting running VMs.
- Registration updates invalidate stale readiness until the current generation is checked, and late installation of the `Plugin` CRD does not block KubeVirt installation.
- A custom stack and its admission components work together end to end.

Component-specific unit, conformance, failure-handling, and compatibility tests belong to the child proposals.

## Backward Compatibility

The design must preserve two invariants:

1. With the `PluggableVirtualizationStack` feature gate disabled, KubeVirt behavior must be identical to pre-VEP KubeVirt.
2. Upgrades must not disrupt already-running VMs.

Administrators are responsible for coordinating compatible KubeVirt, controller plugin, runtime, launcher, and admission versions. Component-specific version skew, protocol compatibility, and failure handling are defined by the child proposals rather than repeated here.

During upgrades, `virt-operator` must preserve the admission ownership selected by the feature gate and stack registration: excluded default-stack-specific admission must not be reintroduced by reconciliation or certificate rotation, stack-agnostic admission must remain active, and administrator-managed admission resources must not be modified or removed. Administrators are responsible for upgrading their admission components to preserve the KubeVirt API contract. This separation avoids operator ownership conflicts, but does not by itself guarantee compatibility with every KubeVirt release or make switching operating modes safe.

Gate transitions, changes to a selected registration, and removal or rollback of a stack while its VMs exist require an explicit policy before they can be considered supported.

## Graduation Requirements

The sections above describe the intended design. Alpha implements a subset; readiness monitoring, readiness-based workload admission gating, and the admission split are deferred to beta.

### Alpha

- [ ] Introduce the `PluggableVirtualizationStack` feature gate and coordinate its use with the child proposals and dependent feature gates.
- [ ] Install the `VirtualizationStackPlugin` CRD during `virt-operator` bootstrap, before creation of the `KubeVirt` CR.
- [ ] Define `VirtualizationStackPlugin` schema validation, administrative access, and how workloads select a registration consistently across stack components. Include an optional `status` field, left unpopulated in alpha.
- [ ] Verify through explicit regression tests that disabling the feature gate, or enabling it without a stack registration, preserves pre-VEP behavior.
- [ ] Implement all-or-nothing admission ownership: omit all KubeVirt admission webhooks and policies for registered custom stacks, with administrators supplying all required replacement admission through Structured Plugins.
- [ ] Verify that admission ownership is preserved through operator reconciliation, upgrades, and certificate rotation, and that administrator-managed admission resources remain untouched.
- [ ] Document administrator responsibility for verifying all the plugin dependencies before submitting workloads; Alpha stage has no readiness controller or readiness-based workload admission gate.
- [ ] Verify that plugins may be installed after the `KubeVirt` CR and that core installation and readiness do not depend on stack readiness.
- [ ] Define supported gate transitions, registration changes, stack removal, and rollback behavior.
- [ ] Complete the child proposals and verify one alternative stack with its admission components end to end.

### Beta

- [ ] Separate stack-agnostic and stack-specific admission logic. Stack-specific admission logic would be moved to VAPs/MAPs installed by the `virt-operator`, while stack-agnostic admission logic will either remain in `virt-api`-based webhook or be moved to the CRD CELs. Stack-agnostic admission would be enabled for custom stacks as well.
- [ ] Define and verify the alpha-to-beta admission ownership transition without admission gaps or conflicting mutation.
- [ ] Implement the virt-operator controller that monitors referenced dependencies and populates `VirtualizationStackPlugin.status`.
- [ ] Gate VM/VMI creation on `VirtualizationStackPlugin` stack readiness, covering missing dependencies, dependency loss and recovery, and unavailable APIs without disrupting running VMs.
- [ ] Verify that readiness reconciliation tolerates late dependency installation and does not block KubeVirt core installation or readiness.

### GA

To be defined in a follow-up revision.

## Open Questions

- How is a `VirtualizationStackPlugin` registration selected for workloads, and how is that choice kept consistent with runtime and launcher selection? Is an initial cluster-wide selection sufficient, or is a workload reference needed before heterogeneous stacks are supported?

- Which registration fields require schema validation, and which administrative roles may create or modify registrations?

- Which feature-gate transitions and registration updates or deletions are permitted while VMs using the stack exist?

- What is the supported removal and rollback procedure for an alternative stack, including its administrator-managed admission resources?
