# VEP #427: Multiple sources per network

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.11
- This VEP targets beta for version:
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required prior to targeting a milestone / release.

- [x] (R) Enhancement tracking issue created; VEP number and directory updated
- [ ] (R) Alpha target version explicitly mentioned and approved
- [ ] (R) Beta target version explicitly mentioned and approved
- [ ] (R) GA target version explicitly mentioned and approved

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

- Combining the pod network source, including `multus.default`, with
  another source. SIG Network has not decided whether that combination
  makes sense, and the Multus case does not depend on it. This VEP neither
  supports nor rules it out.
- Bindings other than `sriov`. The devices that motivate this VEP are
  SR-IOV VFs, and no use case for another binding has been raised.
- Hot-plugging such an interface into a running VM. Resource claims of a
  pod cannot change after the pod is created, so the VM is restarted
  instead.
- Changes to DRA networks (VEP #183).
- Deploying Multus or DRA drivers.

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
`resourceClaim`. Other combinations are rejected. The schema does not
change, because "one source per network" is an admission rule today, and
only that rule is relaxed.

A network with both sources is handled as a Multus network everywhere: pod
annotation, interface naming, interface status and the guest device.
"DRA network" keeps meaning a network with `resourceClaim` alone, so VEP
#183 behavior does not change.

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

With the `MultiSourceNetworks` gate enabled, a network with both sources
must:

- use the `sriov` binding;
- not be the default network;
- have a non-empty `claimName` and `requestName`, with `claimName` listed in
  `spec.resourceClaims`;
- use a claim and request pair that no other network, GPU or host device
  uses;
- not use the same NAD as another claim-backed network of the VM;
- not share the VMI with a DRA network.

Admission does not read the claim or template, so a `requestName` that does
not exist in it is not rejected here. The launcher pod then fails to start.
GPUs from VEP #10 behave the same way.

With the gate disabled, a network with two sources is rejected with a
message that names the gate.

### Lifecycle

- Adding such a network to a running VM sets `RestartRequired`.
- Changing the NAD name of such a network also requires a restart.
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
- A DRA driver that prepares the device and leaves the CNI call to Multus,
  such as dra-driver-sriov in MULTUS mode.

### Risks

- network-resources-injector. Since VEP #106 the injector, not KubeVirt,
  turns a NAD's `resourceName` into an extended resource request, for every
  network of the pod. A claim-backed network then also gets the extended
  resource, and the pod stays pending, or could get a second VF if a device
  plugin serves the same name. Mitigation: run the injector with
  `--network-resource-name-keys` set to a key that only device-plugin NADs
  carry; it then skips claim-backed networks. Tested on our testbed. With
  this setup one NAD cannot serve device-plugin and claim-backed networks
  at the same time, so moving VMs one at a time needs a second NAD with the
  same configuration for the claim-backed VMs. A per-network skip in the
  injector would remove that limit and needs agreement in the Network
  Plumbing WG. Clusters without the injector are not affected.
- Multus does not match devices to networks by claim request. It pools the
  allocated devices by their `k8s.cni.cncf.io/resourceName` attribute and
  hands them out in order to the networks whose NAD has that resource name.
  When each claim-backed network of a VM uses its own resource name, as in
  a setup with one NAD and resource name per rail, each pool holds one
  device and the mapping is exact. Alpha supports only this case. Admission
  rejects two claim-backed networks on the same NAD. Two NADs that share a
  resource name cannot be detected, because KubeVirt does not read NADs,
  so the user guide states the rule. Sharing a resource name would depend
  on the order of allocation results, which the API does not promise, and
  is left to Beta.

### Open decision: pod network source

`pod`, and `multus` with `default: true`, combined with another source are
rejected for now. SIG Network will decide whether the pod network may take
its device from a claim. Allowing it later only relaxes an admission rule.

## API Examples

```yaml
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
   ([dra-driver-sriov#186](https://github.com/k8snetworkplumbingwg/dra-driver-sriov/pull/186),
   open). The driver picks the NAD and writes the Multus annotation, so the
   user supplies only a claim. KubeVirt owns the launcher pod's networks
   annotation and needs a VMI network for each guest interface, so this
   would need its own design on the KubeVirt side. It could complement this
   VEP later.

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
- If the gate is turned off, running VMs keep running. New VMIs with two
  sources are rejected, so such VMs do not start until the gate is enabled
  again or the spec is changed.

## Functional Testing Approach

- Unit tests (Alpha):
  - admission: gate on and off, each rejected combination, claim reference
    checks, binding, duplicate claim and request pairs, two claim-backed
    networks on one NAD, mixing with DRA networks;
  - pod rendering: claim request on the compute container, Multus
    annotation unchanged, other networks unaffected;
  - one interface status entry per network;
  - migratable and restart-required decisions.
- E2E (Beta), on a lane with Multus v4.3.2, dra-driver-sriov and SR-IOV
  NICs:
  - a VM with a claim-backed network boots and the guest sees the VF with
    the MAC and VLAN from the NAD;
  - an unsatisfiable claim keeps the VM pending with a scheduling event;
  - live migration of a VM with a template-backed claim and no GPU;
  - two claim-backed networks on different NADs each get the VF of their
    own request;
  - a claim-backed network and a plain Multus network in one VM.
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
- [ ] Unit tests listed in Functional Testing Approach.

### Beta

- [ ] E2E tests listed in Functional Testing Approach, stable.
- [ ] Decision on the pod network source.
- [ ] Injector interplay settled with the Network Plumbing WG: a
  per-network skip, or the key-based setup documented as the supported
  way.
- [ ] Claim-backed networks that share a resource name, with a mapping that
  does not depend on order: matching by claim request in Multus, agreed
  with the Network Plumbing WG, or a check that fails the VM when a network
  did not get the VF of its request.
- [ ] User guide page with a working claim template and NAD.

#### On-By-Default Readiness

- The feature has no effect unless a network sets two sources, so enabling
  the gate by default changes nothing for existing VMs.
- The e2e lane has been voting and stable for at least one release.

### GA

- [ ] No open items from Beta.
- [ ] Feature gate removed.
