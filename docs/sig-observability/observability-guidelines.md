# Observability VEP guidelines

KubeVirt observability is externalized to the standalone
[kubevirt-observability-controller](https://github.com/kubevirt/kubevirt-observability-controller)
operator, which owns Prometheus metrics, recording rules, and alerts for
KubeVirt ([VEP #143](../../veps/sig-observability/143-monitoring-stack-separation/vep.md)).

A VEP that introduces new metrics, recording rules, or alerts must name
kubevirt-observability-controller as the repository carrying them, for
example in its Repos table. Changes that only extend the guest agent
stats path (new guest agent categories) still belong to
[kubevirt/kubevirt](https://github.com/kubevirt/kubevirt), which remains
the collection entry point; see
[VEP #385](../../veps/sig-observability/385-guest-device-info/vep.md) for
an example of the split.
