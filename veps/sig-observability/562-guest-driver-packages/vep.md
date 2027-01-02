# VEP #562: Guest Driver Package Metrics

> **Reviewing for kubevirt/kubevirt?** Read
> [kubevirt/kubevirt Changes](#kubevirtkubevirt-changes) and nothing else.

## VEP Status Metadata

### Target releases

This VEP extends [VEP #385](../385-guest-device-info/vep.md) and defines no feature gate of its
own, so it tracks no target versions here. It ships at the maturity of the pipeline VEP #385
extends, see
[VEP #143's target releases](../143-monitoring-stack-separation/vep.md#target-releases).

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [ ] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [x] (R) Alpha target version is explicitly mentioned and approved: tracked by VEP #143
- [x] (R) Beta target version is explicitly mentioned and approved: tracked by VEP #143
- [x] (R) GA target version is explicitly mentioned and approved: tracked by VEP #143

## Overview

VEP #385 reports the driver bound to each VirtIO device of a Windows VM. A Windows guest can also
hold driver packages that no present device uses: drivers for devices that are absent or not yet
attached, older copies left in the Driver Store after an upgrade, and drivers of the hypervisor a
VM was migrated from. This VEP reports those packages, and alerts on outdated or unwanted ones.

Minimum versions and unwanted packages are policy decisions KubeVirt cannot make, so both come
from the mapping VEP #385 introduced, supplied by the distributor or administrator. Upstream
supplies none, so neither alert can fire on a default installation.

## Motivation

- A driver whose device is not attached today is used as soon as the device is: hotplug, a new
  disk bus, a changed network model. An outdated package then goes into use without warning, and
  the device metric of VEP #385 cannot see it beforehand
- VEP #385's device metric covers only VirtIO and QEMU devices, because the guest agent's device
  query filters on their vendor IDs. Drivers of any other vendor are not visible at all, whether
  their device is attached or not
- Windows VMs migrated from another hypervisor sometimes keep leftovers of guest tools and
  drivers. They can cause driver conflicts and service failures, and are found one incident at a
  time

QEMU adds `guest-get-driver-packages` for this purpose
([qga: Add Windows driver information commands](http://patchwork.ozlabs.org/project/qemu-devel/list/?series=540361),
QEMU 12.0), and VEP #143's pipeline already collects guest agent data of this kind.

Upstream status: under review on qemu-devel as series 540361 (v7). The version gate and field table
assume it lands in QEMU 12.0 with the fields above; both are updated if it lands in a later release
or with different fields.

## Goals

- INF name, version and vendor are queryable from Prometheus for every out-of-box driver package a
  Windows VM reports
- VMs where no installed package of a driver reaches its minimum version are identified per driver
  and per Windows release
- VMs carrying an unwanted package are identified per package, by vendor or by INF name
- Minimum versions and unwanted packages are supplied and revised as data at runtime, in the
  mapping that already holds the device minimums of VEP #385
- Windows VMs that cannot report packages are distinguishable from VMs that report no outdated or
  unwanted ones
- No metric, rule or alert of VEP #385 changes

## Non Goals

- **Removing drivers or packages from guests.** KubeVirt does not manage software inside a guest.
  Migration tooling removes other hypervisors' guest tools at import time.
- **Inbox drivers.** Drivers shipped with Windows are not in the out-of-box package list. VirtIO
  drivers and other hypervisors' guest tools drivers are out-of-box.
- **Whether a driver is loaded.** Packages carry no runtime state. The device metric of VEP #385
  covers the drivers bound to devices.
- **Drivers installed only as services.** An installer can register a driver service without
  staging a package, as older guest tools installers did. Such drivers are not in the package
  list; `guest-get-driver-services` can cover them later, see Alternatives.
- **Registry and file residue of uninstalled software.** The guest agent does not report it.
- **Linux guests.** The command is Windows-only.

## Definition of Users

- **VM owners** running Windows VMs
- **Cluster administrators** running Windows VMs migrated from other hypervisors
- **Vendors distributing KubeVirt**, who ship the observability stack and the mapping with their
  product

## User Stories

- As a cluster administrator, I want to know which VMs hold an outdated VirtIO driver package even
  if the matching device is not attached, so that an update covers every driver before it is used.
- As a VM owner, I want an alert when my VM holds no current package of a driver, so that I can
  update it without checking the Driver Store myself.
- As a cluster administrator who migrated a Windows fleet from another hypervisor, I want to see
  which VMs still carry leftover guest tools or drivers, so that I can remove them before they
  cause a failure.
- As a cluster administrator, I want VMs that could not be checked reported apart from clean VMs,
  so that a missing guest agent command is not mistaken for a clean guest.
- As a vendor distributing KubeVirt, I want to ship one list of minimum driver versions that
  covers both bound drivers and installed packages.

## Repos

| Repo | Carries |
|---|---|
| [kubevirt/kubevirt](https://github.com/kubevirt/kubevirt) | One more guest agent category on the stats path VEP #143 defines |
| [kubevirt/kubevirt-observability-controller](https://github.com/kubevirt/kubevirt-observability-controller) | Package metrics, mapping schema `v1alpha3`, recording rules and alerts |
| [kubevirt/hyperconverged-cluster-operator](https://github.com/kubevirt/hyperconverged-cluster-operator) | Shipped mapping moved to `v1alpha3` |
| [kubevirt/monitoring](https://github.com/kubevirt/monitoring) | Runbooks |

## kubevirt/kubevirt Changes

The package payload crosses the repository boundary as an opaque field and is parsed in
`kubevirt-observability-controller`.

### QEMU Guest Agent Command

`guest-get-driver-packages`, Windows-only, added in QEMU 12.0. It returns the out-of-box
driver packages in the Windows Driver Store, enumerated through DISM:

| Field | Meaning |
|---|---|
| `published-name` | Published INF name, e.g. `oem12.inf` |
| `original-name` | Base name of the original INF file, e.g. `netkvm.inf`. Optional |
| `version` | Four-part version from the INF `DriverVer` entry |
| `vendor` | Package provider from the INF. Optional |
| `date` | Driver date from the INF `DriverVer` entry. Optional, not used |
| `class` | Driver class from the INF. Optional, not used |

### Data Path

`guest-get-driver-packages` becomes another guest agent category on the collection path VEP #143
defines, cached like `guestGetDevices`. The contract change is one request field and
one response field, both named `guestGetDriverPackages`; collection, caching, aggregation,
transport and scrape are unchanged.

The package list changes only when drivers are installed or removed, so the command takes the
longest time-to-live the pipeline defines for cached agent data: 30 minutes.

Any error the guest agent itself returns, such as `CommandNotFound` or a DISM error, yields an empty
payload and a successful response, cached for the time-to-live
([kubevirt/kubevirt#19632](https://github.com/kubevirt/kubevirt/pull/19632)). Errors the agent did
not produce, such as a timeout or an unresponsive agent, are not cached as a result and take
[VEP #143's error path](../143-monitoring-stack-separation/vep.md#an-agent-that-hangs).

### Scale Impact

| Interaction | Type | Originating component | Frequency | Change |
|---|---|---|---|---|
| Stats fetch from each virt-launcher | gRPC, node-local socket | virt-handler | once per VMI per poll | unchanged count; response grows by one field |
| `guest-get-driver-packages` on the guest agent | guest agent command | virt-launcher | once per Windows VM per 30 minutes; on timeout, every poll until [kubevirt/kubevirt#20367](https://github.com/kubevirt/kubevirt/pull/20367) adds a backoff | **new**, bounded by the command's time-to-live unless it times out |

- Response growth is ~100 bytes per package, a few KB per Windows VMI per poll. Linux VMIs add
  nothing
- libvirt's agent timeout and virt-handler's `GetVMStats` deadline are both 5 seconds, the latter
  shared by all categories. A call exceeding them drops the VMI's whole stats response and keeps the
  guest agent busy, so guest agent probes, fsfreeze and status polling fail until it finishes. The
  checklist below gates on this

### Existing VMs Across an Upgrade

A VM running across the upgrade reports no package data until it is live-migrated or restarted
onto a new virt-launcher. No VMI spec or status field changes.

### Testing

Functional, in the Windows lane:

- A Windows VMI with a guest agent implementing the command carries a `guestGetDriverPackages`
  payload listing its VirtIO driver packages

Caching and agent error handling are already covered by unit tests shared by all categories. The
risk specific to this command is its duration, which the measurement in [Scale](#scale) covers.

### Checklist

Required before the category ships, at whichever maturity VEP #143 has then.

- [ ] `guest-get-driver-packages` added as a VMStatsCollector category, end to end
- [ ] [kubevirt/kubevirt#20367](https://github.com/kubevirt/kubevirt/pull/20367) merged, so a
      timed-out call is not retried every poll
- [ ] VEP #143's non-blocking `GetVMStats` merged, if the first call measured in [Scale](#scale)
      takes over 5 seconds, the `GetVMStats` budget shared by all categories
- [ ] Windows lane image rebuilt with a guest agent that implements the command
- [ ] Windows lane test asserting a Windows VMI's stats response carries package data

## Design

Everything from here to the end of this document is `kubevirt-observability-controller`, apart from
the shipped mapping in `hyperconverged-cluster-operator` and the runbooks in `kubevirt/monitoring`.

### Request Policy

The controller requests `guestGetDriverPackages` for every VMI whose guest OS family is Windows and
whose reported guest agent version is 12.0 or newer, the QEMU release that introduced the command,
as VEP #143 does for `guest-get-devices`.

The category maps to the package metric below, so an allowlist that leaves it out stops the
command from being requested. The package metric, its reference metrics, rules and alerts form a
new group, `guest-driver-packages`. It is used with VEP #385's `guest-drivers` group, which
reports a rejected mapping.

### Package Metric

**Name:** `kubevirt_vmi_guest_driver_package_build_number`

**Type:** Gauge, one sample per published package per VM, whether the mapping lists it or not.

**Labels:**

| Label | Example | Source |
|-------|---------|--------|
| `node`, `namespace`, `name`, `kubernetes_vmi_label_*` | `worker-1`, `default`, `win-vm-1` | stamped on every VMStatsCollector series |
| `inf_name` | `netkvm.inf` | `original-name`, lower-cased |
| `published_name` | `oem12.inf` | `published-name` |
| `driver_version` | `100.103.104.30200` | `version` |
| `vendor` | `example virtio vendor` | `vendor`, lower-cased |
| `guest_os_version_id` | `2022` | the VMI's reported guest OS version |

**Value:** The build number of `driver_version`, the last of its four components, as defined by
[VEP #385](../385-guest-device-info/vep.md#driver-build-number).

- `inf_name` and `vendor` match mapping entries case-insensitively. A missing field yields an
  empty label
- The guest agent reaches the host over virtio-serial, so a VM where the command works reports at
  least the virtio-serial driver package. A Windows VM without package series was not assessed:
  its guest agent lacks the command, the command failed, or it has reported no data yet. Neither
  was a VM whose packages lack `guest_os_version_id`

### Mapping Schema `v1alpha3`

The ConfigMap `kubevirt-guest-device-drivers-config` keeps its name, location, watch and
`drivers.yaml` key from VEP #385. Its schema becomes `v1alpha3`, which keys minimum versions by
driver and adds unwanted packages:

- `drivers[]`: one entry per driver, with
  - `name`: required, informational
  - `deviceIDs`: optional list, matched against `device_id` of VEP #385's device metric
  - `infName`: optional, matched against `inf_name`
  - `minimum[]`: required, one `driverVersion` per `guestOSVersionID`
- `unwantedPackages[]`: each entry sets exactly one of `vendor` or `infName`

Validation, on top of VEP #385's:

- Every driver sets `deviceIDs`, `infName` or both
- An `infName` or device ID belongs to at most one driver
- A driver has at most one minimum per `guestOSVersionID`, and every `driverVersion` has a build
  number
- `vendor` and `infName` are non-empty
- `drivers` and `unwantedPackages` are optional and may be empty; such a mapping is valid and emits
  no reference metrics

Package minimums compare build numbers, so they carry the numbering assumption of
[VEP #385](../385-guest-device-info/vep.md#driver-build-number): a mapping lists only drivers from
one stream whose last version component orders builds.

The controller accepts only `v1alpha3`, and the distributor ships the `v1alpha3` mapping with the
controller. From the release this VEP ships in, `v1alpha3` only gains optional fields. A change that
alters the meaning or validity of an existing mapping takes a new version, accepted alongside
`v1alpha3`.

### Reference Metrics

All are gauges emitted by the controller from the mapping alone.

| Metric | Value | Labels | One series per |
|---|---|---|---|
| `kubevirt_guest_device_driver_minimum_build_number` | build number | `device_id`, `guest_os_version_id`, `driver_version`, `device_name` (from `name`) | device ID and Windows release of a driver with `deviceIDs` |
| `kubevirt_guest_driver_package_minimum_build_number` | build number | `inf_name` (lower-cased), `guest_os_version_id`, `driver_version`, `driver` (from `name`) | Windows release of a driver with `infName` |
| `kubevirt_guest_driver_package_unwanted_info` | `1` | `vendor`, `inf_name` (both lower-cased, the one not set empty) | unwanted entry |

The first is VEP #385's reference metric with its name, labels and value unchanged, so VEP #385's
recording rule and alert read the new schema as they read the old one.

### Recording Rules and Alerts

`vmi:kubevirt_vmi_guest_driver_package_build_number:max` yields one series per (VMI, INF,
Windows release) whose highest installed build is below the minimum, valued at that build:

```promql
(
  max by (namespace, name, inf_name, guest_os_version_id) (
    kubevirt_vmi_guest_driver_package_build_number
  )
  < on (inf_name, guest_os_version_id) group_left
  max by (inf_name, guest_os_version_id) (
    kubevirt_guest_driver_package_minimum_build_number
  )
)
unless on (namespace, name)
kubevirt_vmi_guest_driver_package_build_number{inf_name=""}
```

A current package next to older copies of the same driver keeps the VM clean. A driver the mapping
does not list, or a VM reporting no `guest_os_version_id`, matches nothing. A VM reporting a
package without `original-name` is not assessed for outdated packages, since the package cannot be
tied to a driver and may be its current copy.

`vmi:kubevirt_vmi_guest_driver_package_unwanted:info` yields one series per unwanted package per
VMI:

```promql
max by (namespace, name, inf_name, published_name, driver_version, vendor) (
    kubevirt_vmi_guest_driver_package_build_number
  and on (vendor)
    kubevirt_guest_driver_package_unwanted_info{vendor!=""}
  or
    kubevirt_vmi_guest_driver_package_build_number
  and on (inf_name)
    kubevirt_guest_driver_package_unwanted_info{inf_name!=""}
) * 0 + 1
```

The `!=""` filters keep an entry from matching packages that report no vendor or INF name.

- `max by` on the outdated rule's reference side, and `and` in the unwanted rule, tolerate
  duplicate reference series, so multiple controller replicas cannot abort either rule
- `max by` strips `node` and every `kubernetes_vmi_label_*`, so the series cannot inherit
  user-defined cardinality

Alerts, with the `vm` label added like every VM alert:

| Alert | Expr | For | `severity` | `operator_health_impact` |
|---|---|---|---|---|
| `OutdatedGuestDriverPackages` | `vmi:kubevirt_vmi_guest_driver_package_build_number:max{namespace!=''}` | `1h` | `warning` | `none` |
| `UnwantedGuestDriverPackages` | `count by (namespace, name) (vmi:kubevirt_vmi_guest_driver_package_unwanted:info{namespace!=''})` | `1h` | `warning` | `none` |

`OutdatedGuestDriverPackages` fires per VMI and driver; its `description` names the VM, the INF and
its highest installed build. `UnwantedGuestDriverPackages` fires once per VMI with the number of
unwanted packages as its value; its runbook lists them from the recording rule and points at the
removal path for their vendor.

A cluster-scoped alert in VEP #385's `guest-drivers` group fires while a mapping is rejected, so a
rejected mapping, such as a `v1alpha2` mapping after the upgrade, does not silence the outdated
alerts unnoticed:

| Alert | Expr | For | `severity` | `operator_health_impact` |
|---|---|---|---|---|
| `InvalidGuestDriverMapping` | `max(kubevirt_guest_device_driver_config_invalid) == 1` | `10m` | `warning` | `none` |

`OutdatedGuestDeviceDrivers` stays as VEP #385 defines it. The two outdated alerts report
different conditions: the driver bound to a device is outdated, and no installed package of a
driver is current. Both can fire for one VM.

### Risks and Mitigations

| Risk | Mitigation |
|---|---|
| **Operational.** Raising a minimum or adding an unwanted entry can alert every affected VM at once | The `1h` `for` duration and Alertmanager grouping, as for VEP #385 |
| **Correctness.** Provider names are not unique to a product: a vendor can publish guest tools drivers and unrelated drivers under one provider, change its provider name between releases, or use several spellings at once | Unwanted entries match by INF name as well as by exact provider string; a provider entry needs every spelling in use |
| **Operational.** The guest agent runs one command at a time, and DISM keeps running in the guest after the command times out, so other agent commands for that VM fail until it finishes | Failed calls back off, and a first call over 5 seconds requires the non-blocking `GetVMStats`, see [Checklist](#checklist). The category does not ship if later calls also approach the guest agent command timeout, see [Scale](#scale) |
| **Operational.** An intermittent command failure clears a VM's package series until the next successful run, which resets the `for` duration of both alerts | A VM failing persistently shows as not assessed, see API Examples |
| **Security.** The package inventory, including third-party software, is disclosed to anyone who can read the metrics | Not a new class of exposure: `kubevirt_vmi_guest_os_info` and VEP #385's device metric report guest software through the same endpoint under the same controls |

## API Examples

### Metric Output

```
kubevirt_vmi_guest_driver_package_build_number{
  node="worker-1", namespace="default", name="win-vm-1",
  inf_name="netkvm.inf", published_name="oem5.inf",
  driver_version="100.95.104.26200", vendor="example virtio vendor",
  guest_os_version_id="2022"
} 26200
kubevirt_vmi_guest_driver_package_build_number{
  node="worker-1", namespace="default", name="win-vm-1",
  inf_name="exampledrv.inf", published_name="oem8.inf",
  driver_version="2.1.0.0", vendor="example corp.",
  guest_os_version_id="2022"
} 0
```

### Example PromQL Queries

Windows VMs not assessed:
```promql
kubevirt_vmi_guest_os_info{os_id="mswindows"}
unless on (namespace, name)
kubevirt_vmi_guest_driver_package_build_number{guest_os_version_id!=""}
```

### Mapping

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: kubevirt-guest-device-drivers-config
  # the controller's own namespace; this is the default kustomize deployment
  namespace: virt-observability-controller-system
data:
  drivers.yaml: |
    version: v1alpha3
    drivers:
      - name: NetKVM
        infName: netkvm.inf
        deviceIDs: ["1041"]
        minimum:
          - guestOSVersionID: "2022"
            driverVersion: "100.103.104.30200"
    unwantedPackages:
      - infName: exampledrv.inf
```

With this mapping, `win-vm-1` above fires both package alerts: `netkvm.inf` build `26200` is its only
NetKVM package and below `30200`, and `exampledrv.inf` is unwanted. A NetKVM device bound to a
driver below `30200` also fires `OutdatedGuestDeviceDrivers`.

Prefer `infName` entries for unwanted packages: INF names stay stable across guest tools releases,
while provider names may change.

## Alternatives

The collection-side alternatives of VEP #385 apply unchanged.

| Option | Rejected because |
|---|---|
| Emit only packages the mapping lists, by INF or vendor | Bounds series to what is configured, but emits nothing on a default installation and hides unlisted drivers, including residue from a vendor not listed yet. Remains the fallback if scale testing exceeds the bound in Series Counts |
| Extend VEP #385's device metric with package data | Packages carry no PCI device ID and devices no INF name, so the two cannot be joined per driver |
| Use `guest-get-driver-services` for loaded state | Returns every kernel driver service, inbox ones included, hundreds per VM, and needs a filter in the data path. Can be added later for non-PnP drivers. Current guest tools installers stage their drivers, non-PnP ones included, as packages, so services add only service-only leftovers of older installs |

## Does it belong to core KubeVirt?

Only the guest agent category does: it reaches the guest through virt-launcher, the one component
with access to the guest agent, on the path VEP #143 defines for exactly this. Metrics, mapping,
rules and alerts live in `kubevirt-observability-controller`, next to VEP #385's.

## Scalability

### API and Call Interactions

The virt-launcher and guest agent interactions are in [kubevirt/kubevirt Changes](#scale-impact).
The mapping watch is VEP #385's.

### Series Counts

- One series per out-of-box package per Windows VM. A virtio-win installation contributes one
  package per driver, about 15; older copies after upgrades and drivers of other vendors add to
  that. If more than 50 package series per Windows VM are reported at the 95th percentile, the
  package metric emits only packages the mapping lists, plus the virtio-serial package
  (`vioser.inf`) so a VM where the command works stays assessed
- Reference metrics: one series per mapping entry and Windows release, tens in practice
- Both recording rules are filters, bounded by outdated and unwanted packages, near zero in a
  healthy fleet

## Update/Rollback Compatibility

### Enablement on Upgrade

The category is requested once the controller is upgraded. Windows VMs report packages as they
move to a new virt-launcher and as their guest agent gains the command. With no mapping: package
series, empty recording rules, no alert able to fire.

A `v1alpha2` mapping is rejected after the upgrade, which leaves VEP #385's alert without minimums
until the mapping is moved to `v1alpha3`; `InvalidGuestDriverMapping` fires until then. The
distributor ships the `v1alpha3` mapping with the controller; an administrator-written mapping is
moved by hand:

- `version: v1alpha2` becomes `version: v1alpha3`
- Each `devices[]` entry becomes a `drivers[]` entry with `name` set from `deviceName`,
  `deviceIDs` set to a list holding its `deviceID`, and `minimum` unchanged

```yaml
# v1alpha2
version: v1alpha2
devices:
  - deviceID: "1041"
    deviceName: "VirtIO network device"
    minimum:
      - guestOSVersionID: "2022"
        driverVersion: "100.103.104.30200"
# v1alpha3
version: v1alpha3
drivers:
  - name: "VirtIO network device"
    deviceIDs: ["1041"]
    minimum:
      - guestOSVersionID: "2022"
        driverVersion: "100.103.104.30200"
```

### Rollback

KubeVirt does not support rolling a cluster back. The feature writes no state and adds no VMI
field.

## Functional Testing Approach

### The Happy Path

A Windows VM with a guest agent implementing the command reports its packages, one series per
package appears, and a mapping with a minimum above one package's build and an unwanted entry for
another fires `OutdatedGuestDriverPackages` and `UnwantedGuestDriverPackages` for that VM and
nothing else.

| Segment | Tier | Covers |
|---|---|---|
| Payload to package series | unit | A captured response parses into the expected label sets, build values and series count; an empty payload yields nothing |
| Package series plus mapping to firing alerts | rule tests (promtool) | Over synthetic series, see below |
| Mapping to reference metrics | functional, Linux guests | Applying, mutating and deleting a `v1alpha3` mapping is reflected in all three reference metrics |

### Edge and Regression Cases

Unit:

- Each validation rule of [Mapping Schema `v1alpha3`](#mapping-schema-v1alpha3), and a `v1alpha2`
  mapping, is rejected, the previous mapping retained, and the invalid-config gauge set
- A `v1alpha3` mapping without `drivers` and `unwantedPackages` is accepted, emits no reference
  metrics, and leaves the invalid-config gauge at `0`

Rule tests (promtool):

- Only an older build of a driver: fires. An older copy next to a current one: does not
- An older copy next to a package with an empty `inf_name`: does not fire
- An equal or newer build, a driver not listed, a Windows release not listed: do not fire
- A package matched by vendor, and one matched only by INF name: fire once each; a package
  matched by both: fires once; a package whose provider and INF are both unlisted: does not
- Duplicate reference series from multiple controller replicas do not abort either rule
- VEP #385's device rule fires unchanged against the reference metric derived from `deviceIDs`
- `InvalidGuestDriverMapping` fires while the invalid-config gauge is `1` on any replica, and not
  while it is `0`

Functional, against a cluster with Linux guests only:

- No package series are produced, and every other VMStatsCollector metric is still
  reported

## Implementation History

- 2026-12-04: VEP created: [#563](https://github.com/kubevirt/enhancements/pull/563)

## Graduation Requirements

### Alpha

N/A - this VEP ships at the maturity of VEP #143, see Target releases.

### Beta

Everything below is required before this VEP ships, at whichever maturity VEP #143 has then, and
graduates with VEP #143.

kubevirt/kubevirt-observability-controller:

- [ ] Request policy, package metric, mapping schema `v1alpha3`, package minimum and unwanted
      reference metrics, recording rules and alerts, per Design, with promtool tests
- [ ] Unit and functional tests, per Functional Testing Approach
- [ ] Example mapping in the docs, including unwanted entries by vendor and by INF name,
      recommending `infName` over `vendor`
- [ ] Operator documentation: Windows-only, guest agent requirement, finding VMs not assessed

kubevirt/hyperconverged-cluster-operator:

- [ ] Shipped mapping moved to `v1alpha3` in the same release as the controller

kubevirt/monitoring:

- [ ] `OutdatedGuestDriverPackages`, `UnwantedGuestDriverPackages` and `InvalidGuestDriverMapping`
      runbooks merged, the latter including the `v1alpha2` to `v1alpha3` migration

#### On-By-Default Readiness

- [ ] With no mapping, neither alert can fire
- [ ] A Linux-only cluster shows no package series and no regression in any other VMStatsCollector
      metric
- [ ] Disabling the `guest-driver-packages` group removes the package metric, its rules and
      alerts, and stops the command from being requested, while `guest-drivers` keeps working

#### Scale

- [ ] Package series per Windows VM measured on representative guests, including a VM migrated
      from another hypervisor, against the bound in Series Counts
- [ ] DISM enumeration duration and the time it holds the guest agent measured on representative
      guests, separately for the first call after guest agent start, which initializes DISM,
      against the 5 second guest agent command timeout and `GetVMStats` budget, and added to
      VEP #143's per-command justification

### GA

- [ ] Feedback gathered on the package labels and the unwanted-package matching
- [ ] Mapping schema promoted to `version: v1`
