# VEP #41: Object Graph Library for VM Dependencies

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.6
- This VEP targets beta for version: not requested yet, see [Graduation Criteria](#graduation-criteria)
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [x] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] : https://github.com/kubevirt/enhancements/issues/41
- [x] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

This VEP proposes a Go library that lists the objects a VM or VMI needs to be created and to run. The library can later be adapted to support more KubeVirt types such as VirtualMachineTemplates.

In alpha, the graph was a virt-api subresource behind the `ObjectGraph` feature gate. This VEP moves it to a library in a new repository, `kubevirt/kubevirt-object-graph`.

## Motivation

As new features are added to KubeVirt, the list of objects a VM depends on keeps growing (DataVolumes, PVCs, instancetypes, preferences, Secrets, ConfigMaps, NADs, the backend-storage PVC, etc.). Finding all of them for backup, disaster recovery or migration is error-prone, and currently, every tool that needs them has to write and maintain its own code for it.

The alpha subresource only works for a VM that exists in a live cluster. Many consumers only have a manifest, for example when restoring a deleted VM or checking a GitOps change before applying it. A library that computes the graph from the VM spec and status works for all of them.

## Goals

- Provide a library that returns a list of the objects a VM or VMI depends on.
- Work from a VM manifest, without needing a live VM/VMI.
- Provide a stable and extensible format that consumers can store and filter.
- Remove the alpha subresource from kubevirt.

## Non-Goals

- Checking that referenced objects exist.
- Listing container images.
- In this VEP, listing resources that can only be found by querying the cluster, such as IPAMClaims. A follow-up may add them, see [Feature Lifecycle Phases](#feature-lifecycle-phases).
- Listing cluster infrastructure objects such as StorageClasses, PriorityClasses and PersistentVolumes.
- Reimplementation of existing VM/VMI specs.

## User Stories

1. As a KubeVirt user or admin, I want all the dependencies of a VM/VMI, so I can understand and troubleshoot what it needs.
2. As a backup partner, I want the list of objects related to a VM, so I can back up and restore everything it needs.
3. As a consumer, I want to filter by lifecycle, optional, or resource type.
4. As a platform operator, I want to replicate a VM to another cluster and know what to copy.
5. As a GitOps tool, I want the objects that make up the desired state of a VM, without controller-generated objects.
6. As a consumer, I want to compute the graph from a manifest (a backed-up VM, or a VM not created yet).

## Repos

- [KubeVirt Object Graph](https://github.com/kubevirt/kubevirt-object-graph) (new, owned by sig-storage)
- [KubeVirt](https://github.com/kubevirt/kubevirt), for the removal of the alpha

## Design

### Graph representation

The graph is a flat, deduplicated list of nodes:

```go
type ObjectID struct {
    Group     string `json:"group"`               // "" for the core group
    Resource  string `json:"resource"`            // plural, e.g. "persistentvolumeclaims"
    Kind      string `json:"kind"`                // e.g. "PersistentVolumeClaim"
    Namespace string `json:"namespace,omitempty"` // "" only for cluster-scoped objects
    Name      string `json:"name"`                // empty when the name is not known yet
}

type Node struct {
    ObjectID  `json:",inline"`
    Lifecycle Lifecycle `json:"lifecycle"` // Persistent or Runtime
    // Optional is true when KubeVirt can create and run the VM without this object.
    Optional bool `json:"optional,omitempty"`
    // ParentRef points to the node a controller creates this object from.
    ParentRef *ObjectID `json:"parentRef,omitempty"`
}

type Graph struct {
    metav1.TypeMeta `json:",inline"` // apiVersion objectgraph.kubevirt.io/v1alpha1, kind ObjectGraph
    Root  ObjectID `json:"root"`
    Nodes []Node   `json:"nodes"`
}
```

Each object appears once. For example, if one reference is required and another optional, the node will be required.

`lifecycle` tells a backup what to keep. A `Persistent` object holds data or config that is lost if it is not backed up. A `Runtime` object is recreated by KubeVirt when the VM starts, so a backup can skip it.

`optional` matters on restore. Examples of optional objects are a ConfigMap volume marked optional, a DataVolumeTemplate source, which CDI only needs to fill the PVC, and an instancetype whose ControllerRevision is in the graph. A restore check should fail only when a missing node is `Persistent` and not optional.

`parentRef` tells which objects a controller creates, so users do not write them. The VM controller creates the VMI, the DataVolumes from `dataVolumeTemplates`, the instancetype and preference ControllerRevisions and the backend-storage PVC, so these point to the VM. CDI creates a DataVolume's PVC, so it points to the DataVolume. A GitOps tool keeps the nodes without a `parentRef`. A backup still keeps every `Persistent` node, with or without a `parentRef`.

`apiVersion` and `kind` let a stored graph say which format it uses. During alpha the `apiVersion` is `objectgraph.kubevirt.io/v1alpha1` and the format can still change. From beta on, the `apiVersion` changes only on a breaking format change.

### Included resources

The list will evolve organically when new dependencies are included:

- Volumes: PVCs, DataVolumes and their PVCs, ConfigMaps, Secrets, ServiceAccounts, cloud-init Secrets, sysprep Secrets or ConfigMaps, and container disk pull Secrets.
- The kernel boot container pull Secret.
- Utility volume and memory dump PVCs, optional.
- DataVolumeTemplate sources (clone source, DataSource, import credentials and CA ConfigMaps), all optional.
- Instancetypes, preferences and their ControllerRevisions.
- Access credential Secrets.
- The `spec.serviceAccountName` ServiceAccount.
- DRA claims and claim templates.
- NetworkAttachmentDefinitions referenced in `spec.networks`.
- The backend-storage PVC ([VEP #312](../312-declarative-vmstate/vep.md)). Its name comes from the VM status or `spec.virtualMachineState`. When neither has it, the node has an empty name.
- In VM graphs, the VMI when it exists, as `Runtime`.
- During a storage migration, the source PVCs from the VM or VMI status.

Volumes hotplugged without `--persist` are only in the VMI. For a running VM, the library builds one graph from both the VM and the VMI.

The library reports the references it does not handle yet, so a consumer can treat the graph as incomplete.

#### Example output

A running VM with a DataVolumeTemplate from a DataSource, a cluster instancetype, a NAD and a backend-storage PVC:

```json
{
  "kind": "ObjectGraph",
  "apiVersion": "objectgraph.kubevirt.io/v1alpha1",
  "root": {"group": "kubevirt.io", "resource": "virtualmachines", "kind": "VirtualMachine", "namespace": "ns1", "name": "vm1"},
  "nodes": [
    {"group": "apps", "resource": "controllerrevisions", "kind": "ControllerRevision", "namespace": "ns1", "name": "vm1-u1-instancetype-1", "lifecycle": "Persistent",
     "parentRef": {"group": "kubevirt.io", "resource": "virtualmachines", "kind": "VirtualMachine", "namespace": "ns1", "name": "vm1"}},
    {"group": "cdi.kubevirt.io", "resource": "datasources", "kind": "DataSource", "namespace": "golden", "name": "fedora", "lifecycle": "Persistent", "optional": true},
    {"group": "cdi.kubevirt.io", "resource": "datavolumes", "kind": "DataVolume", "namespace": "ns1", "name": "vm1-disk", "lifecycle": "Persistent",
     "parentRef": {"group": "kubevirt.io", "resource": "virtualmachines", "kind": "VirtualMachine", "namespace": "ns1", "name": "vm1"}},
    {"group": "instancetype.kubevirt.io", "resource": "virtualmachineclusterinstancetypes", "kind": "VirtualMachineClusterInstancetype", "name": "u1.medium", "lifecycle": "Persistent", "optional": true},
    {"group": "k8s.cni.cncf.io", "resource": "network-attachment-definitions", "kind": "NetworkAttachmentDefinition", "namespace": "ns1", "name": "br1", "lifecycle": "Persistent"},
    {"group": "kubevirt.io", "resource": "virtualmachineinstances", "kind": "VirtualMachineInstance", "namespace": "ns1", "name": "vm1", "lifecycle": "Runtime",
     "parentRef": {"group": "kubevirt.io", "resource": "virtualmachines", "kind": "VirtualMachine", "namespace": "ns1", "name": "vm1"}},
    {"group": "kubevirt.io", "resource": "virtualmachines", "kind": "VirtualMachine", "namespace": "ns1", "name": "vm1", "lifecycle": "Persistent"},
    {"group": "", "resource": "persistentvolumeclaims", "kind": "PersistentVolumeClaim", "namespace": "ns1", "name": "persistent-state-for-vm1-abcde", "lifecycle": "Persistent",
     "parentRef": {"group": "kubevirt.io", "resource": "virtualmachines", "kind": "VirtualMachine", "namespace": "ns1", "name": "vm1"}},
    {"group": "", "resource": "persistentvolumeclaims", "kind": "PersistentVolumeClaim", "namespace": "ns1", "name": "vm1-disk", "lifecycle": "Persistent",
     "parentRef": {"group": "cdi.kubevirt.io", "resource": "datavolumes", "kind": "DataVolume", "namespace": "ns1", "name": "vm1-disk"}}
  ]
}
```

### Placement

The library will live in a new repository in the kubevirt org, `kubevirt/kubevirt-object-graph`, owned by sig-storage.

The alpha subresource, its feature gate and its API types will be removed from kubevirt/kubevirt after the first library release. The virtctl `objectgraph` command can be removed, or changed to build the graph on the client side with the library.

The main risk of splitting this out is that KubeVirt can add new reference fields independently of the library. Ideally, the library's CI should catch this. For example, by inspecting the KubeVirt API and failing if a new field is neither handled nor explicitly listed in an exclusion list.

## Alternatives Considered

### Keep the subresource

The subresource could stay, alone or as a thin wrapper over the library. It only works for VMs in a live cluster and nobody has explicitly asked for an HTTP API, so it may not be worth maintaining in core KubeVirt.

### Library inside kubevirt/kubevirt

As a package in the main module, consumers would have to import `kubevirt.io/kubevirt`. As a staged module, like `kubevirt.io/api`, an API change and the graph change could land in the same PR, but the graph logic would then be maintained in kubevirt/kubevirt.

### Hierarchical tree (alpha design)

The alpha tree duplicated shared objects and nested them inconsistently, so every consumer had to flatten it. A flat list is easier to filter and to store.

### Labels with a label selector

Typed `lifecycle` and `optional` fields are clearer than labels, and consumers can filter a Go slice without a selector.

## Scalability

Graphs are built on demand in the consumer's process.

## Update/Rollback Compatibility

The alpha subresource is removed. There are no changes to the VM or VMI API.

## Functional Testing Approach

Unit and functional tests for every node type and for every possible graph root, and ideally, the CI checks described in [Placement](#placement).

## Implementation History

1. Create `kubevirt/kubevirt-object-graph` from the existing prototype.
2. First library release.
3. A consumer adopts the library.
4. Remove the alpha subresource from kubevirt.
5. Beta.

## Graduation Requirements

The library will be released as alpha. Beta graduation could be considered once there are:

- At least one consumer that uses a tagged library release in place of its own code.
- Positive feedback about the API from consumers without requiring breaking API changes.

### Beta to GA

- At least one beta release.
- Feedback from the consumer.

### Feature Lifecycle Phases

- Alpha (v1.6+): virt-api subresource that returns a tree.
- Beta: the library, with at least one consumer.
- GA: `v1.0.0`.

Possible follow-ups, each with its own VEP when a consumer needs it:

- An aggregated API that serves graphs for any CRD.
- External graph providers, in the style of [KEDA external scalers](https://keda.sh/docs/2.21/concepts/external-scalers/), for objects that only a cluster query can find, such as IPAMClaims.
