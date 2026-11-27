# VEP #550: Include KubeVirtBMC in the KubeVirt organization

## VEP Status Metadata

### Target releases

KubeVirtBMC is an out-of-tree project with its own release cadence and no
feature gate in kubevirt/kubevirt. Stages below track the project's inclusion
milestones, aligned to the KubeVirt release in which each is reached.

- This VEP targets alpha for version:
- This VEP targets beta for version:
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [ ] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

This VEP proposes moving [KubeVirtBMC](https://github.com/kubevirtbmc/kubevirtbmc)
into the KubeVirt organization as `kubevirt/kubevirtbmc`, and adding a
**Virtual BMC** section to the KubeVirt user guide.

KubeVirtBMC runs a virtual Baseboard Management Controller (BMC) for each
KubeVirt VirtualMachine. The BMC speaks IPMI and DMTF Redfish, which lets
bare-metal provisioning tools such as Metal3/Ironic, Tinkerbell and Seeder
manage KubeVirt VMs the same way they manage physical servers.

The community accepted the KubeVirtBMC design proposal in 2024
([kubevirt/community#264][dp-pr], [design-proposals/kubevirtbmc.md][dp]).
Its first phase, "Transfer the KubeBMC project to the KubeVirt organization",
was never completed. This VEP finishes it.

## Motivation

- **The accepted proposal was never finished.** A GSoC project
  ([kubevirt/community#386][gsoc]) was set up to do the transfer, but it
  closed without one. Outside the org, the project went on to deliver the
  rest of the plan: Phase 2 (aligning the CRD with the proposed design) and
  Phase 3 (Redfish, including virtual media).
- **People use it.** Four organizations are listed in
  [ADOPTERS.md][adopters]: SUSE (Harvester CI), CLASTIX (kMetal), CESTC and
  vCluster Labs. The CNCF blog published a walkthrough of the Metal3
  integration ([Metal3 meets KubeVirtBMC][cncf-blog]) that provisions a
  KubeVirt VM with Ironic over Redfish virtual media. A second CNCF blog post
  ([Rebuilding a 2,500-VM test lab on KubeVirt][cncf-blog-vsphere])
  describes an adopter that moved a test lab of about 2,500 VMs (about 300
  hosts) from vSphere and VirtualBMC to KubeVirt, with KubeVirtBMC as the
  IPMI BMC layer for Metal3.
- **It already carries KubeVirt names.** The Go module path is
  `kubevirt.io/kubevirtbmc` and the API group is `bmc.kubevirt.io`. Hosting
  the project in the KubeVirt org puts those names under KubeVirt governance.
  It also gives the maintainers, who come from three companies (SUSE, KubeRox
  Technologies, CESTC), a vendor-neutral home.
- **The community asked for a VEP.** The maintainers asked on kubevirt-dev
  ([thread][ml]) whether KubeVirtBMC could join the org alongside
  `kubevirt/redfish-controller`. The question was discussed at the community
  call on 2026-11-25 and then at the maintainers' meeting. The guidance was to
  propose the inclusion through a VEP. A [follow-up on the thread][ml-reply] on
  2026-11-30 confirmed the inclusion, the SIG ownership and the exemption from
  the release timeline.

## Goals

- Transfer `kubevirtbmc/kubevirtbmc` to `kubevirt/kubevirtbmc`, keeping git
  history, issues, releases and the existing `bmc.kubevirt.io/v1beta1` API.
- Bring the repository under KubeVirt governance: Peribolos-managed teams,
  OWNERS files, Prow, and KubeVirt CI.
- Move the user-facing operations docs into a new **Virtual BMC** section of
  `kubevirt/user-guide`.
- Clarify how KubeVirtBMC relates to `kubevirt/redfish-controller` (see
  [Relationship with redfish-controller](#relationship-with-redfish-controller)).

## Non Goals

- Changes to kubevirt/kubevirt. KubeVirtBMC is an optional add-on that uses
  only the public KubeVirt and CDI APIs.
- Merging the KubeVirtBMC and redfish-controller code bases, or deprecating
  either project, as part of this VEP.
- Integration with HCO. A later VEP may propose it.
- Managing physical servers or their real BMCs. KubeVirtBMC only emulates
  BMCs for KubeVirt VMs.
- Serving several VMs from one agent Pod. This could lower the per-VM cost
  (see [Scalability](#scalability)) and may be proposed later.

## Definition of Users

- **Cluster administrators** who install KubeVirtBMC and decide how BMC
  endpoints are exposed (in-cluster, NodePort/LoadBalancer, or a dedicated
  management network).
- **VM owners and platform engineers** who run bare-metal provisioning tools
  (Metal3/Ironic, Tinkerbell, Seeder, OpenShift and OpenStack installers)
  against KubeVirt VMs for CI, development, labs and demos.

## User Stories

- As a platform engineer, I want to run my Metal3/Ironic provisioning flow
  against KubeVirt VMs so that I can test it without physical hardware.
- As a CI owner, I want one IPMI/Redfish endpoint per VM, so that tools that
  assume one BMC per host work without changes.
- As a cluster administrator, I want to put BMC endpoints on a separate
  management network (Multus), the same way physical BMCs are wired.
- As a tenant in a restricted cluster, I want to run a BMC for my VM without
  installing cluster-wide CRDs or webhooks (standalone mode).
- As a KubeVirt user, I want to find BMC documentation in the KubeVirt user
  guide next to the rest of the KubeVirt docs.

## Repos

- **New: `kubevirt/kubevirtbmc`**, transferred from `kubevirtbmc/kubevirtbmc`
  with GitHub's repository transfer so that history, issues and redirects are
  kept. The Helm chart stays in the repository under `deploy/charts/`.
- **`kubevirt/project-infra`**: add the repository and the
  `kubevirtbmc-maintainers` team to the Peribolos org configuration, and add
  Prow presubmit and periodic jobs.
- **`kubevirt/user-guide`**: add a new Virtual BMC section with the
  KubeVirtBMC core operations and user guide content.
- **`kubevirt/community`**: update `design-proposals/kubevirtbmc.md` to point
  to this VEP.
- **`kubevirt/kubevirt.github.io`**: add `go-import` meta tags for
  `kubevirt.io/kubevirtbmc`, so that the vanity import path resolves to the new
  repository. Today `go get kubevirt.io/kubevirtbmc` does not resolve.

The initial maintainers are the current KubeVirtBMC maintainers:

| Name | GitHub | Affiliation |
|------|--------|-------------|
| Zespre Chang | @starbops | SUSE |
| Anish Bista | @anishbista60 | KubeRox Technologies |
| Yan Zhu | @halfcrazy | CESTC |

## Design

### Architecture

The core architecture is the same as in the accepted
[design proposal][dp]. A `virtbmc-controller` reconciles each
`VirtualMachineBMC` into a per-VM `virtbmc` Deployment (one Pod) and
Service. The Pod
translates IPMI and Redfish requests into KubeVirt API calls.

The one structural addition is **standalone mode** (v0.12.0). It runs
`virtbmc` without the CRD, the controller or cert-manager: a single process
serves one VM using a kubeconfig.

See the [current KubeVirtBMC architecture diagram][arch].

### Relationship with redfish-controller

Both `kubevirt/redfish-controller` ([VEP 176][vep-176]) and KubeVirtBMC
expose KubeVirt VMs through Redfish. According to VEP 176, redfish-controller
runs one shared service for all eligible VMs. KubeVirtBMC runs one BMC
endpoint per VM and also supports IPMI. The two designs fit different
topologies and can coexist in the organization.

The KubeVirtBMC maintainers are open to:

- sharing the CI conformance suites (DMTF Redfish-Service-Validator, Redfish
  interoperability profiles, Metal3 e2e),
- hosting redfish-controller pages in the same user-guide **Virtual BMC**
  section.

### Documentation

KubeVirtBMC docs currently live at `docs.kubevirtbmc.io`. They will not be
copied wholesale into the KubeVirt user guide. Only the core operations and
user guide content moves into a new top-level **Virtual BMC** section of
`kubevirt/user-guide`, placed after **Storage**. That content covers
installation, configuration, IPMI, Redfish, virtual media and standalone
mode.

Project-specific material stays outside the user guide: architecture
internals, the full API reference, adopters, publications and contributor
docs. The `kubevirtbmc/docs` repository, which builds `docs.kubevirtbmc.io`,
is not transferred to the KubeVirt organization.

## API Examples

The API is not changed. It stays at `bmc.kubevirt.io/v1beta1`:

```yaml
apiVersion: bmc.kubevirt.io/v1beta1
kind: VirtualMachineBMC
metadata:
  name: node-0-bmc
  namespace: lab
spec:
  virtualMachineRef:
    name: node-0
  authSecretRef:
    name: bmc-credentials      # keys: username, password
  service:
    type: LoadBalancer         # ClusterIP (default) | NodePort | LoadBalancer
  networkRef: mgmt-net         # optional Multus NetworkAttachmentDefinition
  ipmi:
    enabled: true              # IPMI is off by default; Redfish is always on
  redfish:
    virtualMedia:
      storage:
        storageClassName: fast
        volumeMode: Block
      tls:
        caBundleConfigMapRef:
          name: image-server-ca
```

```bash
# Redfish
curl -u admin:secret http://node-0-virtbmc.lab.svc/redfish/v1/Systems/1
# IPMI
ipmitool -I lanplus -H node-0-virtbmc.lab.svc -U admin -P secret power status
```

## Alternatives

Alternatives considered for where KubeVirtBMC is hosted.

1. **Keep KubeVirtBMC outside the KubeVirt org.** KubeVirt users would have
   to find BMC support outside the KubeVirt project and its docs. The project
   would keep using `kubevirt.io` names that the KubeVirt org does not govern.
2. **Contribute KubeVirtBMC features into redfish-controller instead.** The
   architectures differ: one shared service versus a per-VM BMC. IPMI support,
   the per-VM network topology and the CRD-based lifecycle would need a
   rewrite. Existing adopters would have to migrate. This VEP keeps both
   projects.

## Does it belong to core KubeVirt?

No. KubeVirtBMC is an external controller and agent that uses only public
KubeVirt and CDI APIs. It needs no changes in kubevirt/kubevirt and is
released independently, in the same way as CDI or the migration controller.
It belongs in its own repository in the KubeVirt organization.

## Scalability

- **Per VM:** each VM with a BMC gets one virtbmc agent Deployment (one Pod)
  and one Service. The Pod requests 10m CPU and 50Mi memory by default, with
  no limits. Both are configurable with `--agent-cpu-request` and
  `--agent-memory-request`.
  The cost grows linearly with the number of VMs that have a BMC.
- **Controller:** besides its own resources, it watches VirtualMachines,
  Secrets and Pods. VirtualMachine and Secret events are mapped to the
  `VirtualMachineBMC` objects in the same namespace, and Pod events through a
  label. The informer cache itself is not scoped, though: the controller lists
  and watches these resources in all namespaces, so its memory grows with the
  number of VirtualMachines, Secrets and Pods in the cluster. Secrets are the
  worst case, because the cache holds their data while the controller needs
  only the one Secret each `VirtualMachineBMC` references.
- **Planned improvement (Beta):** scope the controller's watches and cache,
  so that its memory and RBAC no longer grow with the whole cluster.
- **Agent:** each agent watches only its own VM and VMI.
- **Standalone mode** adds no controller load.

## Update/Rollback Compatibility

- The transfer changes no APIs and no resource names. The Go module path is
  already `kubevirt.io/kubevirtbmc`.
- Container images keep publishing to the existing `kubevirtbmc/*` Docker Hub
  repositories. Publishing to `quay.io/kubevirt`, like other KubeVirt
  projects, is a Beta item. During the transition
  images are published to both, so existing manifests and Helm values keep
  working.
- GitHub redirects the old repository URLs, including the release download
  URLs used by install manifests. The Helm repository at
  `charts.kubevirtbmc.io` keeps working.
- KubeVirtBMC and KubeVirt are upgraded independently. Some features need a
  minimum KubeVirt version, for example the `DeclarativeHotplugVolumes`
  feature gate for virtual media. These requirements are documented per
  release.

## Functional Testing Approach

All suites below run today in GitHub Actions. They stay as merge-blocking
checks after the transfer (Alpha) and move to KubeVirt Prow in Beta:

- **Unit and envtest** suites for the controller and the agent. Run on every
  PR; any failure blocks merge.
- **e2e** on kind with KubeVirt and CDI: controller lifecycle, IPMI/Redfish
  power and boot actions, virtual media, and standalone mode. Run on every
  PR; any failure blocks merge.
- **Redfish conformance**: the DMTF Redfish-Service-Validator (CSDL schema
  checks) and Redfish-Interop-Validator (Ironic `OpenStackIronicProfile`).
  They run against `hack/redfish/interopserver`, which serves the real
  Redfish resource manager on in-memory fake clients (no cluster). They are
  path-filtered: they run only when a PR touches the Redfish, resource
  manager or session code. Each run validates both the base ref and the PR
  and fails only on failures the PR introduces (`--fail-on-introduced`), so
  known gaps already on `main` do not block unrelated work.
- **Metal3 e2e**: a full Ironic provisioning flow against KubeVirt VMs. It
  takes 40-70 minutes, so it runs on demand: on PRs that touch the Metal3
  test paths, on PRs with the `need-metal3-e2e` label, and on every push to
  `main`, release branches and tags.

On Prow, the conditional suites map as follows:

- Redfish conformance becomes required presubmits with `run_if_changed` on
  the same paths. Tide requires a `run_if_changed` job only when the PR's
  changes match it, and branchprotector leaves it out of the always-required
  contexts. Unrelated PRs do not wait for it, and matching PRs cannot merge
  until it passes. The base-vs-PR diff lives in the make targets, so the job
  runs them with `PULL_BASE_SHA` and exits non-zero only on introduced
  failures.
- Metal3 e2e becomes an optional presubmit (`optional: true`,
  `run_if_changed` on the same paths, or `/test metal3-e2e`) plus a
  postsubmit on `main` and release branches. Tide never waits for it.

## Implementation History

- 2023-11: Started as KubeBMC at SUSE Hack Week 23 (IPMI).
- 2024-04-15: Design proposal accepted ([kubevirt/community#264][dp-pr]).
- 2025-02-10: GSoC project to transfer KubeVirtBMC opened ([kubevirt/community#386][gsoc]). Closed 2025-12-04 without the transfer.
- 2025-12-15: v0.7.0, Redfish virtual media.
- 2026-04: VEP 176 proposes kubevirt-redfish. `kubevirt/redfish-controller` was created 2026-05-13.
- 2026-06 to 2026-10: v0.8.0 to v0.11.0. IPMI toggle, configurable Service type, Multus management network, virtual media TLS and storage options, Metal3 e2e and DMTF conformance in CI.
- 2026-09-02: CNCF blog post [Metal3 meets KubeVirtBMC: Provisioning KubeVirt VMs Like Bare Metal][cncf-blog].
- 2026-11-19: v0.12.0, standalone mode and static `virtbmc` binaries.
- 2026-11-23: Inclusion question raised on kubevirt-dev ([thread][ml]). Discussed at the community call on 2026-11-25, then at the maintainers' meeting. Guidance: propose the inclusion through a VEP.
- 2026-11-30: [Follow-up on the kubevirt-dev thread][ml-reply] confirms the inclusion, the SIG ownership and the exemption from the release timeline.
- 2026-12-03: CNCF blog post [Rebuilding a 2,500-VM test lab on KubeVirt: Keeping IPMI provisioning with KubeVirtBMC][cncf-blog-vsphere].

## Graduation Requirements

Alpha covers what is needed to join the organization without breaking
existing users. Beta moves the project onto KubeVirt infrastructure. GA is
about long-term API and operational stability.

### Alpha

Joining the organization:

- [ ] VEP approved. `kubevirt/kubevirtbmc` and the `kubevirtbmc-maintainers`
  team declared in Peribolos (`kubevirt/project-infra`).
- [ ] Repository transferred with history, issues, releases and GitHub
  redirects kept. Go module path and `bmc.kubevirt.io/v1beta1` API unchanged.
- [ ] Governance aligned with KubeVirt: OWNERS/OWNERS_ALIASES, the KubeVirt
  code of conduct, the KubeVirt security reporting process, and DCO sign-off.
- [ ] Prow merge automation (`/lgtm`, `/approve`, tide) enabled. The existing
  unit and e2e jobs remain required checks. The Redfish conformance jobs
  remain merge-blocking on the PRs they run on (see
  [Functional Testing Approach](#functional-testing-approach)).
- [ ] Metal3 e2e (40-70 min) stays on demand. It runs automatically on PRs
  that change the Metal3 test paths, and on any PR with the
  `need-metal3-e2e` label. Maintainers can apply the label with
  `/label need-metal3-e2e` through the Prow label plugin. It also runs on
  every push to `main`, to release branches and to tags.
- [ ] `go-import` meta tags for `kubevirt.io/kubevirtbmc` added to the
  KubeVirt website, so the vanity import path resolves.
- [ ] First release cut from `kubevirt/kubevirtbmc`. The install manifest and
  Helm chart work from the new location.
- [ ] Virtual BMC section (core operations and user guide only) merged in
  `kubevirt/user-guide`.

### Beta

Running on KubeVirt infrastructure:

- [ ] Images published to `quay.io/kubevirt`, and still published to
  `kubevirtbmc/*` on Docker Hub during the transition.
- [ ] Controller watches and cache scoped (see [Scalability](#scalability)).
- [ ] Unit and e2e presubmits run on KubeVirt Prow. Redfish conformance
  becomes required `run_if_changed` presubmits on the Redfish paths. Metal3
  e2e becomes an optional presubmit (`run_if_changed` or
  `/test metal3-e2e`). Periodic jobs
  run against the latest KubeVirt release and KubeVirt `main`.
- [ ] Supported KubeVirt version matrix published in the docs and covered by
  CI.
- [ ] Upgrade test from the previous KubeVirtBMC release in CI.
- [ ] Release process documented in the repository.
- [ ] Conformance suites (DMTF validator, Metal3 e2e) documented so that
  other KubeVirt Redfish projects can reuse them.

#### On-By-Default Readiness

Not applicable. KubeVirtBMC is an opt-in add-on. Nothing is enabled in
KubeVirt clusters unless the add-on is installed.

### GA

Production stability:

- [ ] `VirtualMachineBMC` API graduated to `bmc.kubevirt.io/v1`, with
  conversion from `v1beta1` and a documented deprecation policy.
- [ ] Controller leader election (`--leader-elect`, already supported)
  enabled by default, and HA behaviour for agents documented.
- [ ] At least two consecutive releases from `kubevirt/kubevirtbmc` with no
  breaking changes.
- [ ] `docs.kubevirtbmc.io` and the `kubevirtbmc/*` Docker Hub images retired,
  with redirects or deprecation notices.

[dp]: https://github.com/kubevirt/community/blob/main/design-proposals/kubevirtbmc.md
[dp-pr]: https://github.com/kubevirt/community/pull/264
[gsoc]: https://github.com/kubevirt/community/issues/386
[adopters]: https://github.com/kubevirtbmc/kubevirtbmc/blob/main/ADOPTERS.md
[ml]: https://groups.google.com/g/kubevirt-dev/c/71gtVI8QIUo
[ml-reply]: https://groups.google.com/g/kubevirt-dev/c/71gtVI8QIUo/m/2KY9P9PxDQAJ
[cncf-blog]: https://www.cncf.io/blog/2026/09/02/metal3-meets-kubevirtbmc-provisioning-kubevirt-vms-like-bare-metal/
[cncf-blog-vsphere]: https://www.cncf.io/blog/2026/12/03/rebuilding-2500-vm-test-lab-on-kubevirt/
[vep-176]: https://github.com/kubevirt/enhancements/blob/main/veps/sig-compute/176-redfish-support/vep.md
[arch]: https://github.com/kubevirtbmc/kubevirtbmc/blob/main/docs/assets/images/kubevirtbmc_architecture.png
