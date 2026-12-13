# VEP #190: Kubevirt Structured Plugins

Owners:
- @iholder101
- @vladikr

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.9. 
- This VEP targets alpha 2 for version: v1.10.
- This VEP targets alpha 3 for version: v1.11.
- This VEP targets beta for version:
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [ ] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Target version is explicitly mentioned and approved
- [ ] (R) Graduation criteria filled

## Table of contents

- [Release Signoff Checklist](#release-signoff-checklist)
- [Overview](#overview)
- [Motivation](#motivation)
- [Goals](#goals)
- [Non Goals](#non-goals)
- [Definition of Users](#definition-of-users)
- [User Stories](#user-stories)
- [Repos](#repos)
- [Design](#design)
  - [The Launcher Hook](#the-launcher-hook)
    - [Launcher hook modes](#launcher-hook-modes)
    - [Guest Definition Hook](#guest-definition-hook)
    - [CEL list merge](#cel-list-merge)
    - [PreBoot Hook](#preboot-hook)
    - [PreMigrationSource Hook](#premigrationsource-hook)
    - [Launcher hook points](#launcher-hook-points)
    - [Launcher hook API examples](#launcher-hook-api-examples)
  - [The Node Hook](#the-node-hook)
    - [Node hook points](#node-hook-points)
    - [Node hook API examples](#node-hook-api-examples)
  - [Admission Policies and Webhooks](#admission-policies-and-webhooks)
    - [Admission options](#admission-options)
    - [API example:](#api-example)
  - [Plugin metadata](#plugin-metadata)
- [API Examples (full version)](#api-examples-full-version)
- [Alternatives](#alternatives)
- [Limitations](#limitations)
  - [Domain schema coverage](#domain-schema-coverage)
- [Possible future enhancements](#possible-future-enhancements)
  - [Versioning and Upgrade Path](#versioning-and-upgrade-path)
  - [multi-plugin support](#multi-plugin-support)
  - [NodeReconcile Hook](#nodereconcile-hook)
  - [Split to more parte CRDs](#split-to-more-parte-crds)
- [Scalability](#scalability)
- [Update/Rollback Compatibility](#updaterollback-compatibility)
- [Functional Testing Approach](#functional-testing-approach)
- [Implementation History](#implementation-history)
- [Graduation Requirements](#graduation-requirements)
  - [Alpha](#alpha)
  - [Alpha 2 (v1.10)](#alpha-2-v110)
  - [Alpha 3 (v1.11)](#alpha-3-v111)
  - [Beta](#beta)
  - [GA](#ga)

## Overview

KubeVirt currently has a gated feature that allows for virtual machine (VM) customization through a sidecar model that modifies raw libvirt XML.
While functional, this approach is very limited (see below), and untrivial to create complex features with.

This proposal is building on the philosophy of frameworks like NRI (Node Resource Interface).
It introduces a structured hooking-based plugin mechanism to replace the existing "sidecar hook" model.
The new mechanism will enable a safer, holistic, maintainable and powerful way of integrating out-of-tree functionality
into KubeVirt.

Not only will this plugin mechanism be able to modify the domain XML in a more structured way, but this proposal adds
node-level hooks to perform operations by virt-handler, allowing privileged modifications to resources like
housekeeping CPUs, PRlimit, or node sockets.

Additionally, we propose integrating Kubernetes' Mutating Admission Policy to extend customization to pod and vmi
specifications, enhancing the flexibility of virtual machine deployments.

## Motivation

Often, KubeVirt features must be implemented through external extensions rather than in-tree changes.
See user stories below for detailed cases where this is needed.

The current hooking mechanism in KubeVirt allows sidecars to directly modify libvirt XML.
While this is helpful, this is an extremely partial and fragile solution that does not allow for
complex features to be implemented completely out of tree.
For example, it lacks the ability to perform node-level (possibly privileged) operations,
change the virt-launcher's resources, modify the VMI's conditions, and more.

This proposal suggests to deprecate and eventually remove the old Sidecar hook approach.

Instead, we will be introducing a complete and full plugin mechanism that will allow for complex features
to be implemented entirely out of tree, while being able to perform node-level operations,
modify objects like pods, VMs and VMIs via admission techniques and much more.
This will be achieved by introducing a `Plugin` Custom Resource Definition (CRD) that will serve as a central
place to capture all plugin-related components, which will let the admin both reason about a plugin easily
and to permit only whatever's acceptable by him via admission policies.

## Goals

The high level goal is to allow complex features to be implemented out-of-tree while integrating well with KubeVirt.

For example, this includes:
- Support a structured way of modifying the `DomainSpec` via plugins connected at well-defined hook points.
- Support two plugin modes: simple CEL-based and advanced sidecar-based.
- Support modifying Kubernetes objects (e.g. VM, VMI, virt-launcher pod, other pods, etc) via admission policies or webhooks.
  this can be helpful to modify properties like resources, conditions (e.g. migratability), etc.
- Track and depend on Kubernetes Admission Policies and Webhooks as part of a plugin,
  providing a central place to reason about objects modifications and validations.
- Support node-level (possibly privileged) operations in virt-handler via trusted plugins in well-defined hook points.
- Deprecate and eventually remove the `Sidecar` feature gate.

## Non Goals

- Allowing arbitrary, unvalidated XML modifications.
- Provide a helper library/framework for simplifying Plugin development (this should be addressed in a follow-up VEP).

## Definition of Users

- KubeVirt Developer: aims to develop features for KubeVirt.
- Cluster administrator: in charge of managing clusters in production.

## User Stories

- As a cluster admin, I would like to extend or modify KubeVirt in my clusters, but I am not interested in forking
  KubeVirt or rebuilding it due to the maintenance overhead.
- As a KubeVirt developer, I would like to design a feature for advanced VM owners, so that they can test it quickly
  and provide feedback. When it is in good shape, I would like to file a mature VEP with a POC and feedback from
  real users.
- As a KubeVirt developer of a very complex feature, I understand that a VEP would be challenging to review and comprehend.
  To help the community understand my intentions, I wish to build a high-quality POC that demonstrates a limited-scoped
  working feature to serve as a base ground for an enhancement proposal discussion.
- As a KubeVirt developer, I want to be able to develop a feature that the core
  KubeVirt community does not aim to maintain for at least one of these reasons:
  - A niche specialized behavior is needed that does not make sense upstream.
  - Too complex / dangerous / for most use-cases.
  - No expertise in this subject among the community members (no one to maintain it).

## Repos

kubevirt/kubevirt

## Design

The architecture of the new Plugin mechanism will consist of these different components:
**launcher hook**, **node hook**, **mutating policies** and **plugin metadata**.

Let's describe them one by one,
then explain the overall CRD structure that centralizes all plugin-related configuration and components.

### The Launcher Hook

Launcher hooks run inside `virt-launcher` at well-defined hook points in the VM lifecycle. Each entry in
`launcherHooks` selects a **mode** - `cel` or `sidecar` - and the **hook point(s)** it applies to. A `cel` entry
targets a single hook point (`hookPoint`) with an inline expression; a `sidecar` entry declares a socket and lists
the hook points it serves (`permittedHooks`), so one sidecar can handle several hook points. Shared fields
(`condition`, `failureStrategy`, `timeout`) live at the hook entry level. Hooks are applied in declaration order
within a plugin, and in alphabetical order by plugin name across plugins.

#### Launcher hook modes

Each launcher hook entry uses one of two modes:

**Simple (`cel`)**: A CEL expression evaluated inline, targeting a single hook point via `hookPoint`.
These are valuable for changes that do not require complex logic, and are easily deployable - no need to write
code, build a container image, or run a sidecar. The expression's input/output type is determined by the hook
point (e.g. the `DomainSpec` for `GuestDefinition`). CEL support is added per hook point as it makes sense; not
every hook point supports it.

**Advanced (`sidecar`)**: A sidecar container runs inside `virt-launcher`, listening on a defined socket. It is a
gRPC server exposing one method per hook point, so a single sidecar can serve multiple hook points via
`permittedHooks`. At each hook point, `virt-launcher` sends a request to the socket with the relevant context
(e.g. the `DomainSpec` and a `SidecarContext` for `GuestDefinition`).

#### Guest Definition Hook

`guestDefinition` is the domain-definition mutation hook. It focuses on modifying
the `DomainSpec`, a Go struct generated from the VirtualMachineInstance (VMI) spec, which serves as the internal
representation of a VM's desired configuration before conversion to the hypervisor definition format (e.g. libvirt XML).
Hooks will be executed after the initial `DomainSpec` generation but before the final XML is created.

The current KubeVirt `DomainSpec` struct only includes a subset of the fields available in the full libvirt `DomainSpec`.
To allow the plugin complete control over the generated XML (similar to the legacy Sidecar Hook),
hooks operate on the complete, fully-expanded libvirtxml `Domain` struct, translated from and back to `DomainSpec`.

The guest definition hook fires right after the domain XML is generated but before it's handed to libvirt.
It also fires on a live migration target with `InvocationContext=MigrationTarget`, where the returned spec is discarded
since the domain XML comes from the source. This call exists for sidecar side effects (target-side setup),
and a failure with `failureStrategy: Fail` fails the migration.
More guest-definition hook points may be added if needed.

#### CEL list merge

**Background:** A CEL mutation returns a sparse `Domain`. The fields it sets are deep-merged into the current domain,
but a list it sets replaces the existing list, so changing a single list element is destructive. For example, KubeVirt
fills the guest's SMBIOS system information (the manufacturer, serial number, UUID, etc. that the guest sees) as a
list of entries. To change only the manufacturer, a plugin has to rebuild the whole `SysInfo` list from `domainSpec`,
copying every block and entry that should stay and handling a domain that has no SMBIOS block yet:

```
Domain{
  OS: DomainOS{SMBios: DomainSMBios{Mode: "sysinfo"}},
  SysInfo: domainSpec.SysInfo.map(block, has(block.SMBIOS)
    ? DomainSysInfo{
        FWCfg: block.FWCfg,
        SMBIOS: has(block.SMBIOS.Chassis)
          ? DomainSysInfoSMBIOS{
              Chassis: block.SMBIOS.Chassis,
              System: DomainSysInfoSystem{Entry: block.SMBIOS.System.Entry.filter(entry, entry.Name != "manufacturer") + [DomainSysInfoEntry{Name: "manufacturer", Value: vmi.Annotations["smbios.kubevirt.io/manufacturer"]}]}
            }
          : DomainSysInfoSMBIOS{
              System: DomainSysInfoSystem{Entry: block.SMBIOS.System.Entry.filter(entry, entry.Name != "manufacturer") + [DomainSysInfoEntry{Name: "manufacturer", Value: vmi.Annotations["smbios.kubevirt.io/manufacturer"]}]}
            }
      }
    : block)
  + (domainSpec.SysInfo.all(block, !has(block.SMBIOS))
    ? [DomainSysInfo{SMBIOS: DomainSysInfoSMBIOS{System: DomainSysInfoSystem{Entry: [DomainSysInfoEntry{Name: "manufacturer", Value: vmi.Annotations["smbios.kubevirt.io/manufacturer"]}]}}}]
    : [])
}
```

This is verbose and error-prone, and the same applies to any list in the domain, such as disks or interfaces.

**Design:** Starting with Alpha 3, a list in a CEL mutation can carry a directive, with the element identity declared
by the plugin author as a key expression (in the style of CEL's `sortBy`):

| Form | Semantics |
|------|-----------|
| `[...]` | Replace the existing list (unchanged). |
| `[...].mergeBy(e, key)` | Merge each listed element into the existing element with the same key, or append it if there is none. Other existing elements are kept, in order. |
| `[...].removeBy(e, key)` | Remove the existing element with the same key as each listed element. |
| `[...].append()` | Append the listed elements to the existing list. |

With directives, the same mutation only names the entry it changes and how to match it:

```
Domain{
  OS: DomainOS{SMBios: DomainSMBios{Mode: "sysinfo"}},
  SysInfo: [DomainSysInfo{SMBIOS: DomainSysInfoSMBIOS{System: DomainSysInfoSystem{
    Entry: [DomainSysInfoEntry{Name: "manufacturer", Value: vmi.Annotations["smbios.kubevirt.io/manufacturer"]}].mergeBy(e, e.Name)
  }}}].mergeBy(s, has(s.SMBIOS))
}
```

#### PreBoot Hook

Some plugin use cases require modifying guest initialization artifacts that are generated at runtime -
for example, cloud-init configuration that depends on CNI data (Multus network-status annotations)
only available after pod creation. The guest definition hook cannot address this because it operates on
domain XML, not guest initialization media.

The `preBoot` hook fires inside `startDomain()`, after all artifacts (cloud-init ISO, NVRAM, firmware, etc.)
have been generated but before the VM is started via `CreateWithFlags`. This placement gives the sidecar
access to the finalized artifacts while still allowing modifications before the guest sees them.

**Design:**
- Sidecar-only (not CEL) - these hooks perform filesystem side effects, not structured data transformations.
- Socket-based signaling: `virt-launcher` calls the sidecar's socket to signal that artifacts are ready.
  The sidecar performs its modifications and responds when done.
- Filesystem access via shared volume: the plugin author's Mutating Admission Policy (MAP) sets up an
  `emptyDir` volume mounted in both the compute container and the sidecar container. The sidecar can
  read and modify generated artifacts directly on the shared filesystem.
- KubeVirt passes the artifact paths in an `artifact_paths` map (`cloudInitISO`, `ephemeralDiskDir`) - the sidecar
  knows which files it needs to modify.
- The [kubevirt/plugins](https://github.com/kubevirt/plugins) SDK will provide helpers for common operations
  (e.g., cloud-init ISO extraction, modification, and repacking).

**Ordering with multiple plugins:** PreBoot hooks fire sequentially in the standard plugin ordering
(alphabetical by plugin name, declaration order within each plugin). Each plugin's sidecar sees the
filesystem state left by the previous plugin's sidecar. Plugin authors should be aware of this
and design their modifications to be composable.

**Note on hook ordering:** Guest definition hooks fire during domain definition (before `startDomain()`).
PreBoot hooks fire later, during `startDomain()`. A domain mutation hook could add a device that
affects cloud-init configuration - plugin authors should be aware of this ordering when designing
plugins that combine both hook types.

**Example use case:**
A networking plugin that configures guest cloud-init network settings based on runtime CNI data
(see [VEP 337](https://github.com/kubevirt/enhancements/issues/337)). The plugin's sidecar reads
Multus network-status annotations via the Downward API, extracts the cloud-init ISO from the shared
volume, injects the appropriate network configuration, and repacks the ISO.

#### PreMigrationSource Hook

Live migration behavior in KubeVirt is currently controlled entirely by internal logic.
Plugins that manage specialized hardware, networking, or storage may need to customize migration
parameters on a per-workload basis - for example, enabling multifd parallel migration and tuning
thread counts for high-bandwidth workloads, or selecting specific compression methods.

The `preMigrationSource` hook fires in `virt-launcher` on the migration source, just before
the `MigrateToURI3` libvirt API call. The sidecar receives the generated migration flags
and parameters, and can modify them before the migration begins.

**Design:**
- Sidecar-only (not CEL) - migration parameter tuning requires logic that goes beyond simple expressions.
- The sidecar receives the full set of migration flags (e.g., `VIR_MIGRATE_PARALLEL`,
  `VIR_MIGRATE_COMPRESSED`) and parameters (e.g., `Bandwidth`, `ParallelConnections`,
  `Compression` method, `MigrateDisks` list) via a new gRPC message.
- The sidecar can enable/disable flags and set parameter values, giving full control over
  migration behavior. This allows plugins to both enable features (e.g., multifd) and
  configure them (e.g., number of parallel connections).
- The response carries only the changes: `set_flags` and `clear_flags` for flag bits, and the parameters to set or
  remove.
- A new protobuf service and message types will be defined for this hook point.
- The sidecar can also perform other pre-migration preparation (e.g., signaling external systems,
  preparing source-side resources).

**Naming:** Named `PreMigrationSource` to match the existing node hook convention and to
leave room for a future `PreMigrationTarget` launcher hook on the destination side. Note this is a distinct hook
from the existing `PreMigrationSource` **node** hook (`NodeHookPreMigrationSource` in code): the node hook runs in
virt-handler's plugin DaemonSet before migration starts, while this new **launcher** hook
runs inside `virt-launcher` itself, immediately before the `MigrateToURI3` libvirt call, and can directly modify
the migration flags/parameters passed to libvirt.

**Example use case:**
A storage plugin that enables multifd migration with a tuned thread count for VMs using
high-throughput network-attached storage, while keeping the default single-stream migration
for VMs with local disks.

#### Launcher hook points

Launcher hooks are available at the following hook points:

| Hook Point | Purpose | Modes | Input/Output |
|-----------|---------|-------|--------------|
| `GuestDefinition` | Guest definition mutation | `cel` or `sidecar` | Domain XML in, mutated domain XML out |
| `PreBoot` | Modify generated artifacts before VM start | `sidecar` only | Socket signal, filesystem access |
| `PreMigrationSource` | Customize migration flags and parameters | `sidecar` only | Migration config in, modified config out |

#### Launcher hook API examples

<ins>Simple (CEL)</ins>:

```yaml
launcherHooks:
  - cel:
      hookPoint: GuestDefinition
      expression: 'Domain{CPU: DomainCPU{Mode: "host-passthrough"}}'
```

<ins>Advanced (sidecar)</ins>, one sidecar serving multiple hook points:

```yaml
launcherHooks:
  - sidecar:
      socketPath: "/var/run/kubevirt-plugin/my-cool-plugin/hook.sock"
      permittedHooks:
        - GuestDefinition
        - PreBoot
        - PreMigrationSource
```

Note: The socket would need to reside under `/var/run/kubevirt-plugin/<my-plugin-name>`,
which will be defined as a shared volume with the compute container.
The plugin's container will have visibility only to its plugin folder in an isolated way.

### The Node Hook

To support node-level customizations, hooks can also define operations triggered by the virt-handler pod.
These are invoked via gRPC calls from virt-handler to a plugin server
(a DaemonSet running on each node).
The communication is via a socket (its path is defined by the `Plugin` CR).
The existence of a socket marks the readiness of the plugin - similarly to NRI plugins.

The node hooks will not be running by virt-handler directly, but instead will be triggered by virt-handler via an RPC
mechanism to be run inside the plugin's DaemonSet.
This approach gives the cluster-admin the flexibility to decide (via validating admission policies) what are the acceptable
resources and capabilities that the plugin DaemonSet will be defined with.
It also delegates the responsibility of managing resources to the plugin author.

These hooks are invoked at specific points in virt-handler’s controllers.
Node hooks cannot modify `DomainSpec` or XML directly but can influence runtime behavior.
Plugins can implement both launcher and node hooks for cohesive functionality.

Similarly to the launcher hooks, `virt-handler` communicates with the relevant socket at pre-defined hook points.
It provides a `NodeContext` struct to provide context to the plugin's DaemonSet.
`NodeContext` carries the node name and the host-view PID of the VMI's virt-launcher process (0 at hook points where it isn't running).
With it the plugin DaemonSet can act on the launcher from the host side, e.g. access its filesystem tree (`/proc/<pid>/root`) or its cgroups,
and find the QEMU process through the same cgroup tree.

#### Node hook points

- **PreVMStart**: Before VM launch (e.g., setup node devices/network; aligns with vmUpdateHelperDefault).
- **PostVMStart**: After VM is running (e.g., verify node resources).
- **OnVMStop**: Before VM stops (e.g., cleanup node resources; aligns with processVmUpdate on shutdown).
- **PostVMStop**: After VM has stopped (e.g., final cleanup).
- **PreMigrationSource**: Before migration from source node (e.g., prepare sockets; aligns with migrateVMI in migration-source.go).
- **PreMigrationTarget**: Before migration to target node (e.g., setup target sockets; aligns with prepareMigrationTarget in migration-target.go).
- **PostMigrationTarget**: After migration completes on target (e.g., repair/verify; aligns with finalizeMigration).

The plugin would have to explicitly mention which hook points it wishes to register for.

#### Node hook API examples

```yaml
nodeHooks:
  - socket: /var/run/my-node-socket.sock
    permittedHooks:
    - PreVMStart
    - PostVMStop
    condition: "vmi.status.conditions.exists(c, c.type == 'Ready' && c.status == 'True')"
```

### Admission Policies and Webhooks

In order to provide pod or VMI level modifications and validations,
the new plugin mechanism would be able to track and depend on Kubernetes
[Mutating Admission Policies](https://kubernetes.io/docs/reference/access-authn-authz/mutating-admission-policy/)
and [Validation Admission Policies](https://kubernetes.io/docs/reference/access-authn-authz/validating-admission-policy/).
By utilizing these admission policies, we would support providing a declarative policy to modify and/or validate VMIs
and pods which would be performed on the API server's side.

The fact that admission policies/webhooks are listed in the `Plugin` CR has the following advantages:
1. It provides a centric place to holistically understand every plugin component.
2. It allows the KubeVirt plugin mechanism to track these objects and consider the plugin ready only when they are
deployed and ready for action.

**Note:** tracking and readiness verification are not implemented yet. The references are currently informational.

#### Admission options

This VEP proposes to use admission mutations and validations according to the amount of complexity needed.
It is recommended to use the least complex method whenever possible.

These admission policies/webhooks will be tracked by KubeVirt's plugin mechanism,
but a different component (e.g. the job/controller that implements the plugin) will be responsible to deploy and delete them.

<ins>Admission policies</ins>:

Admission policies can be used to mutate or validate an object using a declarative model that runs on the API server.
This is preferred over admission webhooks whenever possible.

For these cases, the plugin can reference admission policies by name and namespace.
The plugin mechanism will verify that the referenced policies are ready before considering
the plugin to be fully ready to use.

<ins>Admission webhooks</ins>:

Since admission policies are purely CEL (or JSONPatch) based, they are more limited than admission webhooks.
For example, they cannot make API calls or perform a chain of statements - only a single expression.
Therefore, in complex scenarios, an admission webhook would also be supported.
Similarly to admission policies, the plugin can reference webhooks by name.
The plugin mechanism will verify that the referenced webhooks are ready before considering
the plugin to be fully ready to use.

#### API example:

```yaml
spec:
  mutatingAdmissionPolicies:
    - name: "my-mutating-policy-1"
  validatingAdmissionPolicies:
    - name: "my-validating-policy-1"
    - name: "my-validating-policy-2"
  mutatingAdmissionWebhooks:
    - name: "my-mutating-webhook-1"
    - name: "my-mutating-webhook-2"
  validatingAdmissionWebhooks:
    - name: "my-validating-webhook-1"
```

### Plugin metadata

Each plugin would have to provide some basic metadata about itself.

The main idea here goes beyond specifying a unique name and identity to the plugin,
but also set the ground for providing an upgrade path, versioning, multi-plugin support, dependency between plugins and more.
See [possible plans for the future](#possible-future-enhancements) below.

These are the basic fields every plugin would need to populate:
- failureStrategy: Defines the default behavior when a hook fails. `Fail` (default) blocks the operation, `Ignore` logs the error and continues. Individual hooks can override this.
- condition: A CEL expression that filters which VMIs the plugin applies to. Individual hooks can further narrow with their own condition.
- timeout: Per-hook field. The maximum duration to wait for a hook response before considering it failed (e.g. `30s`, `2m`). Defaults to `30s`.

The plugin’s name comes from the Kubernetes object metadata (`metadata.name`).
Versioning and upgrade path are deferred to [future enhancements](#possible-future-enhancements).

## API Examples (full version)

```yaml
apiVersion: plugin.kubevirt.io/v1alpha1
kind: Plugin
metadata:
  name: monitoring-hook
spec:
  condition: "vmi.metadata.labels['network-plugin'] == 'custom'"
  failureStrategy: Fail

  launcherHooks:
    # CEL guest-definition mutation
    - cel:
        hookPoint: GuestDefinition
        expression: 'Domain{CPU: DomainCPU{Mode: "host-passthrough"}}'

    # one sidecar serving multiple hook points
    - sidecar:
        socketPath: "/var/run/kubevirt-plugin/monitoring-hook/hook.sock"
        permittedHooks:
          - GuestDefinition
          - PreBoot
          - PreMigrationSource
      timeout: 30s

  mutatingAdmissionPolicies:
    - name: "my-mutating-policy-1"
  validatingAdmissionPolicies:
    - name: "my-validating-policy-1"
    - name: "my-validating-policy-2"
  mutatingAdmissionWebhooks:
    - name: "my-mutating-webhook-1"
    - name: "my-mutating-webhook-2"
  validatingAdmissionWebhooks:
    - name: "my-validating-webhook-1"

  nodeHooks:
    - socket: /var/run/my-node-socket.sock
      permittedHooks:
      - PreVMStart
      - OnVMStop
      - PostVMStop
```

## Alternatives

One of the obvious alternatives to this approach is forking KubeVirt in order to provide out-of-tree functionality.

While a fork is possible, the maintenance price of using it is huge,
mainly because the core KubeVirt is not aware of the made changes,
hence the added features can go through rough rebase conflicts, which is bad,
or be completely broken by new KubeVirt logic, which is worse.

## Limitations

### Domain schema coverage

Using a typed, validated domain model instead of raw XML is a deliberate tradeoff: it is what allows mutations to be
checked, but it also bounds what plugins can express. Both `guestDefinition` modes operate on the libvirtxml types
KubeVirt vendors, so a field those types do not model cannot be set:

- CEL mutations are compiled at plugin admission against the control plane's schema and fail on unmodeled fields.
- Sidecars exchange the domain as XML, but it is unmarshaled into the same typed model on both ends.
- A replacement `virt-launcher` image alone is not enough: an unmodeled field also needs libvirtxml support plus a
  KubeVirt dependency bump, or a downstream KubeVirt build against a patched libvirtxml.

Allowing arbitrary, unvalidated XML modifications remains a non-goal: a raw pass-through would reintroduce the
unvalidated modifications this VEP exists to prevent.

## Possible future enhancements

These are ideas that we are not currently aiming to implement.
They are left here for a reference for future discussions.

* Version Incompatibility: XML changes may break with updates to KubeVirt or libvirt.
Plugins declare version constraints (kubeVirtVersionCondition, libvirtVersionCondition) and upgrade paths,
ensuring compatibility across versions.
This is an example to be considered:
```yaml
spec:
  PluginMetadata:
    name: "best-plugin-ever"
    version: "0.0.1"
    failureStrategy: Fail
    timeout: 30s
    kubeVirtVersionCondition: "version > 1.5"
    libvirtVersionCondition: "version > 9.0.0"
    upgradePaths:
      - KubeVirtVersion: 1.7
        pluginImageTag: 1.7
      - KubeVirtVersion: 1.8
        pluginImageTag: 1.8
    dependsOn:
      - "another-cool-plugin"
    preservePaths: "domainspec.devices.disks"
```
* Better Auditing: Changes are not tracked, making debugging difficult.
Consider for modifications to be logged via Kubernetes events for traceability.
* Support multi-plugins: dependencies, conflict detection, etc.

### Versioning and Upgrade Path

With the following fields the plugin system will enable to properly define version constraints and a planned upgrade path:
- kubeVirtVersionCondition: a CEL based condition constraint for KubeVirt's version.
- libvirtVersionCondition: a CEL based condition constraint for Libvirt's version.
- upgradePaths: This field will be a list of values mapping a KubeVirt version to an image tag.
  - For example: `KubeVirtVersion: 1.7 -> pluginImageTag: 1.7, KubeVirtVersion: 1.8 -> pluginImageTag: 1.8`, etc.
  - In the above example, picture the v1.7 image existing and used in production, while the 1.8 image does not yet exist.
However, when v1.8 is released, an image with a 1.8 tag would be added to a remote registry, allowing the Plugin owner
To plan an upgrade path in advance.

In order to update the Plugin itself, a new Plugin CR instance can be created on the cluster with different version conditions.

### multi-plugin support

The plugin system architecture aims to allow multiple plugins running on the same cluster.
In addition, plugins could provide dependencies between one another.
The plugin system should also validate that plugins do not override each other's values.

The following fields will be defined for this purpose:
- dependsOn: a list of plugins that have to run before this plugin.
- preservePaths: paths to exempt from modifications (NRI-inspired for conflict avoidance).

In addition, behind the scenes, modifications to the `DomainSpec` would be converted to a list of JSON patches.
This would allow multiple plugins to work on separate set of fields and allow separation of concerns.
In addition, this will allow validating that there is no conflict between different plugins so that they don't
override each other's data.

Only if a plugin is dependent on another plugin, both can edit the same fields, because now a clear ordering
is defined between them. This way one plugin can do some work that another plugin would finalize.

### NodeReconcile Hook

Alpha 1's node hooks are lifecycle-event-driven - they fire at specific points in a VM's lifecycle
(PreVMStart, PostVMStop, migration events, etc.). Some node-level plugin operations might benefit from continuous
reconciliation rather than reacting to discrete events. For example, managing a node's hugepage pool requires
knowing the total hugepage demand across all running VMs on a node, not just reacting to individual VM start/stop
events.

This idea was explored for Alpha 2 as a `NodeReconcile` node hook point that would fire on every `virt-handler`
reconcile iteration, providing a `NodeContext` (node info, VMIs on the node, and the KubeVirt CR) rather than a
single VMI. It was ultimately dropped from Alpha 2 scope: unlike every other hook point, `NodeReconcile` does not
gate a VM lifecycle transition, so `failureStrategy` and `timeout` have no real meaning for it - which suggests
this is a background state reconciliation problem rather than a lifecycle hook. Such use-cases (e.g. extracting
KSM management out of core KubeVirt) may be better served by an out-of-tree controller/DaemonSet that plugins can
rely on, rather than a lifecycle hook point.

If revisited, the design considered:
- Firing on every `sync()` call in the virt-handler VMI controller (i.e. once per VMI reconcile). Plugin
  implementations would need to be idempotent and short-circuit when relevant state hasn't changed.
- A `NodeContext` containing node info (labels, annotations, capacity, allocatable resources), the VMIs currently
  running on the node, and the KubeVirt CR (feature gates, migration defaults, developer configuration, etc.).
- CEL conditions evaluating against the same `NodeContext`, using `node`, `vmis`, and `kubevirt` variables, to
  filter unnecessary calls given the hook's high firing frequency.

**Example use case:** A hugepage pool management plugin that tracks total hugepage demand across all VMs on the
node and adjusts the node's hugepage allocation accordingly, using a CEL condition to fire only when the node has
specific labels.

### Split to more parte CRDs

Create further orthogonality and allow reuse by having a `DomainHook` CR, a `NodeHook` CR and a `Plugin` CR which can
reference them to control the orchestration for their use.

An interesting idea to revisit.

## Scalability

From the Plugin mechanism perspective we don't envision any scalability concerns.

However, obviously the plugin authors would have the responsibility to keep their implementation scalable.

## Update/Rollback Compatibility

See `Versioning and Upgrade Path` section above.

## Functional Testing Approach

<!--
An overview on the approaches used to functional test this design)
-->

## Implementation History

<!--
For example:
01-02-1921: Implemented mechanism for doing great stuff. PR: <LINK>.
03-04-1922: Added support for doing even greater stuff. PR: <LINK>.
-->

- v1.9 (Alpha 1): Initial plugin framework - domain hooks, node hooks, admission policies, and plugin metadata. PRs #191, #358.
- v1.10 (Alpha 2): `domainHooks` renamed to `launcherHooks`, new `preBoot` and `preMigrationSource` launcher hooks. PRs kubevirt/kubevirt#19160, #19403.

## Graduation Requirements

<!--
The requirements for graduating to each stage.
Example:
### Alpha
- [ ] Feature gate guards all code changes
- [ ] Initial implementation supporting only X and Y use-cases

### Beta
- [ ] Implementation supports all X use-cases

It is not necessary to have all the requirements for all stages in the initial VEP.
They can be added later as the feature progresses, and there is more clarity towards its future.

Refer to https://github.com/kubevirt/community/blob/main/design-proposals/feature-lifecycle.md#releases for more details
-->

### Alpha

Alpha

- [x] Feature gate (`Plugins`) guards all code changes.
- [x] Plugin CRD is defined and registered.
- [x] Simple domain hooks (CEL) are functional.
- [x] Advanced domain hooks (plugin sidecar via socket) are functional for a single hook point.
- [x] Node hooks are functional for at least PreVMStart and OnVMStop hook points.
- [x] failureStrategy (Fail/Ignore) and timeout are respected.
- [x] Basic functional tests covering domain hooks and node hooks.

### Alpha 2 (v1.10)

- [x] `domainHooks` renamed to `launcherHooks` with discriminated union structure.
- [x] `guestDefinition` launcher hook type supports CEL and sidecar modes (functionally equivalent to Alpha 1 domain hooks).
- [x] `preBoot` launcher hook is functional: fires after artifact generation, before VM start, with shared volume support.
- [x] `preMigrationSource` launcher hook is functional: sidecar can modify migration flags and parameters.
- [x] New gRPC service and protobuf messages for `preBoot` and `preMigrationSource` hooks.
- [x] Functional tests covering `preBoot` and `preMigrationSource` hook points.

### Alpha 3 (v1.11)

- [ ] CEL `guestDefinition` mutations support the `mergeBy`, `removeBy` and `append()` list directives, and misuse is rejected at plugin admission.
- [ ] Unit tests for the merge rules and a functional test for the SMBIOS example.

### Beta

### GA
