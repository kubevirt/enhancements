# VEP #492: Discover virt-launcher sockets from VMI.Status.ActivePods

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.11
- This VEP targets beta for version:
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [ ] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

virt-handler finds the virt-launcher pods on its node by reading an on-disk ghost record cache. A record is written when virt-handler first connects
to a launcher, persisted as a checkpoint file, and read back by the domain informer to decide which launchers to poll. It is the only place the
domain informer looks.

That makes it blind to a launcher it has never connected to. A virt-launcher that starts while virt-handler is down has no record, so the domain
informer has no entry for it until some other path connects to it.

`VMI.Status.ActivePods` already holds the pod UIDs of every launcher pod of a VMI, and virt-handler already derives socket paths from them in its
launcher client code. This VEP adds it as a second place the domain informer looks, behind a feature gate.

The two sources are added, not swapped. `ActivePods` is authoritative for a launcher that is still claimed by a live VMI, including one this
virt-handler has never seen. A ghost record is the only trace of a launcher whose VMI has left the cluster, and that trace is what makes the existing
cleanup paths fire. Neither covers the other's case, so the domain informer reads the union of both.

### This does not change what virt-handler trusts

An earlier revision of this work paired the change with authenticating the command channel, on the assumption that the cache was what kept discovery
narrow. It is not, and the distinction matters enough to state up front.

Ghost records are written by `GetLauncherClient`, from a socket path that `FindSocket` already derived from `VMI.Status.ActivePods`. A pod that
reaches `ActivePods` therefore gets a ghost record written for it exactly as it would be discovered directly. The trust anchor is `ActivePods` both
before and after this change, and the cache adds nothing to it. Records also live in `<virt-private-dir>`, which no tenant pod can reach, so adding
`ActivePods` beside them widens nothing.

What makes `ActivePods` membership meaningful is the admission-side fix for GHSA-9m94-w2vq-hcf9, which restricts who may own-reference a VMI. That is
independent of this VEP and is not a prerequisite, since ghost records offer no protection against that case either.

## Motivation

The ghost record cache is the wrong source of truth for *which launchers exist on this node*:

1. **It only knows what virt-handler has already connected to.** A launcher started while virt-handler was down is invisible to the domain informer
   until another path reaches it. That does not by itself mark the VMI Failed, since `calculateVmPhaseForStatusReason` also needs
   `IsLauncherClientUnresponsive`, which reads `ActivePods`. It does mean domain polling misses a running VM.

2. **A record can outlive the launcher it names.** If virt-handler crashes between deleting a VMI and cleaning up, the record persists and points at
   a socket that no longer exists.

3. **It depends on a writable host filesystem.** Corruption, permission changes or disk pressure break discovery entirely.

The API server already holds this information, in a field virt-handler reads for every launcher connection it makes. Reading it for discovery too
removes the first problem outright and demotes the other two: a record is no longer the only thing standing between virt-handler and a running VM.

## Goals

- The domain informer discovers launchers from `VMI.Status.ActivePods`, through virt-handler's existing VMI informer.
- A virt-launcher that starts while virt-handler is down is discovered when virt-handler comes back.
- A launcher whose VMI has left the cluster keeps being discovered, so the existing cleanup paths still fire for it.
- No new informer, no new API call, no new RBAC.

## Non Goals

- **Removing the ghost record store.** An earlier revision of this VEP proposed it. See *Alternatives*.
- **Authenticating the command channel.** Verifying the identity of the process answering on a launcher socket is a separate concern, and one this
  change does not make more pressing. See the Overview.
- **Restricting who may own-reference a VMI.** The admission-side fix for GHSA-9m94-w2vq-hcf9 is out of scope and is not a prerequisite.
- **Changing the gRPC command channel protocol.** The existing `Cmd` and `CmdInfo` services are unchanged.
- **Removing other on-disk caches.** virt-handler also persists container-disk mount info and hotplug disk state. Different lifecycles, out of scope.

## Definition of Users

- **VM owners** whose VMs must survive virt-handler restarts and upgrades without disruption.
- **Cluster administrators** performing KubeVirt upgrades who need zero VM downtime.

## User Stories

- As a VM owner, I need my VM to keep running when KubeVirt is upgraded and virt-handler restarts, even if my VM started while virt-handler was down.
- As a cluster admin, I need virt-handler to discover the launchers on a node after a restart without depending solely on disk state.

## Repos

- [KubeVirt](https://github.com/kubevirt/kubevirt/)

## Design

### One socket source, chosen at startup

`List`, `handleResync` and `handleStaleSocketConnections` all need the same thing: the launcher sockets on this node, and the domain each one belongs
to. Each took that from the ghost record store directly.

They now take a socket source, chosen once when the domain informer is built. Every socket it yields carries the way to build its own domain, so
nothing below the informer branches on where a socket came from, and the stale-socket watchdog no longer has to look an owner back up by socket path.

With the gate off, the source is the ghost record store and behaviour is unchanged. With it on, the source is the union of `ActivePods` and the ghost
record store.

### Discovery through ActivePods

[`Status.ActivePods`](https://kubevirt.io/api-reference/main/definitions.html#_v1_virtualmachineinstancestatus) maps launcher pod UID to node name.
virt-controller rebuilds it on every VMI reconcile from pods in the VMI's namespace carrying a controller `ownerReference` to the VMI, skipping pods
that are down.

Discovery resolves each VMI's local socket with
[`cmdclient.FindSocket`](https://github.com/kubevirt/kubevirt/blob/main/pkg/virt-handler/cmd-client/client.go), which is how `GetLauncherClient`
already does it. It reads the node name from `NODE_NAME`, which the virt-handler DaemonSet sets, skips `ActivePods` entries for other nodes without
touching the filesystem, keeps only sockets that exist at `/pods/<podUID>/volumes/kubernetes.io~empty-dir/sockets/launcher-sock`, and returns an
error rather than guessing when a VMI has more than one local socket. Reusing it means the domain-watcher and the VM controller always talk to the
same peer.

The VMI store passed to the domain-watcher is the global `vmiInformer` store, which holds every VMI in the cluster, because the domain informer
predates the source/target filtered informers. Node-name filtering makes that cheap enough for Alpha. For Beta the domain-watcher should take the
filtered `vmiSourceInformer` and `vmiTargetInformer` stores and stop iterating remote VMIs at all.

This is consistent with KubeVirt's architecture: the
[reviewer guide](https://github.com/kubevirt/kubevirt/blob/main/docs/reviewer-guide.md) says to avoid adding informers to node-level components like
virt-handler, and that "virt-handler shouldn't need permissions to list all Pods because viewing pods is virt-controller's responsibility". Using the
VMI informer's `ActivePods` follows both: no new informer, and pod discovery stays in virt-controller's domain.

### Why the two sources are added rather than swapped

`ActivePods` cannot answer for a launcher whose VMI has left the cluster, because the field left with the VMI. That happens whenever the API server's
view and the node's diverge: a VMI deleted while virt-handler was down, a VMI that migrated away before its source virt-handler restarted, a pod
force-deleted, a pod orphaned from its VMI with `--cascade=orphan`. In each case a launcher, or the state one left behind, is still on the node.

Those cases are not new, and virt-handler already handles all of them, through the domain informer:

- A domain for a VMI that no longer exists is shut down by `sync()` (`!vmiExists && domainAlive`), with the usual grace period.
- A launcher whose socket is gone yields a domain marked for deletion, which reaches `processVmCleanup` and unmounts the container disk and hotplug
  volumes. Nothing else on the node knows those mounts exist: they are in the host mount namespace, and the kubelet only reclaims the pod's own
  directory.
- A domain whose UID differs from the VMI now under that name is cleaned up before the new VMI proceeds, which is what lets a same-name VMI start.

All of it keys off the domain informer having an entry. Removing the ghost record from discovery removes the entry, and with it every one of those
behaviours. Keeping it as a second source keeps them, with no new code: the record produces the domain, and the paths above are the ones already in
main.

### More than one local socket per VMI

A ghost record holds a single `SocketFile` per VMI, so resync structurally polled at most one socket. `ActivePods` does not have that property: a
migration target landing on the source node gives two live local sockets for one VMI. Domains are keyed by namespace/name, so emitting one event per
socket would make the two launchers overwrite each other and flap every resync.

`FindSocket` resolves this by refusing to guess: a VMI with two local sockets yields an error, so the `ActivePods` side reports no socket for it that
cycle. That is already what `GetLauncherClient` does. The ghost record side still names the socket virt-handler adopted, so the union reports that
one, which is both stable and what happens on main today. The case is reachable only during a same-node migration and clears as soon as one socket
goes away.

### Reading the union

A launcher that both sources know about, which is the normal case, must produce one domain and not two. The union reports each socket path once, and
`ActivePods` is read first, so a socket both sources name is reported with the identity `ActivePods` gives it.

The sources cannot disagree about that identity. A ghost record is written from a socket path `FindSocket` resolved through `ActivePods`, so for any
socket both of them name, they name the same VMI.

### Startup sequence

With the gate on:

1. Start the VMI informers and wait for the initial list to sync.
2. Start the domain informer. Its `List` reads the VMI store and the ghost records, derives socket paths, and calls `GetDomain` on each.
3. The resync loop rediscovers from the same sources on each tick.

Today `factory.Start` and `domainSharedInformer.Run` are concurrent, which is safe because ghost records come from disk. Step 1 is what makes the
`ActivePods` half of the union useful at startup rather than only from the first resync. It is not load-bearing for correctness: an early `List`
against an empty VMI store returns the ghost record subset, which is what virt-handler would have seen anyway.

### Error handling and recoverability

A socket listed in `ActivePods` but not yet present on disk is skipped and retried on the next resync. That covers a launcher whose socket is not up
yet, and a pod whose `ActivePods` entry is ahead of or behind reality.

If a socket exists but `GetDomain` fails, the domain is reported with status `Unknown`, which `sync()` skips, exactly as a failed dial does today.
Discovery never marks a VMI Failed on its own. That still happens only through the existing unresponsive-socket path.

### Feature gate

The change is guarded by a new `VMIBasedLauncherDiscovery` feature gate (Alpha, off by default). Disabled, the domain informer reads ghost records
and behaves exactly as it does today. Enabled, it reads both.

The gate lives in the KubeVirt CR, so it is resolved once at startup, after that informer has synced: before then `ClusterConfig` falls back to the
defaults and every gate reads as disabled. Reading it live would let call sites disagree, and virt-handler cannot act on a change without a restart
anyway. **Enabling the gate therefore requires restarting virt-handler**, which the DaemonSet does not do on its own, because its pod template
carries no configuration hash.

## Alternatives

### Replace the ghost record cache instead of adding to it

Earlier revisions of this VEP removed ghost records from discovery entirely, on the principle that virt-handler should never read VMI state from
disk.

**Not chosen.** Every case in *Why the two sources are added rather than swapped* then needs its own replacement, because the domain informer has no
entry to work from. Those revisions grew a periodic sweep over the records, a second cleanup branch in `execute` to catch what the sweep's queued key
lost, UID comparisons in both to survive a reused VMI name, and a hand-rolled shutdown with its own grace-period bookkeeping, duplicating
`helperVmShutdown`. That is four mechanisms reimplementing, less well, paths that already exist and are already tested. The disk read it bought back
is one virt-handler still performs, since the records are still written either way.

### Add a pod informer to virt-handler

A node-scoped pod informer filtered by `kubevirt.io=virt-launcher` and `spec.nodeName`.

**Not chosen.** The reviewer guide explicitly says to avoid adding informers to node-level components, and that virt-handler should not need
permission to list pods. `ActivePods` gives the same information through an informer that already exists.

### Keep ghost records, add freshness checks

On startup, compare records against the VMI informer, discard those with no matching VMI and add those missing one.

**Not chosen.** This is the union, with extra steps and a reconciliation pass that can be wrong in both directions. Reading both sources at discovery
time needs no reconciliation.

### CRI-based discovery

Query the container runtime directly for virt-launcher containers.

**Deferred.** CRI gives the most accurate picture of what is actually running, but needs a CRI socket connection and runtime metadata parsing. It can
be added later as a cross-check.

### Watch the host filesystem for socket creation

Use inotify to watch the kubelet pods directory for new `launcher-sock` files.

**Not chosen.** Any pod with an `emptyDir` volume named `sockets` gets that path created by the kubelet, so the directory is writable by tenants.
This is the shape of GHSA-9m94-w2vq-hcf9, and it is why discovery derives socket paths from `ActivePods` rather than from the filesystem.

## Does it belong to core KubeVirt?

Yes. Launcher discovery is entirely internal to virt-handler, a core component, and cannot be externalized.

## Scalability

No new informers, no new list/watch, no new RBAC. Discovery reads the in-memory VMI store, so it adds no API server traffic. The per-cycle cost is
one `os.Stat` per local pod, on top of the checkpoint reads virt-handler already does.

**VMI store scope.** Alpha uses the global `vmiInformer` store (all VMIs in the cluster), filtering to local pods by the node name in `ActivePods`,
so each resync costs O(total VMIs) in-memory comparisons plus one `os.Stat` per *local* pod. Acceptable for Alpha. Beta should pass the node-filtered
`vmiSourceInformer` and `vmiTargetInformer` stores instead, reducing the iteration to O(VMIs on this node).

No new CRDs, no new controllers.

## Update/Rollback Compatibility

**Upgrade:** The gate is off by default, so upgrading adds the code without activating it. Enabling it adds a second source to discovery. Ghost
records are written and read on both paths, so there is nothing to migrate.

**Rollback:** Disabling the gate drops the `ActivePods` source. The records were maintained throughout, so discovery falls back to a current cache
rather than a cold one, and nothing on the node has to be rebuilt.

## Functional Testing Approach

### Unit

- VMI store iteration discovers the launcher sockets on this node via `ActivePods`.
- A launcher that started while virt-handler was down is discovered even though no ghost record names it.
- A launcher whose VMI has left the cluster is still discovered, because a ghost record names it.
- A socket both sources name is reported once.
- An empty VMI store yields the ghost record subset, not an empty list.
- A socket listed in `ActivePods` but absent on disk is skipped, and discovery never marks a VMI Failed on its own.
- `ActivePods` entries for pods on other nodes are skipped by node name, with no `os.Stat` on their socket paths.
- A VMI with two local sockets yields one domain event, for the socket the ghost record names, so the two launchers cannot overwrite each other in
  the domain cache.
- `handleResync` and `handleStaleSocketConnections` read the same source as `List`.

### Functional / e2e

- Start a VMI, restart virt-handler with the gate enabled, confirm the VMI keeps running and its domain still round-trips through the informer.
- Upgrade KubeVirt, which restarts virt-handler. All running VMIs must survive with no disruption.
- Enable then disable the gate. VMs keep running across both restarts.
- Delete a VMI while virt-handler is down, then start virt-handler. Its container disk and hotplug mounts must be gone.
- Migrate a VMI away from a node, restart that node's virt-handler before it has cleaned up, and confirm the source node is left with no leftover
  mounts, network state or launcher client.

## Implementation History

- An earlier revision paired this change with VEP-491, authenticating the virt-launcher command socket. Dropped once it was established that
  `ActivePods`, not the ghost record cache, is what virt-handler trusts.
- Later revisions removed the ghost record cache from discovery entirely. Dropped in favour of the union, see *Alternatives*.

## Graduation Requirements

### Alpha

- [ ] Changes guarded by the `VMIBasedLauncherDiscovery` feature gate, resolved once at startup
- [ ] `List`, `handleResync` and `handleStaleSocketConnections` discover launchers from both `ActivePods` and ghost records
- [ ] Startup discovers launchers that started while virt-handler was down
- [ ] At most one domain event per VMI per resync, including when a VMI has more than one local socket
- [ ] Unit tests listed above pass
- [ ] Functional tests listed above pass

### Beta

- [ ] No VMI disruptions reported in alpha
- [ ] Domain-watcher refactored to accept the node-filtered VMI stores (`vmiSourceInformer` + `vmiTargetInformer`) instead of the global one

#### On-By-Default Readiness

- Zero reports of VMIs killed on upgrade with the gate enabled
- Startup time measured and documented for nodes with 100+ VMs
- Release note states that enabling the gate requires a virt-handler restart, since the gate is resolved at startup and the DaemonSet does not roll
  on a configuration change

### GA

- [ ] No outstanding functional or reliability gaps
- [ ] Feature has been on-by-default for at least one minor release with no regressions
- [ ] Gate locked on, ghost records read only as the second discovery source
