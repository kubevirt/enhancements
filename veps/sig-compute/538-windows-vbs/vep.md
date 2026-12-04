# VEP #538: Windows VBS with native Virtual Secure Mode

## VEP Status Metadata

Tracking issue: [kubevirt/enhancements#538](https://github.com/kubevirt/enhancements/issues/538)

### Target releases

<!--
A PR must update this section during the planning phase of a given release in order to track it.
PRs that will not update the VEP during the planning phase will not be able to graduate the
VEP by creating a code PR to kubevirt/kubevirt to bump the phase in-code.

Please avoid targeting future releases in this section. Only capture the upcoming release.
For example, during the planning phase for version v1.123, do **not** target beta for v.124 in advance.
-->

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

Expose native Virtual Secure Mode (VSM) and XMM hypercall features through the
VM/VMI API so Windows guests can use Virtualization-Based Security (VBS), including
Hypervisor-protected Code Integrity (HVCI). Alpha targets KubeVirt v1.11.0,
with VSM/XMM enablement in the default CentOS Stream 9 kernel and QEMU/libvirt
userspace targeted by that release.

## Motivation

Native VSM offers an alternative to nested virtualization for Windows VBS.
KubeVirt needs explicit feature configuration and validation; performance benefits
must be established through matched workload comparisons.

## Goals

- Expose VSM and XMM hypercall input/output through the existing feature API.
- Validate CPU and enlightenment dependencies without changing existing VM defaults.
- Enable Windows VBS/HVCI using the default CS9 kernel and QEMU/libvirt userspace by the target release (KubeVirt v1.11).

## Non Goals

- Configure Windows security policy or enable general nested Hyper-V workloads.
- Change default CPU models or Hyper-V enlightenment selection.
- Deliver custom kernels or alternate launchers.
- Support live migration or memory-state save/restore in alpha.

## Definition of Users

Windows VM owners, cluster administrators and integrators qualifying Windows workloads.

## User Stories

- As a VM owner, I can request native VSM and verify VBS/HVCI inside Windows.
- As a cluster administrator, I can use existing node selectors or affinity to place
  VSM-enabled VMs on nodes with the required Intel CPU and kernel/KVM support,
  and use VMI conditions and launch errors to diagnose rejected configurations.
- As an existing user, my VM's behavior remains unchanged when I omit the new fields.

## Repos

- `kubevirt/enhancements`: proposal and tracking.
- `kubevirt/kubevirt` and `kubevirt/api`: API, validation, conversion and tests.
- `kubevirt/user-guide`: configuration and limitations.
- `kubevirt/common-instancetypes`: optional Windows preferences.

## Design

### Feature API

Add optional `FeatureState` fields:

| Field under `spec.domain.features` | Proposed libvirt XML under `domain/features` |
| --- | --- |
| `hyperv.vsm` | `hyperv/vsm` |
| `hyperv.xmmInput` | `hyperv/xmm_input` |
| `kvm.xmmOutput` | `kvm/xmm_output` |

The proposed output feature is under `kvm`, while VSM and XMM input are
under `hyperv`. XMM input already has upstream libvirt support; the VSM and
XMM output mappings remain proposed interfaces.

Upstream references:

- [KVM Hyper-V VSM RFC v2, November 2026](https://patchew.org/linux/20261113183448.84094-1-dwmw2@infradead.org/).
- [QEMU VBS/VSM secure-plane RFC, August 2026](https://ratatoskr.run/qemu-devel/2026/08/17370374/t).
- [libvirt: Support hv-xmm-input enlightenment](https://github.com/libvirt/libvirt/commit/7b6702d516b7c594907242f71e009b25e8d99b03).

The KVM and QEMU RFCs describe ongoing upstream VSM work; they do not establish
support for the proposed libvirt XML. Upstream libvirt references for VSM and
XMM output, final XML placement and required component versions remain to be
confirmed before Alpha.

Omitted fields add no XML. A present feature defaults `enabled` to true; preserve
explicit false through defaulting, conversion and serialization.
A proposed `VSM` gate protects the fields during alpha, including VM templates,
direct VMIs and preferences if added. Follow existing feature lifecycle conventions.

### Hyper-V enlightenments

Retain explicit feature selection. For alpha, require both XMM features with
enabled VSM and reject XMM-only enablement or combination with
`hypervPassthrough`. This limits alpha to the supported VSM profile; it does not
assert that XMM features inherently require VSM.
An optional reference preference in `kubevirt/common-instancetypes` can supply
VAPIC, VPIndex, SyNIC, direct synthetic timers, IPI, extended TLB flush and the
Hyper-V clock, with EVMCS disabled. That repository owns the preference and its
tests; this VEP does not add a second profile-selection API.

Confirm mandatory enlightenment dependencies before alpha and qualify synthetic
timers per Windows version. Use CRD CEL rules for cross-field constraints, scoped
to the new fields so existing VMs remain valid. Reserve webhook validation for
checks CEL cannot express, including cluster feature-gate state. Reject conflicts
without overriding explicit choices.

### CPU model handling

The initial Alpha target is amd64/KVM with an Intel host-passthrough CPU,
guest `vmx` disabled and EVMCS disabled. Document the underlying stack's supported
combinations and validate these settings before Alpha. KubeVirt does not
automatically disable guest VMX; if the stack rejects VSM with VMX enabled,
surface that failure through existing launch-error reporting.

AMD and other CPU models require support in KVM, QEMU and libvirt plus validation
evidence. They can be added by updating this VEP when the API and design remain
unchanged; materially different behavior requires further design review.
Unsupported architectures and emulation remain outside the Alpha scope.
CPU host-model and Hyper-V host-model remain unchanged.

### Kernel and userspace requirements

Enable the proposed VSM gate through the KubeVirt CR:

```yaml
spec:
  configuration:
    developerConfiguration:
      featureGates:
        - VSM
```

The required native VSM/XMM support must land in the default CS9 kernel/KVM
and QEMU/libvirt userspace targeted by KubeVirt v1.11 before Alpha. KubeVirt's
domain types and libvirtxml conversions must preserve the new fields. Enabling
the VSM gate does not install or update the host kernel.

The default userspace moves to CentOS Stream 10 in KubeVirt v1.12 under
[VEP 210](https://github.com/kubevirt/enhancements/blob/main/veps/sig-compute/210-centos-stream-10/vep.md).

Use existing scheduling controls to select nodes supporting the Alpha CPU profile.
Admission validates configuration; unsupported stacks rely
on libvirt/QEMU rejection and existing launch-error reporting. Never silently
omit a requested feature. Alpha does not require an OS-version check or new
libvirt/QEMU/KVM preflight capability discovery; broader discovery is separate
future work.

### Guest configuration and lifecycle

Document each supported Windows version's firmware, Secure Boot, SMM and persistent
TPM requirements using existing APIs. Guest administrators enable VBS/HVCI and
verify its running state inside Windows.

For VSM-enabled VMIs, Alpha has the following lifecycle restrictions:

- **Live migration:** report `LiveMigratable=False` with a stable VSM reason and
  explanatory message. Reject `VirtualMachineInstanceMigration` requests,
  including migrations initiated by `virtctl migrate` or automated controllers.
- **Eviction and node maintenance:** reject the `LiveMigrate` eviction strategy,
  including when inherited from cluster configuration. `LiveMigrateIfPossible`
  must follow its existing non-migratable fallback; it cannot preserve the running
  VMI through migration. Node maintenance therefore requires downtime and a cold
  stop/start on a compatible node.
- **Memory-state save/restore:** do not support suspend-to-disk/hibernate or
  checkpoint/restore operations that save and later restore running VSM state.
  Reject such requests rather than producing state that cannot be restored.
- **Snapshots and backups:** disk-only snapshots/backups do not capture running
  VSM state and cannot resume the running guest. Recovery requires a cold boot
  and preservation of the guest's required disk, firmware and persistent TPM
  state; document and validate that recovery procedure before claiming support.
- **Feature changes:** changing VSM/XMM configuration requires a cold stop/start;
  a guest reboot alone does not recreate the domain with the new configuration.

## API Examples

VMI fragment; for a VirtualMachine, place under `spec.template`. A complete Windows
profile also needs the agreed dependencies, firmware, TPM and scheduling settings.

```yaml
spec:
  architecture: amd64
  domain:
    cpu:
      model: host-passthrough
      features:
        - name: vmx
          policy: disable
    features:
      hyperv:
        vsm:
          enabled: true
        xmmInput:
          enabled: true
        evmcs:
          enabled: false
      kvm:
        xmmOutput:
          enabled: true
```

## Alternatives

### Hyper-V host-model

Libvirt can discover and expand supported enlightenments, avoiding an API field
for each feature and reducing KubeVirt's dependency logic. This is tracked in
[issue #18359](https://github.com/kubevirt/kubevirt/issues/18359), separately from
CPU host-model.

An unconditional switch would change existing VMs' exposed features on subsequent
VMI creation or cold restart, even without spec changes. Upgrades or placement on
another node could also change the feature set. Explicit overrides, including
features disabled for compatibility, must remain effective.

Migration must preserve the source's expanded feature set, including VSM/XMM
through XML round trips, and verify destination compatibility. Expanding features
independently at the destination risks changing the guest interface. Libvirt
expansion does not establish support for transferring VSM state; mixed node
capabilities and userspace versions further constrain migration.

Host-model therefore needs opt-in or an existing-VM compatibility strategy,
verified overrides, complete serialization, migration checks and upgrade/rollback
semantics. Explicit fields avoid making those broader changes a VSM prerequisite.
VSM may later integrate with that approach once compatibility and override
semantics are agreed; host-model is not a prerequisite for VSM Alpha.

### Plugin or sidecar

These still require core support for validation, serialization and lifecycle
handling. Typed CEL also depends on the control plane's available domain fields.

### Single VBS switch

A complete profile would couple guest policy, CPU choices and enlightenments.
Extending the existing feature API is a smaller change.

## Does it belong to core KubeVirt?

Yes. Core KubeVirt owns domain feature configuration, validation, serialization
and lifecycle restrictions.

## Scalability

Fixed-size fields and local validation/conversion add no controller. Measure guest
resource overhead and document the migration restriction's maintenance impact.

## Update/Rollback Compatibility

Omitted fields preserve existing behavior. Verify control-plane/launcher version
skew cannot silently discard requested features.

Stop affected VMs before downgrade and follow a tested guest recovery procedure:
removing fields alone may conflict with Windows security policy or protected state.
Preserve disk, firmware and TPM identities across restart and rollback.

## Functional Testing Approach

### Upstream KubeVirt coverage

- API/defaulting, gate and CEL validation, including XMM-only rejection and unchanged legacy VMs.
- Functional assertions that requested features produce the correct domain XML,
  including explicit false, round trips and non-opt-in controls. Use integration
  coverage where available; these assertions do not require a Windows E2E test.
- Migration, eviction and memory-state restrictions.
- Successful startup on the default CS9 host kernel and launcher userspace and existing launch-error
  reporting for rejected unsupported configurations; no new preflight discovery
  is required for Alpha.

The optional reference preference and its configuration tests belong in
`kubevirt/common-instancetypes`. KubeVirt tests verify feature semantics and domain
configuration without duplicating preference coverage.

### Windows acceptance

Maintain full Windows test definitions upstream for downstream/integrator
execution, following the `common-instancetypes` pattern; full Windows guests
cannot run in upstream CI. Enable Memory Integrity, verify VBS/HVCI is running
rather than merely configured, and cover reboot, cold start, persistent identity,
disable/re-enable and rollback on the default CS9 stack.

Microsoft Validation OS is the Windows environment available for upstream CI.
Investigate whether it supports native VSM/VBS/HVCI before proposing guest smoke
coverage; its suitability is currently unknown. Alpha requires recorded full
Windows acceptance and agreed recurring downstream execution ownership, not full
Windows execution in upstream CI.

Matched performance comparisons record hardware, software, configuration,
security state, throughput, resource overhead, latency percentiles and boot time.

## Implementation History

- 23 November 2026: initial VEP prepared.
- 24 November 2026: tracking issue #538 created.

## Graduation Requirements

### Alpha

- [ ] Design and target release approved; gated API and validation implemented.
- [ ] Required VSM/XMM support available and tested in the default CS9 kernel/KVM and QEMU/libvirt userspace targeted by KubeVirt v1.11.
- [ ] Supported CPU/Windows matrix and component versions documented.
- [ ] Serialization, version skew, failure handling and lifecycle restrictions tested.
- [ ] Full Windows VBS/HVCI and rollback acceptance passed downstream; recurring execution ownership agreed.

### Beta

- [ ] Stable API with recurring supported-matrix coverage.
- [ ] Diagnostics, upgrade/rollback and representative performance validated.
- [ ] Remaining lifecycle limitations resolved or explicitly accepted.

#### On-By-Default Readiness

Default gate enablement preserves per-VM opt-in semantics and existing VM defaults,
with regression coverage across supported configurations.

### GA

- [ ] Supported hypervisor stack and lifecycle limitations accepted.
- [ ] Sustained functional, security, performance and upgrade coverage.
