---
title: Diagnose VM storage performance issues with virtctl storage inspect
vep-number: "CNV-73537"
creation-date: "2026-12-23"
status: implementable
authors:
  - "@davmarro"
owning-sig: sig-storage
participating-sigs:
  - sig-observability
  - sig-scale
reviewers: []
approvers: []
feature-gate: ""
latest-milestone: "v1.11"
replaces: []
superseded-by: []
---

# VEP [CNV-73537](https://redhat.atlassian.net/browse/CNV-73537): Diagnose VM storage performance issues with `virtctl storage inspect`

## Overview

This VEP invites feedback from all the teams on `virtctl storage inspect` before implementation begins. We welcome examples of storage problems the proposed views might miss, comparisons that could be misleading and suggestions for improving the diagnostic workflow.

The command would help users diagnose storage performance issues and volume access failures in a virtual machine (VM). For a selected disk, users could check whether the volume is accessible and compare where requests queue or slow down across the guest, virtual disk, host and storage backend. The report would show I/O measurements alongside filesystem usage, cache settings, path health and recent errors.

For this read-only command, we propose using the standard VEP cycle as a guide and reviewing the [implementation requirements](#implementation-requirements) as a single checklist.

## Motivation

A write from an application can pass through the guest operating system, the virtual disk managed by QEMU, the host and a storage backend. Each layer can queue, cache or combine requests. A delay at any of these points can look like a slow disk to the application.

For example, a database may take longer to commit transactions because the VM has reached an I/O limit or because the backing device has slowed down. To tell these cases apart, an operator needs to match different names for the same disk and compare measurements from several tools while the problem is occurring.

## Goals

- Distinguish failures to provision, attach or mount a volume from slow I/O on an accessible disk.
- Show where requests accumulate and whether a rise in latency is visible at more than one layer.
- Reveal occasional slow operations that an average can hide and show how caching may affect the comparison.

## Non Goals

The command helps users decide where to investigate next. It does not infer a root cause, change storage settings or run a benchmark. It reads existing APIs and metrics without installing collectors or executing commands on nodes or inside guests.

## Definition of Users

VM owners need to identify the affected disk and understand what the VM is experiencing. Cluster administrators and storage operators can extend the investigation to host devices and backend volumes using their existing permissions.

## User Stories

- As a VM owner, I want to see why my VM is waiting for a volume so I can resolve a startup failure.
- As a VM owner investigating intermittent database stalls, I want to see whether individual writes or flushes take much longer than usual.
- As a cluster administrator, I want to compare the virtual disk and its backing device during the slowdown so I can decide whether to investigate the VM or the storage system first.
- As a storage operator, I want to identify the backend volume and check for path failures or recovery activity during the incident.

## Repos

[kubevirt/kubevirt](https://github.com/kubevirt/kubevirt) contains the `virtctl` command and its tests. The [KubeVirt user guide](https://github.com/kubevirt/user-guide) will describe the required permissions, available metrics and example investigations.

## Design

### Using the command

Suppose PostgreSQL commits are taking longer than usual on the VM `rhel9-db01` in the `vm-workloads` namespace. Start with the namespace to browse VMs, supply the VM name to list its disks, or select the `data` disk directly. The examples below use illustrative measurements from the same five-minute window.

```console
$ virtctl storage inspect -n vm-workloads
$ virtctl storage inspect rhel9-db01 -n vm-workloads
$ virtctl storage inspect rhel9-db01 -n vm-workloads --disk data
$ virtctl storage inspect rhel9-db01 -n vm-workloads --disk data --details
```

Use the arrow keys and `Enter` to select an item, `Backspace` to go back and `q` to quit. Redirecting output captures one plain-text report and exits.

The [storage diagnostics R&D effort (CNV-67783)](https://redhat.atlassian.net/browse/CNV-67783) produced a [table of candidate metrics, their sources and availability (CNV-70908)](https://redhat.atlassian.net/browse/CNV-70908?focusedCommentId=19504908). We used it to select the measurements shown in each view.

**Available** means an enabled API or exporter supplies the value or the inputs to calculate it. **Needs integration** means the client must correlate a separate source with the disk. **Needs export** means an API or collector must first expose the data. If the client cannot access a source or match it to the disk, it explains the gap and keeps the remaining data visible.

### Summary

The selected volume is accessible. At the virtual disk, operations average 16.25 ms with 10.40 requests outstanding. On the host, they average 1.85 ms with 1.18 requests outstanding. The slow flush is another reason to inspect writes more closely.

![Summary for the data disk on vm-workloads/rhel9-db01 showing higher latency and queue depth at the virtual disk than at the host.](images/proposed-summary.png)

| Observation | What the summary shows | Source | Availability |
| --- | --- | --- | --- |
| Volume access | Claim, binding, attachment and guest mount | Volume and Guest tabs, from Kubernetes and the guest agent | Available where reported |
| Volume publication | Confirmation that the pod can use the volume | Volume tab, from the storage driver or kubelet | Needs export |
| I/O rate and throughput | Completed operations per second (IOPS) and MiB/s | I/O and Guest tabs, from operation and byte counters | Available for the VM disk and mapped host. Other layers require their own telemetry |
| Mean latency and average queue depth | Milliseconds per operation and outstanding requests | I/O and Guest tabs, from durations, completions and queue statistics | Available for the VM disk and mapped host. Estimates carry the `est.` label |
| Slowest operation | Operation, highest populated latency range and estimated completions in that range | Latency tab, using the virtual disk histogram | Available when the histogram is exported |

### Detailed view

Press `d` to switch between the summary and the detailed view, or start with `--details`. Keys `1` through `5` switch tabs while keeping the same disk and time window.

#### 1. I/O

Reads average 1.25 ms at both layers. Writes average 20 ms at the virtual disk and 2 ms at the host, suggesting that the operator check VM limits and scheduling first. Caching, request merging and shared devices can also affect the difference between layers.

![I/O comparison of reads, writes, flushes, queue depth and activity for the virtual disk, host device and backend volume.](images/proposed-io.png)

| Metric | [Virtual disk](https://github.com/kubevirt/kubevirt/blob/main/pkg/monitoring/metrics/virt-handler/domainstats/block_metrics.go) (`kubevirt_vmi_storage_`) | [Host device](https://github.com/prometheus/node_exporter/blob/master/collector/diskstats_linux.go) (`node_disk_`) | Availability |
| --- | --- | --- | --- |
| I/O rate (IOPS) | `iops_read_total`, `iops_write_total` | `reads_completed_total`, `writes_completed_total` | Available |
| Throughput (MiB/s) | `read_traffic_bytes_total`, `write_traffic_bytes_total` | `read_bytes_total`, `written_bytes_total` | Available |
| Mean I/O latency (ms) | `read_times_seconds_total`, `write_times_seconds_total` per completion | `read_time_seconds_total`, `write_time_seconds_total` per completion | Available |
| Average queue depth (requests) | Rate of accumulated read and write time | Rate of `io_time_weighted_seconds_total` | Available, estimated on the virtual disk |
| Mean request size (KiB/op) | Bytes per completion from KubeVirt counters | Bytes per completion from node-exporter counters | Available |
| Flush rate (ops/s) | `flush_requests_total` | `flush_requests_total` | Available |
| Mean flush latency (ms) | `flush_times_seconds_total` per flush | `flush_requests_time_seconds_total` per flush | Available |

The headings give the metric prefixes. The client shows reads and writes separately, adds their rates for total IOPS and divides their combined duration by their combined completion count for mean latency. With no completions, IOPS is zero and mean latency is undefined.

Queue depth includes requests waiting and in service. Dividing accumulated I/O time by the window duration estimates virtual disk queue depth. This estimate can miss requests still in flight, so the client prefers a measured value for the same interval.

| Layer | Metric | Source | Availability |
| --- | --- | --- | --- |
| Virtual disk | Measured average queue depth (read, write, total) | QEMU `avg_rd_queue_depth`, `avg_wr_queue_depth` via libvirt | Needs export with the averaging interval |
| Virtual disk | Merged virtio-blk reads and writes (requests/s) | QEMU `rd_merged`, `wr_merged` | Needs export |
| Virtual disk | UNMAP rate (ops/s) | QEMU `unmap_operations` | Needs export |
| Virtual disk | Mean UNMAP latency (ms) | QEMU `unmap_total_time_ns` per UNMAP | Needs export |
| Virtual disk | Bytes unmapped in the window | QEMU `unmap_bytes` | Needs export |
| Host device | Discard rate (ops/s) | `node_disk_discards_completed_total` | Available |
| Host device | Mean discard latency (ms) | `node_disk_discard_time_seconds_total` per discard | Available |
| Host device | Bytes discarded in the window | Increase in `node_disk_discarded_sectors_total` × 512 | Available |
| Host device | In-flight requests | Latest `node_disk_io_now` | Available |
| Host device | Device busy time (%, optional) | Rate of `node_disk_io_time_seconds_total` × 100 | Available |
| Backend volume | IOPS and mean latency (ms) | Provider operation counts and durations per volume | Needs integration |
| Backend volume | Read/write throughput (MiB/s) and mean request size (KiB/op) | Provider bytes and completions per direction | Needs integration |
| Backend volume | Average queue depth (requests, optional) | Provider average of outstanding volume requests | Needs integration |

An exporter can obtain queue depth from libvirt’s `RdQueueDepthAvg` and `WrQueueDepthAvg` and the remaining virtual disk counters from [QEMU block statistics](https://www.qemu.org/docs/master/interop/qemu-qmp-ref.html). The client shows UNMAP and host discard separately because the host may combine or delay requests to reclaim space.

#### 2. Latency

Mean flush latency is 4 ms, but one of the 600 flushes took between one and five seconds. The distribution helps the operator spot intermittent delays and identifies their range without implying an exact maximum.

![Latency distribution showing 599 flushes within 10 ms and one in the 1–5 second range.](images/proposed-latency.png)

| Layer | Metric | Source | Availability |
| --- | --- | --- | --- |
| Virtual disk | Read, write and flush completions by latency range (ms) | `kubevirt_vmi_storage_io_latency_seconds_bucket` | Available with [KubeVirt Metrics Exporter (KME)](https://github.com/openshift-virtualization/kubevirt-metrics-exporter/blob/main/docs/metrics.md) |
| Virtual disk | Estimated count and share in the slowest populated range | Increases in adjacent histogram buckets and the operation total | Available from the same histogram |

The client matches the histogram’s `disk` label to the KubeVirt `drive` label and keeps each `operation` separate. It preserves the highest populated range, including an open-ended range. Bucket boundaries determine whether the report can distinguish delays lasting seconds from those lasting minutes.

#### 3. Volume

The client follows the disk from the VirtualMachineInstance (VMI) to its persistent volume claim (PVC) and bound persistent volume (PV). Here the claim `rhel9-db01-data` maps to `dm-3` on `worker-2`. Both paths are up and the provider reports no recovery in progress.

![Volume access, mapping from the claim to the host device, multipath state and backend health.](images/proposed-volume.png)

| Layer | Information shown | Source | Availability |
| --- | --- | --- | --- |
| Kubernetes | Active PVC | VMI `status.volumeStatus`, VM volumes or DataVolume `status.claimName` | Available |
| Kubernetes | Capacity, storage class and bound PV | PVC `status.capacity`, `spec.storageClassName` and `spec.volumeName` | Available |
| Kubernetes | Provisioning and binding state | PVC and PV phases and provisioning events | Available |
| Container Storage Interface (CSI) | Driver and volume handle | PV `spec.csi.driver` and `spec.csi.volumeHandle` | Available for CSI volumes |
| Volume access | Attachment state and last error | `CSIDriver.spec.attachRequired` and `VolumeAttachment.status` for the PV and node | Available when attachment is required |
| Volume access | Mount and attachment failures | VM launcher pod `FailedMount` and `FailedAttachVolume` events | Available while retained |
| Volume access | Mount or publication status on the node | CSI node plugin or kubelet records for the volume and pod | Needs export for positive confirmation |
| Volume access | Event history, retries, timestamps, reasons and messages | Kubernetes Events for the PVC, PV and launcher pod | Available while retained |
| Host | Node, operating system and kernel version | VMI `status.nodeName` and Node `status.nodeInfo` fields `osImage` and `kernelVersion` | Available |
| Host | Configured local path | PV `spec.local.path` or `spec.hostPath.path` | Available for local and hostPath volumes |
| Host | Device, mount or network path serving the disk | Volume and node inventory matched to `node_disk_info` for block devices | Needs integration with node inventory |
| Host | Multipath path count and underlying device states | [node-exporter](https://github.com/prometheus/node_exporter/blob/master/collector/dmmultipath_linux.go) `node_dmmultipath_device_paths` and `node_dmmultipath_path_state` | Available with the `dmmultipath` collector |
| Host | Per-path checker and device-mapper states, selection policy and timestamped failures or recoveries | `multipathd` path groups, checks and journal events | Needs export |
| Host | Device errors, resets and disconnects | Node kernel events for the mapped device | Needs export |
| Storage provider | Backend volume identity and replica locations relative to the VM node | Provider placement data matched to the CSI driver and volume handle | Needs integration |
| Storage provider | Health, degraded state, recovery or backfill progress and storage errors | Provider health metrics, recovery counters and events | Needs integration |
| Storage provider | Capacity, used space and utilization | Provider capacity and usage for the volume, pool or cluster | Needs integration |

Some drivers skip attachment. The client reports successful publication only when the storage driver or kubelet confirms it for this volume and pod.

#### 4. Guest

PostgreSQL uses `/var/lib/pgsql` on `/dev/vdb`. The guest observes 20.50 ms per write, close to the 20 ms measured at the virtual disk. The guest agent can report filesystem usage even when disk performance counters are unavailable.

![Guest view showing the XFS mount, 68% filesystem usage and read and write latency for the data disk.](images/proposed-guest.png)

| Layer | Metric or observation | Source | Availability |
| --- | --- | --- | --- |
| Guest | Disk identity | Match the VMI disk serial to the guest device in `filesystemlist` | Available with a unique guest agent match |
| Guest | Filesystem type and mount point | VMI `filesystemlist` fields `fileSystemType` and `mountPoint` | Available with the guest agent |
| Guest | Filesystem capacity, used bytes and utilization | [`kubevirt_vmi_filesystem_capacity_bytes` and `kubevirt_vmi_filesystem_used_bytes`](https://github.com/kubevirt/kubevirt/blob/main/pkg/monitoring/metrics/virt-handler/domainstats/filesystem_metrics.go) or `filesystemlist` | Available with the guest agent |
| Windows guest | IOPS and mean latency (ms) | KME `kubevirt_vmi_storage_guest_iops` and `kubevirt_vmi_storage_guest_latency_avg_seconds` | Available with KME, PowerShell and guest agent `guest-exec` |
| Windows guest | Throughput (MiB/s) | [windows_exporter](https://github.com/prometheus-community/windows_exporter/blob/main/docs/collector.physical_disk.md) `windows_physical_disk_read_bytes_total` and `windows_physical_disk_write_bytes_total` | Needs integration with guest disk identity |
| Windows guest | Average queue depth (requests) | Sample mean of `windows_physical_disk_requests_queued` | Needs integration with guest disk identity |
| Linux guest | IOPS, throughput, mean latency and average queue depth | Same `node_disk_` counters as the host, collected from [disk statistics](https://docs.kernel.org/admin-guide/iostats.html) inside the guest | Needs integration with guest disk identity |
| Guest | Disk and filesystem errors | Guest kernel logs or Windows Event Log | Needs export of guest events |

The guest view shows throughput by direction and average queue depth. It reports IOPS and mean latency separately for reads and writes and for both combined.

#### 5. Cache

The VM requests `cache=none`. QEMU reports `direct=true` and `no-flush=false`, so it bypasses the host page cache and honors flush requests. The client reports each live flag as true, false or unavailable, and never infers it from the requested mode.

![Cache settings for the guest, QEMU and host, with separate VM, node and storage pool statistics.](images/proposed-cache.png)

| Scope | Metric or setting | Source | Availability |
| --- | --- | --- | --- |
| Virtual disk | Requested cache mode | VMI [`spec.domain.devices.disks[].cache`](https://github.com/kubevirt/kubevirt/blob/main/staging/src/kubevirt.io/api/core/v1/schema.go) or the VM template equivalent | Available when specified |
| QEMU | Writeback enabled | `query-block` → `inserted.cache.writeback` | Needs export |
| QEMU | Host page cache bypassed | `query-block` → `inserted.cache.direct` | Needs export |
| QEMU | Flush requests ignored | `query-block` → `inserted.cache.no-flush` | Needs export |
| Guest disk | Write cache mode reported by the guest | Guest OS disk policy, such as Linux [`/sys/block/<device>/queue/write_cache`](https://www.kernel.org/doc/html/v5.15/block/queue-sysfs.html) | Needs export from the guest |
| Host device | Write cache mode reported by the host | Host `/sys/block/<device>/queue/write_cache` | Needs export from the node |
| Host ATA device | Hardware write cache enabled | node-exporter `node_disk_ata_write_cache_enabled` | Available when reported by udev |
| Whole VM | Reclaimable guest I/O cache (bytes) | [`kubevirt_vmi_memory_cached_bytes`](https://github.com/kubevirt/kubevirt/blob/main/pkg/monitoring/metrics/virt-handler/domainstats/memory_metrics.go) | Available when reported by the guest |
| Whole node | Cached memory and buffers (bytes) | [node-exporter](https://github.com/prometheus/node_exporter/blob/master/collector/meminfo_linux.go) `node_memory_Cached_bytes`, `node_memory_Buffers_bytes` | Available |
| Whole node | Dirty memory and memory under writeback (bytes) | node-exporter `node_memory_Dirty_bytes`, `node_memory_Writeback_bytes` | Available |
| Backend volume, pool or array | Cache capacity, used bytes and dirty bytes | Provider cache size, occupancy and dirty data gauges | Needs integration |
| Backend volume, pool or array | Read hits, misses and hit ratio (%) | Provider read hit and miss counters for the same cache | Needs integration |

VM and node memory figures cover all activity in their respective scopes. The 75% read hit ratio applies to the whole storage pool. The client calculates it from hits and misses for the same cache and leaves it undefined when there are no lookups.

### Monitoring and disk discovery

On **OpenShift**, the client discovers the [`thanos-querier` route](https://docs.redhat.com/en/documentation/monitoring_stack_for_red_hat_openshift/4.22/html/accessing_metrics/accessing-monitoring-apis-by-using-the-cli) in `openshift-monitoring` and queries its Prometheus-compatible API with the caller’s permissions. On **standalone KubeVirt**, users supply `--prometheus-url` for metrics. An explicit URL also works when the caller cannot discover the OpenShift route. The client never forwards cluster credentials to an arbitrary URL. Without monitoring, resource status and events remain visible.

The rolling window defaults to **five minutes** (`--window 5m`). Set `--window` to a positive duration such as `15m` to change how much history each refresh covers. Rates, averages and histograms use the same end time and window. The report labels instantaneous values separately and distinguishes insufficient samples from zero activity.

For a running VM, the client reads the VMI to identify the current node and volume. For claim-backed disks it follows the PVC to the bound PV. For a stopped VM, it shows the template and retained events.

Host device selection is automatic. The client needs a reliable link between the volume and the device, such as a node inventory mapping the volume to the major and minor numbers in `node_disk_info` on that node. [VolumeAttachment status](https://kubernetes.io/docs/reference/kubernetes-api/config-and-storage-resources/volume-attachment-v1/) can confirm attachment but does not guarantee a device name. If the mapping is ambiguous or unavailable, or a network volume has no local device, the report explains why the host comparison is absent. Host counters include every workload using that device.

We propose no dedicated cluster feature gate. The client only reads data the caller can already access, changes no cluster state and stops querying on exit.

### Proof of concept

The [prototype](https://github.com/davmarro/kubevirt/tree/0ac30f4b13c45ffaaeff0a35137a8d81667e4173/pkg/virtctl/storage) demonstrated that comparing VM and host measurements can help distinguish two causes of slow reads. These captures come from recorded lab runs using an explicit monitoring URL, a manually verified device mapping and four detail tabs. Automatic discovery, the Cache tab and additional data sources are part of the proposed design.

**Virtual disk IOPS limit.** With a limit applied in QEMU, reads slowed at the VM disk while the host queue stayed nearly empty. This points the operator toward the virtualization layer.

![Prototype summary with a QEMU IOPS limit. The virtual disk slowed down while the host queue stayed nearly empty.](images/poc-qemu-limit.png)

| Measurement | VM disk `data` | Host `vdb` |
| --- | ---: | ---: |
| Read IOPS | 85.99 | 78.45 |
| Mean read latency | 13.28 ms | 0.74 ms |
| Average queue depth | Not shown | 0.06 requests |

**Host read delay.** With a delay on the backing device, mean read latency rose at both layers for the same request size. The five-minute window includes requests completed before the delay began.

![Prototype I/O tab with an injected host delay. Both the VM disk and the backing device show increased read latency.](images/poc-storage-delay.png)

| Measurement | VM disk `data` | Host `dm-1` |
| --- | ---: | ---: |
| Mean read size | 4 KiB | 4 KiB |
| Mean read latency | 7.76 ms | 5.43 ms |
| Average queue depth | 0.59 requests (estimated) | 0.38 requests |

**Flush activity.** In a separate HammerDB run with `cache=none`, the VM disk reported nearly one flush per write while the host reported no flushes. The difference illustrates why each layer’s flush counters and cache settings matter.

![Prototype I/O view during a HammerDB run with cache set to none.](images/poc-hammerdb.png)

| Measurement | VM disk `datadisk` | Host `dm-7` |
| --- | ---: | ---: |
| Writes per second | 527.57 | 3547.83 |
| Flushes per second | 527.39 | 0.00 |
| Mean flush latency | 0.31 ms | Undefined |

## API Examples

On OpenShift, this command opens the detailed view for the last fifteen minutes. The client discovers the monitoring endpoint and attempts to resolve the host device.

```console
$ virtctl storage inspect rhel9-db01 -n vm-workloads --disk data --details --window 15m
```

On standalone KubeVirt, this example uses a local proxy to Prometheus. The saved report includes all five tabs for the default five-minute window.

```console
$ virtctl storage inspect rhel9-db01 -n vm-workloads --disk data --details --prometheus-url http://127.0.0.1:9090 > rhel9-db01-data.txt
```

## Alternatives

A monitoring dashboard is useful for exploring historical trends. To investigate a VM that cannot start, it would also need access to live volume bindings, attachment state and events. A separate CLI could retrieve these resources, but it would have to maintain its own handling of KubeVirt disk identity and lifecycle changes.

## Does it belong to core KubeVirt?

The association between a VM disk and its backing volume can change during hotplug or migration. Keeping the command in `virtctl` lets KubeVirt maintain and test these associations alongside the VM lifecycle. Storage providers retain responsibility for collecting their own metrics.

## Scalability

Browsing a namespace lists VMs without querying metrics for every disk. While a disk is selected, the client refreshes at most once every five seconds, reuses unchanged volume metadata and skips overlapping requests. It fetches attachment lists only when needed and backs off when the API or monitoring service throttles requests.

## Update/Rollback Compatibility

The command works with running VMs without restarting them. During an upgrade, it shows the metrics supported by each source. If a VM restarts, migrates or switches volumes, the client discards stale samples and resolves the new storage path before resuming the comparison.

## Implementation History

The [proof of concept](#proof-of-concept) informed the initial design for the interactive summary and detail tabs.

## Implementation Requirements

- [ ] Inspect a disk and capture a matching text report with the default and a custom window.
- [ ] Discover monitoring on OpenShift and support an explicit endpoint on standalone KubeVirt.
- [ ] Resolve a host device automatically on a supported block storage configuration and explain missing or ambiguous mappings.
- [ ] Demonstrate both slowdown scenarios, a rare slow flush and a volume access failure.
- [ ] Show the configured cache mode and available VM and node cache usage with their respective scopes.
- [ ] Verify correct disk selection across migration, hotplug and volume replacement.
- [ ] Document supported metrics, permissions and limitations. Verify useful partial reports with restricted access.
- [ ] Confirm that only active inspections generate queries, refreshes remain bounded under load and exiting cancels outstanding requests.
- [ ] Validate the documented diagnostic workflows across supported storage configurations and resolve outstanding correctness, security and reliability issues.
