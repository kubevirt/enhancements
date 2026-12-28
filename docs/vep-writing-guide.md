# Writing a Good VEP

This guide complements [`vep.md`](../veps/NNNN-vep-template/vep.md), the VEP template. The
template defines which sections a VEP must have; this document is about how to write each one
well.

This guide is expected to evolve. Propose changes via PR when a review surfaces a recurring
issue not yet captured here.

## Document Structure

- Keep the template's section set and order intact. Every section must be addressed — write
  "N/A" with a one-line reason if it doesn't apply.
- `vep.md` is the single source of truth: all feature-level content (motivation, design, API,
  graduation) lives in it. Never split a proposal across multiple content-bearing files, and
  never redirect a reader elsewhere to understand what the feature is.
- As the VEP progresses (Alpha → Beta → GA), edit `vep.md` in place. Do not create a
  phase-specific file (`foo-beta.md`, `foo-part2.md`); record the change in Implementation
  History instead.
- Extra files in the VEP directory are for material not required to understand the feature —
  raw research, a POC report, benchmark data, an appendix. If a reader needs the extra file to
  understand the feature or its design, it belongs in `vep.md` instead.

## Overview

- A short summary that lets a reader grasp the VEP's core topic and what problem it resolves —
  not a repeat of Motivation or Design.
- Avoid describing a specific mechanism or solution (the "how"); that belongs in Design.

## Motivation

- Explain why this matters now: the cost of the status quo and the benefit to users — not just
  "we need X."
- Back the claim with evidence where possible (bug reports, user requests, precedent) rather
  than asserting need.
- Don't restate Goals as prose.

## Goals

- State an outcome (what/why) only, never a mechanism (how) — the mechanism belongs in Design.
- Not phased — don't write "Alpha: X, Beta: Y" here; stage scope belongs in Graduation
  Requirements.
- Each goal should be measurable: it must be possible to say whether it was met.

## Non Goals

- Justify each exclusion; "less work" isn't a reason on its own. A smaller scope is fine if
  what's left is still viable and answers the real user need (an MVP); it's not fine if what's
  left only works once the missing pieces are filled in later — whether by a follow-up VEP or
  by updating this same VEP toward Beta/GA. Goals and Non Goals describe the feature's end
  result, not an intermediate step. For example, excluding live-migration support needs strong
  justification on its own — it's core to KubeVirt, and a feature that doesn't account for it
  isn't viable just because it's smaller in scope.
- A Non Goal usually just means out of scope for this VEP, with no claim about the future
  either way. If you're actively rejecting an idea rather than merely leaving it out, say why
  explicitly.

## Definition of Users

- Identify who is affected by role (e.g. cluster admin, namespace admin, VM owner), not by
  scenario. Save the concrete story for User Stories.

## User Stories

- Concrete, scenario-based ("As an admin managing X, I need Y so that Z"), not abstract
  capability lists.
- The persona in each story should be one of the roles listed in Definition of Users.
- Multiple stories are fine when they show genuinely different needs or personas; don't pad
  with near-identical variations of the same story.
- Stop at what the user needs/experiences — implementation detail belongs in Design.

## Design

- This is where "how" lives; anything mechanism-level found elsewhere belongs here.
- Describe what components do and how they interact (boundaries, interfaces, data), not the
  code that implements it. A precise sequence of calls or a wire format belongs here only
  when it resolves real ambiguity; a step-by-step code walkthrough never does.
- Avoid file and function names unless one is literally an API field or value — the code
  changes constantly, and the VEP should describe a high-level abstraction that survives
  refactoring.
- When naming an API field or value, consider whether a generic term would future-proof it
  against other backing mechanisms (e.g. `podStatus` instead of `multusStatus`, if the field
  could plausibly apply beyond Multus). This doesn't mean avoiding the feature's own subject
  technology — a VEP about `passt` still says `passt`.
- Before introducing a new API mechanism, check whether an existing one already covers a similar
  need — reuse or extend it instead of adding a parallel path. If some duplication is genuinely
  unavoidable (e.g. mirroring a field between the VM and VMI to resolve a lifecycle constraint),
  justify it explicitly.
- State the reasoning behind a choice when a reviewer could reasonably ask "why this way?";
  skip it for trivial choices.
- Check prior art (Kubernetes extension mechanisms, related KEPs and VEPs) before designing
  something novel.
- Cross-reference instead of repeating content from another section.
- Include risks and mitigations covering security, UX, and operational impact. Name the
  specific risk and how it's mitigated; don't write a generic "there are risks" statement.

## API Examples

- Concrete request/response or custom resource (CR) examples, not prose description of fields.
- An edge/error case is encouraged when it clarifies the contract, but not mandatory — the
  normal case is the minimum bar.

## Alternatives

- An option must address the same goals as the chosen approach to count as an alternative; one
  that only serves something already declared a Non Goal is out of scope, not an alternative.
  For an option that does qualify, don't dismiss it by citing a Non Goal — that defines what
  this VEP isn't attempting, not why a working alternative is worse. Reject it on its own
  merits (cost, risk, complexity, fit).
- Trading off a secondary goal doesn't disqualify an alternative; judge it against the primary
  goal(s) it does address.
- Ground the comparison in reference data/implementations from comparable projects where
  possible.

## Does it belong to core KubeVirt?

- Applies when the VEP targets `kubevirt/kubevirt`. If the proposal already lives in another
  repository or out-of-tree component (as listed under `Repos`), mark `N/A` with a brief note.
- Justify why the functionality cannot live out of tree: an external controller, another
  KubeVirt-org repository (e.g. CDI, SSP, HCO), or a plugin mechanism such as
  [network binding plugins](https://kubevirt.io/user-guide/network/network_binding_plugins/)
  and the emerging
  [structured plugins (VEP-190)](../veps/sig-compute/190-kubevirt-structured-plugins/vep.md)
  initiative. Where a plugin mechanism is still maturing, evaluate whether its direction fits.
- Base the argument on architectural coupling (core VM/VMI lifecycle, API ownership, security
  boundary), not deployment convenience ("fewer components to install" is not enough on its
  own). If only a small hook or downward API is missing, consider adding that extension point
  to core rather than the whole feature.

## Scalability

- Quantify: call type, estimated frequency/throughput, originating component, for each new or
  changed API interaction.
- Call out any new list/watch behavior against existing resources explicitly. Avoiding this is
  a common source of unreviewed scale regressions.
- Consider bursts and scale, not just steady state: many VMs using the feature starting at
  once (e.g. VM pool scale-up), a node drain or upgrade migrating many of them together, high
  VM density per node, and very large clusters (thousands of nodes).

## Update/Rollback Compatibility

- During a rolling upgrade, VMs launched under an older version keep running (and may
  live-migrate or stay in place) while components upgrade underneath them. Address what
  happens to a VM that predates the change: must it be migrated/restarted to pick up new
  behavior, or must the new code correctly handle state/domain XML produced by the older
  version?
- Cover version skew between coexisting components during a rolling upgrade, not just an
  idealized atomic upgrade.
- KubeVirt does not support version rollback (downgrading a cluster to an older version).
  That said, some version-skew behavior still deserves analysis, covered next.
- Check new-to-old interactions; they occur even though rollback is unsupported. For example,
  a node that was down during the rolling upgrade can rejoin while still running an older
  virt-handler and virt-launchers. The new components must keep communicating with those, so
  any state the new version writes for them (VMI/VM fields, annotations, migration data) must
  remain understandable to the old one.
- Address what happens if the feature is disabled or discontinued while VMs/resources already
  use it, whether it is dropped (together with its Feature Gate) in a later release or an
  operator turns the Feature Gate off on a live cluster. Do already-running VMs keep the
  behavior configured at launch until they are restarted or migrated? Are API fields set
  under the gate dropped, rejected on update, or ignored? This matters most at Beta, where
  the Feature Gate defaults to enabled, so users may be affected without having explicitly
  opted in.

## Functional Testing Approach

- Be precise about test tiers used (integration, functional/e2e) and which claim each one
  covers; don't loosely call something "e2e."
- Unit tests are a standard part of development and do not need to be specified in a VEP —
  only mention them when justifying an exception (skipping unit tests) or noting that a
  scenario is covered at a lower tier rather than needing e2e. Don't rely on higher-level
  tests to cover what a unit test should.
- For functional/e2e coverage, assert user-facing/API-level behavior, not internals (e.g.
  domain XML) — internals violate layering.
  - e2e tests cost real CI resources: cover as much as reasonably possible in unit and
    integration tests first, and reserve e2e for what only a live cluster can verify (e.g.
    interaction between virt-controller, virt-handler and virt-launcher, or the user-visible
    end result such as a booted guest or a completed migration).
- Lead with the real happy-path scenario before edge cases.
- This section verifies stated functionality; it isn't where new functionality gets defined.
- All testing must show a sustained non-flaky signal over time, not just "tests exist."

## Implementation History

`vep.md` is edited in place as the feature moves through Alpha/Beta/GA rather than rewritten
from scratch — this section is what keeps that evolution visible over time.

- Terse, dated log of actual milestones (PR merged, alpha shipped, graduation approved).
- Not a forward plan, and not narrative about why the document itself changed shape.

## Graduation Requirements

- Each stage's criteria must be objective and independently verifiable (a metric, test, or
  documented behavior) — no "stable enough."
- Functional tests: encouraged, not required, for Alpha; required for Beta and GA. Alpha's
  relaxed bar applies only inside the feature's own Feature-Gated path; it must not introduce
  risk to existing, already-stable functionality.
- User-facing documentation: required for Beta and GA in the target project's documentation,
  since Beta features are enabled by default and GA features are stable.
- Skipping Alpha, or omitting a Feature Gate, needs strong explicit justification that
  convinces the VEP's reviewers and approvers.
- Beta must resolve all functional/security/monitoring gaps that became known during Alpha —
  nothing user-facing left open.
- `On-By-Default Readiness` (Beta) exists because Beta Feature Gates default to on: state
  concretely what must be true for that to be safe (known gaps closed, monitoring in place,
  a way to disable it if it misbehaves) — not just "it's ready."
- GA must leave no functional/security/testing item outstanding, including retiring the
  Feature Gate.
