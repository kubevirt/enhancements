# VEP 487: Pluggable virt-launcher Pod Rendering in virt-controller

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: `v1.11.0`
- This VEP targets beta for version: TBD
- This VEP targets GA for version: TBD

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [ ] (R) Enhancement issue created, which links to this document
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

This document is a focused companion to
[VEP 82: Plugin-based generalization of KubeVirt's virtualization stack](https://github.com/kubevirt/enhancements/issues/82).
It defines how `virt-controller` makes rendering of `virt-launcher` Pods
pluggable while retaining ownership of Kubernetes orchestration and final Pod
assembly.

Today, `virt-controller` renders a `virt-launcher` pod spec that contains several values specific to the in-tree Libvirt/QEMU virtualization stack. Examples are the `compute` container's image itself, command-line arguments, runtime directories, memory overhead, and stack-specific node-selectors. This prevents an out-of-tree virtualization stack from supplying its own `virt-launcher` without modifying KubeVirt core.

This VEP proposes two hook points in the launcher pod rendering process to invoke plugin rendeirng logic:

  1. An RPC renderer which receives the VMI and resolved rendering context. It returns a
`StackRenderResult` containing the stack-specific parts for `virt-controller`
to assemble into a Pod.

  2. A CEL (Common Expression Language) renderer instead
modifies the Pod produced by default in-tree rendering. `virt-controller`
validates the final Pod in both cases.

## Motivation

The current launcher Pod renderer combines common KubeVirt Pod construction
with details required by the in-tree Libvirt/QEMU/KVM stack.

Examples of stack-specific behavior include:

- selecting the `virt-launcher` image;
- setting the launcher command, arguments, and environment;
- mounting `/var/run/libvirt` and other runtime directories;
- calculating memory consumed by the VMM and management processes;
- selecting nodes by machine type, CPU model, firmware, or stack capability;

A stack-rendering RPC lets alternate stacks supply these parts while reusing
KubeVirt's generic storage, resource allocation and orchestration related fields.
CEL provides a declarative option for stacks that only need to modify the
default-rendered Pod.

## Goals

- Support RPC plugins that receive the VMI and rendering context and return
  a typed `StackRenderResult`.
- Support CEL plugins that modify the default-rendered launcher Pod before
  final validation.
- Keep stack-specific rendering in the selected renderer and common Pod
  assembly in `virt-controller`.
- Keep Kubernetes clients, informer stores, controller caches, and cluster-state
  lookups inside `virt-controller` core.
- Validate stack-rendering results and enforce cluster policy on the assembled
  Pod.
- Isolate renderer failures to affected VMIs and avoid making
  `virt-controller` unavailable.
- Preserve current Libvirt/QEMU/KVM rendering behavior when the feature is
  disabled or the default in-tree renderer is selected.
- Define the plugin interface such that it can be versioned and tested independently
  of a specific virtualization stack.

## Non Goals

- Making admission webhooks, `virt-handler`, node labeling, or
  `virt-launcher` lifecycle APIs pluggable. Those are covered by the parent VEP
  or separate follow-up VEPs.
- Defining how a VMI selects a virtualization stack.
- Removing Libvirt/QEMU semantics from the KubeVirt v1 API. Generalizing the KubeVirt API
  to make it virtualization-stack-agnostic is a much bigger work that will be taken up in 
  the future based on the learnings from the parent VEP #82.
- Allowing a renderer plugin to create Kubernetes resources or call back into
  `virt-controller`.
- Exposing controller-local clients, informer stores, or Go implementation
  types through the proposed plugin API. The plugin implementation does not have access to any data structures from core KubeVirt. The plugin implementation should be self-sufficient and not 
  depend on more information from `virt-controller` than what is provided via the interface.


## Definition of Users

- **Virtualization stack developers** who provide a launcher implementation
  and need to construct its Pod without changing KubeVirt core.
- **Platform operators** who install and configure virtualization stack
  plugins.
- **KubeVirt maintainers** who own the renderer contracts, orchestration, and
  final validation.
- **KubeVirt distributors** who may ship additional renderers while preserving
  the upstream control-plane contract.

## User Stories

- As a cluster administrator, I want to run VM workloads on a virtualization
  stack that KubeVirt does not support in tree, without maintaining a fork of
  KubeVirt.
- As a cluster administrator, I want to use a specialized virtualization stack
  for workloads that require different hypervisor capabilities, hardware
  integration, isolation properties, or performance characteristics.
- As a virtualization stack developer, I want to integrate an experimental or
  niche launcher with KubeVirt so that users can exercise it in real clusters
  and provide feedback before it is considered for broader upstream support.
- As a KubeVirt distributor, I want to ship and support a differentiated
  virtualization stack while continuing to consume upstream KubeVirt releases
  without carrying invasive changes to `virt-controller`.

## Repos

- [kubevirt/kubevirt](https://github.com/kubevirt/kubevirt)
- [kubevirt/enhancements](https://github.com/kubevirt/enhancements)
- Out-of-tree repositories that implement stack-rendering RPC services

## Breakdown of Virt Launcher pod rendering process

The rendering of the Virt-Launcher Pod from the VMI and cluster configuration has 2 conceptual parts:

1. **Stack-level rendering.** The launcher image, command, runtime volumes,
   sidecars, memory overhead, and device requirements depend on the
   virtualization stack. CPU architecture, firmware, and the stack's node
   capabilities also affect these choices. During migration, the stack
   determines the CPU compatibility requirements of the target.
2. **KubeVirt-level Gneeric Pod rendering.** Guest storage, cloud-init and secret mounts,
   user hook sidecars, resource allocation, and DRA integration belong to
   KubeVirt. KubeVirt also owns Pod identity, common scheduling and security
   policy, and migration orchestration.

Today, the VMI controller in `watch/vmi/lifecycle.go` calls
`TemplateService.RenderLaunchManifest` for a normal launch, or
`RenderLaunchManifestNoVm` for a temporary storage-provisioning Pod.
The migration controller's `createTargetPod` calls `RenderMigrationManifest`
with the VMI, migration, and source Pod. All 3 entry points use the private
`renderLaunchManifest` function in `TemplateService` to build the Pod. `createTargetPod` then adds
migration-specific metadata, scheduling constraints, and SELinux settings
before creating the target Pod.

These paths mix stack-level and KubeVirt-level rendering. This VEP separates
the 2 parts so a plugin can replace stack-level rendering over RPC or modify
the assembled default Pod with CEL.

## Design

### Rendering Pipeline

`TemplateService` will expose the same 3 entry points as today:

  1. `RenderLaunchManifest`,
  2. `RenderLaunchManifestNoVm`, and
  3. `RenderMigrationManifest`.
  
Each entry point calls `renderStack` and then `assembleFinalPod`. When an RPC
renderer is configured, `renderStack` calls the RPC service for a
`StackRenderResult`. Otherwise, including when a CEL renderer is configured,
the in-tree renderer selected by the current hypervisor configuration
(Libvirt/QEMU/KVM or Libvirt/QEMU/MSHV) returns the same result type.

Both results go through the same Pod assembly stage. A configured CEL
renderer runs after assembly and before final Pod validation. The controller that called `TemplateService`
only creates the final pod returned by it.

```mermaid
flowchart TB
    classDef plugin fill:#fce4ec,stroke:#ad1457,color:#4a1028
    classDef coreRefactored fill:#fff3e0,stroke:#ef6c00,color:#4e2600
    classDef coreUnchanged fill:#e3f2fd,stroke:#1565c0,color:#102a43
    Controller["VMI / migration controller"]
    subgraph Template["TemplateService"]
        Entry["RenderLaunchManifest / RenderLaunchManifestNoVm<br/>RenderMigrationManifest"]
        Stack["renderStack"]
        InTree["In-tree stack renderer"]
        Assembly["Validate StackRenderResult<br/>assembleFinalPod"]
        CEL["Evaluate CEL and apply Pod modifications"]
        Final["Validate final Pod"]
    end
    Plugin["RPC stack renderer Service"]
    API["Kubernetes API server"]
    Controller -->|"VMI + core rendering inputs"| Entry
    Entry --> Stack
    Stack -->|"no RPC renderer configured"| InTree
    Stack -->|"RPC: VMI + StackRenderContext"| Plugin
    Plugin -->|"StackRenderResult"| Assembly
    InTree -->|"StackRenderResult"| Assembly
    Entry -->|"original VMI + core assembly inputs"| Assembly
    Assembly -->|"no CEL renderer configured"| Final
    Assembly -->|"CEL renderer configured: default-rendered Pod"| CEL
    CEL -->|"modified Pod"| Final
    Final -->|"Pod"| Controller
    Controller -->|"create Pod"| API
    class Plugin,CEL plugin
    class Stack,Assembly,Final coreRefactored
    class Controller,Entry,API,InTree coreUnchanged
```

Legend for above flowchart:

```mermaid
---
config:
  flowchart:
    nodeSpacing: 12
    padding: 6
---
flowchart TB
    classDef plugin fill:#fce4ec,stroke:#ad1457,color:#4a1028
    classDef coreRefactored fill:#fff3e0,stroke:#ef6c00,color:#4e2600
    classDef coreUnchanged fill:#e3f2fd,stroke:#1565c0,color:#102a43
    LegendPlugin["External plugin"]:::plugin
    LegendRefactored["New or refactored KubeVirt core"]:::coreRefactored
    LegendUnchanged["Unchanged KubeVirt core"]:::coreUnchanged
```

The stack-rendering interface is defined in `TemplateService`:

```go
type StackRenderer interface {
    Render(
        context.Context,
        *virtv1.VirtualMachineInstance,
        StackRenderContext,
    ) (StackRenderResult, error)
}
```

The RPC adapter handles serialization and deadlines.
The plugin owns its Deployment and Service. Rendering is side-effect-free;
errors prevent Pod creation for the affected VMI.

### Relationship to VEP 359

VEP ([#359](https://github.com/kubevirt/enhancements/issues/359) proposes a `ManifestRenderer` - that still remains the
Pod-producing interface. `StackRenderer` is an internal extension point within
`TemplateService`. The offline renderer used by `PodFromVM` and `PodFromVMI`
leaves the plugin unset and uses the in-tree implementation without calling RPC
or evaluating CEL.

### Renderer Input

The RPC request carries the contract version, a VMI copy, and
`StackRenderContext`. Core resolves the cluster state needed by the renderer.
The plugin receives no clients or informer caches.

```go
type StackRenderContext struct {
    Architecture                       string             // Fallback when spec.architecture is empty.
    Mode                               LauncherRenderMode // launch, migration-target, provisioning.
    AdditionalGuestMemoryOverheadRatio *string            // nil when no cluster ratio is configured.
    Migration                          *MigrationContext  // Set only for migration-target.
}

type MigrationContext struct {
    SourceNodeLabels       map[string]string
    SourcePodNodeSelectors map[string]string
}
```

Core clears inline `userData`, `userDataBase64`, `networkData`, and
`networkDataBase64` from both cloud-init formats in the request copy.
Secret references remain names. The original VMI is unchanged and remains
available to Pod assembly and the launcher runtime.

For migration, core supplies source-node labels and source-Pod selectors as
separate snapshots. Decentralized migration transfers both snapshots.
Labels are passed without stack-specific prefix filtering. The renderer uses
established source-Pod compatibility selectors where present.

### Renderer Output and Pod Assembly

The RPC returns:

```go
type StackRenderResult struct {
    Compute         corev1.Container   // Image, command, args, env, stack mounts. Resources unset.
    ExtraContainers []corev1.Container // Stack sidecars.
    Volumes         []corev1.Volume    // Stack volumes.
    NodeSelector    map[string]string  // Stack-required selectors.
    Overhead        resource.Quantity  // Stack overhead, ratio already applied.
    Devices         []string           // Stack devices to request; empty when none are needed.
}
```

`assembleFinalPod` adds VMI storage and secret mounts, user hook sidecars,
common supporting containers, and Pod policy. It sets the compute resources,
name `compute`, and first-container position. Resource calculation uses the
stack overhead plus KubeVirt's supplementary overhead.

Assembly also sets owner references, `kubevirt.io/created-by`, image pull
policy, seccomp, runtime class, and SELinux policy. It merges common and stack
scheduling requirements while preserving VMI selector precedence.

For migration, assembly adds the migration label and annotation, added node
selectors, source anti-affinity, handler-image affinity where required, and
the target SELinux level. Stack-specific CPU selectors come from the renderer.

### CEL Renderer

A CEL renderer is an alternative to an RPC renderer, not a second step after
RPC rendering. `virt-controller` first renders and assembles the Pod using the
default in-tree path. It then evaluates the registered CEL expressions against
that Pod in-process and applies the resulting modifications. The CEL renderer
does not implement `StackRenderer` or return a `StackRenderResult`.

### Registration

The initial `VirtualizationStackPlugin` API supports only RPC renderer plugins.
An RPC registration identifies the Service:

```yaml
apiVersion: virstackplugin.kubevirt.io/v1alpha1
kind: VirtualizationStackPlugin
metadata:
  name: openvmm-mshv
spec:
  controller:
    renderer:
      apiVersion: v1alpha1
      rpc:
        service:
          namespace: openvmm-system
          name: openvmm-controller-plugin
          port: 9443
        timeout: 5s
  runtime:
    socketName: openvmm-mshv.sock
```

When CEL support is added, a renderer registration selects either RPC or CEL,
not both. A CEL registration does not require a Service. The CEL configuration
schema will be defined in phase 2.

### Renderer Selection

The parent VEP defines how a virtualization stack is selected. If the selected
stack declares a renderer in its `VirtualizationStackPlugin` resource,
`virt-controller` uses the corresponding RPC or CEL path.

The selection is stable for the lifetime of a launcher Pod. Reconciliation may
re-render before Pod creation, but it must not mutate an already-created
launcher Pod to a different stack or renderer. Migration targets use the same
stack as the source VMI.

An unset plugin selects the in-tree renderer without post-processing. A missing
or unavailable configured plugin is an error.

### Validation

Core validates the `StackRenderResult` before assembly: required compute
fields, permitted container fields and devices, volume references, name
collisions, and output size limits. After any CEL modifications, core validates
the final Pod before creation to enforce cluster policy and preserve
core-owned fields such as compute resources.

### Failure Handling and VMI Status

Renderer failure never makes `virt-controller` itself unready. It prevents Pod
creation only for the affected VMI.

Registration, version compatibility, RPC, CEL, and validation failures are
reported through VMI conditions and rate-limited events. Messages include the
selected stack and a sanitized error summary, not the full request.

RPCs have bounded deadlines. Recovery uses controller work-queue retry and
backoff. A failed plugin invocation never falls back to another stack or to
the unmodified default Pod.

## API Versioning

The `VirtualizationStackPlugin` CRD and stack-rendering RPC API are versioned
separately. The configured rendering API version determines:

- input field semantics;
- `StackRenderResult` fields and assembly rules;
- supported modes;
- final validation rules.

Core calls the configured rendering API directly. There is no version
negotiation or `GetPluginInfo` handshake. Unsupported configured API versions
are rejected explicitly.

Changes that only add optional input or response fields may be compatible.
Changes to required fields or interpretation of existing fields require a new
version.

## Update/Rollback Compatibility

The `PluggableVirtualizationStack` feature gate guards plugin selection and
dispatch during alpha.

With the gate disabled, only the default in-tree virtualization stack is supported:

- RPC and CEL renderers are not invoked;
- existing VM and VMI APIs require no changes.
- The in-tree renderer and final assembly preserve existing launcher Pod
  behavior. Golden and end-to-end tests enforce this invariant.

Already-running launcher Pods are not re-rendered during a
`virt-controller` upgrade. A renderer update affects only Pods rendered after
the new plugin generation is observed. Operators are responsible for ensuring
that plugin updates remain compatible with the corresponding runtime and
launcher images.

During a KubeVirt upgrade, the cluster administrator is responsible for
upgrading the plugin as needed and verifying that it supports the target
KubeVirt version.

Rollback cannot preserve VMIs created with a renderer or stack unknown to the
rolled-back KubeVirt version.

## Design Alternatives

### Complete Pod Returned by the Plugin

A complete-Pod contract makes the plugin responsible for KubeVirt storage,
ownership, sidecars, and policy. A typed stack result keeps those
responsibilities in core and gives plugin authors a smaller contract.

### Core-to-Plugin RPC Contract defined as Fine-grained Functions

The parent VEP originally proposed RPCs such as `GetLauncherImage`,
`GetLauncherCommand`, `GetAdditionalVolumes`, `GetLauncherCapabilities`,
`GetRunAsUserGroup`, and `GetNodeSelectors`.

A single RPC returns the stack's rendering result together. This avoids
multiple round trips and ordering dependencies between calls.

### Deploy Renderer Plugin as a Sidecar of `virt-controller`

Running an RPC renderer beside each `virt-controller` avoids a cluster Service
call but couples plugin installation, scaling, upgrade, and failure domains to
the core Deployment.

The independently managed Service model keeps that lifecycle separate.

## Implementation Plan

1. **Phase 1 (alpha): RPC only.** Add the versioned RPC contract, renderer
   adapter, and shared Pod assembly while preserving the default in-tree
   rendering behavior.
2. **Phase 2: CEL rendering.** Add CEL as an alternative renderer type.
   Render the Pod using the default in-tree path, then apply CEL modifications
   before final Pod validation.
3. **Phase 3: Structured Plugins integration.** Expose the launcher-rendering
   API through the Structured Plugins (#190)
   mechanism. The launcher-rendering API may change to meet the requirements
   of that mechanism.

## Functional Testing Approach

### Unit tests

- Verify the in-tree default renderer produces semantically equivalent Pods to
  the pre-refactor path.
- Run the same output-validation test table against the in-tree default
  renderer and RPC adapter.
- Verify RPC plugins receive a sanitized VMI copy and rendering context and
  return a `StackRenderResult`.
- Verify assembly preserves core-owned fields, VMI storage, user hook sidecars,
  resource calculation, and supplementary overhead.
- Verify migration context preserves custom source labels and established
  source-Pod selectors for local and decentralized migration without requiring
  Libvirt CPU labels for custom stacks.
- Verify oversized, malformed, incomplete, and conflicting results are rejected.
- Verify configured API-version validation, deadlines, cancellation, status mapping, and
  malformed responses.
- Verify offline rendering remains in-tree without calling RPC or evaluating CEL.


### Conformance tests

A standalone conformance suite is published for plugin implementers to run
against an RPC service without deploying a KubeVirt cluster. It verifies:

- deterministic and idempotent rendering;
- supported render modes;
- valid stack fragments and resource ownership;
- compatibility with core Pod assembly;
- error handling;
- final-Pod validation compatibility.

The suite supplies representative render requests and checks the responses
against the versioned stack-rendering contract.

### Functional and end-to-end tests

- Start a VMI using the in-tree default renderer with the feature gate both
  disabled and enabled.
- Start equivalent VMIs using an RPC renderer.
- Verify migration-target and provisioning modes.
- Make the RPC service unavailable and verify only affected VMIs fail and
  recover after service restoration.
- Return a forbidden privileged container and verify Pod creation is blocked.
- Upgrade `virt-controller` while VMIs rendered by the RPC plugin are running.
- Verify renderer updates affect new Pods without mutating running Pods.
- In phase 2, verify a CEL renderer modifies the default-rendered Pod and that
  CEL errors or invalid modifications prevent Pod creation.

## Implementation History

- 2026-10-02: Initial companion VEP drafted.
- 2026-10-14: Changed the plugin contract to complete Pod construction over
  RPC only.
- 2026-11-15: Restore CEL alongside RPC and pass the default-rendered launcher
  Pod, VMI, and renderer context to plugins.
- 2026-12-07: Split stack rendering from final Pod assembly using an RPC
  `StackRenderResult` contract.

## Graduation Requirements

### Alpha

For Alpha v1:

- [ ] Guard renderer selection and dispatch with the
  `PluggableVirtualizationStack` feature gate.
- [ ] Demonstrate semantic equivalence of the in-tree default renderer with
  pre-refactor behavior.
- [ ] Implement the versioned VMI and `StackRenderContext` request and
  `StackRenderResult` response contract.
- [ ] Add RPC renderer configuration to `VirtualizationStackPlugin` and
  implement the adapter.
- [ ] Implement shared final Pod assembly and stack-result validation.
- [ ] Run output-validation tests against the in-tree renderer and RPC adapter.
- [ ] Demonstrate one non-default virtualization stack end to end.
- [ ] Verify that invalid output from the renderer plugin cannot create a Pod.
- [ ] Verify that a renderer failure affects only VMIs selecting that renderer.

For Alpha v2:

- [] Add the CEL-based launcher rendering as another hook point.
- [] Migrate launcher-rendering API to be a part of Structured Plugins.


### Beta

- [ ] Launcher rendering API through Structured Plugins should be stable and serve the use-cases of custom virtualization stacks.
- [ ] Expose the launcher-rendering API as part of the Structured Plugins
  mechanism.
- [ ] Implement stack-rendering RPC discovery, mTLS, deadlines,
  cancellation, and error mapping.
- [ ] Run contract tests against RPC renderers.
- [ ] At least two non-default RPC stack implementations have exercised the
  contract.
- [ ] The renderer API has documented compatibility and deprecation policies.
- [ ] Upgrade and rollback behavior are covered by CI.
- [ ] RPC load, failover, and backoff behavior is validated at supported
  control-plane scale.
- [ ] The conformance suite is published for out-of-tree plugin authors.
- [ ] Security review of registration, mTLS, and final validation is complete.
- [ ] No unresolved high-severity renderer isolation or validation defects.

#### On-By-Default Readiness

- [ ] The default renderer has no known behavior regression.
- [ ] VEP #82 (PR #311) is proposing `status` field for the `VirtualizationStackPlugin` CRD.
  If the registered renderer is unavailable, the status of `VirtualizationStackPlugin` CR will be `NotReady`, which will block workload admission.
- [ ] Metrics and alerts distinguish plugin failures from core reconciliation
  failures.
- [ ] Documentation covers installation, upgrades, troubleshooting, and
  removal.

### GA

- [ ] The render contract and compatibility policy are stable.
- [ ] The feature gate is removed.
- [ ] RPC implementations have sustained multi-release usage.
- [ ] All supported upgrade and rollback paths are continuously tested.
- [ ] Conformance is required for supported third-party renderers.

## Open Questions

- Which resolved inputs are needed for emulation and stack-affecting feature
  configuration?
- How should the result express stack-specific affinity and probe translation?
- Which volume names and runtime paths form the shared contract between stack
  rendering and core storage and supporting containers?
- Which protobuf representation will preserve Kubernetes unknown fields while
  remaining consumable by out-of-tree plugins?
- What RPC timeout and concurrency defaults are appropriate at supported VMI
  creation rates?
- What authentication authority issues and rotates renderer server and client
  certificates?
- Which VMI condition should own render failures before the VMI has a launcher
  Pod?
