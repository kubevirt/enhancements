# VEP #587: Launcher Configuration and Lifecycle Management

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.11
- This VEP targets beta for version:
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required prior to targeting a milestone / release.

- [x] (R) Enhancement tracking issue created; VEP number and directory updated
- [x] (R) Alpha target version explicitly mentioned and approved
- [ ] (R) Beta target version explicitly mentioned and approved
- [ ] (R) GA target version explicitly mentioned and approved

## Overview

Some workloads require QEMU/libvirt capabilities or device support delivered in
an alternative virt-launcher image. Allowing administrators and managing operators
to inject those images for selected workloads lets providers deliver specialized
stacks independently of KubeVirt's default launcher, while regular VMs continue
using the default stack in the same installation.

Image injection must also integrate with KubeVirt's workload lifecycle. An
intentionally selected image should be recognized as current, and updates should
converge on its replacement without repeated migrations or disabling updates for
regular VMs. This proposal makes alternative launchers part of normal restart,
migration and workload-update behavior, with providers owning compatibility and
VM owners free from managing image references.

## Motivation

[kubevirt-aie](https://github.com/kubevirt/kubevirt-aie) builds alternative
virt-launcher images for accelerated infrastructure enablement. Selected GPU
workloads need that QEMU/libvirt stack while regular workloads continue using
the default launcher in the same installation. The
[kubevirt-aie-webhook](https://github.com/kubevirt/kubevirt-aie-webhook) supplies
an admission-based image-selection integration for this use case.

Admission integrations can replace the compute image, but this does not tell
KubeVirt which image is desired. Comparing an injected image against the default
launcher can repeatedly classify replacement pods as outdated and initiate
further migrations. [KubeVirt PR #20101](https://github.com/kubevirt/kubevirt/pull/20101)
proposes a cluster-admin-authorized per-VMI exemption from image-driven workload
updates as an immediate mitigation. The exemption is proposed work, not an
accepted desired-image lifecycle API.

An exemption stops the loop but cannot drive alternative-image updates.
Disabling updates cluster-wide also affects regular VMs. Both need consistent
desired-image handling across pod creation and outdated detection.

## Goals

- Run default and alternative launcher images in the same installation.
- Let administrators and managing operators control selection without VM
  owners supplying image references.
- Converge image-driven updates on the configured image for each VMI.
- Preserve existing restart, migration and workload-update strategy behavior.
- Make selected configuration and actual launcher images inspectable.

## Non Goals

- Additional handler DaemonSets, custom handler binaries, or overrides to the
  launcher image used by handler capability discovery. These require separate
  node-level design; selected launchers must work with the deployed handler
  and its capability discovery.
- New node pools or automatic capability detection. Existing VMI placement and
  device scheduling mechanisms remain responsible for placement.
- Certifying arbitrary stacks or validating migration compatibility. The
  configuration provider owns image and transition compatibility.
- New hypervisor selection, migration transformation or upgrade orchestration
  protocols. Existing migration and version-skew requirements apply.
- Changing images in existing pods, building images or discovering new releases.

## Definition of Users

- **Cluster administrators** authorize and configure available launcher images.
- **Managing operators**, such as HCO, reconcile configurations and update image
  references through their existing release management.
- **VM owners** request workloads and devices and use normal restart, migration
  and workload updates under administrator policy.

## User Stories

### Alternative and regular workloads

As a cluster administrator enabling kubevirt-aie for selected GPU workloads, I
want those workloads to use the accelerated launcher while regular workloads
continue using and receiving updates to the default launcher.

### Provider-managed updates

As a managing operator, I want to publish an updated alternative launcher
reference so existing workload-update policy moves running workloads to it,
without replacing images in existing pods.

### Ordinary VM operation

As a VM owner, I want restarted or migrated workloads to receive the launcher
selected by current administrator configuration without managing image names.

## Repos

- `kubevirt/kubevirt`: API, controller integration and tests.
- `kubevirt/user-guide`: configuration and operational documentation.
- Providers such as HCO consume this API in separate integration changes.

## Design

### Separate configuration resource

Introduce a cluster-scoped `LauncherConfiguration` CR in
`launcher.kubevirt.io/v1alpha1`, containing an image reference and VMI selectors.
The separate resource retains independent reconciliation and RBAC delegation
from the original proposal without introducing handler pools or node ownership.
Only authorized administrators or managing operators may write it.

virt-operator installs the CRD and RBAC. The `LauncherConfigurations` feature
gate guards the feature and defaults to disabled in Alpha. The installation's
default image and `workloadUpdateStrategy` retain their existing configuration.

### Selection

The required `vmiSelector` contains optional `deviceNames` and `labels` criteria.
`deviceNames` matches any GPU or host-device `deviceName` requested by the VMI.
`labels` is a standard `metav1.LabelSelector`. Either criterion matching is
sufficient when both are present; at least one must be supplied. An explicitly
empty label selector matches all VMIs, following Kubernetes semantics; an
omitted selector contributes no match.

Configurations are evaluated in ascending name order; the first match wins.
Admission warns about readily detectable overlap. Multiple matches do not
compose images. With no match, the default launcher is selected. All consumers
below use the same resolver and informer-backed configuration cache.

Selection uses current VMI state, including when rendering migration destination
pods. It is not pinned for the VMI lifetime. Editing selectors or VMI labels can
change the desired image, but never rewrites an existing pod. Providers must
ensure such changes represent valid transitions for affected workloads.

VMI labels can be user-controlled: selection is not authorization for privileged
capabilities. Administrators can restrict labels and device requests through
existing admission policy. VM owners cannot supply arbitrary image references.

### Future DRA selection

DRA-backed GPU and host-device requests use `claimName` and `requestName`
instead of `deviceName` ([VEP 10](../../sig-compute/10-dra-devices/vep.md)). Future selection
should support these separately: `claimName` identifies a VMI-local
`spec.resourceClaims[]` entry referring to a claim or template; `requestName`
identifies a request within the claim. Neither belongs in `deviceNames`.

That extension must decide whether to match local references or referenced
claim/template properties, such as device class. Concrete claim names vary
across VMIs, and allocation data may become available only after pod-image
selection. This revision adds no DRA fields or watches; DRA workloads can use
label selection meanwhile. Direct claim selection is not a Beta prerequisite.

### Pod creation and reporting

virt-controller resolves the desired image for every new source or migration
destination pod. It uses that image for compute and launcher-image helper/init
containers requiring the same build. The image used within the virt-handler
DaemonSet, node placement, device handling and handler binary remain unchanged.

Pods record the selected configuration name and UID in
`launcher.kubevirt.io/configuration-name` and
`launcher.kubevirt.io/configuration-uid` annotations. Default-image pods omit
these annotations. They report selection for that pod without pinning later
selections. Existing VMI image status continues reporting the actual image.

### Outdated detection and updates

Both the VMI controller's outdated markers and the workload updater compare the
actual image against the same resolved desired image. As today, comparison uses
full image-reference equality, not semantic version ordering or compatibility
inference. Providers should use immutable references so content changes are
represented by configuration changes.

A matching alternative image is current even when it differs from the default.
Changing its configured reference makes affected running VMIs outdated. Existing
`workloadUpdateStrategy` determines automatic migration or eviction. With
automatic image updates disabled, restart or explicit migration is required
to pick up the image. Migrations for other live updates retain existing behavior.

Configuration create/update/delete events and relevant VMI selector changes
enqueue desired-image and marker reconciliation, including after periodic
workload-update polling stops. A default-image change does not make workloads
with unchanged alternative images outdated.

Existing pods retain their images until replaced. A configuration change neither
rewrites an existing migration destination nor cancels an in-flight migration.
After completion, normal reconciliation may detect another image update.

### Provider responsibility and upgrades

Administrators or managing operators publish references compatible with the
control plane, handler, host and existing workloads, including transitions caused
by selector changes. As with today's default image, desired images may be ahead
of running launchers during upgrades. HCO or another provider updates references
through its release procedure; normal workload-update behavior then applies.

KubeVirt adds no compatibility negotiation or upgrade orchestrator. Invalid
images and failed migrations use existing reporting; non-migratable workloads
follow existing maintenance procedures.

### Removal and feature disablement

Deleting a configuration selects the next match or default for future pods.
Existing pods remain unchanged, but reconciliation may initiate an update under
existing policy. Providers must ensure compatibility for this transition.

Disabling the gate is allowed with configurations and alternative workloads
present. Once controllers observe it, they ignore configurations and use the
default image for new pods and outdated detection. Existing pods, including
migration destinations, retain their images; in-flight migrations continue.
The next restart or migration uses the default stack, whose compatibility is
the provider's responsibility.

Depending on `workloadUpdateStrategy`, disablement may itself trigger migration
or eviction. Administrators wanting workloads to stay in place must account for
that policy. No drain or cross-object admission guard is required. The CRD and
stored configurations remain; re-enabling the gate restores selection.

## API Examples

Image references and device resource names are illustrative. This configuration
selects the alternative launcher for VMIs requesting `example.com/accelerator`.
The resource must already be available through the installation's permitted
host-device configuration and device plugin.

```yaml
apiVersion: launcher.kubevirt.io/v1alpha1
kind: LauncherConfiguration
metadata:
  name: accelerated-stack
spec:
  launcherImage: registry.example.com/kubevirt/virt-launcher:1.11-accelerated-1
  vmiSelector:
    deviceNames:
      - example.com/accelerator
```

```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachine
metadata:
  name: accelerated-vm
spec:
  runStrategy: Always
  template:
    spec:
      domain:
        resources:
          requests:
            memory: 1Gi
        devices:
          hostDevices:
            - name: accelerator
              deviceName: example.com/accelerator
          disks:
            - name: root
              disk:
                bus: virtio
      volumes:
        - name: root
          containerDisk:
            image: registry.example.com/guest-images/example:1
```

`launcherImage` is a required non-empty string; admission validates container
image-reference syntax without contacting a registry. Syntactically valid but
unpullable images use existing pod failure reporting. `vmiSelector` is required.
When present, `deviceNames` is a non-empty list of unique extended-resource-name
strings; `labels` follows Kubernetes label-selector validation. The CRD schema
validates required fields, list uniqueness and the requirement for at least one
criterion; admission validates image syntax and feature-gate availability.
Optional criteria are not defaulted. Image and selector are mutable. No new
required VM/VMI fields are introduced. Creation and spec changes require the
gate; deletion remains available for cleanup.

## Alternatives

### Structured plugin with launcher lifecycle hooks

Plugin-driven image selection was previously proposed in
[enhancements PR #436](https://github.com/kubevirt/enhancements/pull/436), which
extended VEP 190 with `Plugin.spec.launcherImage` selected by a VMI CEL condition.
It was closed without merging. The
[review discussion](https://github.com/kubevirt/enhancements/pull/436#issuecomment-5683303616)
also raised the unchanged node-labeller image and capability assumptions. The
[author's response](https://github.com/kubevirt/enhancements/pull/436#issuecomment-5686376560)
explained kubevirt-aie's need for per-workload selection instead of a global
image override. This prior proposal is not an available plugin API.

An equivalent plugin needs a hook or declarative result before pod rendering,
with VMI context and the desired image shared by both outdated consumers. It
also needs configuration-change notifications and defined readiness, failure,
migration and removal behavior. Pod mutation, domain and node hooks alone do
not provide this contract.

With those extensions, plugins could support richer external selection. This
proposal instead provides declarative selection without provider callbacks for
each comparison. SIG review should consider implementing the contract through
[VEP #190](../../sig-compute/190-kubevirt-structured-plugins/vep.md).

### External mutation and update exemptions

The exemption proposed by
[PR #20101](https://github.com/kubevirt/kubevirt/pull/20101) prevents repeated
image-driven updates but cannot drive alternative rollout. Disabling updates
cluster-wide also affects default workloads. Both are interim mitigations.

### Previously proposed alternative: VEP 200 (Worker Pools)

[VEP 200: Worker Pools](https://github.com/kubevirt/enhancements/issues/200),
previously suggested in [enhancements PR #202](https://github.com/kubevirt/enhancements/pull/202),
combined handler DaemonSets, node placement and launcher image selection.
The proposal and its [PoC implementation](https://github.com/kubevirt/kubevirt/pull/17597)
are closed and unmerged.
Some stacks need node-level changes, but those add handler ownership and
capability-discovery concerns to workloads only needing another launcher. They
can be designed separately while reusing this lifecycle contract.

### Embedded KubeVirt CR configuration

Embedding the same list in the KubeVirt CR is possible. A separate resource
allows independent provider reconciliation and RBAC delegation without granting
write access to the entire installation configuration. Both require the same
image-resolution behavior in core.

## Does it belong to core KubeVirt?

Pod rendering, outdated markers and workload updates are core lifecycle decisions
that must agree on the desired image. Admission-only image mutation cannot
coordinate these decisions. Image builds and provider releases remain external.

The plugin alternative could preserve this boundary through core hooks; see
Alternatives for the required contract and trade-off against declarative selection.

## Scalability

virt-controller adds one shared list/watch for configuration resources. Selection
uses cached data with no per-VMI configuration API reads. For P configurations,
each pod rendering or outdated evaluation requires O(P) selector evaluations,
plus the labels/devices each examines. A small number of stacks is expected.

A configuration change can require O(N * P) selection work for N VMIs and queued
metadata reconciliation. Node drains and upgrade bursts reuse existing migration
concurrency limits and workqueue throttling. Tests must verify no unbounded retry
loop or per-comparison live lookup. virt-api shares a configuration informer
across admission handlers for overlap warnings, adding one list/watch per API
replica rather than live lists per request. Both components follow normal
informer startup synchronization. No new watches on VMIs or pods are needed
beyond their existing controller informers, and no launcher-pod scan is required
for disabling the gate.

## Update/Rollback Compatibility

Enabling the gate without configurations preserves default behavior. Configuration
changes preserve running pods but can change outdated status and trigger existing
update policy. VM template labels affect subsequent VMIs; running-instance
selection uses the VMI's own labels.

During rolling upgrades, running launchers remain until migrated or restarted.
Providers coordinate image references with supported control-plane/handler skew
and existing workloads. This proposal adds no handler/launcher wire protocol and
does not expand version-skew guarantees. Adoption waits until upgraded controllers
support the resolver; tests must cover older launchers with upgraded components.

Configuration removal and feature disablement follow Design. Reverting an image
reference is another provider-managed transition, not proof that migration to
the previous stack is compatible. KubeVirt version downgrade remains unsupported.

## Functional Testing Approach

Most coverage belongs in the
[KubeVirt integration test framework (VEP 371)](../371-envtest-framework/vep.md):
real controllers, a local API server and etcd, without a full cluster, kubelet,
guest or accelerator hardware. Tests create matching and unmatched VMIs together
and assert controller-created pod images and configuration annotations.

Integration coverage includes:

- Configuration creation, image/selector changes, deletion and VMI label changes.
- Expected compute/helper images in source and migration destination pods;
  existing pods remain unchanged, including during in-flight configuration changes.
- Outdated markers and workload-update migration/eviction requests, using simulated
  pod/VMI and migration status transitions. Once actual and desired images match,
  reconciliation must not request another image-update migration.
- Default-image updates leaving current alternative workloads alone, alternative
  updates affecting only selected workloads, and explicit migration selecting the
  current image when automatic updates are disabled.
- Gate disablement returning selection and outdated detection to default while
  retaining existing pods, followed by re-enablement.
- Schema/admission rejection, configuration events waking reconciliation after
  polling stops, and reconciliation bursts.

Unit tests cover selector matching, omitted/empty criteria, OR semantics, ordering,
reference validation and image comparison without duplicating integration scenarios.

Live-cluster tests verify what simulated status transitions cannot: guest boot,
completed migration to an updated image, image-pull failure reporting and a
control-plane upgrade with older launchers. Reuse existing suites and compatible
fixtures; these tests establish lifecycle behavior, not arbitrary stack compatibility.
Alpha-specific functional lanes are non-gating; Beta and GA coverage must provide
a sustained, non-flaky CI-gating signal.

## Implementation History

- 2026-03-17: Original Worker Pools proposal closed to explore plugins; see the
  [unconference outcome](https://github.com/kubevirt/enhancements/pull/202#issuecomment-4076419811).
- 2026-04-24: [PoC #17597](https://github.com/kubevirt/kubevirt/pull/17597)
  linked from the tracking issue, including pool-aware image selection and outdated
  detection. The closed PoC is prior art, not implementation of this revised API
  or evidence of a shipped feature.

## Graduation Requirements

### Alpha

- [ ] `LauncherConfigurations` gate disabled by default
- [ ] Separate CRD, RBAC, validation and deterministic selection
- [ ] Shared resolution for pod creation and both outdated consumers
- [ ] Configuration events wake reconciliation under existing update policy
- [ ] Configuration visibility, image reporting and documented disablement behavior
- [ ] Unit and controller integration coverage of the defined contract

### Beta

- [ ] Mixed-workload integration coverage and focused live-migration functional tests pass
- [ ] Focused live upgrade coverage plus integration removal, disablement and burst tests pass
- [ ] Beta functional coverage is CI-gating
- [ ] Provider responsibilities and operations documented in the user guide
- [ ] Known Alpha correctness, security and observability gaps resolved

#### On-By-Default Readiness

With no configurations, selection and updates must retain stock behavior.
Provider failure must not block unrelated default workloads. Tests must show
convergent reconciliation, bounded update activity and documented disablement before
the feature becomes enabled by default.

### GA

- [ ] Beta lifecycle tests provide a sustained, non-flaky CI-gating signal
- [ ] API and operational documentation cover supported transitions
- [ ] No outstanding functional or security gaps; feature gate retired
