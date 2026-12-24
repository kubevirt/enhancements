# VEP 582: allowWorkloadRestart - fast node drains via restart fallback

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.11
- This VEP targets beta for version:
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [x] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR): https://github.com/kubevirt/enhancements/issues/582
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

Introduce a new `allowWorkloadRestart` field in the migration configuration
(cluster-wide in the KubeVirt CR, and per-workload via `MigrationPolicy`),
mirroring the existing `allowWorkloadDisruption`.

`allowWorkloadDisruption` trades *workload availability* for migration
completion: a stalled migration may pause the VMI (or switch to post-copy) to
force a switchover. It only helps when memory transfer is the problem. It does
nothing when the migration has structurally **failed** (e.g. the target pod is
unschedulable, or a referenced ConfigMap/Secret is gone), and nothing for VMIs
that cannot live-migrate at all.

`allowWorkloadRestart` is the more disruptive flavor of the same trade-off: it
trades *workload uptime* - a full VM restart - for a bounded, fast node drain.
When enabled, a VMI being evacuated whose migration cannot deliver is
gracefully shut down and restarted on a schedulable node instead of blocking
the upgrade.

The mechanism is scoped to **drain-initiated** migrations: a user-initiated
live migration (`virtctl migrate`) that fails leaves the VM running on its
current node, exactly as today. Restarting a healthy, running VM because an
optional migration failed would be strictly worse than doing nothing; no
drain is blocked, so there is nothing to unblock.

## Motivation

Node drains during cluster upgrades rely on live migration to evacuate VMs
with zero downtime. Three classes of VMIs block or stall upgrades today:

1. **Failed migrations.** A migration whose target pod is unschedulable, or
   which references a deleted ConfigMap/Secret, is doomed. Today the
   migration controller idles on such conditions - up to
   `unschedulablePendingTimeoutSeconds` (5 minutes) for an unschedulable
   target, or the 15-minute catch-all pending timeout - then fails the
   migration. The VMI never leaves the node and the drain hangs until an
   administrator intervenes.

2. **Slow migrations.** Busy workloads may fail to converge before the
   completion budget (`completionTimeoutPerGiB` / `completionTimeoutFactor`)
   is exhausted. `allowWorkloadDisruption` improves this case (post-copy or
   pause), but the pause path can itself end in a `progressTimeout` failure,
   leaving the node blocked anyway.

3. **Non-migratable VMIs.** VMIs using host devices or otherwise not
   live-migratable cannot be evacuated by migration at all; with the default
   eviction strategy the drain blocks on their disruption budget.

In all three cases the workaround is manual (set `evictionStrategy: None`
per VM, restart VMs by hand, or wait out timeouts). Cluster administrators
performing an upgrade would often prefer clear, bounded disruption: restart
these VMs, free the node, finish the upgrade.

### Core design principle: failure vs. slowness

An unschedulable target pod is a migration that has **failed**, not a
migration that is **slow**; KubeVirt already detects it immediately: the
migration controller reads the target pod's `Unschedulable` condition today,
then idles out the 5-minute `unschedulablePendingTimeoutSeconds` before
giving up. Other failure classes are *not* directly observable today: a
deleted ConfigMap/Secret referenced by the VMI surfaces only as a target pod
stuck in `Pending`/`ContainerCreating` with kubelet-side `FailedMount`
events, which the migration controller does not watch; it is caught solely by
the 15-minute catch-all pending timeout. Therefore:

- **Detected failures are acted on at detection.** No deadline, no idle time:
  for an unschedulable target the migration is canceled and the workload
  restarted immediately, skipping the pointless 5-minute wait.

- **Undetected failures inherit the existing catch-all deadline.** For
  classes the controller cannot observe directly, the restart fires when the
  existing catch-all pending timeout trips - still bounded, and no *new*
  deadline is introduced. Building true immediate detection (watching pod
  events or container statuses - kubelet-reported, potentially late,
  node-health dependent) is deferred; see Alternatives.

- **Slowness keeps the existing deadline chain.** "Slow" is only knowable
  relative to a budget, so the restart escalation hooks into the existing
  completion-budget mechanism rather than introducing new timers.

## Goals

- Add `allowWorkloadRestart` to `MigrationConfiguration` (KubeVirt CR) and to
  `MigrationPolicySpec`, alongside `allowWorkloadDisruption`.
- On failure of a **drain-initiated** migration, abort it and restart the VMI:
  immediately for an unschedulable target pod (deterministically detected
  today), and when the existing catch-all pending timeout trips for failure
  classes not directly detectable today (e.g. a missing referenced object).
- On **completion-budget exhaustion** of a drain-initiated migration, restart
  the VMI when the less disruptive escalations (post-copy, pause) are
  unavailable or fail.
- Allow the drain of **non-migratable VMIs** to proceed by restarting them.
- **Scope strictly to node drains:** only evacuation-controller-created
  migrations (identified by the existing
  `kubevirt.io/evacuationMigration` annotation) and VMIs being evacuated are
  eligible. User-initiated migrations that fail never restart the workload.
- Never restart anything unless the administrator opted in; default off and
  guarded by a feature gate.
- Emit clear conditions and events stating that a workload was restarted, and
  which trigger caused it (failure vs. budget exhaustion).

## Non Goals

- Per-VM field on the `VirtualMachine`/`VMI` spec in Alpha (per-workload
  granularity is provided by `MigrationPolicy` selectors; a dedicated
  `evictionStrategy: Restart` may be proposed separately).
- Replacing or weakening `evictionStrategy` semantics: explicit per-VM
  strategies (`None`, `External`, `LiveMigrate`) keep precedence over the
  cluster-wide flag.
- Replacing `allowWorkloadDisruption`, post-copy, or auto-converge; restart
  is an escalation *below* them in the disruption/uptime trade-off.
- Acting on **user-initiated** migrations: a failed or slow migration that is
  not part of a node drain never restarts the workload, regardless of the
  flag.
- Speeding up drains for workloads that tolerate no disruption whatsoever.
- Hard-guaranteeing a drain deadline for VMs that cannot be scheduled
  anywhere after restart (the recreated VM may stay pending until capacity
  exists; the *drained node* is freed regardless).
- Evacuating VMIs whose storage is **node-local** (e.g. `ReadWriteOnce` on a
  node-local provisioner): these cannot be placed on any other node, so the
  restart frees the drained node but leaves the workload down indefinitely.
  This class is documented, not solved; "restart" is not evacuation for it.

## Definition of Users

- **Cluster administrators** performing KubeVirt/platform upgrades who can
  tolerate VM restarts during a maintenance window in exchange for a fast,
  predictable upgrade.
- **Platform operators** (e.g. OpenShift/CNV administrators) who need a
  defined, bounded evacuation behavior for VMs that are slow or impossible to
  live-migrate.
- **End users / VM owners** are *affected* (their VMs may be restarted);
  their contract is defined by the existing `evictionStrategy` on their VM
  and by `MigrationPolicy` overrides.

## User Stories

- As a cluster administrator, I want to upgrade my cluster quickly, even if
  this means that VMs which are slow to migrate (or cannot migrate) are
  restarted.
- As a cluster administrator, when a drain migration fails because its target
  pod is unschedulable, I want the VM restarted the moment the failure is
  detected, not after the 5-minute unschedulable timeout.
- As a cluster administrator, when a drain migration fails in a way that
  cannot be detected directly (a referenced ConfigMap/Secret is gone), I want
  the restart when the existing 15-minute catch-all timeout trips, rather
  than an unbounded blocked drain.
- As a VM owner, my live migrations outside a drain must never restart my VM:
  an optional migration that fails while my VM runs happily on a healthy node
  is not improved by restarting it.
- As a cluster administrator, I want a slow migration to be turned into a
  restart once the completion budget is exhausted, so the drain completes in
  bounded time.
- As a VM owner, I want to be able to opt my workloads out of restarts (via
  `evictionStrategy` or a `MigrationPolicy`), keeping zero-downtime
  guarantees where I need them.
- As an administrator, I want events and conditions explaining every
  restart that was performed on my behalf.

## Repos

- [kubevirt/kubevirt](https://github.com/kubevirt/kubevirt) - migration
  controller (failure/slow decision chain, restart invocation), eviction /
  node-drain logic, API types, virt-handler, e2e tests.
- [kubevirt/user-guide](https://github.com/kubevirt/user-guide) -
  documentation of the new field and its interaction with
  `allowWorkloadDisruption`.

## Design

### API

New optional boolean on `MigrationConfiguration`
(`kubevirt.io/v1`, KubeVirt CR `spec.configuration.migrations`):

```go
// AllowWorkloadRestart indicates that workloads which cannot complete their
// live migration - because the migration failed (e.g. unschedulable target
// pod, missing referenced objects) or did not converge within the completion
// budget - may be restarted (graceful shutdown and rescheduling elsewhere)
// instead of blocking the node drain. This is more disruptive than
// AllowWorkloadDisruption (which may lead to a VM pause) and less disruptive
// than failing the drain. Defaults to false.
AllowWorkloadRestart *bool `json:"allowWorkloadRestart,omitempty"`
```

The same field is added to `MigrationPolicySpec` so administrators can grant
the allowance per workload (namespace/selector-based), exactly like
`allowWorkloadDisruption` today.

`false`/unset keeps current behavior in every scenario. The behavior is
guarded by a feature gate (`WorkloadRestart`) with the standard lifecycle:

- **Alpha:** gate off by default; must be enabled together with the field.
- **Beta:** gate on by default, but the *field* still defaults to `false`;
  the restart behavior remains an explicit opt-in even with the gate on
  (see On-By-Default Readiness).
- **GA:** gate is removed; behavior is keyed solely on the field.

### Restart decision chain

The evacuation controller, the migration controller, and the virt-launcher
migration monitor apply the following, in order:

1. **Failed drain migration → restart at detection.** This rule applies only
   to migrations created by the evacuation controller - identified by the
   existing `kubevirt.io/evacuationMigration` annotation on the
   `VirtualMachineInstanceMigration` object - and, for the no-migration case,
   to VMIs on draining nodes. User-initiated migrations are exempt (see
   Goals/Non Goals). With `allowWorkloadRestart` enabled for the workload and
   the failure detected, the migration is canceled and the restart initiated:

    - **Unschedulable target pod** - detected immediately today via the
      target pod's `Unschedulable` condition: restart right away, skipping
      the 5-minute `unschedulablePendingTimeoutSeconds` idle.
    - **Failures not directly detectable** (e.g. a deleted ConfigMap/Secret
      referenced by the VMI): the controller observes no signal for these
      beyond a target pod stuck pending; the restart fires when the existing
      15-minute catch-all pending timeout trips (today that timeout deletes
      the target pod and the migration fails); no new deadline is
      introduced.
    - **`progressTimeout` exhaustion or an abort** of a drain migration.
    - A restart *without* a live migration attempt is likewise performed for
      VMIs that are known to be non-migratable when the drain would otherwise
      block; the evacuation controller already classifies these in the same
      sync that picks migration candidates, so this is an additional outcome
      of an existing code path rather than a new loop.

2. **Completion-budget exhausted → escalate.** When the completion budget
   (`completionTimeoutPerGiB` / `completionTimeoutFactor`) fires, the
   existing escalation ladder applies, extended by one rung:

   | Condition (budget exhausted) | Action |
   |---|---|
   | `allowPostCopy` (and VMI is post-copy-able) | switch to post-copy (unchanged) |
   | `allowWorkloadDisruption` | pause to complete the switchover (unchanged) |
   | only `allowWorkloadRestart` | **cancel migration and restart the workload** |

   If `allowWorkloadDisruption` and `allowWorkloadRestart` are both enabled,
   the less disruptive pause is attempted first; if the paused migration
   still fails (`progressTimeout`, failed switchover), rule 1 catches the
   failure and the restart happens without further delay. This keeps a total
   ordering of interventions by disruptiveness:
   post-copy < pause < restart < failed drain.

   **Component choreography.** The ladder up to and including pause is
   enforced by the *virt-launcher* migration monitor, which runs inside the
   VMI pod and cannot restart anything; it dies together with the workload.
   The restart rung is therefore a two-step dance: virt-launcher cancels the
   migration stamping a dedicated abort reason, and the migration
   controller, observing the failed migration together with the flag and the
   drain scoping, performs the actual restart. The existing abort plumbing
   (`MigrationState.AbortRequested` and the migration conditions/abort
   events) carries the signal; the new part is the controller-side reaction.
   The reverse direction matters too: the virt-launcher monitor has no
   access to the KubeVirt CR or `MigrationPolicy`s, so the *resolved*
   `allowWorkloadRestart` allowance - gate, drain scoping, and policy
   resolution included - is carried into the VMI's `migrationState` resolved
   migration-configuration options at handoff, the same way the rest of the
   effective migration configuration reaches the monitor today.

3. Explicit per-VM `evictionStrategy` values always take precedence: a VM
   with `evictionStrategy: External` or `None` is never restarted by this
   mechanism, and a VM with `evictionStrategy: LiveMigrate` keeps blocking
   even with the cluster-wide flag on; the cluster-wide flag must not
   override an explicit per-VM zero-downtime choice. A restart of such a
   VM requires the allowance to come from a `MigrationPolicy` that
   explicitly selects it, resolved per workload (the same policy resolution
   that produces the effective migration configuration carried on the VMI).

### Restart mechanics

- **Executor.** The restart is a direct, graceful VMI deletion performed by
  the migration controller (failure and budget paths) or the evacuation
  controller (non-migratable path), honoring
  `terminationGracePeriodSeconds`. This is a *new responsibility*: today no
  KubeVirt controller terminates a running VMI because a migration failed;
  the migration controller aborts migrations via VMI status only. The delete
  action must be idempotent and requeue-safe: a VMI already terminating must
  not be deleted again or wedge the reconciliation queue.
- **PodDisruptionBudgets are intentionally bypassed.** PDBs constrain the
  eviction API, not direct controller deletes; spending the disruption
  budget the administrator granted is the point of the opt-in flag. This is
  stated explicitly so the bypass is not mistaken for an oversight.
- The migration keeps its ordinary `MigrationFailed` phase and original
  failure reason (e.g. the target-pod-removal reason), so the root cause
  stays visible for debugging, plus a dedicated `WorkloadRestart`
  `MigrationCondition` whose message records the trigger (`Failure` or
  `CompletionBudgetExhausted`). The condition - not the migration's failure
  reason - is the machine-readable record of why the workload was
  restarted, and stays distinguishable once the budget-exhaustion rung
  lands.
- For VMIs owned by a `VirtualMachine` (running), the standard VM controller
  reconciliation recreates them on any schedulable node; no new machinery
  is needed for placement; the drained node is freed as soon as the source
  pod terminates. VMIs whose storage is node-local cannot be placed anywhere
  else and stay down until the node returns; the emitted event must say so
  (see Non Goals).
- VMIs **not** owned by a `VirtualMachine` are terminated and not recreated;
  this matches existing eviction semantics for standalone VMIs and is
  documented accordingly.
- Events are emitted on both the migration (why it was abandoned) and the
  VMI (that it was restarted for drain progress and why), so the
  administrator can audit every disruption.
- A promotable metric/counter records restarts grouped by trigger, so the
  cost of an upgrade in VM restarts is visible afterwards.

## API Examples

Opt in cluster-wide for the upgrade window (revert afterwards):

```yaml
apiVersion: kubevirt.io/v1
kind: KubeVirt
metadata:
  name: kubevirt
  namespace: kubevirt
spec:
  configuration:
    migrations:
      allowWorkloadDisruption: false
      allowWorkloadRestart: true
```

Or grant it per workload group:

```yaml
apiVersion: migrations.kubevirt.io/v1alpha1
kind: MigrationPolicy
metadata:
  name: batch-workloads-restartable
spec:
  allowWorkloadRestart: true
  selectors: {}
  namespaceSelector:
    matchLabels:
      kubernetes.io/metadata.name: batch-workloads
```

## Alternatives

- **Extend `allowWorkloadDisruption` to cover failures** - rejected: pausing
  the workload cannot fix an unschedulable target or a missing object; the
  two knobs act on disjoint failure domains (memory-convergence stalls vs.
  structural migration failures), and conflating them would also silently
  change the meaning of an existing, released field.

- **Waiting out a timeout for an already-detected failure** - rejected: an
  unschedulable target pod is reported deterministically via the pod's
  `Unschedulable` condition, so idling the 5-minute
  `unschedulablePendingTimeoutSeconds` before restarting buys nothing and
  directly contradicts the user story of fast upgrades. This rejection does
  *not* extend to failure classes with no observable signal (missing
  referenced objects): those keep the existing catch-all deadline, since the
  outcome is genuinely unknown until the clock runs out.

- **Immediate detection of missing referenced objects** (watch target-pod
  events or container statuses for `FailedMount` /
  `CreateContainerConfigError`) - deferred: such signals are kubelet-reported,
  potentially late, and dependent on node health; consuming them naively
  risks restarting workloads because a node was briefly unresponsive. If a
  later release wants to cut the 15-minute catch-all wait, this is the
  mechanism, behind the existing feature gate.

- **Acting on user-initiated migrations** - rejected: scoping restarts to
  *all* failed migrations would restart VMs whose node is not being drained
  at all, taking workloads down that are running happily. The
  `kubevirt.io/evacuationMigration` annotation already distinguishes
  drain-initiated migrations, so the scope is enforceable at no cost.

- **Per-VM `evictionStrategy: Restart`** (always restart on drain, never
  attempt migration) - deferred: static per-VM settings lose zero-downtime
  migration for the 99% of drains where migration works; the value of this
  VEP is precisely that restart is a *fallback*. This can be layered on top
  later without conflicting with the cluster-wide flag.

- **External controller / admin tooling** (watch migrations, restart VMs on
  failure/slowdown) - rejected: requires re-implementing the migration
  monitor's internal decision chain (stall detection, abort reasons, budget
  computation) outside the controller, with race conditions against the
  controller's own abort paths. See "Does it belong to core KubeVirt?".

- **Per-VM field instead of migration configuration** - deferred to a later
  VEP: `MigrationPolicy` selectors already deliver per-workload granularity
  without growing the VMI spec.

## Does it belong to core KubeVirt?

Yes. The decision points live exclusively inside the migration controller
(failure detection, stall/budget logic) and the drain/eviction path, both
core kubevirt/kubevirt components. An external controller or plugin (VEP-190)
cannot access the in-flight migration state (`migrationState`, monitor
decisions) with sufficient fidelity, and would race the controller's own
cancellation and abort handling. The restart itself is the standard
graceful-shutdown path that core already owns.

## Scalability

- API impact is one optional boolean in two existing objects; no new
  controllers, informers, or hot loops.
- The failure/slow decision chain is per-migration and reuses existing
  monitor computations; no additional O(workloads) passes.
- **Restart storms:** during a full-cluster rolling upgrade, the fallback
  may restart many VMs at once (skip-the-line restarts are not bounded by
  `parallelMigrationsPerCluster`, since they are not migrations). For alpha
  this is by design: the administrator explicitly asked for speed over VM
  uptime; beta graduation must add a restart concurrency bound (e.g. a
  `workloadRestartsPerNode`-style configuration) and/or rely on the
  disrupted-node drain serializing pods per node.
- Restarted VMIs simply reuse the existing scheduler; no new scheduling
  pressure beyond what a crash-restart creates today.

## Update/Rollback Compatibility

- Purely additive optional field; unset means `false` and behavior is
  byte-for-byte unchanged. No back-compat defaulting trick is needed
  (unlike `allowWorkloadDisruption`, which follows `allowPostCopy`).
- Guarded by the `WorkloadRestart` alpha feature gate.
- Downgrade-safe: an older KubeVirt ignores the field; migrations simply
  regain today's time-out-then-fail behavior.
- Rolling-upgrade skew: the budget-exhaustion rung lives in the
  virt-launcher migration monitor on the *source* pod. During the kubevirt
  upgrade window itself, a source pod predating this feature lacks the
  rung, so restarts only occur via the controller-side failure paths; the
  full ladder applies to source pods launched after the upgrade.
- Rollout: an admin flips the field on for the upgrade window and off
  afterwards; `false` (re-)enforcement is immediate for future migrations.

## Functional Testing Approach

- **Unit tests** of the monitor/decision chain, covering the full
  cross-product: {failure, budget-exhausted} × {drain-initiated,
  user-initiated} × {post-copy, disruption, restart, none, combinations} ×
  {evictionStrategy: unset, LiveMigrate, LiveMigrateIfPossible, None,
  External}, asserting ordering (post-copy < pause < restart), that only
  `kubevirt.io/evacuationMigration`-annotated migrations trigger restarts,
  that an unschedulable target never waits for the unschedulable timeout
  when the flag is set, and that undetectable failures do wait out the
  catch-all (no new deadline).
- **E2E tests:**
    - Slow-migration VM (dirtying memory faster than it can converge) with
      only `allowWorkloadRestart` enabled → migrated-then-restarted within
      budget + shutdown time; correct events/conditions.
    - Unschedulable target (taint all candidate nodes) → restart triggered
      immediately, demonstrably *before* `unschedulablePendingTimeoutSeconds`.
    - Deleted ConfigMap referenced by the VMI → restart when the catch-all
      pending timeout trips (not later, not sooner), events record the
      trigger.
    - **Drain scoping:** a user-initiated migration that fails (unschedulable
      target) with the flag on → migration fails as today, VMI keeps running,
      never restarted.
    - `allowWorkloadDisruption` + `allowWorkloadRestart` both on → pause
      attempted first; forced failed switchover collapses into the immediate
      restart path.
    - Flag off/default → all above scenarios behave exactly like today
      (timeouts, failed migration, blocked drain).
    - Standalone VMI (no `VirtualMachine` owner) → terminated, not recreated,
      events explain why.
    - `evictionStrategy: External`/`None` VMIs are never restarted by the
      flag; an explicit per-VM `evictionStrategy: LiveMigrate` VMI keeps
      blocking with only the cluster-wide flag set, and is restarted only
      when a matching `MigrationPolicy` grants the allowance.
    - Non-migratable VMI (host device) with flag on → drain proceeds via
      restart; default off → drain still blocked.
    - Non-migratable VMI due to node-local storage → node freed, workload
      stays down, event explains that re-placement is impossible (the
      documented caveat, asserted observable).
- **Test levels:** unit-level coverage of the decision chain before moving
  to e2e; per-release lanes for the e2e matrix above.

## Implementation History

- 2026-12-10: Initial proposal.
- 2026-12-11: Scoped restarts to drain-initiated migrations
  (`kubevirt.io/evacuationMigration`); split failure handling into
  detected (immediate) vs. undetectable (existing catch-all deadline)
  classes; specified the restart executor, its two-component
  choreography, and the intentional PDB bypass; documented the
  node-local-storage caveat.
- 2026-12-11: Review revisions after cross-checking against the
  controller-side POC: the migration keeps its original failure reason and
  the `WorkloadRestart` condition records the trigger; documented the
  resolved-allowance propagation into `migrationState` and the
  rolling-upgrade skew of the launcher-side budget rung; added the
  node-local-storage event requirement to alpha graduation. Confirmed that
  an explicit per-VM `evictionStrategy: LiveMigrate` keeps precedence over
  the cluster-wide flag; restarting such a VM requires a policy-granted
  allowance.

## Graduation Requirements

### Alpha

- [ ] `WorkloadRestart` feature gate guards all code changes.
- [ ] Drain scoping enforced and tested: user-initiated migrations are never
  restarted; only `kubevirt.io/evacuationMigration`-annotated migrations
  and evacuated VMIs are acted on.
- [ ] Failure-triggered restart: immediate for an unschedulable target;
  at the existing catch-all pending timeout for missing referenced
  objects.
- [ ] Budget-exhaustion-triggered restart in the escalation ladder.
- [ ] Cluster-wide (KubeVirt CR) and `MigrationPolicy` configuration.
- [ ] Conditions, events, and a restart counter by trigger.
- [ ] Node-local-storage restarts emit an event stating that re-placement
      is impossible (the workload stays down; only the node is freed).
- [ ] Unit and e2e coverage of the decision matrix above.
- [ ] User-guide documentation of the failure-vs-slow semantics and the
  precedence rules.

### Beta

- [ ] Sufficient time for feedback; at least one release in alpha.
- [ ] Restart concurrency bounding for mass-drain scenarios.
- [ ] Revisit direct detection of presently-undetectable failure classes
  (pod events / container statuses) to cut the 15-minute catch-all wait.
- [ ] Observability: dashboards/alerts on restart counters.
- [ ] Confirm interplay with decentralized-migration (VEP-24) source/target
  split of the monitor decisions.

#### On-By-Default Readiness

The feature stays **off** by default even when the gate goes beta-on: the
field itself is an explicit opt-in, and restarting user workloads must never
happen without an administrator's deliberate choice. Beta therefore means
gate-default-on with *field*-default-off; the restart behavior stays opt-in.
Beta readiness means: the opt-in surface (CR + policy) is stable and
documented, the decision chain is fully covered by tests, and observability
makes the cost in restarts auditable after every upgrade.

### GA

- [ ] Multiple releases in beta with no correctness escapes.
- [ ] Mass-drain (full-cluster upgrade) performance validated at scale.
- [ ] Documented guidance on combining with `allowWorkloadDisruption` /
  post-copy.
