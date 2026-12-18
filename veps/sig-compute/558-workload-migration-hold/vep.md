# VEP #558: Workload-requested live migration hold

## VEP Status Metadata

### Target releases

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

Some workloads can migrate most of the time, but not at certain moments. For example, a game that uses a native GPU path cannot survive a migration while it runs. This VEP adds a way for the VMI's own workload or an authorized controller to put a time-limited **migration hold** on a VMI. While the hold is active, virt-controller does not start migrations, whether a user requested them or a node drain did. Instead it reports why, and every hold expires.

## Motivation

Today the only options are these:
- `evictionStrategy: None`, which is permanent;
- `LiveMigratable=False`, which is decided by KubeVirt, not by the workload;
- an admission policy outside KubeVirt, which is what we run today.

The admission-policy pattern works, but it has three problems:
- it rejects the migration object without telling the drain logic;
- it has no expiry;
- every user reinvents it.

## Goals

- A VMI-level hold with an owner, a reason and an expiry.
- virt-controller respects the hold for `VirtualMachineInstanceMigration` objects and for evictions. A held eviction is retried after the hold ends, or after its expiry.
- A cluster-wide maximum hold duration, set by the admin, so that node drains always make progress.
- A VMI condition `MigrationHeld` with the reason and the expiry.
- Holds can come from:
  - a subresource API (`virtctl migration-hold set|clear`);
  - optionally, from inside the guest through the guest agent (to be decided before beta).

## Non Goals

- Blocking migrations forever (that is `evictionStrategy: None`).
- Deciding *when* a workload needs a hold. That belongs to the workload.
- Changing migration policies or the downtime logic.

## Definition of Users

- **VM owner:** the workload, or its controller, that knows when migration is unsafe.
- **Cluster admin:** sets the maximum hold duration and drains nodes.

## User Stories

- As a VM owner, I set a hold while a session uses a non-migratable GPU mode, and I clear it when the session ends.
- As a cluster admin, I drain a node and see which VMIs are held, by whom, and until when. The drain finishes at the latest after the maximum hold duration.

## Repos

`kubevirt/kubevirt` and `kubevirt/user-guide`.

## Design

- **Subresource:** `PUT /apis/subresources.kubevirt.io/v1/namespaces/{ns}/virtualmachineinstances/{name}/migration-hold`, with the body `{reason, durationSeconds}`. `DELETE` clears the hold. RBAC gives the verb separately from `migrate`.
- **Status:** `status.migrationHold: {reason, setBy, expiresAt}` plus the condition `MigrationHeld=True`.
- **virt-controller:**
  - New migration objects for a held VMI stay `Pending`, with an event, until the hold clears or expires. They are not rejected.
  - Evictions follow the same rule.
  - The `KubeVirt` CR gets `spec.configuration.migrations.maxHoldDuration`, with a default to be agreed with the SIG, for example 30 minutes.
- **In-progress migrations:** a hold set during a migration does not cancel it.
- **Guest-initiated holds (optional, later phase):** a guest agent command, mapped by virt-handler onto the same status. It is gated separately.

## API Examples

```shell
virtctl migration-hold set desktop-3d --reason "native D3D11 session" --duration 2h
virtctl migration-hold clear desktop-3d
```

```yaml
status:
  migrationHold:
    reason: native D3D11 session
    setBy: system:serviceaccount:desktop:session-controller
    expiresAt: "2026-12-01T20:00:00Z"
  conditions:
  - type: MigrationHeld
    status: "True"
```

## Alternatives

1. **`ValidatingAdmissionPolicy` + parameter ConfigMap.** This is the path we run today. It works with no KubeVirt change, but it has no expiry and gives the drain no feedback.
2. **An annotation only.** Simpler, but it has no authorization separate from `update` on the VMI.
3. **`evictionStrategy` per moment.** Changing the VM spec during a session is heavy, and it does not cover user-requested migrations.

## Does it belong to core KubeVirt?

Yes. Only virt-controller can make migrations and evictions wait consistently, and report it.

## Scalability

It adds one status field and one condition per VMI, with no new watches. The extra work is the controller's requeue of held migrations.

## Update/Rollback Compatibility

The feature is optional and gated. On rollback, held migrations proceed as before, so the hold is lost and nothing is blocked.

## Functional Testing Approach

- Set a hold, create a migration: it stays `Pending`. Clear the hold: the migration starts.
- Drain with a hold: the eviction waits until the hold ends or `maxHoldDuration` passes.
- RBAC: a user who has `migrate` but not `migration-hold` cannot set a hold.

## Implementation History

- 2026-12-02: VEP proposed.

## Graduation Requirements

### Alpha

- [ ] Feature gate guards all code changes
- [ ] Subresource, status and condition, controller logic, `maxHoldDuration`
- [ ] Unit and functional tests

### Beta

- [ ] `virtctl` support and documentation
- [ ] Feedback from adopters
- [ ] Guest-agent holds decided: either in, or dropped

#### On-By-Default Readiness

There is no behaviour change for VMIs without a hold.

### GA

- [ ] Stable for two releases
