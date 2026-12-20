---
name: Virtualization Enhancement Proposal (VEP) Tracker
about: Track a VEP through graduation from Alpha to GA
title: 'VEP NNNN: Your short, descriptive title'
labels: kind/tracker, kind/enhancement
assignees: ''
---
<!-- 
Please refer to https://github.com/kubevirt/enhancements/blob/main/docs/feature-lifecycle.md
-->

<!--
This issue's number is the VEP number. Once the VEP PR is opened, set it as the
`vep-number:` field in the VEP's front matter (see `veps/NNNN-vep-template/vep.md`).
-->

**Primary contact (assignee)**:
<!-- 
Handle of the current contact for the feature.

Use the `/assign` command to assign the assignee on creation of the issue.
-->

/assign $ASSIGNEE

**Current Feature Stage**:

<!-- 
The current target stage of the feature (mirrors front matter `stage:`):
should be one of Alpha, Beta, GA or Deprecated.
-->

**Latest Milestone**:

<!--
Mirrors the VEP's front matter `latest-milestone:` field (e.g. `v1.10`): the current
(upcoming) or most recent release targeting this VEP. Update during the planning phase
before VEP Freeze whenever targeting an upcoming release.
-->

**Proposal status**:

<!--
Mirrors the VEP's front matter `status:` field: implementable | implemented |
deferred | rejected | withdrawn | replaced (leave blank or `TBD` until the initial
VEP PR merges). Keep this in sync whenever the VEP PR updates the front matter status.
-->

**Feature Gate**:

<!-- 
The full name of the feature gate controlling feature visibility before GA.
-->

**Responsible SIGs**:

<!-- 
Primary SIG and optional additional SIGs responsible for the feature.

Use the `/sig $SIG` command to associate the primary SIG with the enhancement.
-->

Primary SIG:
/sig $SIG

Additional SIGs (optional):
/sig $SIG

**Reviewers**:

<!--
Handles of the reviewers who committed to reviewing this VEP's design, assigned by the
owning SIG after triage. Should match the VEP's front matter `reviewers:` field.
-->

**Approvers**:

<!--
Handles of the SIG chairs/leads who committed to approving this VEP's design, assigned by
the owning SIG after triage. Should match the VEP's front matter `approvers:` field.
-->

**Enhancement link**:

<!-- 
Link to the merged enhancement.
For example: https://github.com/kubevirt/enhancements/blob/main/veps/sig-compute/10-dra-devices/vep.md.

If the enhancement is not merged yet, please link the VEP PR.
Once the VEP PR is merged, update this section to contain the merged enhancement.
-->

**Timeline**:

<!-- 
See https://github.com/kubevirt/enhancements/blob/main/docs/feature-lifecycle.md#feature-stages for more context; please include links to relevant PRs.
`Target` mirrors the VEP's front matter `milestone:` entries (entries beyond the current stage record planned intent; planning ahead to GA is preferred).
-->

- [ ] Alpha
  - Target:
  - [ ] VEP PRs: <!-- merged as `implementable` before VEP Freeze -->
  - [ ] Code PRs:
  - [ ] Docs PRs:

- [ ] Beta
  - Target: <!-- leave blank until planned; planning ahead is preferred -->
  - [ ] VEP PRs:
  - [ ] Code PRs:
  - [ ] Docs PRs:

- [ ] GA
  - Target: <!-- leave blank until planned; planning ahead is preferred -->
  - [ ] VEP PRs:
  - [ ] Code PRs:
  - [ ] Docs PRs:

<!-- 
**Additional context**:
Add any other context about the feature here.
-->

<!--
Full example, filled in:

**Primary contact (assignee)**:

/assign jdoe

**Current Feature Stage**:

Alpha

**Latest Milestone**:

v1.10

**Proposal status**:

implementable

**Feature Gate**:

DeviceProviders

**Responsible SIGs**:

Primary SIG:
/sig compute

Additional SIGs (optional):
/sig network

**Reviewers**:

@reviewer-a, @reviewer-b

**Approvers**:

@sig-compute-chair

**Enhancement link**:

https://github.com/kubevirt/enhancements/blob/main/veps/sig-compute/123-device-providers/vep.md

**Timeline**:

- [x] Alpha
  - Target: v1.10
  - [x] VEP PRs: #145
  - [x] Code PRs: kubevirt/kubevirt#456, kubevirt/kubevirt#460
  - [ ] Docs PRs: kubevirt/user-guide#789

- [ ] Beta
  - Target: v1.11
  - [ ] VEP PRs:
  - [ ] Code PRs:
  - [ ] Docs PRs:

- [ ] GA
  - Target: v1.12
  - [ ] VEP PRs:
  - [ ] Code PRs:
  - [ ] Docs PRs:
-->

> [!IMPORTANT]
> Please keep this description up to date.
