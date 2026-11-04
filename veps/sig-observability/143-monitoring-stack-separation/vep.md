# VEP #143: Monitoring Stack Separation via Hybrid Architecture

## VEP Status Metadata

### Target releases

<!--
A PR must update this section during the planning phase of a given release in order to track it.
PRs that will not update the VEP during the planning phase will not be able to graduate the
VEP by creating a code PR to kubevirt/kubevirt to bump the phase in-code.

Please avoid targeting future releases in this section. Only capture the upcoming release.
For example, during the planning phase for version v1.123, do **not** target beta for v.124 in advance.
-->

- This VEP targets alpha for version: v1.9
- This VEP targets beta for version:
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [x] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [x] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

This proposal introduces a new `kubevirt-observability-controller` component
that consolidates monitoring concerns currently scattered across
`virt-controller`, `virt-handler`, and `virt-launcher`. The controller takes
ownership of cluster-state metrics generation, recording rules/alerts
management, and exposes a clear separation boundary between the KubeVirt control
plane and its monitoring stack.

To achieve this goal, this proposal refactors the gRPC interface between
`virt-handler` and `virt-launcher` to consolidate the many separate monitoring
RPCs into a unified, more flexible `GetVMStats` call, significantly
reducing per-scrape round-trips and allowing more flexibility in what data is
collected.

## Motivation

KubeVirt's monitoring capabilities have grown organically inside core components.
This creates several problems:

- **Tight coupling**: Metric registration, recording rules, and alerting logic are embedded
  in `virt-controller` and `virt-handler`, making it impossible to evolve them independently
  or ship monitoring fixes without a full KubeVirt release.

- **Excessive gRPC round-trips**: Every Prometheus scrape triggers many individual gRPC calls
  per VMI between `virt-handler` and `virt-launcher`, which hurts performance at scale and
  increases latency for scrape targets.

- **Rigid data model**: Each existing RPC has a fixed request/response shape with its own
  parsing logic, making it difficult to collect additional libvirt or guest agent fields.

- **Unclear ownership**: Recording rules and alert definitions live alongside operational
  controller logic, complicating code review, testing, and on-call responsibility boundaries.

Separating monitoring into a dedicated component in a separete repository with a
unified gRPC interface addresses all of these concerns, simplifying the overall
approach, giving more flexibility to evolve what data is collected and how it is
parsed, and preserving backward compatibility with existing deployments.

### Background

This proposal follows up on the monitoring code refactor introduced in
[kubevirt/community#219](https://github.com/kubevirt/community/pull/219), which
proposed a code refactor for the monitoring logic in all KubeVirt components. The
goal was to have a consistent monitoring package, a code structure that is easy to
maintain and evolve, while moving closer to the Kubernetes metric implementation style.

That effort recognized it was important to separate monitoring logic from
business logic to make the codebase more modular, readable, and maintainable,
reducing complexity, lowering the risk of introducing errors, and allowing each
component to be tested independently.

With that foundation in place, the work proposed here becomes significantly
simpler. The monitoring logic is already isolated in dedicated `pkg/monitoring`
directories with consistent patterns, the shared library handles metric
registration, documentation generation, and linting, and the monitoring code
across components follows a uniform structure. This proposal builds on that
foundation by taking the next logical step: extracting the already-separated
monitoring code into its own independently deployable component and
consolidating the gRPC data collection interface.

## Goals

- Introduce a `kubevirt-observability-controller` that generates cluster-state metrics from
  VM/VMI resource specs and status using Kubernetes informers.
- Move recording rules and alert management out of `virt-controller` into the new component.
- Consolidate the many existing monitoring gRPC RPCs into a unified `GetVMStats` RPC
  between `virt-handler` and `virt-launcher`, significantly reducing per-VMI round-trips.
- Simplify the approach for collecting and parsing monitoring data so that adding new libvirt
  domain fields or guest agent data does not require new RPCs or dedicated scrapers.
- Provide flexibility to evolve the monitoring data model.
- Maintain backward compatibility.

## Non Goals

- Replacing Prometheus as the metrics backend or introducing alternative monitoring systems.
- Changing the metrics exposition format (still OpenMetrics / Prometheus text format).
- Migrating non-monitoring concerns out of `virt-controller` or `virt-handler`.

## Definition of Users

- **Cluster administrators**: configure and operate KubeVirt monitoring, set up alert routing,
  and manage Prometheus scrape targets.
- **Platform engineers**: integrate KubeVirt metrics into broader observability stacks
  (Grafana dashboards, alerting pipelines, SLO frameworks).
- **KubeVirt developers**: contribute to monitoring features without needing to modify core
  control-plane components.

## User Stories

- As a cluster administrator, I want monitoring changes to be shipped and updated independently
  from the KubeVirt control plane so that I can receive monitoring fixes without a full
  KubeVirt upgrade.
- As a platform engineer, I want a single, well-documented source of cluster-state VM metrics
  so that I can build reliable dashboards without depending on internal `virt-controller`
  implementation details.
- As a KubeVirt developer, I want monitoring code to live in a separate component with clear
  interfaces so that I can contribute monitoring improvements without risk of breaking
  control-plane logic.

## Repos

- kubevirt/kubevirt
- kubevirt/kubevirt-observability-controller

## Design

The proposal has three pillars:

1. **kubevirt-observability-controller**: a new component for cluster-state metrics and rule
   management.
2. **Unified Monitoring gRPC**: a consolidated RPC that replaces the many per-VMI calls
   with a simpler, more flexible approach.
3. **Recording rules and alerts migration**: relocating rule/alert definitions and lifecycle
   management to the new controller.

### 1. kubevirt-observability-controller

An external HA Deployment (with leader-elected replica), deployed and managed independently
from `virt-operator`. It is **not** part of the core KubeVirt installation and has its own
release lifecycle.

**Responsibilities:**

| Concern | Current Owner | New Owner |
|---|---|---|
| Cluster-state VM/VMI metrics (spec & status) | virt-controller | kubevirt-observability-controller |
| Runtime VM/VMI metrics (guest agent, libvirt domain) | virt-handler | kubevirt-observability-controller |
| PrometheusRule CR management | virt-controller / virt-operator | kubevirt-observability-controller |
| Alert definitions | virt-controller / virt-operator | kubevirt-observability-controller |

**Cluster-State Metrics Generation:**

The controller uses standard Kubernetes informers (shared with a `kube_state_metrics`-style
pattern) to watch `VirtualMachine` and `VirtualMachineInstance` resources. It generates metrics
from resource specifications and status fields, replacing the metrics currently emitted by
`virt-controller`.

Examples of metrics that move:

- `kubevirt_vm_created_total`
- `kubevirt_vmi_phase_count`
- `kubevirt_vmi_vcpu_seconds`
- All VM/VMI label and annotation-derived metrics

The controller exposes a `/metrics` endpoint scraped by Prometheus.

**Runtime VM/VMI Metrics Generation:**

The controller collects runtime data (libvirt domain stats, guest agent info)
by calling the `GetVMStats` gRPC directly on each `virt-handler` pod,
bypassing `virt-api`. This mirrors how Prometheus already reaches
`virt-handler` today via the headless `kubevirt-prometheus-metrics` Service and
avoids introducing `virt-api` as a data-forwarding middleman in the
observability path.

*Discovery:* The controller uses VMI informers to determine which nodes
currently host VMIs. For each active node it resolves the corresponding
`virt-handler` pod endpoint through the headless Service and issues a
`GetVMStats` call. Nodes with no running VMIs are skipped entirely.

*Per-VMI requests:* The `GetVMStats` call lets the controller filter which VMIs
to collect from and specify the stats categories it needs on a per-VMI basis,
rather than one set applied to every VMI on the node, so it can collect different
data for different VMIs in a single call.

*Data aggregation:* Each `virt-handler` aggregates the monitoring data from
its local `virt-launcher` pods over the existing Unix-socket gRPC channel
before responding, so the controller receives one consolidated response per
node rather than per-VMI.

*Authentication:* `virt-operator` issues a dedicated client certificate for
the observability controller, signed by the KubeVirt internal CA. The
controller presents this certificate when connecting to `virt-handler`,
which already validates client certificates on its gRPC endpoint. This
keeps the controller external to the core KubeVirt installation while
reusing the existing infrastructure. The observability controller requires RBAC
permissions to read Secrets in the KubeVirt namespace so it can retrieve the
issued certificate and CA bundle. Downstream vendors may choose whether to grant
these permissions.

**Recording Rules and Alerts Management:**

The controller reconciles `PrometheusRule` CRs that contain KubeVirt's recording rules and
alert definitions. This gives it full ownership of the monitoring rule lifecycle:

- Create/update `PrometheusRule` objects on startup and when the KubeVirt CR changes.
- Remove stale rules on uninstall or configuration changes.
- Version-stamp rules to enable clean upgrades.

### 2. Unified Monitoring gRPC Refactor

#### Current Architecture

Today, monitoring data is served through many separate gRPC RPCs in `cmd.proto` (e.g.
`GetDomainStats`, `GetGuestInfo`, `GetUsers`, `GetFilesystems`, `GetDomain`, among others).
Each has its own request/response message (all requests are `EmptyRequest`), its own
serialization logic, and a dedicated scraper on the `virt-handler` side. The server
(`server.go`) delegates to `DomainManager` methods, which read from two caches
(`domainStatsCache` and `AsyncAgentStore`).

This architecture has two compounding problems:

1. **Performance**: Per Prometheus scrape, each VMI triggers multiple individual gRPC
   round-trips across the different scrapers.
2. **Inflexibility**: The current model limits what information is collected.
   Adding a new libvirt statistic or guest agent field requires defining a new proto message,
   writing a new RPC, adding a new scraper in `virt-handler`, and wiring the data through to
   the metrics endpoint, all tightly coupled to the existing parsing pipeline. This rigidity
   has led to useful data being left uncollected because the cost of plumbing it through is
   disproportionate.

#### Proposed Architecture

A new `GetVMStats` RPC consolidates monitoring queries into fewer, more flexible
calls. The caller specifies which data categories it needs via per-category
request messages. The server only serializes and returns the requested fields
from the existing caches. This drastically simplifies the approach, as new
libvirt or guest agent fields can be appended to the existing messages without
introducing new RPCs, scrapers, or parsing pipelines.

**Key properties:**

- **Selective serialization**: Only requested fields are populated in the response, avoiding
  unnecessary serialization overhead.
- **Simplified data pipeline**: One unified path for collecting, serializing, and parsing
  monitoring data replaces the per-RPC scraper model. Adding a new data source is a matter
  of appending a field to the proto messages rather than building an end-to-end pipeline.
- **Backward compatible**: Existing RPCs remain in the proto definition and continue to work.
  Callers can be migrated incrementally.
- **Extensible**: New libvirt domain fields and guest agent data can be appended to both
  `VMStatsRequest` and `VMStatsResponse` without breaking the wire format or existing
  callers.

#### Proto Changes

In `pkg/handler-launcher-com/cmd/v1/cmd.proto`:

```protobuf
service Cmd {
  // ... existing RPCs stay for backward compat ...
  rpc GetVMStats(VMStatsRequest) returns (VMStatsResponse) {}
}

// Per-category request messages. Initially empty but can be extended later
// to carry filters, pagination, or specific options without changing the
// VMStatsRequest format.
message DomainStatsRequest      {}
message GuestInfoRequest        {}
message GuestFilesystemsRequest {}
message GuestAgentRequest       {}
message GuestUsersRequest       {}
message GuestGetDevicesRequest  {}

message VMStatsRequest {
  DomainStatsRequest      domainStats      = 1;
  GuestInfoRequest        guestInfo        = 2;
  GuestFilesystemsRequest guestFilesystems = 3;
  GuestAgentRequest       guestAgent       = 4;
  GuestUsersRequest       guestUsers       = 5;
  GuestGetDevicesRequest  guestGetDevices  = 6;
  ...
}

message VMStatsResponse {
  Response response         = 1;
  string   domainStats      = 2;
  string   guestInfo        = 3;
  string   guestFilesystems = 4;
  string   guestAgent       = 5;
  string   guestUsers       = 6;
  string   guestGetDevices  = 7;
  ...
}
```

All response fields are JSON-encoded strings (consistent with the current
approach).

#### Guest Agent Categories

This VEP is the source of truth for the categories `GetVMStats` supports. Categories are added by
appending a request and a response field, as above; the collection, caching, aggregation, transport
and scrape paths are unchanged by such an addition.

`guestGetDevices` carries the output of the `guest-get-devices` agent command: driver name, version,
date and PCI device/vendor ID per device. It is Windows-only, and its payload is cached with a 30
minute time-to-live, driver information being mostly static for the life of a VM. It is added for
[VEP #385](../385-guest-device-info/vep.md), which describes the metric built on it.

An agent command the guest does not implement - `guest-get-devices` on a Linux guest, for example -
yields an empty payload and a successful response, cached for the normal time-to-live. It does not
mark the VMI's stats response unsuccessful, and it is not re-executed on every scrape.

### 3. Recording Rules and Alerts Migration

Recording rules and alert definitions are currently managed by `virt-operator` and
`virt-controller`. The migration proceeds as follows:

1. **Extract**: All `PrometheusRule` move from `virt-operator` to the
   `kubevirt-observability-controller` codebase.
2. **Reconcile**: The new controller reconciles the `PrometheusRule` CRs, ensuring they match
   the desired state on every sync loop.

## Migration Strategy

Cluster-state metrics, recording rules, and alert definitions currently owned
by `virt-controller` / `virt-operator` will migrate to
`kubevirt-observability-controller` over two release cycles, giving users time
to adopt the new component. The same two-phase approach applies to all three
concerns.

### Phase 1: Dual-emission (release N)

**Metrics:** Both `virt-controller` and `kubevirt-observability-controller`
emit the same cluster-state metrics. Users who install the new controller will
see duplicate series; they can use Prometheus relabeling or recording rules to
deduplicate if needed. This phase exists so that dashboards and alerts continue
to work regardless of whether the new controller is installed.

**Recording rules and alerts:** Both `virt-operator` and
`kubevirt-observability-controller` reconcile the same `PrometheusRule` CRs.
Because the rule content is identical, Prometheus evaluates the same
expressions regardless of which controller wrote the CR. If both controllers
are running, the last writer wins; since the rule bodies match, the outcome is
the same.

### Phase 2: Removal from core KubeVirt (release N+1)

`virt-controller` stops emitting the migrated cluster-state metrics and
`virt-operator` stops reconciling `PrometheusRule` CRs. From this release
onward, the only source for these metrics, recording rules, and alerts is the
`kubevirt-observability-controller`. Users who depend on any of these **must**
install the new controller before upgrading to this release.

### Per-command transition of Guest agent commands

Every category the controller requests turns into a command executed by
`qemu-guest-agent` inside the guest, at most once per the command's cache TTL.
KubeVirt's own agent poller in `virt-launcher` is already issuing commands on
its own schedule. A single cutover would therefore leave two independent
schedules asking the same guest for the same information, with the cost landing
inside the user's workload.

Guest agent metrics are consequently migrated **one command at a time**, over
the course of beta, and the controller only issues a command when a metric
derived from it is enabled.

Collection in `kubevirt-observability-controller` is opt-in. The
`--enable-vmstats` flag defaults to `false`. The flag also depends on
KubeVirt's `VMStatsCollector` feature gate, since `virt-handler` answers
`/v1/vmstats` with 403 while the gate is off, so a cluster that has not enabled
the gate collects nothing through this path no matter how the controller is
configured.

With collection on, `GetVMStats` requests are built per VMI from the set of
enabled metrics, so a category is only included when at least one enabled
metric is calculated from it. The enabled set comes from the
`--metrics-allowlist` supplied by whoever deploys the controller. No guest
agent command is therefore issued on behalf of a metric that is not exposed.

**The default allowlist tracks what KubeVirt publishes.** The controller's
metric groups are on by default exactly when KubeVirt does not publish their
contents itself, which is what keeps the zero-flag configuration from
double-publishing a series. That rule also runs in the other direction here:
from the release in which `virt-handler` stops emitting a metric, that metric
belongs to the controller's default selection, so a deployment that passes no
`--metrics-allowlist` keeps the series it had before the upgrade.

**Duplication, the opposite case.** The default configuration cannot produce
it because a group is off while KubeVirt publishes its contents.
It takes an allowlist widened past the default: with the gate on and the
command not yet transitioned, both emitters are live and the two series are
identical except in their target labels. The remedy
is the one Phase 1 already gives for cluster-state metrics: drop one of the two
at scrape time with a metric relabeling rule keyed on `job`.

**Names and labels are preserved.** Each transitioned metric keeps its name,
type, help text and label set, including the identity labels (`namespace`,
`name`, and `node` where `virt-handler` sets it). Renames and label changes are
out of scope for the transition.

The unavoidable exception is the Prometheus target labels. The series are
exposed by a different pod and scraped from a different endpoint, so `job`,
`instance`, `pod`, `container`, `service` and `endpoint` take different values.
A query that selects guest agent metrics by `job="kubevirt-prometheus-metrics"`
has to drop or widen that matcher.

**Per-command steps**:

1. **Verify consumers.** Identify everything in KubeVirt fed by the guest agent
   command. Metrics can be moved but `VirtualMachineInstance` status
   fields and the guest agent subresources (`/guestosinfo`, `/userlist`,
   `/filesystemlist`) cannot.
2. **Collect in the controller.** The controller implements the metrics derived
   from the command, with the same names, types and labels `virt-handler`
   emits, asserted by a test per metric. The category is not requested unless
   an enabled metric needs it.
3. **Measure.** The `VMStatsCollector` gate is cluster-wide and binary, so
   toggling it switches every command transitioned so far at once; a gate
   off/on comparison measures the aggregate, not this command. Isolation comes
   from the allowlist instead: hold the gate on and toggle only the metrics
   derived from this command in `--metrics-allowlist`, which adds or removes
   exactly its category, since requests are built from the enabled metric set.
   Three points, measured as agent round trips per guest and command latency:
   the command disabled in the controller, which is current behaviour with the
   legacy poll as the only caller; the command enabled with step 4 not yet
   done, the transient state where both callers are live and the worst case for
   the guest; and the same measurement repeated after step 4, when the
   controller is the only caller. The aggregate gate off/on comparison is still
   run, once per release, as a check on the cumulative effect rather than as
   the per-command measurement.
4. **Remove from KubeVirt.** `virt-handler` stops scraping the command's data
   from `virt-launcher` and stops emitting the corresponding metric, and in the
   same release the metric joins the controller's default selection, so a
   gate-enabled cluster running the controller with no allowlist flags sees no
   change in the series it gets. If step 1 found no other consumer,
   `virt-launcher` also drops the command from its agent poller.

**The removals stay behind the feature gate.** During beta, every command removal
will be guarded by the same `VMStatsCollector` feature gate that guards the rest
of the KubeVirt-side change, which is still in place for the whole of beta.

With the gate enabled, `GetVMStats` can be served, and the legacy poll and
`virt-handler` metric for a transitioned command are gone. With
the gate disabled, `virt-launcher` keeps its original poll and `virt-handler`
keeps emitting, for every command, transitioned or not. The removals are
therefore reversible per cluster without a downgrade, but only as a set: the
gate reverts every transitioned command at once, not one of them. Narrowing to
a single command is a controller-side operation, through
`--metrics-allowlist`. The duplication is bounded at every point in the
transition.

### Timeline summary

| Release | virt-controller metrics | PrometheusRule reconciliation (virt-operator) | kubevirt-observability-controller | Action required |
|---|---|---|---|---|
| N | Emitted | Active | Emits metrics + reconciles rules (if installed) | None: install the new controller at your convenience |
| N+1 | **Removed** | **Removed** | Sole source of metrics, rules, and alerts | Install kubevirt-observability-controller before upgrading |

### Communication plan

- Release N release notes will announce the deprecation of cluster-state
  metrics in `virt-controller` and `PrometheusRule` management in
  `virt-operator`, and recommend installing
  `kubevirt-observability-controller`.
- Release N+1 release notes will list the removal as a breaking change with
  a link to the installation guide for the new controller.
- Each guest agent command removed from `virt-handler` will be called out
  individually in that release's notes, naming the metrics affected, stating
  that the controller exposes them by default from that release, giving the
  allowlist entry for anyone who has pinned an explicit allowlist and so does
  not pick up the new default, and flagging the target-label change for
  queries that match on `job` or `pod`.

## Functional Testing Approach

- **Unit tests**: Each metric generator function is tested independently with synthetic
  VM/VMI objects. The unified gRPC handler is tested with mock `DomainManager` implementations
  to verify selective serialization.
- **Integration tests**: A test harness spins up the `kubevirt-observability-controller` with
  a fake Kubernetes API server, creates VM/VMI objects, and asserts the expected metrics are
  exposed on the `/metrics` endpoint.
- **gRPC integration tests**: A test `virt-launcher` gRPC server verifies that
  `GetVMStats` returns correct data for various flag combinations, and that the
  fallback to legacy RPCs works when the new RPC is unimplemented.
- **E2E tests**:
  - Deploy a cluster with the new controller and verify metrics appear in Prometheus.
  - Verify that `PrometheusRule` CRs are created, updated on config change, and removed on
    uninstall.
  - Perform a rolling upgrade and verify no metric gaps during the transition.
  - Verify gRPC fallback behavior during mixed-version rolling upgrades.

## Implementation Phases

1. **Proto changes**: Add `GetVMStats` RPC, `VMStatsRequest`, and
   `VMStatsResponse` messages. Regenerate Go code.
2. **virt-launcher server**: Implement the `GetVMStats` handler, delegating to existing
   `DomainManager` methods.
3. **virt-handler caller**: Update the domain stats scraper, downward metrics, and REST
   handlers to use the new RPC with version-negotiation fallback.
4. **kubevirt-observability-controller scaffold**: Create the external component
   (new binary, Deployment manifest, RBAC, ServiceAccount, and Service), managed
   outside of `virt-operator`. RBAC must include read access to Secrets in the
   KubeVirt namespace for the client certificate and CA bundle. `virt-operator`
   is extended to issue a dedicated client certificate for the controller,
   signed by the KubeVirt internal CA.
5. **Cluster-state metrics migration**: Move VM/VMI informer-based metrics from
   `virt-controller` to the new controller.
6. **Recording rules and alerts migration**: Move `PrometheusRule` reconciliation to the new
   controller.
7. **Dual-emission release (N)**: `virt-controller` continues emitting cluster-state
   metrics and `virt-operator` continues reconciling `PrometheusRule` CRs, while
   `kubevirt-observability-controller` emits the same metrics and reconciles the same
   rules. Deprecation notice published in release notes.
8. **Removal release (N+1)**: `virt-controller` stops emitting the migrated metrics and
   `virt-operator` stops reconciling `PrometheusRule` CRs. Users must install
   `kubevirt-observability-controller` to retain metrics, recording rules, and alerts.

## Scalability

### kubevirt-observability-controller

- Uses shared informers (list+watch) against the Kubernetes API server, the same pattern
  used by `kube-state-metrics`. Memory footprint scales linearly with the number of VM/VMI
  objects.
- HA with leader election. Horizontal scaling is not required because metric
  generation is CPU-light (serializing cached object state).
- `/metrics` endpoint is scraped by Prometheus at the configured interval (typically 30s).
  No additional load on the API server beyond the informer watches.

### Unified gRPC

- Significantly reduces per-VMI gRPC calls per scrape cycle regardless of how many data types
  are requested.
- Response size may increase per call since multiple data types are returned, but total bytes
  transferred remains the same (or decreases slightly due to reduced framing overhead).
- Selective serialization ensures the server only marshals requested fields.

## Update/Rollback Compatibility

<!--
Does this impact update compatibility and how?)
-->

The `kubevirt-observability-controller` is an **external** component, deployed and managed
independently from `virt-operator`. It is not part of the core KubeVirt installation, has
its own release lifecycle, and is installed/upgraded separately by the cluster administrator.
This architectural decision provides clear separation of concerns and simplifies
compatibility.

### Upgrade Scenarios

**Upgrading KubeVirt without monitoring:**

- Core KubeVirt upgrade proceeds normally.
- No metrics available (expected behavior).
- No action required.

**Upgrading KubeVirt with monitoring desired:**

- Install/upgrade `kubevirt-observability-controller` independently (it is not managed by
  `virt-operator`).
- Requires KubeVirt version with the new `GetVMStats` RPC.
- `virt-operator` must have issued the controller's client certificate.
- The controller needs RBAC access to read Secrets in the KubeVirt namespace for
  the client certificate and CA.
- Can be updated on its own release cadence without updating KubeVirt.

### Rollback Scenarios

**Rolling back core KubeVirt:**

- `kubevirt-observability-controller` is external and independently managed, so no action
    required.
- If rolling back to a version without the new `GetVMStats` RPC:
  - `virt-controller`/`virt-handler` metrics endpoints will have VM/VMI metrics again.
  - `kubevirt-observability-controller` can remain installed (but no metrics will be
    collected), or be uninstalled.

## Functional Testing Approach

<!--
An overview on the approaches used to functional test this design)
-->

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

- [ ] Feature gate `VMStatsCollector` guards KubeVirt-side code changes
  (gRPC refactor in `virt-handler`/`virt-launcher`)
- [ ] `GetVMStats` RPC implemented in `virt-launcher` and called by `virt-handler`
  with fallback to legacy RPCs
- [ ] Cluster-state metrics emitted by the new controller (subset of metrics migrated)
- [ ] Unit and integration test coverage for the new RPC and controller

### Beta

- [ ] All cluster-state metrics migrated from `virt-controller`
- [ ] Recording rules and alert management fully owned by the new controller
- [ ] E2E tests covering upgrade/rollback scenarios and gRPC fallback
- [ ] Legacy individual monitoring RPCs deprecated in documentation
- [ ] Performance benchmarks comparing per-scrape latency before and after
- [ ] Per-command guest agent transition mechanism in place: `GetVMStats`
  categories resolved from the set of enabled metrics, driven by the metric
  allowlist supplied by the deployer
- [ ] Every metric transitioned so far is in the controller's default metric
  selection from the release that removed it from `virt-handler`, with a test
  asserting the default set covers what `virt-handler` no longer emits
- [ ] Name, type and label parity between the `virt-handler` series and the
  controller series asserted per transitioned metric
- [ ] `VMStatsCollector` feature gate graduated to beta and still guarding every
  guest agent command removed from `virt-handler`, so disabling it restores the
  pre-transition behaviour

### GA

- [ ] Legacy individual monitoring RPCs removed from `virt-handler` caller code
  (proto definitions kept for wire compatibility)
- [ ] Cluster-state metrics removed from `virt-controller` and `PrometheusRule`
  reconciliation removed from `virt-operator` (release N+1);
  `kubevirt-observability-controller` is the sole source for metrics, recording
  rules, and alerts
- [ ] All in-scope guest agent commands transitioned; `virt-launcher` no longer
  polls any command kept alive solely to feed a metric
- [ ] `VMStatsCollector` feature gate removed; the guest agent command removals
  become unconditional
- [ ] Upgrade/rollback tests pass across two consecutive releases
- [ ] Documentation updated with new architecture diagrams and operator guide
