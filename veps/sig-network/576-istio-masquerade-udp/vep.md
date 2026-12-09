# VEP #576: Forward declared UDP ports for masquerade VMs with Istio

## VEP Status Metadata

Owning SIG: Network. Primary contact: @ANAMASGARD. Stage: New. [Enhancement tracker](https://github.com/kubevirt/enhancements/issues/576).

### Target releases

Alpha targeting awaits SIG Network review. Beta and GA are unscheduled.

### Release Signoff Checklist

- [ ] Enhancement tracker links to the merged VEP directory.
- [ ] Alpha target approved.
- [ ] Beta target approved.
- [ ] GA target approved.

## Overview

A masquerade VMI with an injected Istio sidecar can declare a UDP port, but traffic arriving on that port does not reach the guest. Introduce an opt-in alpha feature gate, `IstioMasqueradeUDPForwarding`, for declared UDP ports on these VMIs. [Problem report](https://github.com/kubevirt/kubevirt/issues/19882).

## Motivation

A Kubernetes Service may deliver a UDP datagram to the launcher pod, where the masquerade binding owns the last hop to the guest. Its existing Istio-specific inbound rules handle the TCP exceptions used by the sidecar. Istio's TCP proxy does not forward the UDP datagram.

## Goals

- Deliver inbound traffic for explicitly declared UDP ports to the guest over either IP family.
- Apply the same behavior to UDP ranges when `PortRangesSpec` is enabled.
- Preserve existing TCP proxy and SSH behavior.

## Non Goals

SCTP support, interfaces without a port declaration, and changes to Istio or Kubernetes NetworkPolicy are outside this proposal.

## Definition of Users

Cluster operators control the feature gate. VM owners configure masquerade interfaces and the Services that expose their applications.

## User Stories

A VM owner runs a DNS service on both TCP and UDP port 53. With Istio injection enabled, the owner can expose the UDP listener through a Service while TCP traffic continues to use the existing mesh path.

## Repos

The implementation belongs in `kubevirt/kubevirt`. User-facing configuration and lifecycle guidance belong in `kubevirt/user-guide`.

## Design

During launcher pod network setup, virt-handler reads the cluster feature gate. With the gate enabled and Istio injection selected, the masquerade binding installs an inbound forwarding rule for each declared UDP port or enabled UDP range. TCP declarations keep the existing Istio exception handling. A UDP declaration that includes port 22 must not create a TCP/22 rule. The existing output and loopback rules still apply.

Istio's TCP proxy policies do not cover UDP. Operators who allow this feature should apply the network controls they normally use for UDP workloads.

## API Examples

In the KubeVirt CR, add `IstioMasqueradeUDPForwarding` to `spec.configuration.developerConfiguration.featureGates`. The VMI must request Istio injection. The following excerpt shows the annotation and the interface fields. Verify that the launcher pod contains an `istio-proxy` container before testing UDP with either gate setting.

```yaml
metadata:
  annotations:
    sidecar.istio.io/inject: "true"
spec:
  domain:
    devices:
      interfaces:
        - name: default
          masquerade: {}
          ports:
            - name: dns-udp
              port: 53
              protocol: UDP
  networks:
    - name: default
      pod: {}
```

## Alternatives

Enabling the behavior for every cluster would change reachability during upgrade. The gate gives operators an explicit rollout choice. A separate binding plugin would require VM owners to replace the binding that already manages these port declarations.

## Does it belong to core KubeVirt?

The built-in masquerade binding programs the forwarding rules in the existing launcher pod network namespace. An external controller would need to coordinate with that same per-pod setup and teardown.

## Scalability

The binding adds at most one inbound UDP rule per declared port or range per enabled address family. A range remains a single range rule. There are no additional watches or API writes.

## Update/Rollback Compatibility

The alpha gate defaults to off. Enable it after the relevant virt-handlers have been upgraded. Rules are created during launcher network setup. Changing the gate does not rewrite a running launcher's existing rules. Recreate the launcher to exercise the new configuration. During rollout or rollback a new migration target uses the settings available on its node.

## Functional Testing Approach

Compare gate-off rules with the existing rules for both address families. With the gate enabled, test single ports, ranges, mixed TCP and UDP declarations, and the port-22 exception. On an injected masquerade VMI, send traffic through a Service to UDP listeners and check the guest's replies. Verify a TCP listener and a VMI without injection as controls.

## Implementation History

SIG Network requested a VEP and feature gate during review of the initial implementation. [Review discussion](https://github.com/kubevirt/kubevirt/issues/19882#issuecomment-6917108396) and [implementation PR](https://github.com/kubevirt/kubevirt/pull/19891).

## Graduation Requirements

### Alpha

- [ ] SIG Network approves the design and alpha target.
- [ ] Gate-off behavior and both address families have regression coverage.
- [ ] End-to-end tests demonstrate the enabled UDP path and existing TCP behavior.

### Beta

- [ ] Document operator rollout, migration, and rollback behavior.
- [ ] Collect results on supported Istio and KubeVirt combinations.

#### On-By-Default Readiness

SIG Network should review the change in UDP reachability, upgrade evidence, and operator feedback before proposing default enablement.

### GA

Set GA criteria with SIG Network after operating experience in beta.
