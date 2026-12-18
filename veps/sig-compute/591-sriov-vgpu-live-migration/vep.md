---
title: "VEP 591: SRIOV vGPU Migrations"
vep-number: 591          # equals the tracking issue number; set on issue creation
creation-date: "2026-12-16"   # date the VEP document was first drafted
status: implementable     # implementable | implemented |
                          # deferred | rejected | withdrawn | replaced

authors:
  - "@aseeef"

owning-sig: sig-compute   # sig-compute | sig-network | sig-storage
participating-sigs: []    # other SIGs that must LGTM before merge

reviewers:
  - "@github-handle"      # reviewers assigned after SIG triage
approvers:
  - "@xpivarc"      # SIG chairs/leads who commit to approving the design

feature-gate: SRIOVVGPULiveMigration # empty value ("") only if VEP body contains explicit opt-out justification
stage: alpha              # alpha | beta | ga — target stage for latest-milestone
latest-milestone: "v1.11"  # current (upcoming) or most recent release targeting this VEP
milestone:                # per-stage targets; entries beyond `stage` are planned intent
  alpha: "v1.11"
  beta: ""            # omit this entry until planned; planning ahead is preferred
  ga: ""              # omit this entry until planned; planning ahead is preferred

replaces: []              # VEP numbers this supersedes, if any
superseded-by: []         # VEP numbers that supersede this, if any
---

# VEP 591: SRIOV vGPU Migrations

## Overview

This VEP proposes providing the necessary plumbing in KubeVirt to enable SRIOV vGPU Live Migrations.

## Motivation

GPU usage is increasing with more and more companies running AI workloads, so companies are now requesting live migration to support GPU enabled VMs.

## Goals

- Enable SRIOV vGPU Live Migrations

## Non Goals

- This VEP will not own any shared infrastructure between MDev and SRIOV vGPU Migrations. This includes (but is not 
  limited to):
  - Migration hook server registration
  - Shared scheduling logic
  - Detecting stalls

## Definition of Users

**Cluster Operator:** Admins with cluster wide access.

## User Stories

- As a cluster operator, I want to be able to use newer kernels and operator systems (e.g. RHEL 10 or Ubuntu 24) that
  support only the SRIOV path for most GPUs and still be able to Live Migrate my GPU VMs.

## Repos

- kubevirt/kubevirt

## Design

On top of the existing MDev-based vGPU Live Migration three additional changes are needed:
- Tell apart SRIOV vGPUs from PCI GPUs: Both passthrough devices and SRIOV devices report their types as `HostDevicePCI`.
  In order to tell them apart, a simple HW utility method is needed that peeks at 
  `/sys/bus/pci/devices/<pci_address>/physfn` in order to determine whether the device is a raw passthrough device or
  an SRIOV device.
- vGPU Domain Mutation Hook: Similar to the existing MDev vGPU Design, we need a hook that uses the pre-migration hook
  server in order to mutate the SR-IOV PCI address for the target's domain XML during a migration.
- The new `SRIOVVGPULiveMigration` feature gate will be used to gate both SRIOV specific logic, and the shared logic
  with `MDevVGPULiveMigration`. Shared logic will be gated using an "or" operator. Note that the code for shared logic
  will be owned by the `MDevVGPULiveMigration` and will be removed as `MDevVGPULiveMigration` graduates.

While changes aim to be vendor neutral, today NVIDIA is the only vendor that has broad support implement for vGPU 
Migrations and therefore NVIDIA will be the primary test case for this feature.

## API Examples

No new API besides the new feature gate.

## Alternatives

N/A

## Does it belong to core KubeVirt?

<!--
Explain why this feature belongs to the core KubeVirt repository and which other alternatives were considered.
Other alternatives can be:
- External controllers.
- Plugins (see VEP-190).
- Other existing repositories in the KubeVirt organization (e.g. HCO / CDI / etc.).
-->
Yes. This feature is an extension of live migration—a core KubeVirt feature. Moreover, it also builds on an already accepted VEP (mDev vGPU Migrations).

## Scalability

N/A

## Update/Rollback Compatibility

N/A

## Functional Testing Approach

Functional tests for this VEP will require either:
- New hardware on KubeVirt (today CI only has T4 GPUs which do not support SRIOV).
- New drivers to simulate fake SRIOV migrations.

We leave a decision for selecting one of these choices (or another) for future work.

## Implementation History

<!--
For example:
01-02-1921: Implemented mechanism for doing great stuff. PR: <LINK>.
03-04-1922: Added support for doing even greater stuff. PR: <LINK>.
-->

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
- [ ] Feature gate guards all code changes
- [ ] SRIOV Migrations have been tested manually on NVIDIA Hardware

### Beta
- [ ] End-to-end tests exist
- [ ] Test with NVIDIA vGPU Operator
- [ ] Documentation

#### On-By-Default Readiness

<!--
Beta features are enabled by default.
In this section, please specify what needs to be done in order for the VEP to be ready to be enabled by default.
-->

### GA
- TBD