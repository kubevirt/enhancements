# VEP Proposal Governance

## Overview

[Feature Lifecycle](feature-lifecycle.md) documents two axes for tracking a feature: the
KubeVirt release cycle phases (design → implementation → stabilization) and the feature
maturity stages (alpha → beta → GA → deprecated). This document covers a third, independent
axis: the **proposal governance** lifecycle — the state a VEP *document itself* is in,
regardless of the feature's implementation maturity.

This axis is captured in a YAML front matter block at the top of every `vep.md`. The front
matter is the single source of truth for a VEP's governance state; the tracking issue and
any project boards should reflect it, not the other way around.

The model — a `status:` field moving through `implementable → implemented` (plus side and
terminal states), a `stage` / `latest-milestone` / `milestone` trio, and an explicit
`reviewers:` / `approvers:` metadata block — is adapted from the
[Kubernetes KEP process](https://github.com/kubernetes/enhancements/tree/master/keps/NNNN-kep-template),
tailored to KubeVirt's GitHub-native toolchain.

> **Note:** This governance layer was introduced by
> [VEP-282](https://github.com/kubevirt/enhancements/issues/282); see that VEP for the full
> motivation and design discussion.

## Front Matter Schema

```yaml
---
title: Your short, descriptive title
vep-number: NNNN          # equals the tracking issue number; set on issue creation
creation-date: "YYYY-MM-DD"   # date the VEP document was first drafted
status: implementable     # implementable | implemented |
                          # deferred | rejected | withdrawn | replaced

authors:
  - "@github-handle"

owning-sig: sig-awesome   # sig-compute | sig-network | sig-storage
participating-sigs: []    # other SIGs that must LGTM before merge

reviewers:
  - "@github-handle"      # reviewers assigned after SIG triage
approvers:
  - "@github-handle"      # SIG chairs/leads who commit to approving the design

feature-gate: FeatureName # empty value ("") only if VEP body contains explicit opt-out justification
stage: alpha              # alpha | beta | ga | deprecated — target stage for latest-milestone
latest-milestone: "v1.x"  # current (upcoming) or most recent release targeting this VEP
milestone:                # per-stage targets; entries beyond `stage` are planned intent
  alpha: "v1.x"
  beta: "v1.x"            # omit this entry until planned; planning ahead is preferred
  ga: "v1.x"              # omit this entry until planned; planning ahead is preferred
  # deprecated: "v1.x"    # uncomment when proposing deprecation of a feature

replaces: []              # VEP numbers this supersedes, if any
superseded-by: []         # VEP numbers that supersede this, if any
---
```

Meta-VEPs (under `veps/meta-VEPs/`) set `feature-gate: ""` and are exempt from `stage`,
`latest-milestone`, and `milestone`, since they describe process changes rather than
features.

## Governance States

A VEP document is in exactly one of six states at any time:

| State | Meaning | Who sets it | Required by |
|---|---|---|---|
| `implementable` | Design approved; VEP is tracked for a release | SIG approvers, at PR merge | VEP Freeze |
| `implemented` | Feature has reached GA; VEP is complete | Author + SIG | After GA code merges |
| `deferred` | Not actively progressing; removed from release tracking | SIG | Any time |
| `rejected` | Will not proceed | SIG approvers + author | Any time |
| `withdrawn` | Author has discontinued the proposal | Author | Any time |
| `replaced` | Superseded by another VEP | Author of replacement | At replacement VEP merge |

```
         [PR merged before VEP Freeze]
                      │
                      ▼
                implementable ────────────────────► deferred
                      │                            (no active progress)
                      │  Feature reaches GA
                      ▼
                 implemented

   (at any point) ──────────────────────────────► withdrawn
                                                  (author decides)
   (at any point) ──────────────────────────────► rejected
                                                  (SIG + author agree)
   (when superseded) ───────────────────────────► replaced
```

`implementable` and `implemented` form the normal progression. `deferred`, `rejected`,
`withdrawn`, and `replaced` are side or terminal states reachable at any point, as noted
above.

## Merging and Targeting a Release

Merging a VEP as `implementable` is the critical gate. It requires:

1. Named `reviewers` and `approvers` in the front matter (no `TBD` entries) — the formal
   signal that the project has the capacity and commitment to work on the VEP during the
   targeted release.
2. `stage`, `latest-milestone`, and the matching `milestone.<stage>` entry set in the front
   matter (meta-VEPs exempt).
3. The merge happening before the VEP Freeze for `latest-milestone` (see
   [kubevirt/sig-release](https://github.com/kubevirt/sig-release/tree/main/releases) for
   the schedule).

### Using `stage`, `latest-milestone`, and `milestone`

- **`stage`** (`alpha` | `beta` | `ga` | `deprecated`): the active target stage for
  `latest-milestone`.
- **`latest-milestone`**: the current (upcoming) or most recent release actively targeting
  this VEP. Setting or bumping `latest-milestone` to the upcoming release (and bumping
  `stage` when graduating or deprecating) in a planning-phase VEP PR before VEP Freeze opts
  the VEP into that release — covering initial targeting, graduation, multi-release stages,
  and re-targeting after a slip.
- **`milestone`**: per-stage release targets (`alpha`, `beta`, `ga`, and optionally
  `deprecated`). Entries beyond the current `stage` record planned future intent (planning
  ahead toward GA is preferred, and is not a graduation pre-approval; see
  [Feature Lifecycle](feature-lifecycle.md)). If a planned release passes without a
  planning-phase PR, `stage` and `latest-milestone` remain at the last targeted release.

## Field Rules

| Field | Rule |
|---|---|
| `vep-number` | Required; positive integer matching a tracking issue in `kubevirt/enhancements` |
| `status` | Required; one of `implementable`, `implemented`, `deferred`, `rejected`, `withdrawn`, `replaced` |
| `owning-sig` | Required; owning SIG name (e.g. `sig-compute`, `sig-network`, `sig-storage`) |
| `reviewers` | Required; real GitHub handles (no `TBD` when `status: implementable`) |
| `approvers` | Required; real GitHub handles (no `TBD` when `status: implementable`) |
| `feature-gate` | Key always required; `""` allowed only for meta-VEPs or with explicit opt-out justification in the VEP body |
| `stage` | Required when `status: implementable`; one of `alpha`, `beta`, `ga`, `deprecated` (meta-VEPs exempt) |
| `latest-milestone` | Required when `status: implementable`; release version matching the targeted release (meta-VEPs exempt) |
| `milestone.<stage>` | Required for the current `stage` when `status: implementable` (meta-VEPs exempt) |
| `replaces` / `superseded-by` | List of VEP numbers (`[]` when empty); `superseded-by` must be non-empty when `status: replaced` |

## Getting Reviewers and Labels

- **Reviewer suggestions**: each owning SIG maintains an `OWNERS` file under `veps/<sig>/`
  with a `reviewers:` block. Prow's blunderbuss plugin uses this list to suggest reviewers
  automatically on new VEP PRs. Populate `reviewers:` and `approvers:` in the front matter
  with the assigned handles once the SIG has triaged the proposal.
- **`kind/vep` label**: `veps/OWNERS` automatically applies the `kind/vep` label via Prow's
  `owners-label` plugin to any PR touching files under `veps/`.

## Automation Status (Phased Rollout)

CI enforcement of VEP-282 rolls out in two phases:

- **Phase 1 — Metadata format**: CI checks that `vep.md` carries a valid YAML front matter
  block with required keys and well-formed values (`status`, `owning-sig`, `vep-number`,
  `stage`, `latest-milestone`, `milestone`, `feature-gate`, list-form `replaces` /
  `superseded-by`). Pre-existing VEPs not yet migrated warn only rather than blocking PRs.
- **Phase 2 — Workflow enforcement**: CI adds status-transition validation, non-`TBD`
  `reviewers` / `approvers` checks, `stage` / `latest-milestone` / `milestone.<stage>`
  consistency, `vep-number` issue verification, and VEP Freeze blocking (with a
  maintainer-controlled `freeze-exception` label bypass).

Until a rule is enforced by CI in its respective phase, SIG approvers check it manually
before merging a VEP PR.
