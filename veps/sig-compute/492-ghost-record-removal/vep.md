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

virt-handler discovers virt-launcher pods on its node by reading an on-disk ghost record cache. This cache is persisted as checkpoint files and is the
primary mechanism the domain informer uses to find launcher sockets after a restart. When the cache is stale (a launcher started while virt-handler was down),
`handleResync` does not see that launcher, so the domain informer has no entry for it until VMI sync reconnects through `ActivePods`. A missing ghost record
does not by itself mark the VMI Failed. The VMI goes Failed only when its socket is gone or marked unresponsive. The cache is still a second, disk-backed
source of truth that can miss launchers or point at a stale socket.

This VEP replaces the ghost record cache, as the discovery mechanism, with virt-handler's existing VMI informers. Each VMI's `Status.ActivePods` already contains the
pod UIDs of all launcher pods for that VMI, and virt-handler already derives socket paths from these UIDs in its launcher client code. The ghost record store
is a redundant, error-prone cache of information that is already available through the API server. On startup, virt-handler's VMI informers perform a full
list, giving it every VMI on the node, including ones that appeared while it was down.

The on-disk record stays, with one job left. It is no longer read to find a launcher, and it is not a source of domains. It is read in one direction
only, to answer "did this node adopt a launcher whose VMI is now gone, whose local state nobody is going to reclaim". See *What the ghost record is
still for*.

### This does not change what virt-handler trusts

An earlier revision of this work paired ghost record removal with authenticating the command channel, on the assumption that the cache was what kept
discovery narrow. It is not, and the distinction matters enough to state up front.

Ghost records are written by `GetLauncherClient`, from a socket path that `FindSocket` already derived from `VMI.Status.ActivePods`. A pod that reaches
`ActivePods` therefore gets a ghost record written for it exactly as it would be discovered directly. The trust anchor is `ActivePods` both before and
after this change, and the cache adds nothing to it.

So this VEP neither widens nor narrows the trust surface. It is a reliability change. The security question it used to carry, that `ActivePods` is built
from controller owner references and a user can create a pod carrying one in their own namespace, is real, is tracked as
[GHSA-9m94-w2vq-hcf9](https://github.com/kubevirt/kubevirt/security/advisories/GHSA-9m94-w2vq-hcf9), and is answered by restricting who may set such an
owner reference at admission. That work is independent of this one and neither blocks the other.

## Motivation

virt-handler's ghost record cache is an on-disk checkpoint store (`GhostRecordStore`) that maps VMI namespace/name to socket file paths and VMI UIDs. It is
populated when virt-handler first connects to a launcher and persists across restarts. The cache has three fundamental problems:

1. **Stale on restart.** A virt-launcher that starts while virt-handler is down is not in the cache, so `handleResync` cannot see it until some other
   path connects. This does not by itself mark the VMI Failed: `calculateVmPhaseForStatusReason` needs no domain *and*
   `IsLauncherClientUnresponsive`, which reads `ActivePods`, not ghost records. But the cache is still the wrong source of truth for domain polling,
   since resync cannot see a launcher it has not recorded and a stale record can point it at the wrong socket.

2. **Stale on cleanup failure.** If virt-handler crashes between deleting a VMI and cleaning up the ghost record, the stale record persists. On restart,
   virt-handler may try to connect to a socket that no longer exists, or worse, to one that has been reused by a different pod.

3. **Disk dependency.** The cache relies on a writable host filesystem. Filesystem corruption, permission changes, or disk pressure can prevent virt-handler
   from reading or writing records, breaking the entire discovery mechanism.

The acceptance criteria was: "virt-handler never reads VMI-related info from disk." This VEP does not fully meet it, and the deviation is
deliberate. Discovery stops reading from disk, which is what all three problems above are about. One read remains, for cleanup, because nothing else
on the node can answer the question it answers. *What the ghost record is still for* makes the case.

## Goals

- virt-handler discovers virt-launcher pods on its node from its existing VMI informers and `VMI.Status.ActivePods`, not from on-disk checkpoints.
- A virt-launcher that starts while virt-handler is down is discovered on startup without any data loss.
- The source of truth for "which launchers exist on this node" is the API server, not a local cache.
- The on-disk record is never read to discover or manage a launcher, only to reclaim local state for one that is gone.
- Local state is reclaimed even when the VMI leaves the cluster behind virt-handler's back.

## Non Goals

- **Authenticating the command channel.** Verifying the identity of the process answering on a launcher socket is a separate concern, and one this
  change does not make more pressing. See the Overview.
- **Restricting who may own-reference a VMI.** The admission-side fix for GHSA-9m94-w2vq-hcf9 is what makes `ActivePods` membership meaningful. It is
  out of scope here and is not a prerequisite, since ghost records offer no protection against that case either.
- **Changing the gRPC command channel protocol.** The existing `Cmd` and `CmdInfo` services remain unchanged.
- **Removing the launcher client cache.** The in-memory `LauncherClientInfoByVMI` cache (which holds open gRPC connections) is retained. Only the on-disk
  ghost record persistence is removed.
- **Removing other on-disk caches.** virt-handler also persists container-disk mount info and hotplug disk state on disk. Those are separate concerns with
  different lifecycles and are out of scope.

## Definition of Users

- **VM owners** whose VMs must survive virt-handler restarts and upgrades without disruption.
- **Cluster administrators** performing KubeVirt upgrades who need zero VM downtime.

## User Stories

- As a VM owner, I need my VM to keep running when KubeVirt is upgraded and virt-handler restarts, even if my VM started while virt-handler was down.
- As a cluster admin, I need virt-handler to discover all launchers on the node after restart without depending on disk state that might be stale or
  corrupted.

## Repos

- [KubeVirt](https://github.com/kubevirt/kubevirt/)

## Design

### Discovery via VMI informers and ActivePods

The domain-watcher's resync loop currently discovers sockets by iterating ghost records. This VEP replaces that with iteration over the VMI store's
`ActivePods`.

[`Status.ActivePods`](https://kubevirt.io/api-reference/main/definitions.html#_v1_virtualmachineinstancestatus) maps launcher pod UID to node name.
virt-controller rebuilds it on every VMI reconcile from pods in the VMI's namespace carrying a controller `ownerReference` to the VMI, skipping pods
that are down. The ghost record store is therefore a redundant cache of what the VMI informer already has, and dropping it adds no informer or API
server pressure.

Discovery resolves each VMI's local socket with
[`cmdclient.FindSocket`](https://github.com/kubevirt/kubevirt/blob/main/pkg/virt-handler/cmd-client/client.go), which is how `GetLauncherClient` already
does it. It reads the node name from the `NODE_NAME` environment variable, which the virt-handler DaemonSet sets, and treats an empty value as a
wildcard that matches every node. It skips `ActivePods` entries for other nodes without touching the filesystem, keeps only sockets that exist at
`/pods/<podUID>/volumes/kubernetes.io~empty-dir/sockets/launcher-sock`, and returns an error rather than guessing when a VMI has more than one local
socket. Reusing it means the domain-watcher and the VM controller always talk to the same peer.

The VMI store passed to the domain-watcher is the global `vmiInformer` store, which holds every VMI in the cluster, because the domain informer predates
the source/target filtered informers. Node-name filtering makes that cheap enough for Alpha. For Beta the domain-watcher should take the filtered
`vmiSourceInformer` and `vmiTargetInformer` stores and stop iterating remote VMIs at all.

This is consistent with KubeVirt's architecture: the
[reviewer guide](https://github.com/kubevirt/kubevirt/blob/main/docs/reviewer-guide.md) explicitly says to avoid adding informers to node-level components
like virt-handler, and that "virt-handler shouldn't need permissions to list all Pods because viewing pods is virt-controller's responsibility." Using the
VMI informer's `ActivePods` follows both principles: no new informer, and pod discovery stays in virt-controller's domain.

For each discovered local socket, the domain informer's initial `List` and every resync then:

1. Call `CmdInfo.Info` for version negotiation.
2. Call `Cmd.GetDomain` to retrieve the domain state.
3. Emit the domain event into the domain informer's event channel.

`List` runs only after the VMI informer has synced, so `ActivePods` is populated. An early `List` against an empty store would report no domains at all
and sync an empty domain cache, and `handleResync` only emits `Modified`, so it could not repair that.

### More than one local socket per VMI

A ghost record holds a single `SocketFile` per VMI, so resync structurally polled at most one socket. `ActivePods` does not have that property: a
migration target landing on the source node gives two live local sockets for one VMI. Domains are keyed by namespace/name, so emitting one event per
socket would make the two launchers overwrite each other and flap every resync.

`FindSocket` resolves this by refusing to guess: a VMI with two local sockets yields an error, so discovery skips it for that cycle and reports no
domain. That is already what `GetLauncherClient` does, so the two stay consistent instead of driving different peers. The case is reachable only during
a same-node migration and clears as soon as one socket goes away. Picking a winner would need source/target awareness the domain-watcher lacks, since
`migrationState.targetPod` is a pod *name* while socket paths are keyed by pod UID, and bridging them needs a pod informer this VEP rules out.

### One socket source, chosen at startup

Both discovery paths answer the same question: which launcher sockets does this node have, and which domain does each belong to. So the gate selects
one socket source when the domain informer is built, and nothing below that point tests it again. A source yields, per socket, its path and a way to
build the domain that owns it, from the VMI or from the ghost record as appropriate.

`List`, `handleResync` and `handleStaleSocketConnections` all read that source. This replaces `listSockets(d.ghostRecordStore.list())`, which the last
two called directly, and it means the watchdog builds its deletion-marked domain from the entry discovery just produced, rather than looking the owner
back up by socket path.

### API server dependency

Ghost records gave the domain-watcher a node-local path to discover sockets. Replacing them with the VMI informer adds an API server dependency, but
not a new one: virt-handler already blocks on
[`cache.WaitForCacheSync`](https://github.com/kubevirt/kubevirt/blob/main/cmd/virt-handler/virt-handler.go) at startup, and the VMI reconcile loop
cannot act on detected domains without the VMI informer anyway. After startup `handleResync` reads the in-memory store, so an outage does not affect
discovery, and no API call is made per socket.

Second, `ActivePods` is written by virt-controller, so a launcher created while virt-controller is wedged is invisible until it catches up. Also not
new: `GetLauncherClient` resolves sockets through `FindSocket`, which reads the same field, so such a VMI is already unmanageable on main. What changes
is that the domain-watcher shares that dependency instead of keeping an independent disk-backed view, which is the point: one source of truth that can
lag by a reconcile, instead of two that can disagree.

### Error handling and recoverability

A socket that is listed in `ActivePods` but not yet present on disk is skipped and retried on the next resync. That covers a launcher whose socket is
not up yet, and a pod whose `ActivePods` entry is ahead of or behind reality.

If a socket exists but `GetDomain` fails, the domain is reported with status `Unknown`, which `sync()` skips, exactly as a failed dial does today.
Discovery never marks a VMI Failed on its own. That still happens only through the existing unresponsive-socket path, where the socket is gone or has
been marked unresponsive.

### What the ghost record is still for

A ghost record is written by `GetLauncherClient`, after `FindSocket` has already resolved the socket through `ActivePods`, and it lives in
`<virt-private-dir>`, which no tenant pod can reach. It is not a second opinion about what is running on the node. It is virt-handler's own record
that it adopted a launcher, and it is the only thing that survives the VMI leaving the API server.

That matters because of what `ActivePods` cannot answer. A VMI that leaves the cluster while virt-handler is not looking takes `ActivePods` with it,
so discovery finds no socket, no domain is produced, no informer event fires, and the key is never enqueued. Kubernetes still reaps the pod and the
domain, by ownerReference and then by the kubelet. It does not reap the container disk and hotplug mounts virt-handler made, which live in the host
mount namespace and are known to nothing else on the node. Without a record of the adoption there is nowhere to learn that they exist.

So the record is kept, written and deleted exactly as it is today, and read in exactly one place: a sweep that runs at startup and every minute
after, which queues cleanup for any record whose VMI has left the store and whose socket file has left the host. The test is for the file, not for
anything listening on it: the socket lives in the launcher pod's `emptyDir`, so the kubelet removes it along with the pod directory. While it is
there the pod's mounts may still be in use, whatever state the process is in, so those records are left for a later sweep.

The direction is the whole design. A record can cause a teardown of state that is already gone, which is a no-op, and it can never cause
virt-handler to adopt, manage or report a launcher. So a wrong record costs nothing, where a wrong record in a discovery path used to mean managing
the wrong launcher or missing one entirely. The two sources cannot disagree about what this node is running, because only one of them is ever asked.

This also covers two cases the discovery change alone did not: a VMI force-deleted after its finalizer was removed by hand, and a launcher pod
orphaned from its VMI with `--cascade=orphan`, which nothing in Kubernetes reaps at all.

`listSockets` and the `findBySocket` lookup in `handleStaleSocketConnections` do go, because the socket source leaves them with no caller on either
path. The rest of `GhostRecordStore` stays for the lifetime of the feature.

#### The `LastKnownUID` fallback

`VirtualMachineController.execute` resolves the VMI UID from the VMI object, then from the domain cache, then from `LastKnownUID`, that last step
covering a VMI gone from the informer whose domain cache entry has no UID either. It is kept, and it is what gives the cleanup sweep a UID to work
with: the sweep enqueues a key, `execute` finds no VMI and no domain, and the record supplies the identity that `processVmCleanup` needs to unmount
by UID. The identity comes from virt-handler's own record of the adoption, not from what a launcher claims about itself.

The `LauncherClientInfoByVMI` in-memory cache is kept too. It caches open gRPC connections and is rebuilt from live VMI data on startup.

### Startup sequence

The new virt-handler startup sequence, when the feature gate is enabled:

1. Start the VMI informers and wait for the initial list to sync. The domain informer is not started yet.
2. Start the domain informer. Its `List` reads the populated VMI store, derives socket paths from `ActivePods`, and calls `GetDomain` on each.
3. The resync loop rediscovers from the same store on each tick.
4. Begin processing VMI events.

Today `factory.Start` and `domainSharedInformer.Run` are concurrent. That is safe only because ghost records are loaded from disk before either
starts. It is not safe once `List` reads the VMI store: an early `List` can sync an empty domain cache. The checkpoint files are still loaded at
startup, as they are today, but nothing waits on them.

### Live migration

During live migration, both the source and target launcher pods appear in `VMI.Status.ActivePods`. The source node's `vmiSourceInformer` and the target
node's `vmiTargetInformer` each see the VMI. Each virt-handler instance discovers only the local pod (the remote pod's socket path does not exist locally),
which is the same behavior as today.

### Handling launcher disappearance

When a VMI is deleted or its `ActivePods` changes, the VMI informer fires an event and virt-handler drops the cached client for the removed pod UID.
During migration the source pod is deleted while the target runs elsewhere, so the source virt-handler drops only its local client and tears nothing
down, since the VMI is still alive.

This is a behavioural change. With ghost records, an absent socket file made `getDomainFromRecord` return a synthetic domain with `DeletionTimestamp`
set, signalling the reconcile loop to clean up. Now absent sockets are simply omitted, and disappearance is detected through the VMI informer rather
than by polling the filesystem.

The `handleStaleSocketConnections` watchdog remains for detecting sockets that become unresponsive without a corresponding VMI state change (e.g. process
crash inside the container). It iterates the same VMI store instead of ghost records. When a stale socket is found via VMI-based discovery, the domain is
constructed from the VMI object (namespace, name, UID) rather than from a ghost record.

That makes it the second path to narrow. The watchdog can only build a domain for a VMI that is still in the store, so a VMI that has left the API
server no longer produces a deletion-marked domain from either path. With `LastKnownUID` that is three ways `execute` used to learn about a VMI it
can no longer see, all of which assumed virt-handler could reconstruct VMI identity from local state.

What is left once they are gone is a VMI that leaves the cluster while virt-handler is not looking:

- Discovery iterates the VMI store, the VMI is not in it, so no socket is found and no domain is produced.
- `handleStaleSocketConnections` builds its socket list from the same discovery, so the socket is never considered.
- The orphan branch in `execute` requires `domainExists`. With no domain it cannot fire, and with neither a VMI event nor a domain event the key is
  never enqueued at all.
- `processVmCleanup` is therefore not reached, and it is what unmounts container disks and hotplug volumes. Neither mounter has a recovery sweep:
  both key their checkpoint by VMI UID and are only ever called with a VMI object.

The pod and the domain are still reaped: the launcher pod is a controller-owned dependent of the VMI, so garbage collection deletes it and the
kubelet terminates it. The mounts are not, and nothing outside virt-handler knows they exist.

The cleanup sweep described above is what reaches them, and it is why the ghost record is kept. Three ways in:

- A VMI deleted while virt-handler was down. The record outlives it, the socket goes with the pod, and the next sweep reclaims the state.
- A VMI that migrated away before its source virt-handler restarted. Same shape, same fix.
- A VMI force-deleted with its finalizer stripped, or a launcher pod orphaned with `--cascade=orphan`. The second has no reaper in Kubernetes at
  all, so the sweep waits for the socket to go and reclaims the state whenever that happens.
- A new VMI that reuses the name of one whose state was never reclaimed. Here the leak stops the new VMI from starting, since `GetLauncherClient`
  refuses to overwrite a record under the same key with a different UID. The sweep and the cleanup both compare UIDs, so the old launcher is
  reclaimed even while the key is served.

Reaching that state needs more than a queued key: `execute` resolves the VMI for a key and returns early when it is not owned by this node, and its
stale-UID branch needs a cached domain, which discovery cannot produce for a launcher that is already gone. So cleanup is driven from the record
itself, whose UID is what `processVmCleanup` unmounts by.

### Feature gate

The change is guarded by a new `VMIBasedLauncherDiscovery` feature gate (Alpha, off by default). Disabled, virt-handler uses the ghost record cache and
behaves exactly as it does today. Enabled, it discovers launchers from the VMI store. Ghost records are written and deleted either way, and the
cleanup sweep runs either way, since it is correct on both paths.

The gate is resolved once at startup, after the KubeVirt informer has synced, and the resulting value is passed to every component that needs it.
Reading it live would let call sites disagree, and virt-handler cannot act on a change without a restart anyway, since the startup ordering below
depends on the value. **Enabling the gate therefore requires restarting virt-handler**, which the DaemonSet does not do on its own because its pod
template carries no configuration hash.

## Alternatives

### Add a pod informer to virt-handler

Add a node-scoped pod informer filtered by `kubevirt.io=virt-launcher` and `spec.nodeName`.

**Not chosen.** The [reviewer guide](https://github.com/kubevirt/kubevirt/blob/main/docs/reviewer-guide.md) explicitly says to avoid adding informers to
node-level components like virt-handler because of API server pressure at scale. It also says "virt-handler shouldn't need permissions to list all Pods
because viewing pods is virt-controller's responsibility." Using `VMI.Status.ActivePods` from the existing VMI informer avoids both problems.

### Keep ghost records, add freshness checks

On startup, compare ghost records against the VMI informer. If a ghost record has no matching VMI, discard it. If a VMI has no ghost record, add one.

**Not chosen.** This reduces the staleness window but does not eliminate the on-disk dependency or the filesystem failure modes. It also adds complexity
(two sources of truth that must be reconciled).

### CRI-based discovery

Query the container runtime (CRI) directly to find virt-launcher containers on the node.

**Deferred.** CRI gives the most accurate picture of what is actually running, but requires a CRI socket connection and parsing runtime metadata. The VMI
informer is simpler and already available. CRI-based validation can be added later as a cross-check.

### Watch host filesystem for socket creation

Use inotify/fsnotify to watch the kubelet pods directory for new `launcher-sock` files.

**Not chosen.** Fragile (filesystem watching misses events under load), does not work across filesystem boundaries, and duplicates what the VMI informer
already provides.

## Does it belong to core KubeVirt?

Yes. Ghost record management is entirely internal to virt-handler, a core component. The discovery mechanism cannot be externalized.

## Scalability

No new informers, no new list/watch, no new RBAC. Discovery reads the in-memory VMI store, so it adds no API server traffic at all. The per-cycle cost
is one `os.Stat` per local pod, replacing N checkpoint file reads at startup.

The cleanup sweep adds one pass per minute over the records this node holds, each costing a map lookup and one `os.Stat`. That is bounded by the
number of VMIs on the node, not by the cluster.

**VMI store scope.** Alpha uses the global `vmiInformer` store (all VMIs in the cluster), filtering to local pods by the node name in `ActivePods`, so
each resync costs O(total VMIs) in-memory comparisons plus one `os.Stat` per *local* pod. Acceptable for Alpha. Beta should pass the node-filtered
`vmiSourceInformer` and `vmiTargetInformer` stores instead, reducing the iteration to O(VMIs on this node).

No new CRDs, no new controllers.

## Update/Rollback Compatibility

**Upgrade:** The gate is off by default, so upgrading adds the code without activating it. Enabling it switches discovery to `ActivePods`. The
checkpoint files keep being written and pruned on both paths, so there is nothing to migrate and nothing to delete.

**Rollback:** Disabling the gate reverts discovery to ghost records, against a cache that is current, because it was maintained throughout. Unlike a
design that stopped writing the records, rollback is not a cold start.

## Functional Testing Approach

### Unit

- VMI store iteration discovers all launcher sockets on the node via `ActivePods`.
- Socket path is correctly derived from pod UID.
- Launcher that started while virt-handler was down is discovered on startup (VMI informer initial list catches it).
- VMI deletion triggers client cleanup (drop local client, not VMI teardown), and deletes the ghost record, so a launcher closed cleanly leaves
  nothing for the sweep.
- The cleanup sweep queues a record whose VMI and socket are both gone, and leaves one alone while either is still there.
- `handleResync` uses VMI store iteration, not ghost records.
- `handleStaleSocketConnections` uses VMI store iteration, not ghost records.
- Domain `List` reports nothing at all while the VMI store is empty, which is why it must not run before the VMI informer has synced.
- A socket listed in `ActivePods` but absent on disk is skipped, and discovery never marks a VMI Failed on its own.
- `ActivePods` entries for pods on other nodes are skipped by node name, with no `os.Stat` on their socket paths.
- A VMI with two local sockets produces no domain event, so the two launchers cannot overwrite each other in the domain cache.

### Functional / e2e

- Start a VMI, kill virt-handler, wait for the VMI's domain to be running, start virt-handler. VMI must remain Running.
- Start a VMI while virt-handler is down. When virt-handler starts, the VMI must be discovered and reported as Running.
- Upgrade KubeVirt (which restarts virt-handler). All running VMIs must survive with no disruption.
- Enable then disable the feature gate. Discovery returns to ghost records without killing VMs.
- Delete a VMI while virt-handler is down, then start virt-handler. Its container disk and hotplug mounts must be gone.
- Migrate a VMI away from a node, restart that node's virt-handler before it has cleaned up, and confirm the source node is left with no leftover
  mounts, network state or launcher client.
- Orphan a launcher pod from its VMI and delete the VMI. Once the pod is gone, the sweep must reclaim the mounts.

## Implementation History

N/A

## Graduation Requirements

### Alpha

- [ ] Changes guarded by the `VMIBasedLauncherDiscovery` feature gate, resolved once at startup
- [ ] `handleResync` and `handleStaleSocketConnections` discover launchers from VMI store's `ActivePods` instead of ghost records
- [ ] Ghost records are written and deleted as before, read only by the cleanup sweep, and never used to discover or manage a launcher
- [ ] Startup discovers launchers that started while virt-handler was down
- [ ] Domain `List` waits for the VMI informer to sync before deriving sockets
- [ ] At most one domain event per VMI per resync, with no event at all when a VMI has more than one local socket
- [ ] Confirmed by functional test that the cleanup sweep reclaims local state in all three cases: a VMI deleted while virt-handler was down, a VMI
      that migrated away before its source virt-handler restarted, and a launcher pod orphaned from its VMI
- [ ] Unit tests listed above pass
- [ ] Functional tests listed above pass

### Beta

- [ ] No VMI disruptions reported in alpha
- [ ] Ghost record code retained for discovery fallback when the gate is disabled
- [ ] Domain-watcher refactored to accept node-filtered VMI stores (vmiSourceInformer + vmiTargetInformer) instead of the global vmiInformer store

#### On-By-Default Readiness

- Zero reports of VMIs killed on upgrade with the gate enabled
- Startup time measured and documented for nodes with 100+ VMs
- Release note states that enabling the gate requires a virt-handler restart, since the gate is resolved at startup and the DaemonSet does not roll on
  a configuration change

### GA

- [ ] No outstanding functional or reliability gaps
- [ ] Feature has been on-by-default for at least one minor release with no regressions
- [ ] Ghost record discovery removed from the codebase (gate locked on). The record itself and the cleanup sweep stay
