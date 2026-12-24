---
title: Align network state lifetime with the virt-launcher pod
vep-number: 540
creation-date: "2026-11-25"
status: implementable

authors:
  - "@orelmisan"

owning-sig: sig-network
participating-sigs:
  - sig-compute

reviewers:
  - "@EdDev"
  - "@yossisegev"
approvers:
  - "@EdDev"

feature-gate: ""          # not feature-gated; opt-out justification in Graduation Requirements
stage: ga
latest-milestone: "v1.11"
milestone:
  ga: "v1.11"

replaces: []
superseded-by: []
---

# VEP #540: Align network state lifetime with the virt-launcher pod

## Overview

During network setup, virt-handler maintains two kinds of network state:

- **virt-handler's own state** (per VMI): how far setup has progressed, and the pod interface's
  discovered IPs, which it reports in `vmi.status.interfaces[].ip`/`.ips`. Held in memory and backed
  by a durable on-disk copy read only to recover after a virt-handler restart.
- **A handoff to virt-launcher** (bridge binding with IPAM): the DHCP parameters the in-pod DHCP
  server hands the guest. virt-handler discovers these and writes them into the launcher pod for
  virt-launcher to read.

Treating the on-disk copies as the store of record is the root of a cluster of reliability problems.
The state is keyed per VMI but describes one specific launcher pod's network, so it outlives that pod
and a replacement pod for the same VMI reuses it stale; a crash around a write can also leave it torn
or lost. Either way a VM whose network is healthy ends up disrupted (see Motivation).

This VEP removes that reliance: virt-handler stops keeping its own state in a disk backup, and stops
writing the DHCP handoff into the launcher pod. Its own state then lives only as long as the pod it
describes, and the DHCP parameters reach virt-launcher without a cross-boundary write. It is an
internal reliability change with no user-facing API.

## Motivation

Both caches fail in related ways, all rooted in where and how the state is stored.

### Config-state: wrong lifetime (too long)

The config-state is keyed by VMI UID and reclaimed only when the VMI is torn down, so it outlives the
launcher pod whose network it actually describes. A stale `Finished` left by a prior pod makes a
replacement pod for the same VMI skip setup entirely — most clearly on the migration target, where a
failed target attempt leaves stale target-side state that a later attempt reuses, so setup never
re-runs on the real target pod (kubevirt/kubevirt#18103, kubevirt/kubevirt#18087). Reclamation also
depends on teardown actually running, which is not guaranteed: we have seen virt-handler core logic
skip teardown and then call setup for a new pod, leaving the stale state to be reused.

### Config-state: a torn write can kill a healthy VMI

Setup marks a network `Started` before configuring the namespace and `Finished` after. If virt-handler
crashes between the two, the next reconcile reads the persisted `Started`, treats it as unrecoverable,
and fails the VMI — tearing down a pod whose network was actually healthy. Persisting the marker makes
the inconsistent state survive the very restart that could have recovered from it.

### Pod-interface IPs: a durable copy only to survive a restart

The discovered pod IPs are reported into `vmi.status.interfaces`. The on-disk copy exists for one
reason: after a virt-handler restart the in-memory cache is empty, and without it the status loop would
blank the reported IPs. It is a durable copy of state that already exists elsewhere, carrying the same
lifetime risk as the config-state.

### DHCP config: an out-of-band write into the pod

The DHCP parameters must cross from virt-handler (which discovers them) to virt-launcher (which serves
them). Today virt-handler does this by reaching into the launcher pod over procfs and writing a file
into a filesystem another component owns — the one place it writes into the pod at all — rather than an
explicit handoff.

## Goals

1. A VMI's networking never breaks due to stale network state left by a previous pod.
2. A virt-handler restart or crash never, by itself, fails a healthy VMI or drops its reported IPs.
3. virt-handler ultimately writes nothing into the launcher pod's filesystem (a transitional DHCP-file
   write persists through the compatibility window — see Update/Rollback Compatibility).
4. The change stays internal: no VMI API change, and no user-visible behavior beyond the removal of
   these failures.

## Non Goals

1. Change *what* state is tracked — the `Pending`/`Started`/`Finished` model, the pod IP fields, the
   DHCP configuration contents, or the `vmi.Status.Interfaces` reporting contract. This VEP changes
   where and how that state is stored, not its meaning; the existing behavior and contract are
   preserved.
2. Make the netlink-level setup operations themselves idempotent/retriable (tracked separately, e.g.
   kubevirt/kubevirt#18906). This VEP constrains where state lives and who writes it, not how the
   setup steps run; the one case that would benefit (a mid-apply crash) is handled in Design without
   requiring it.
3. Change the in-pod DHCP server's lifecycle. It stays pod-lifetime as today — this VEP changes only
   how its configuration reaches virt-launcher, not when the server starts or stops.

## Definition of Users

This is an internal reliability improvement with no new user-facing API. Two roles are affected:

- **VM owner** — whose VM connectivity and status-reported IPs depend on this network state.
- **Cluster administrator** — who operates KubeVirt, including upgrades and node drains.

## User Stories

- As a VM owner, live-migrating my VM never leaves it without working networking.
- As a VM owner, my running VM keeps its connectivity and the IPs reported in its status for as long
  as it is running.
- As a cluster administrator, I can upgrade KubeVirt or drain a node without running VMs losing or
  corrupting their network state, so they keep connectivity and reported IPs across the rollout.

## Repos

kubevirt/kubevirt.

## Design

### Principle

virt-handler stays the **producer and decider** — it runs privileged setup in the pod network
namespace, discovers the IPs and DHCP parameters, and decides setup progress — but stops being the
**durable store**. Each piece of state is served from the source whose lifetime already matches it:

- What virt-handler needs for itself is kept **in memory**, scoped to the launcher pod, and rebuilt
  after a restart from the live pod (its network namespace).
- What must reach virt-launcher is **handed to it over the existing sync channel** and owned by
  virt-launcher.

virt-handler no longer writes into the launcher pod at all.

### virt-handler's own state (config-state and pod IPs): in-memory, recovered from the namespace

Today both the config-state and the discovered pod IPs are held in memory keyed by VMI UID and backed
by a node-local file. Keep them in memory but drop the file; after a restart, rebuild from the pod's
live network namespace, which virt-handler already reads during setup.

- **Scope the in-memory entry to the pod.** Keyed by VMI UID and held until the VMI is torn down, the
  current entry lets a replacement pod for the same VMI (e.g. a migration target) inherit a stale
  `Finished` — the same lifetime bug, in memory. Bind it instead to the launcher's network namespace —
  its inode, read from `/proc/<launcher-pid>/ns/net` (not the PID, which the kernel reuses, nor the pod
  object, which virt-handler does not observe). Correctness never depends on teardown being called —
  core logic may skip teardown and call setup directly for a new pod — so every setup validates the
  entry against the current launcher's netns inode and discards it if it belonged to a prior pod,
  ensuring a new pod always starts from a full setup.
- **Config-state from the namespace.** On a cold cache, state is inferred from the kubevirt-created
  interfaces, identified by the setup naming scheme (there is no kernel-level ownership marker today):
  a namespace with none of them ⇒ `Pending`; one carrying the **complete** configured topology ⇒
  `Finished`. "Complete" is binding-specific — for masquerade it must include the NAT (nftables) rules,
  which setup applies separately from the interface configuration, not just the bridge and tap.
- **`Started` becomes an in-memory hint**, not a persisted verdict, so the Motivation's torn-write
  failure — a lost `Finished` leaving a persisted `Started` that fails a healthy VMI — cannot occur.
- **Pod IPs.** Reporting into `vmi.status.interfaces` is unchanged; only the post-restart
  repopulation changes. The IP is read from the namespace — binding-specific (bridge setup moves it
  onto a dummy interface, so recovery reads the dummy; masquerade leaves it on the pod interface) —
  never blanked, and never trusted back from the reported status (guest-agent data can override it).
- **Binding coverage.** virt-handler writes this state for the bindings it configures directly —
  bridge, masquerade, passt, and managed-tap binding plugins; SR-IOV is excluded from this setup path.
  Detection and pod-IP recovery are defined per binding: bridge and managed-tap use the
  bridge/tap/dummy topology with the pod IP on the dummy; masquerade adds the NAT rules and keeps the
  pod IP on the pod interface; passt and any future binding on this path need their own "complete"
  signal and pod-IP location. Enumerating and specifying these per-binding rules is part of the
  implementation and is confirmed with sig-network.

The hard case is a **partially configured** namespace (a crash mid-apply). virt-handler works only
from the VMI and the live namespace, and resuming a half-done setup is out of scope — making the
setup steps idempotent/retriable is tracked separately (see Non Goals). For bridge binding with IPAM
it is not just out of scope but impossible: once setup has moved the pod IP off the veth onto the
dummy, a half-configured namespace no longer carries the original IP to recover. So rather than
resume, on observing a namespace it cannot confirm complete, it **fails the VMI**;
the owner (runStrategy for a VM, or migration retry for a target) then brings up a fresh launcher whose
pristine namespace sets up cleanly. No durable marker is needed anywhere — state stays in memory and on
the namespace — and a broken pod is replaced, not repaired, in line with the VEP's principle. This does
not regress Goal 2: a *complete* namespace is recognized as `Finished` and never failed; only a
genuinely incomplete one is, which rests on the completeness check being precise (see Risks). The one
disruptive trigger is a crash during NIC hot-plug into a running VM (rare, and no worse than today's
fail-on-torn-`Started`); initial bring-up and migration targets fail cheaply (no running guest, or
source unaffected).

### DHCP handoff (bridge binding): pass it on the sync channel

Only **bridge** binding persists a DHCP file today (keyed by launcher PID, written into the pod);
masquerade builds its DHCP config inside virt-launcher from the VMI spec and needs no handoff. Keep
the config pod-local, but replace the write-into-the-pod with passing it on the existing sync request,
which already carries per-interface maps virt-handler computes (interface domain attachment, and the
migration hint) — so this adds a field, not a new RPC:

- **Producer.** Setup already discovers the DHCP config; it returns it instead of only writing a file,
  and virt-handler attaches it per-interface to the sync request.
- **Consumer.** virt-launcher takes it from the request and starts its DHCP server, keeping it in
  memory or in its own filesystem.
- **Restart safety.** If virt-handler crashes before the launcher consumes it, the config is
  re-derivable from the configured namespace (the same data the pod-IP recovery reads) and "ensure
  DHCP server started" is idempotent. The config is attached to the sync request independently of
  whether config-state inference skips setup, so a handler that infers `Finished` still re-sends it;
  a duplicate send is a no-op.

### Teardown and unplug

- **Full teardown.** virt-handler drops its in-memory entry; no node-local files of ours remain (any
  legacy directory is cleaned during the transition), and the pod-local DHCP config is reclaimed with
  the pod.
- **Hot-unplug.** virt-handler drops the in-memory entry for the unplugged network; the in-pod DHCP
  server's lifecycle is unchanged (pod-lifetime — see Non Goals).
- **Crash safety.** Teardown and unplug reconcile from reality like setup — after a crash the in-memory
  marker is simply gone and virt-handler re-derives from the namespace and spec — so no durable
  "in-progress" marker, and no torn-write race, is needed.
- **Orphaned entries.** Because reclamation never relies on teardown running (core logic may skip it),
  entries are also swept against the VMIs virt-handler manages and their launcher processes, so stale
  entries cannot accumulate when teardown is missed. The same sweep removes the legacy node-local
  directories during the upgrade transition; in the end state no durable on-disk state exists.

### Risks and Mitigations

- **Completeness-check precision.** A partially configured namespace fails the VMI so a fresh pod can
  set up cleanly; if the check misreads a *complete* namespace as partial, it fails a healthy VMI — the
  very bug this VEP removes. The per-binding "complete" signal (bridge/managed-tap topology; masquerade
  including the NAT rules) must be precise enough that a fully-configured namespace is never classified
  as partial.
- **Wrong-value recovery.** Re-deriving the pod IP is binding-specific; reading the wrong interface
  would report a wrong IP. virt-handler knows the binding (dummy vs. pod interface) — this is why
  status-reseed recovery is rejected (see Alternatives).
- **Compatibility-window cliff.** After the bounded window, a bridge-bound launcher more than 3
  versions behind can no longer receive its DHCP config; documented as unsupported (Graduation
  Phase 3), matching KubeVirt's launcher version-skew expectation.
- **Security.** No new external surface or privileged operation, and one *fewer* cross-boundary write
  — the DHCP config moves onto the authenticated sync channel instead of a file written into the pod.

## API Examples

There is no user-facing (VMI) API change. The only interface that changes is the internal
virt-handler→virt-launcher gRPC sync request, which gains the bridge-binding DHCP configuration.

`VirtualMachineOptions` on the sync request already carries per-interface maps that virt-handler
computes (`interfaceDomainAttachment`, `interfaceMigration`); the handoff adds one more, keyed by
interface name (field numbers illustrative):

```proto
message VirtualMachineOptions {
  // ... existing fields ...
  map<string, string> interfaceDomainAttachment = 8;
  map<string, InterfaceBindingMigration> interfaceMigration = 9;
  // new: per-interface DHCP config for bridge binding, consumed by the launcher's in-pod phase
  map<string, DHCPConfig> interfaceDhcpConfig = 12;
}

message DHCPConfig {
  string name = 1;
  string ip = 2;                 // IPv4 CIDR, e.g. "10.0.2.2/24"
  string ipv6 = 3;               // IPv6 CIDR
  string mac = 4;
  string advertisingIpAddr = 5;  // in-pod DHCP server address (IPv4)
  string advertisingIpv6Addr = 6;
  uint32 mtu = 7;
  string gateway = 8;
  bool ipamDisabled = 9;
  string subdomain = 10;
  repeated Route routes = 11;
}

message Route { string destination = 1; string gateway = 2; }
```

Example `SyncVirtualMachine` request for a bridge-bound interface `net1`:

```yaml
options:
  interfaceDhcpConfig:
    net1:
      name: "eth0"
      ip: "10.0.2.2/24"
      mac: "02:00:00:aa:bb:cc"
      advertisingIpAddr: "169.254.75.1"  # link-local DHCP server address (bridge binding)
      mtu: 1500
      gateway: "10.0.2.1"
      routes:
        - destination: "0.0.0.0/0"
          gateway: "10.0.2.1"
```

virt-launcher reads `interfaceDhcpConfig` from the request and starts its in-pod DHCP server from it,
instead of reading the per-interface `vif-cache` file. During the compatibility window virt-handler
also writes that file for older launchers (see Update/Rollback Compatibility). Caches internal to
virt-handler (config-state, pod IPs) cross no component boundary and so appear in no request.

## Alternatives

- **Move virt-handler's own state into the launcher pod, written over procfs** (the #19023 shape).
  Fixes lifetime, but adds virt-handler writes into the launcher's filesystem and still needs a
  `Started` reconcile. Rejected in favor of in-memory state rebuilt from the namespace, which does not
  write into the pod at all.
- **Key the node-local cache by VMI UID *and* pod UID** (kubevirt/kubevirt#18051). This VEP achieves the
  same per-pod scope — but in memory, keyed by the launcher's network namespace (its inode;
  virt-handler does not observe pods) rather than the pod UID. Keeping it as an on-disk file leaves a durable store on the
  node and retains the torn-write/crash race the VEP removes.
- **Resume a half-done setup via a launcher-owned pod-local marker** instead of failing the VMI. Avoids
  the fail/restart in the rare partial-config case, but adds a new durable, launcher-owned state item
  and a launcher-side mechanism to write it — more machinery than the problem warrants, since replacing
  the pod already resolves it. Rejected.
- **Recover pod IPs by reseeding from `vmi.status.interfaces`** instead of re-deriving from the live
  namespace. *Pros:* binding-agnostic (one recovery path), reuses a store virt-handler already writes.
  *Cons:* the reported status IP is not a faithful source of the *pod* IP — guest-agent data can merge
  into or override it — so recovery could restore the wrong value, and it makes the report its own
  recovery input, perpetuating any earlier error. Rejected for namespace recovery, which yields the
  true pod IP and shares the own-state reconcile pass; the cost is that recovery is binding-aware
  (dummy vs. pod interface), which virt-handler already is.
- **Persist to a new owned CR.** Durable and non-node-local, but adds an API object and per-interface
  write amplification for what the VMI status and the live pod already express. Rejected as heavier
  than reusing existing authoritative sources.
- **Keep virt-handler writing the DHCP file into the pod (no gRPC handoff).** Avoids the handoff work
  but keeps virt-handler writing into the launcher's filesystem — the pattern this VEP sets out to
  leave behind. Kept only as the interim fallback if the gRPC path cannot land in one step.

## Does it belong to core KubeVirt?

Yes. This state is internal to KubeVirt's network setup, written and consumed by virt-handler and
virt-launcher with no external surface — it sits inside core network setup, not at the binding-plugin
boundary, and is core to how KubeVirt configures and reports VM networking.

## Scalability

Net-neutral-to-positive in steady state, with one new burst path to call out.

- **Steady state.** De-persisting virt-handler's own state (config-state and pod IPs) removes
  per-interface node-local file writes during setup and the per-VMI cleanup of node-local directories
  at teardown — a reduction in node-local I/O, not an addition. No new API objects, and no new
  list/watch against any resource.
- **DHCP handoff.** Rides the existing virt-handler→virt-launcher sync request as an
  additional per-interface payload (bridge binding only). One field on a call that already
  happens per interface; no new RPC and no new call frequency. During the compatibility
  window virt-handler both sends the field and writes the procfs file, so that transition
  period keeps today's write cost plus the (small) payload.
- **Burst: cold-cache recovery on virt-handler restart/upgrade.** The one new scale-relevant
  behavior. On restart (including the rolling upgrade that ships this change) the in-memory
  caches are empty, so virt-handler re-derives config-state and pod IPs by reading the live
  network namespace of **every VMI pod on the node at once** — a burst of namespace reads right
  after restart where before it read local files. The reads are the same observed-state pass
  setup already performs, bounded by the node's own pods (no cross-node fan-out, no apiserver
  load), and happen only on a cold cache, not per reconcile. Testing should still include a
  node-drain/upgrade high-density check to confirm recovery stays within acceptable startup time
  and does not delay reconciles for healthy VMIs.

## Update/Rollback Compatibility

The change spans virt-handler and virt-launcher, which upgrade independently, so version skew in
**both** directions must hold. The rule: a **reader tolerates both the new and the old source**, and a
**writer keeps emitting the old source** until everything depending on it has aged out. For the DHCP
handoff this means two shims on two schedules:

- **New handler, old launcher** (the common rollout case — node handler updated, existing launcher
  pods not yet recycled). The old launcher ignores the new sync-request field and still reads the DHCP
  file, so virt-handler **keeps writing the file over procfs until the pod recycles**. Gated by the
  **launcher** version window — the long-lived direction, since a launcher persists until its VMI
  migrates or restarts.
- **New launcher, old handler** (control plane upgraded before a given node's handler, so a brand-new
  launcher lands on a node whose handler only writes the file). The launcher must **never assume the
  gRPC field is present**: it uses the field when present and otherwise reads the file. This fallback
  stays for the whole **handler**-skew window — removable on its own, shorter schedule, not in the same
  step that introduces the handoff. Transient (the handler DaemonSet rolls quickly) but must be correct.

A single virt-handler serves pods of mixed launcher versions, so during the transition it does both —
sends the field *and* writes the file; new launchers prefer the field.

- **In-flight VMIs across a handler upgrade (de-persisting virt-handler's own state).** The upgraded
  handler restarts with a cold cache and rebuilds config-state and pod IPs from the live namespace
  (already-configured ⇒ `Finished`, so setup is not re-run). This relies on the new handler recognizing
  the topology older versions produced — the interface naming scheme and layout must stay stable across
  the skew window, or detection would misread an older pod's namespace and re-run setup. The legacy
  node-local file is read only as a secondary fallback; once rebuilt in memory the handler deletes that
  VMI's directory, and directories for absent VMIs are removed by the orphan sweep (see Design). No VMI
  is disrupted and no reported IP is blanked.
- **Migration across skewed nodes.** Network state is per-node/per-pod and rebuilt by the target node's
  handler against the target pod, so a VM migrating between a new and an old node is set up fresh on the
  target — no shared cache needed.
- **Bounded compatibility window.** "Until the pod recycles" is unbounded on its own, so the
  handler-side DHCP-file shim is capped at **3 launcher versions** behind virt-handler, matching
  KubeVirt's supported launcher skew. After the cutoff virt-handler stops writing the file, so a
  bridge-bound launcher more than 3 versions behind — not migrated or restarted within the window — can
  no longer receive its DHCP config and is **no longer supported** (e.g. a NIC hotplug on it would
  fail). virt-handler's own state carries no launcher dependency, so its node-local shim can be dropped
  independently.
- **Rollback.** Out of scope — KubeVirt does not support downgrading, so new-to-old handler rollback is
  not a supported flow. (New-to-old *skew* during a rolling upgrade is covered above and is distinct
  from rollback.)

## Functional Testing Approach

The change is behavior-preserving — it moves where state lives, not what the VM experiences — so the
new logic is covered by unit tests, and the existing e2e suites are the regression guard.

- **Unit tests** carry the bulk, because the new code is decision/recovery logic exercisable with a
  fake namespace: namespace-based state inference (including masquerade NAT in "complete"), pod-scoped
  invalidation (a changed pod forces full setup; a skipped teardown does not leak stale state), IP
  recovery from the namespace rather than reported status, and the DHCP producer/consumer with the
  file-read fallback for version skew.
- **Existing e2e** already assert the user-facing outcomes this VEP must preserve — connectivity after
  live migration, IPs reported in `vmi.status.interfaces`, and a bridge-bound VM obtaining its DHCP
  lease — so they are the regression signal. New e2e is added only for a user-facing scenario they
  don't already cover; the internal race/crash cases (torn write, partial configuration, skipped
  teardown) can't be reproduced reliably on a live cluster and stay in unit tests.

All relied-upon tests must show a sustained non-flaky signal.

## Implementation History

<!--
dd-mm-yyyy: description. PR: <LINK>
-->

- Prior art: kubevirt/kubevirt#18051 (VMI-UID + pod-UID keying, closed), kubevirt/kubevirt#19023
  (move cache into launcher pod over procfs, prototype).
- Related bugs: kubevirt/kubevirt#18103, kubevirt/kubevirt#18087 (migration-target loop reusing stale
  node-local state), kubevirt/kubevirt#18906 (setup idempotency).

## Graduation Requirements

This VEP is **not feature-gated** (hence `feature-gate: ""`): it changes internal implementation
details of network setup, adds no user-facing API, and has no toggle, so the new behavior is active in
every release that includes it. The items below are delivery milestones, not gate stages — the only
multi-release element is the bounded compatibility window. The initial change targets **v1.11**; the
compatibility shims are removed by **v1.14** (initial + 3 launcher versions, see Phase 3).

### Phase 1 — DHCP handoff over gRPC

Sequenced first as the smaller, self-contained change: it adds one field on an existing boundary and
does not touch virt-handler's own state model.

- [ ] DHCP config delivered to virt-launcher in the gRPC sync request and used by the in-pod phase;
      new launchers prefer it. The procfs DHCP write is retained only as the transition fallback for
      pre-upgrade launchers.
- [ ] Unit tests for the DHCP producer/consumer and the file-read skew fallback; existing bridge-DHCP
      e2e green.

### Phase 2 — in-memory caches and reconcile-from-reality

- [ ] Config-state served in-memory with cold-cache state derived from the observed pod network
      namespace; no node-local config-state file; a complete namespace is recognized as `Finished`
      (never fatal for a healthy VMI), a partially configured one fails the VMI so a fresh pod sets up
      cleanly.
- [ ] Pod IPs served in-memory with cold-cache recovery by re-deriving from the live pod namespace
      (not the reported VMI status); no node-local IP file; IPs never blanked across a virt-handler
      restart.
- [ ] Replacement pod on the same node performs full setup (no stale `Finished`).
- [ ] Legacy node-local read-fallback and cleanup in place for upgrade.
- [ ] Unit tests for the new logic (namespace inference, pod-scoped invalidation, IP recovery), and
      existing e2e (live-migration connectivity, reported IPs) green as the regression guard.

### Phase 3 — remove compatibility shims (gated on version-skew windows); target v1.14

- [ ] Launcher-compatibility window (3 launcher versions) confirmed with sig-network — how many
      launcher versions behind virt-handler keeps writing the DHCP file — and documented as the point
      beyond which older launchers are unsupported.
- [ ] Once no launcher within 3 versions still needs it, virt-handler stops writing the DHCP file;
      bridge-bound launchers more than 3 versions behind are no longer supported.
- [ ] Once no supported handler still omits the gRPC DHCP field, the launcher's file-read fallback is
      removed (separate, shorter handler-skew schedule).
- [ ] Legacy node-local read-fallback and cleanup removed (no launcher dependency, so not gated on the
      windows above).
- [ ] No node-local, VMI-UID-keyed network state remains, and virt-handler no longer writes any cache
      into the launcher pod's filesystem.
