---
title: Multiple sources per network
vep-number: 427
creation-date: "2026-08-19"
status: implementable

authors:
  - "@gunine"

owning-sig: sig-network
participating-sigs: []

reviewers:
  - "@orelmisan"
approvers:
  - "@EdDev"

feature-gate: MultiSourceNetworks
stage: alpha
latest-milestone: "v1.11"
milestone:
  alpha: "v1.11"
  beta: "v1.12"
  ga: "v1.13"

replaces: []
superseded-by: []
---

# VEP #427: Multiple sources per network

## Overview

A VM network has exactly one source today: the pod network, Multus, or a
DRA resource claim. Some networks need two. The motivating case is an
SR-IOV NIC whose VF should be chosen by DRA, so that it can be placed next
to a GPU, while its VLAN and MAC still come from an existing
NetworkAttachmentDefinition (NAD).

This VEP lets a network use more than one source, starting with Multus
together with a resource claim.

## Motivation

GPU workloads that exchange data over the network, for example with
GPUDirect RDMA, perform well only when the GPU and the NIC sit under the
same PCIe root. Otherwise traffic goes through the CPU and throughput drops.
Nothing fails, so the problem is usually found late, in benchmark numbers.

KubeVirt cannot express this placement:

- SR-IOV networks get their VF from a device plugin. The scheduler only
  sees a count and cannot relate the VF to the GPU.
- DRA can place two devices together with a `matchAttribute` constraint,
  but only when both are requests in the same claim. A GPU can already come
  from a claim (VEP #10). A NIC can come from a claim only as a DRA network
  (VEP #183). That replaces Multus for the interface, so the NAD
  configuration is not applied, and VEP #183 leaves SR-IOV out of scope.
- Backing the NAD's resource name with a DeviceClass `extendedResourceName`
  keeps Multus, but the VF is allocated in a separate implicit claim, and
  DRA has no constraint across claims.

Operators work around this by hand. One operator with H200 GPUs and CX7
NICs described on this VEP's PR how they hold every free device with
placeholder pods, choose a matching GPU and NIC set, and release only that
set to the VM ([kubevirt#17174](https://github.com/kubevirt/kubevirt/issues/17174)).
They have to repeat this after every node reboot or launcher pod restart,
and a wrong choice only shows up as low throughput after hand-over.

The parts outside KubeVirt already exist. Multus v4.3.1 and later can map a
device allocated through a claim to a NAD, and dra-driver-sriov has a mode
that prepares the VF and leaves the CNI call to Multus. A plain pod can use
this today. A VM cannot, because the VM spec has no way to say that a
Multus network's device comes from a claim.

## Goals

- A VM owner can request a GPU and an SR-IOV NIC that the scheduler places
  under the same PCIe root. If no node can satisfy this, the VM does not
  start.
- The NIC is configured by an existing NAD, without changing the NAD.
- VMs that use this and VMs that use device-plugin SR-IOV can run in the
  same cluster.
- Spec errors, such as a claim name missing from `spec.resourceClaims` or
  an unsupported source combination, are rejected when the VM is created.
- A claim-backed network does not block live migration when its claim
  comes from a template. The placement constraint is applied again on the
  target node.

## Non Goals

- Hot-plugging such an interface into a running VM. Resource claims of a
  pod cannot change after the pod is created, so the VM is restarted
  instead.
- Changes to DRA networks. VEP #183 owns them, and this VEP does not depend
  on changing how they work.
- Deploying Multus or DRA drivers. They are cluster prerequisites managed
  outside KubeVirt, as Multus and the SR-IOV device plugin are today.

## Definition of Users

- Cluster admin: installs Multus and the DRA drivers, and owns NADs,
  DeviceClasses and ResourceClaimTemplates.
- VM owner: writes VM specs. On hosted platforms this is often the platform
  operator acting for a tenant.

## User Stories

- As a VM owner, I want the scheduler to place my VM's GPU and SR-IOV NIC
  under the same PCIe root, also after restarts, so that I don't have to
  reserve devices by hand.
- As a VM owner, I want different GPU and NIC counts per VM (8+8, 4+4, 4+1)
  and to state which NIC pairs with which GPU.
- As a VM owner, I want a spec mistake to be rejected when I apply it, and a
  VM whose devices cannot be placed together to stay pending with a clear
  reason.
- As a cluster admin, I want to keep my NADs (VLAN, MAC, trust) as they are
  and move VMs to DRA allocation one VM at a time.

## Repos

- kubevirt/kubevirt
- kubevirt/user-guide (Beta)

## Design

### Network sources

A network may set more than one source field. Each source has a role:

- `multus` provides connectivity: the NAD that Multus uses to run the CNI.
- `resourceClaim` provides allocation: the claim request that selects the
  device.

Alpha allows one combination: `multus` (not `default`) with
`resourceClaim`, on an interface with the `sriov` binding. Other
combinations are rejected. The schema does not change, because "one source
per network" is an admission rule today, and only that rule is relaxed.

A network with both sources is handled as a Multus network everywhere: pod
annotation, interface naming, interface status and the guest device.
"DRA network" keeps meaning a network with `resourceClaim` alone, so VEP
#183 behavior does not change.

The `sriov` restriction only limits the Alpha scope. The mechanism does not
depend on the binding, but other bindings are untested, and network binding
plugins also need the claim request on their sidecar. Allowing more bindings
later only relaxes an admission rule.

### Flow

1. A ResourceClaimTemplate has a GPU request, a VF request and a
   `matchAttribute: resource.kubernetes.io/pcieRoot` constraint. The VM
   lists it in `spec.resourceClaims`, refers to the GPU request from
   `gpus[]` (VEP #10) and to the VF request from the network's
   `resourceClaim`.
2. virt-controller renders the launcher pod as for any Multus network, and
   adds the network's claim request to the compute container's
   `resources.claims`. The pod already carries the VM's claims.
   virt-controller does not read the NAD (VEP #106).
3. The scheduler allocates the claim and enforces the constraint.
4. The DRA driver prepares the VF, for example by binding it to vfio-pci.
   Multus matches the allocated device to the NAD through the NAD's
   `k8s.v1.cni.cncf.io/resourceName`, runs the CNI and records the VF's PCI
   address in the network status.
5. virt-launcher attaches the VF from the network status, as it does for
   device-plugin SR-IOV.

virt-handler and virt-launcher do not change.

### Admission

Two feature gates must be enabled: `MultiSourceNetworks` allows a network to
combine sources, and `NetworkDevicesWithDRA` (VEP #183) allows
`resourceClaim` as a network source. The second requirement goes away when
that gate graduates to GA.

A network with both sources must:

- use the `sriov` binding (Alpha scope);
- not be the default network;
- have a non-empty `claimName` and `requestName`, with `claimName` listed in
  `spec.resourceClaims`;
- use a claim and request pair that no other network, GPU or host device
  uses;
- not use the same NAD as another claim-backed network of the VM (see the
  device order item in Risks).

The VM can also have DRA networks and plain Multus networks.

Admission reads neither the claim nor the NAD, so it cannot detect:

- a `requestName` that does not exist in the claim, or a NAD whose resource
  name does not match the device (see Risks);
- a request that allocates more than one device (`count` above 1 or
  `allocationMode: All`). This is not supported, as in VEP #10.

If a gate is disabled, a new VM or VMI with such a network is rejected with a
message that names the missing gate. Update/Rollback Compatibility covers
existing VMs.

### Lifecycle

- Adding such a network to a running VM sets `RestartRequired`.
- Changing the NAD name of such a network works as in VEP #140: a migratable
  VM is live migrated to apply it, and any other VM needs a restart. The
  target pod gets its claim from the same template, so the new NAD must have
  the same resource name as the old one. Otherwise the target pod does not
  start and the VM keeps running on the source node.
- Changing the `resourceClaim` of such a network requires a restart.
- The network does not block live migration when the claim comes from
  `resourceClaimTemplateName`. The target pod gets a new claim and the
  scheduler applies the constraint again. A claim referenced by
  `resourceClaimName` cannot be allocated twice, so that VM is not
  migratable.
- Other devices keep their own rules. A VM with a passthrough GPU is not
  migratable today, so the GPU and NIC case is covered by restart, not by
  migration.
- A restarted VM gets a new launcher pod and a new claim from the template,
  so the placement is enforced again without manual steps.

### Dependencies

- Kubernetes 1.34 or later (`resource.k8s.io/v1`).
- Multus v4.3.1 or later, thick plugin. v4.3.2 fixes a bug found by CNAO
  and is the version kubevirtci gets through CNAO.
- A claim that comes from `resourceClaimTemplateName`. Multus v4.3.2 finds
  claims through the pod status, which does not list claims referenced by
  `resourceClaimName`.
- A DRA driver that prepares the device and leaves the CNI call to Multus,
  such as dra-driver-sriov in MULTUS mode. The driver's automatic attachment
  is not needed. If an admin maps a NAD to the device, it must be the NAD
  named in the VM spec, and the VM cannot also use device-plugin SR-IOV
  networks. Otherwise the pod does not start.
- network-resources-injector, which KubeVirt relies on for secondary networks
  with a device plugin since VEP #106. With its default settings it does not
  work with claim-backed networks. Read the injector item in Risks before
  enabling the gate on a cluster that runs it.

### Risks

- network-resources-injector. Since VEP #106 the injector, not KubeVirt,
  turns a NAD's `resourceName` into an extended resource request, for every
  network of the pod. A claim-backed network then also gets the extended
  resource, and the pod stays pending, or could get a second VF if a device
  plugin serves the same name. Clusters without the injector are not affected.

  Mitigation: a per-network skip in the injector, required for Beta and to be
  agreed with the Network Plumbing WG. KubeVirt has to mark the network,
  because the injector cannot infer it from the pod's `resourceClaims`: it
  runs when the pod is created, before any device is allocated, and the pod
  does not say which claim request belongs to which network. The plan is that
  virt-controller marks claim-backed entries in the pod's
  `k8s.v1.cni.cncf.io/networks` annotation and the injector skips them. The
  marker format is up to the WG. The injector's defaults do not change.

  Alpha workaround, for test clusters only: set the injector's
  `--network-resource-name-keys` to a custom key, and give claim-backed VMs a
  NAD without that key. Tested on our testbed. Warning:
  - The flag is cluster-wide and replaces the default
    `k8s.v1.cni.cncf.io/resourceName`. Every NAD that relies on injection,
    including those for bridge-marker, macvtap and non-KubeVirt workloads,
    must carry the custom key next to the default one, which Multus still
    reads. Pods that use a NAD without it no longer get their resource.
  - It is not an option where an operator manages the injector and the NADs,
    such as sriov-network-operator or downstream products. Those clusters
    need the per-network skip.
- Device order in Multus. Multus does not match devices to networks by claim
  request. It pools the devices from all claims of the pod by their
  `k8s.cni.cncf.io/resourceName` attribute and hands them out in order to the
  networks whose NAD has that resource name. Mitigation: each claim-backed
  network of a VM must use its own resource name, as in a setup with one NAD
  and resource name per rail. Each pool then holds one device and the mapping
  is exact. Admission rejects two claim-backed networks on the same NAD. Two
  NADs that share a resource name cannot be detected, so the user guide
  states the rule. This is not limited to Alpha. Sharing a resource name
  stays unsupported until Multus can match by claim request, because the
  order of allocation results is not guaranteed. Until then, a second NAD
  with its own resource name can carry the same VF configuration.
- Security. A VM owner gets no access to networks or devices beyond what a
  pod in the same namespace has. Multus decides which NADs a namespace may
  use (`namespaceIsolation`). The admin owns the DeviceClasses and the
  driver configuration that publishes a VF's resource name, so a claim cannot
  make a VF match a NAD with another resource name. A claim can carry driver
  parameters. If they leave the VF on its kernel driver instead of vfio-pci,
  that VM does not start and other VMs are not affected. Mitigation: set
  vfio-pci in the DeviceClass, or in an admin-provided claim template as in
  the example.
- Late errors. Some mistakes pass admission and surface only when the
  launcher pod is created:
  - The resource names of the NAD and the device do not match. The CNI call
    has no device and the pod sandbox fails. The error is in the pod events,
    and the VMI's `Ready` condition reports that the pod is not ready to
    start containers. To diagnose, compare the NAD annotation with the
    device attribute in the ResourceSlice.
  - The `requestName` does not exist in the claim. The claim itself is valid,
    so the VF is allocated and the CNI call succeeds, because Multus looks at
    all claims of the pod. The compute container does not get the VF device,
    because its claim request matches nothing, and the guest fails to start.
    To diagnose, compare the `requestName` with the requests in the claim.

  The user guide describes both.

### Open decision: pod network source

`pod`, and `multus` with `default: true`, combined with another source are
rejected for now. SIG Network will decide whether the pod network may take
its device from a claim. Allowing it later only relaxes an admission rule.

## API Examples

The NAD and the VF are linked by resource name: the annotation on the NAD
equals the `k8s.cni.cncf.io/resourceName` attribute that the DRA driver
publishes for the VF.

```yaml
apiVersion: k8s.cni.cncf.io/v1
kind: NetworkAttachmentDefinition
metadata:
  name: vf-nad
  annotations:
    k8s.v1.cni.cncf.io/resourceName: example.com/rail0
spec:
  config: |
    {
      "cniVersion": "1.0.0",
      "name": "vf-nad",
      "plugins": [
        {
          "type": "sriov",
          "vlan": 100
        }
      ]
    }
---
apiVersion: resource.k8s.io/v1
kind: ResourceClaimTemplate
metadata:
  name: gpu-vf
spec:
  spec:
    devices:
      requests:
      - name: gpu
        exactly:
          deviceClassName: gpu.example.com
      - name: vf
        exactly:
          deviceClassName: sriovnetwork.k8snetworkplumbingwg.io
          selectors:
          - cel:
              expression: >-
                device.attributes["k8s.cni.cncf.io"].resourceName ==
                "example.com/rail0"
      constraints:
      - requests: ["gpu", "vf"]
        matchAttribute: resource.kubernetes.io/pcieRoot
      config:
      - requests: ["vf"]
        opaque:
          driver: sriovnetwork.k8snetworkplumbingwg.io
          parameters:
            apiVersion: sriovnetwork.k8snetworkplumbingwg.io/v1alpha1
            kind: VfConfig
            driver: vfio-pci
---
apiVersion: kubevirt.io/v1
kind: VirtualMachine
metadata:
  name: vm-gpu-vf
spec:
  runStrategy: Always
  template:
    spec:
      resourceClaims:
      - name: gpu-vf
        resourceClaimTemplateName: gpu-vf
      domain:
        memory:
          guest: 2Gi
        devices:
          gpus:
          - name: gpu0
            claimName: gpu-vf
            requestName: gpu
          interfaces:
          - name: default
            masquerade: {}
          - name: sriov-net
            sriov: {}
      networks:
      - name: default
        pod: {}
      - name: sriov-net
        multus:
          networkName: vf-nad   # existing NAD, unchanged
        resourceClaim:
          claimName: gpu-vf
          requestName: vf
```

Relevant part of the rendered launcher pod:

```yaml
spec:
  resourceClaims:
  - name: gpu-vf
    resourceClaimTemplateName: gpu-vf
  containers:
  - name: compute
    resources:
      claims:
      - name: gpu-vf
        request: gpu
      - name: gpu-vf
        request: vf
```

The same network with `bridge: {}` instead of `sriov: {}` is rejected:

```
spec.domain.devices.interfaces[1]: interface "sriov-net": a network that
combines multus and resourceClaim sources requires the sriov binding
```

## Alternatives

1. A `resourceClaim` field inside `multus`. This was the first version of
   this VEP and it works. It adds a sub-source under one source type, and
   the same field would be needed again for any other source that needs a
   device. Combining sources covers the case without a new field.
2. A new source type for "NAD plus claim". Same result for users, but a
   fourth source that overlaps with two existing ones.
3. A NAD reference inside `resourceClaim`. The network becomes a DRA
   network, so annotation, naming, status and guest device handling all
   need a separate branch for it. It also brings SR-IOV under the DRA
   source, which VEP #183 left out.
4. DeviceClass `extendedResourceName`. No KubeVirt change, and Multus keeps
   working, but the VF is allocated in its own implicit claim and cannot be
   constrained against the GPU.
5. No link in the API: virt-controller adds every claim request that
   nothing else references to the compute container. The VM spec does not
   say which device a network uses, so admission cannot check it and the
   relation is implicit.
6. Driver-managed attachment
   ([dra-driver-sriov#186](https://github.com/k8snetworkplumbingwg/dra-driver-sriov/pull/186)).
   The driver picks the NAD and writes the Multus annotation, so a pod needs
   only a claim. This does not work for a VM: KubeVirt derives pod interface
   names from the VMI networks and uses them to find the VF for each guest
   interface, so an attachment without a VMI network never reaches the guest.

## Does it belong to core KubeVirt?

Yes. The change is in VMI admission and in the container resources of the
launcher pod that virt-controller renders. A network binding plugin only
acts on the domain inside the launcher and cannot reach either. A mutating
webhook on launcher pods could add the claim request, but it would rely on
internal behavior such as container names and claim copying, and it could
not validate the VM spec.

## Scalability

No new API calls, watches or controllers. virt-controller still renders the
pod from the VMI spec and does not watch ResourceClaims or ResourceSlices.
Admission adds checks linear in the number of networks. Scheduling cost is
the same as for any pod using the same claim.

## Update/Rollback Compatibility

- The schema does not change. Existing VMs are not affected, because two
  sources on one network were rejected before.
- virt-handler and virt-launcher do not change, so node version skew does
  not matter.
- An older virt-controller treats any network with `resourceClaim` as a DRA
  network. The gate should be enabled only after the upgrade completes.
- If one of the two gates is turned off, or virt-api and virt-controller
  see different gate states for a while:
  - Running VMs keep running in their current launcher pod.
  - Live migration of these VMs, and VMIs still being created, are not
    guaranteed to work. virt-controller renders the new pod without the
    network's claim request, so the pod does not get the VF. virt-controller
    logs a warning in this case.
  - New VMIs with two sources are rejected, so such VMs do not start until
    the gate is enabled again or the spec is changed.
  - Updates to an existing VM, such as stopping it or changing its metadata,
    are allowed as long as its two-source networks do not change.

## Functional Testing Approach

- E2E (Beta), on a lane with Multus v4.3.2, dra-driver-sriov and SR-IOV
  NICs:
  - a VM with a claim-backed network boots and the guest sees the VF with
    the MAC and VLAN from the NAD;
  - an unsatisfiable claim keeps the VM pending with a scheduling event;
  - live migration of a VM with a template-backed claim and no GPU;
  - changing the NAD reference of such a VM moves it to the new NAD;
  - two claim-backed networks on different NADs each get the VF of their
    own request;
  - a claim-backed network and a plain Multus network in one VM.
- E2E environment. The kubevirtci SR-IOV provider can already deploy
  dra-driver-sriov and sriov-cni instead of the SR-IOV device plugin
  (`KUBEVIRT_USE_DRA=true`), and sriov-cni processes the NAD. Two things are
  missing: running the driver in MULTUS mode, and driver configuration that
  publishes resource names for the VFs. Because this replaces the device
  plugin, it starts as a separate configuration of the same provider and the
  existing SR-IOV lane does not change. The injector is deployed there once
  it has the per-network skip.
- CI lanes have no GPUs. The placement constraint itself is enforced by the
  Kubernetes scheduler, so e2e covers it with a constraint between two VF
  requests.

## Implementation History

- 2026-08-18: First implementation, with `resourceClaim` under `multus`,
  validated on a GPU and SR-IOV testbed. GPU and VF were placed under one
  PCIe root.
- 2026-08-19: VEP proposed. Presented at the KubeVirt DRA bi-weekly.
- 2026-11-25: Independent PoC from the CNAO side with Multus v4.3.2.
- 2026-11-28: API changed to combining network sources, following SIG
  Network review.
- 2026-12-15: PoC of the two-source API against `main`, validated on an
  SR-IOV testbed (Kubernetes 1.36, Multus v4.3.2, dra-driver-sriov),
  including network-resources-injector.

## Graduation Requirements

### Alpha

- [ ] `MultiSourceNetworks` feature gate guards all changes.
- [ ] `multus` with `resourceClaim` and the `sriov` binding is supported;
  other combinations are rejected.

### Beta

- [ ] The E2E tests in Functional Testing Approach are implemented, run in CI
  and are stable.
- [ ] Decision on the pod network source.
- [ ] Decision on bindings other than `sriov`.
- [ ] A per-network skip in network-resources-injector, agreed with the
  Network Plumbing WG, and the marker set by virt-controller, so that one
  unchanged NAD can serve device-plugin and claim-backed VMs.
- [ ] User guide page with a working claim template and NAD, the rule of one
  resource name per claim-backed network, and the diagnosis steps from Risks.

#### On-By-Default Readiness

- The feature has no effect unless a network sets two sources, so enabling
  the gate by default changes nothing for existing VMs.
- The e2e lane is voting and stable before the code freeze of the Beta
  release.
- If the gate misbehaves, an admin can disable it in the KubeVirt CR.
  Update/Rollback Compatibility describes the effect on existing VMs.
- Metrics: N/A. The feature adds no controller or runtime path, and failures
  show up in existing pod events and VMI conditions.
- During the upgrade in which the gate becomes enabled by default, components
  can see different gate states. VMs with two sources should be created after
  the upgrade completes.

### GA

- [ ] Bugs and feedback reported during Beta are resolved.
- [ ] E2E tests have been stable, without flakes, for at least one release.
- [ ] User guide no longer mentions the gate or Beta limitations.
- [ ] Feature gate removed.
