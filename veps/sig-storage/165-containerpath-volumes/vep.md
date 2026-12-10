# VEP #165: ContainerPath Volumes for KubeVirt VirtualMachines

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.8
- This VEP targets beta for version: v1.10
- This VEP targets GA for version:

### Release Signoff Checklist

Items marked with (R) are required *prior to targeting to a milestone / release*.

- [x] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [x] (R) Alpha target version is explicitly mentioned and approved
- [x] (R) Beta target version is explicitly mentioned and approved
- [ ] (R) GA target version is explicitly mentioned and approved

## Overview

This proposal introduces `ContainerPath` volumes for KubeVirt VirtualMachines, allowing users to expose paths in the virt-launcher pod to the VirtualMachine via virtiofs. This feature provides a mechanism to expose data that external systems (cloud provider webhooks, platform infrastructure) implicitly inject into pods, eliminating the need for additional mutating webhooks or custom volume handling.

## Motivation

KubeVirt VirtualMachines currently lack a general mechanism to expose mounted volumes from the pod filesystem to the guest VM. While KubeVirt supports referencing Kubernetes Secrets and ConfigMaps by name (creating new mounts for the VM), there is no way to expose volumes that are already mounted into the pod at specific paths.

The primary motivation is to support data that is **implicitly injected into pods by external systems** (mutating webhooks, platform infrastructure) without user intervention. This creates a "chicken and egg" problem: the data appears in the pod automatically, but there's no way to expose it to the VM without additional custom webhooks or configuration.

This limitation creates challenges in several scenarios:

- **Cloud Provider Service Account Tokens**: AWS IAM Roles for Service Accounts (IRSA) injects credentials at `/var/run/secrets/eks.amazonaws.com/serviceaccount` via a mutating webhook, requiring additional webhooks like [irsa-mutation-webhook](https://github.com/kubevirt/irsa-mutation-webhook) to make these available to VMs
- **Azure Workload Identity**: Azure AD Workload Identity injects a federated identity token under `/var/run/secrets/azure` via a mutating webhook (the exact mount path depends on the webhook version, see [Azure Workload Identity](#azure-workload-identity)), requiring the pod to carry the `azure.workload.identity/use: "true"` label and a ServiceAccount annotated with the managed identity's client ID. As with IRSA, there is no way to expose this token to the VM guest without additional custom tooling

> **Note:** GKE Workload Identity does not require this mechanism. GKE runs a node-level metadata server proxy (a DaemonSet) that intercepts pod requests to the metadata server and transparently exchanges the pod's Kubernetes ServiceAccount identity for GCP credentials. No token file is ever mounted into the pod, so there is nothing for a `containerPath` volume to expose.
- **Trusted Execution Environments (TEE)**: Confidential computing scenarios often require attestation tokens and runtime-injected secrets that are mounted into pods by platform infrastructure via CSI drivers or init containers

Currently, these scenarios require custom solutions, typically involving mutating webhooks that transform pod specifications or duplicate volume mounts. A general-purpose escape hatch for exposing implicitly-injected pod paths to VMs would eliminate this complexity.

Because the data is injected by systems KubeVirt does not control, the mount path is also not under the user's control. Injectors can and do change their layout between releases: an upgrade can change the depth of the mount or add a per-pod directory, as Azure Workload Identity did in v1.6 (see [the example](#azure-workload-identity-across-webhook-versions)). A VM spec with a fixed `path` stops working when the injector is upgraded, and a running VM can be live migrated to a target pod that was mutated by a newer injector than its source pod. The [path matching extension](#path-matching-glob-patterns-and-fallbackpaths) lets a VM spec describe such layouts without KubeVirt hardcoding knowledge of any particular injector.

## Goals

- Provide a declarative API for exposing mounted volumes from the virt-launcher pod to the VirtualMachine guest
- Support virtiofs as the transport mechanism for maximum compatibility and performance
- Enable read-only access initially to support secret injection use cases securely
- Eliminate the need for mutating webhooks for common cloud provider identity patterns
- Maintain consistency with existing KubeVirt volume handling patterns (similar to Secret volumes)
- Support only filesystem-based access (no disk device exposure)
- Tolerate injectors whose mount path varies between versions or per pod, without encoding knowledge of specific injectors in KubeVirt
- Report which pod path was actually shared with the guest

## Non Goals

- **Replacing Existing Volume Types**: For cases where you want to reference a Kubernetes Secret or ConfigMap object directly by name, continue using the existing Secret and ConfigMap volume types. ContainerPath is for exposing already-mounted paths in the pod
- **Explicit Volume Configuration (e.g., CSI Secrets)**: The primary focus is on **implicitly-injected data** by webhooks and platform infrastructure. While ContainerPath can technically expose explicitly-configured volumes (like CSI Secrets Store volumes), these scenarios may be better served by dedicated volume types in the future since users already control the pod configuration
- **Write Support**: Initial implementation will focus on read-only access. Write support may be considered in future iterations based on user demand and security implications
- **Disk Device Support**: ContainerPath volumes will only be exposed as filesystems via virtiofs, not as block devices or disk images
- **Arbitrary Host Path Access**: This feature does not provide access to the host filesystem, only paths within the virt-launcher pod
- **Automatic Discovery**: Users must explicitly configure ContainerPath volumes; there is no automatic detection or mounting of pod paths. Glob patterns and `fallbackPaths` only select among volumeMounts that match what the user wrote
- **Injector-Specific Knowledge**: KubeVirt does not ship built-in knowledge of where particular injectors (AWS, Azure, Vault, ...) mount their data. Platform-specific integrations that add containerPath volumes on the user's behalf are out of scope for core KubeVirt
- **Backwards Compatibility with Legacy Webhook Solutions**: Existing webhook-based solutions will continue to work but are not a primary consideration for this design

## Definition of Users

- **Platform Engineers**: Infrastructure teams deploying KubeVirt in cloud environments with managed identity services (AWS IRSA, Azure Workload Identity)
- **Application Developers**: Developers building cloud-native applications that need to access cloud provider SDKs and services from within VMs
- **Security Teams**: Teams implementing confidential computing and TEE-based workloads requiring attestation tokens

## User Stories

- As a platform engineer deploying KubeVirt on EKS, I want my VirtualMachines to automatically have access to AWS credentials injected via IRSA without maintaining a separate mutating webhook
- As a platform engineer on Azure, I want my VirtualMachines to seamlessly access Azure services using Workload Identity credentials mounted in the pod
- As an application developer, I want my VM-based application to use the AWS SDK with IRSA credentials that are automatically mounted at the expected path
- As a security team member implementing confidential computing, I want to expose attestation tokens and runtime secrets that are injected into my pod to the trusted VM guest
- As a platform engineer on Azure, I want my VMs to keep receiving Workload Identity tokens when the Azure Workload Identity webhook is upgraded and its mount path changes, including VMs that are live migrated across that upgrade. If the upgrade also changes the token's file name within the mount, I reconfigure the guest application to use the new file name
- As a VM owner, I want to see which path in the virt-launcher pod was actually shared with my guest, so I can tell whether credentials reached the VM and debug when they did not

## Repos

[KubeVirt](https://github.com/kubevirt/kubevirt)

## Design

The design introduces a new volume source type, `containerPath`, which can be used in the `spec.template.spec.volumes` section of a VirtualMachine or VirtualMachineInstance. This volume source references a path within the virt-launcher pod filesystem that corresponds to a mounted volume.

### Key Design Principles

1. **Volume-Mount-Only**: ContainerPath volumes must reference paths that correspond to volumeMounts in the virt-launcher compute container. This provides a clear security boundary - only explicitly mounted volumes can be exposed, not arbitrary filesystem paths
2. **Filesystem-Only**: ContainerPath volumes are exposed exclusively via virtiofs, not as disk devices
3. **Read-Only Default**: Initial implementation supports only read-only access for security
4. **Explicit Configuration**: Users must explicitly declare containerPath volumes; no automatic mounting
5. **Pod-Scoped**: Paths are resolved within the virt-launcher pod, not the host
6. **Consistency with Secrets**: Implementation follows the same patterns as Secret volume handling in KubeVirt

### API Design

A new `ContainerPathVolumeSource` will be added to the KubeVirt API:

```go
type ContainerPathVolumeSource struct {
    // Path is the path within the virt-launcher pod to expose to the VM.
    // Must start with '/' and must not contain '..' (existing CEL rules).
    // The path must correspond to a volumeMount in the virt-launcher compute container.
    // This ensures only explicitly mounted volumes can be exposed, not arbitrary filesystem paths.
    // With PathType Glob, the path may contain wildcards; see "Path Matching" below.
    // Required
    Path string `json:"path"`

    // PathType determines how Path and FallbackPaths are interpreted.
    // Exact (default): each entry is a literal path.
    // Glob: each entry may contain glob wildcards.
    // +optional
    // +kubebuilder:validation:Enum=Exact;Glob
    PathType *ContainerPathType `json:"pathType,omitempty"`

    // FallbackPaths are tried in order when Path does not resolve to a
    // volumeMount. The first entry that resolves is shared with the VM.
    // Each entry follows the same rules as Path, including PathType and
    // the same CEL rules.
    // +optional
    // +kubebuilder:validation:MaxItems=4
    // +listType=atomic
    FallbackPaths []string `json:"fallbackPaths,omitempty"`

    // ReadOnly specifies whether the volume should be mounted read-only
    // Optional, defaults to true
    // +optional
    ReadOnly *bool `json:"readOnly,omitempty"`
}

type ContainerPathType string

const (
    ContainerPathTypeExact ContainerPathType = "Exact"
    ContainerPathTypeGlob  ContainerPathType = "Glob"
)
```

The volume source is added to the existing `VolumeSource` union type:

```go
type VolumeSource struct {
    // ... existing volume sources ...

    // ContainerPath represents a path in the virt-launcher pod
    // +optional
    ContainerPath *ContainerPathVolumeSource `json:"containerPath,omitempty"`
}
```

The VMI's per-volume status reports the path that was shared (see [Resolved Path Status](#resolved-path-status)):

```go
type VolumeStatus struct {
    // ... existing fields ...

    // ContainerPathVolume shows information about a containerPath volume
    // +optional
    ContainerPathVolume *ContainerPathVolumeStatus `json:"containerPathVolume,omitempty"`
}

type ContainerPathVolumeStatus struct {
    // ResolvedPath is the path in the virt-launcher compute container that
    // was selected to be shared with the guest. Empty when no path could be
    // resolved. It does not indicate that the guest has mounted the filesystem.
    // +optional
    ResolvedPath string `json:"resolvedPath,omitempty"`
}
```

### Implementation Details

1. **VolumeMount Resolution**: Paths are resolved against the volumeMounts of the virt-launcher compute container when the virt-launcher pod is created, because injected mounts do not exist before that:
   - The path must exactly match a volumeMount's mountPath, OR
   - The path must be a subpath of a volumeMount's mountPath (for nested directories within a mount)
   - Paths containing `..` are rejected at admission, and symlinks that would escape the volumeMount boundary are rejected
   - The volumeMount must not be under a path reserved for KubeVirt's own use (for example `/var/run/kubevirt` and `/var/run/libvirt`)
   - This ensures only explicitly declared volumes can be exposed, providing a clear security boundary
   - If the path does not resolve, nothing is shared for the volume and the VMI reports `Synchronized=False` with reason `MissingVirtiofsContainers`
2. **Backing Volume Type Restriction**: The volumeMount referenced by a containerPath volume must be backed by one of a limited set of Kubernetes volume types: `ConfigMap`, `Secret`, `Projected`, `DownwardAPI`, or `EmptyDir`. PVCs and HostPath volumes are explicitly not supported, since these are already addressable via existing KubeVirt volume types or are out of scope for the pod-local, credential/config-oriented use cases this feature targets
3. **Volume Resolution**: The virt-launcher pod will validate that the specified path exists and is accessible at runtime
4. **Virtiofs Integration**: The path will be exposed to the VM using the existing virtiofs infrastructure, similar to how Secret volumes are handled
5. **Mount Options**: The volume will be mounted read-only by default, with the read-only constraint enforced at both the virtiofs and libvirt domain levels
6. **Additional Validation**: API validation will also ensure:
   - Path is an absolute path
   - Volume name is unique within the VM spec
7. **Security**: Access is limited to volumeMounts backed by the supported volume types in the virt-launcher pod, preventing exposure of arbitrary filesystem paths or host filesystem access
8. **Feature Gate**: `ContainerPathVolumes` is enabled via `spec.configuration.developerConfiguration.featureGates` on the KubeVirt CR. It also covers `pathType: Glob` and `fallbackPaths`: they extend containerPath resolution without widening its security boundary, and a separate alpha gate would leave the Azure Workload Identity breakage unfixed by default

### Path Matching (Glob Patterns and fallbackPaths)

#### Glob Patterns

With the default `pathType: Exact`, `path` and every `fallbackPaths` entry are literal paths, so existing VM specs keep their meaning. With `pathType: Glob`, entries may contain wildcards using the syntax of Go's [`path.Match`](https://pkg.go.dev/path#Match). A wildcard matches within a single path component, never across `/`, and `\` escapes a metacharacter. An entry without wildcards is resolved as an exact path.

A pattern is matched against the mountPaths of eligible volumeMounts in the compute container (supported backing volume type, not under a reserved path), never against the container filesystem. Anything after the last wildcard component is a subpath within the matched mount: `/var/run/secrets/azure/wi/*/token` matches a mount at `/var/run/secrets/azure/wi/<anything>` and shares its `token` subdirectory.

- Exactly one match: the path resolves to it
- No match: the path does not resolve
- More than one match: the path is ambiguous. Nothing is shared, the VMI reports the matching volumeMounts, and `fallbackPaths` are not tried

In addition to the existing path rules, admission rejects invalid patterns, a wildcard in the first path component (so a pattern cannot range over the whole root), and `**`, which has no recursive meaning in `path.Match`.

#### `fallbackPaths`

`fallbackPaths` is an optional, ordered list of up to 4 additional paths that follow the same rules as `path`. Resolution tries `path` first, then each fallback in order, and shares the first entry that resolves. An entry that matches nothing is skipped. An ambiguous entry stops resolution, so a misconfiguration is not hidden by a later entry.

Entries are matched against volumeMounts, not files. If the compute container mounts `/identity` and `path` is `/identity/token`, the path resolves even if `token` never appears, and fallbacks are not tried. Fallbacks cover layouts at different depths, which one pattern cannot, such as `/var/run/secrets/azure/tokens` and `/var/run/secrets/azure/wi/<hash>`.

#### Resolution Against the Final Pod

Other mutating webhooks can add volumeMounts after KubeVirt's virt-launcher pod webhook has run, which can change the result of resolution. What is shared must match resolution against the final pod. If a launcher pod shares a path other than the one resolution selects, virt-controller does not start the VM in it and reports `Synchronized=False` with reason `ContainerPathResolutionMismatch`, because that path could hold a different credential than intended. Launcher pods created before this extension continue to work.

#### Live Migration

The target pod resolves each volume independently, so after an injector upgrade it may share a different path while the guest keeps the same virtiofs mount tag. File names within that mount depend on the injector (see the [Azure example](#azure-workload-identity-across-webhook-versions)). If the target cannot share a volume that the source shares, or shares a path that does not match resolution, the migration fails and the VM keeps running on the source. The target never picks one of several matches or shares an empty placeholder; keep patterns as narrow as the injector's layout allows.

### Resolved Path Status

`status.volumeStatus[].containerPathVolume.resolvedPath` reports the path in the compute container that is shared for each containerPath volume, including exact paths. It is empty when nothing is shared, and after a live migration it reflects the target once the target becomes active. It shows what the pod exports, not that an application in the guest can read it.

### Relationship to Existing Features

- **Secret Volumes**: ContainerPath follows the same filesystem-based exposure pattern
- **ConfigMap Volumes**: Similar read-only semantics
- **Virtiofs**: Leverages existing virtiofs infrastructure for all filesystem sharing
- **Hotplug**: ContainerPath volumes will not support hotplug in the initial implementation

## API Examples

### AWS IRSA Example

First, create a ServiceAccount with the IRSA annotation:

```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: aws-irsa-sa
  namespace: default
  annotations:
    eks.amazonaws.com/role-arn: arn:aws:iam::123456789012:role/my-role
```

Then create a VirtualMachine that uses this ServiceAccount and exposes the injected credentials:

```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachine
metadata:
  name: aws-vm
  namespace: default
spec:
  running: true
  template:
    spec:
      domain:
        devices:
          filesystems:
          - name: aws-irsa-sa
            virtiofs: {}
          - name: aws-token
            virtiofs: {}
        resources:
          requests:
            memory: 1Gi
      volumes:
      - name: aws-irsa-sa
        serviceAccount:
          serviceAccountName: aws-irsa-sa
      - name: aws-token
        containerPath:
          path: /var/run/secrets/eks.amazonaws.com/serviceaccount
          readOnly: true
```

When the virt-launcher pod is created, the EKS Pod Identity Webhook will inject AWS credentials at `/var/run/secrets/eks.amazonaws.com/serviceaccount`, which the ContainerPath volume then exposes to the VM guest.

### Azure Workload Identity Example

Azure Workload Identity requires the virt-launcher pod to carry the `azure.workload.identity/use: "true"` label and use a ServiceAccount annotated with the managed identity's client ID. The Azure Workload Identity mutating webhook then injects a federated identity token. With webhook v1.5 and earlier, it is mounted at `/var/run/secrets/azure/tokens`:

```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: azure-wi-sa
  namespace: default
  annotations:
    azure.workload.identity/client-id: <AZURE_CLIENT_ID>
```

```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachine
metadata:
  name: azure-vm
  namespace: default
spec:
  running: true
  template:
    metadata:
      labels:
        azure.workload.identity/use: "true"
    spec:
      domain:
        devices:
          filesystems:
          - name: azure-wi-sa
            virtiofs: {}
          - name: azure-token
            virtiofs: {}
        resources:
          requests:
            memory: 1Gi
      volumes:
      - name: azure-wi-sa
        serviceAccount:
          serviceAccountName: azure-wi-sa
      - name: azure-token
        containerPath:
          path: /var/run/secrets/azure/tokens
          readOnly: true
```

Inside the guest, the application sets `AZURE_FEDERATED_TOKEN_FILE` and `AZURE_CLIENT_ID` to use the exposed token with the Azure SDK.

### Azure Workload Identity Across Webhook Versions

The Azure Workload Identity webhook has mounted its token at three different paths:

| Webhook version | Mount path | Token file within the mount |
|---|---|---|
| v1.5 and earlier | `/var/run/secrets/azure/tokens` | `azure-identity-token` |
| v1.6.0 ([Azure/azure-workload-identity#1720](https://github.com/Azure/azure-workload-identity/pull/1720)) | `/var/run/secrets/azure/wi` | `token/azure-identity-token` |
| v1.6.1 and later ([Azure/azure-workload-identity#1749](https://github.com/Azure/azure-workload-identity/pull/1749)) | `/var/run/secrets/azure/wi/<hash>`, where `<hash>` is derived from the pod | `token/azure-identity-token` |

A single volume can cover all three layouts:

```yaml
      volumes:
      - name: azure-token
        containerPath:
          pathType: Glob
          path: /var/run/secrets/azure/wi/*        # v1.6.1 and later
          fallbackPaths:
          - /var/run/secrets/azure/wi              # v1.6.0
          - /var/run/secrets/azure/tokens          # v1.5 and earlier
          readOnly: true
```

On v1.6.1 and later, `path` matches the hashed mount. On v1.6.0 the first fallback matches, and on v1.5 the second. `resolvedPath` shows which one was used.

Path matching does not hide the change in the token's file name between v1.5 and v1.6. A VM live migrated across that change still receives the token, but a guest application using the old `AZURE_FEDERATED_TOKEN_FILE` must be reconfigured. Migration between v1.6.x versions needs no guest changes.

### Confidential Computing / TEE Example

```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachine
metadata:
  name: confidential-vm
spec:
  running: true
  template:
    spec:
      domain:
        devices:
          filesystems:
          - name: attestation
            virtiofs: {}
          - name: runtime-secrets
            virtiofs: {}
        resources:
          requests:
            memory: 2Gi
      volumes:
      - name: attestation
        containerPath:
          path: /run/attestation
          readOnly: true
      - name: runtime-secrets
        containerPath:
          path: /run/secrets/runtime
          readOnly: true
```

## Alternatives

### Alternative 1: Use Existing Secret and ConfigMap Volume Types

Use the existing Secret and ConfigMap volume types to expose this data.

**Pros:**
- No new API needed
- Reuses existing, well-tested volume types

**Cons:**
- Secret and ConfigMap volumes reference Kubernetes objects **by name**, not mounted paths
- Cloud provider credentials (IRSA, Workload Identity) are injected as **projected volumes** by mutating webhooks, not as Secret objects - the tokens are dynamically generated via the TokenRequest API and aren't stored in etcd
- Even if you could copy credential data into Secrets, it would require syncing and create staleness issues (tokens expire and rotate)
- Creates duplicate mounts (once by Kubernetes into the pod, again by KubeVirt from the object)
- Doesn't solve the core problem: data is implicitly injected by external systems without user control

**Conclusion:** Rejected because these volume types work by referencing objects by name, not by referencing already-mounted paths in the pod

### Alternative 2: Extend Secret and ConfigMap Volume Sources

Instead of a new volume source, extend Secret and ConfigMap to support arbitrary paths.

**Pros:**
- Reuses existing volume types
- No new API surface

**Cons:**
- Semantically incorrect (not all paths are secrets or configmaps)
- Would require significant API changes to existing stable types
- Doesn't support non-Kubernetes-object paths (e.g., runtime-injected credentials)
- Creates confusion about what Secret/ConfigMap volumes represent

**Conclusion:** Rejected due to semantic mismatch and API complexity

### Alternative 3: Mutating Webhooks (Status Quo)

Continue requiring mutating webhooks for each use case.

**Pros:**
- No KubeVirt code changes required
- Maximum flexibility for webhook implementations

**Cons:**
- Requires deploying and maintaining separate webhook infrastructure
- Each cloud provider/scenario needs custom webhook
- Webhook failures can block VM creation
- Poor user experience
- Operational complexity

**Conclusion:** Rejected as the problem this VEP aims to solve

### Alternative 4: Allow Any Arbitrary Path (No VolumeMount Constraint)

Allow ContainerPath to reference any path in the virt-launcher pod, with a blacklist of sensitive system paths (`/proc`, `/sys`, `/dev`, etc.).

**Pros:**
- Maximum flexibility
- Simpler API - no need to understand volumeMounts

**Cons:**
- Much larger attack surface - users could attempt to expose any filesystem path
- Requires complex path validation and blacklist maintenance
- Difficult to reason about security - what other paths should be blacklisted?
- Path traversal concerns require extensive validation
- Doesn't align with Kubernetes' volume-based model
- Security reviewers must consider the entire filesystem, not just declared volumes
- Potential for accidental exposure of sensitive data (logs, configs, etc.)

**Conclusion:** Rejected in favor of volumeMount-only constraint for better security posture and clearer boundaries

### Alternative 5: Sidecar Container with Shared Volume

Use a sidecar container to copy data to a shared emptyDir volume.

**Pros:**
- No KubeVirt changes needed
- Works today

**Cons:**
- Requires sidecar for every VM
- Data staleness issues (copies may be out of date)
- Increased resource usage
- Complex to implement for dynamic tokens

**Conclusion:** Rejected due to operational complexity and staleness issues

### Alternatives for Path Matching

These were considered for the path matching extension, not for containerPath volumes as a whole.

- **Regular expressions in `path`**: more expressive, but easy to over-match (`.*` crosses `/`) and harder to check against reserved paths. Rejected in favor of single-component globs plus `fallbackPaths`
- **Glob in `path` without opt-in**: glob metacharacters are literal in the existing beta API, so an existing `path: /data/a[1]` could start matching `/data/a1`. Rejected; globs are opt-in with `pathType`, following Ingress `pathType`
- **Patterns only in `fallbackPaths`**: avoids a new field, but `path` and `fallbackPaths` would follow different rules. Rejected
- **A `paths` list replacing `path`**: `paths: [a, b]` reads as "share both", and clients reading `path` would see it empty. Rejected in favor of the additive `fallbackPaths`
- **Built-in knowledge of injectors** (for example `source: azure-workload-identity`): KubeVirt would have to track third-party releases. Rejected for core KubeVirt; platform-specific integrations can build on containerPath

## Scalability

ContainerPath volumes have minimal scalability impact:

- **No Additional Pods**: Unlike hotplug volumes, ContainerPath volumes don't require attachment pods
- **Virtiofs Overhead**: Shares the same virtiofs infrastructure as Secret and ConfigMap volumes, so overhead is equivalent
- **Path Resolution**: Minimal CPU/memory overhead for path resolution and validation
- **Storage**: No additional storage required; paths reference existing pod data

The primary scalability consideration is the number of virtiofs mounts per VM, which is already limited by the virtiofs infrastructure and is shared across all filesystem volume types.

## Update/Rollback Compatibility

**Upgrade:**
- New API field `containerPath` is additive and optional
- Existing VMs without containerPath volumes are unaffected
- VMs with containerPath volumes require virt-launcher and libvirt components that support the feature
- Feature gate `ContainerPathVolumes` will guard the functionality during alpha/beta phases
- `pathType`, `fallbackPaths` and `status.volumeStatus[].containerPathVolume` are additive and optional
- `pathType` defaults to `Exact`, so existing paths keep their literal meaning, including any that contain glob metacharacters

**Rollback:**
- Rolling back to a version without ContainerPath support will cause VMs using this feature to fail validation
- Existing running VMs will continue to run but cannot be updated
- Users must remove containerPath volumes from VM specs before rollback to ensure VM lifecycle operations work
- Rolling back to a version without path matching: `pathType` and `fallbackPaths` are dropped and a pattern in `path` is treated as a literal path, which will not resolve. Users should replace patterns and fallbacks with an exact path before rolling back

**VM Migration:**
- Both source and destination pods must support containerPath volumes
- Behavior depends on the backing volume type of the referenced volumeMount:
  - Secret, ConfigMap, Projected, and DownwardAPI (including ServiceAccount tokens) volumes are re-projected on the target node by Kubernetes, so containerPath volumes backed by these types continue to work transparently after migration
  - EmptyDir volumes are not automatically repopulated on the target node. If an EmptyDir path is populated by a sidecar (e.g., the HashiCorp Vault Agent Injector), the sidecar starts on the target pod and repopulates the data; a plain EmptyDir with no such sidecar will be empty after migration
- See [Live migration](#live-migration) for target path selection and failure handling.

## Functional Testing Approach

**Note on Cloud Provider Testing**: While the primary use cases involve cloud provider credential injection (IRSA, Workload Identity), the core functionality can be fully tested without cloud provider infrastructure. Tests simulate credential injection by pre-populating directories in the pod, which is functionally equivalent to what cloud provider webhooks do.

### Unit Tests
- API validation for ContainerPathVolumeSource
  - Valid absolute paths that match volumeMounts
  - Invalid relative paths
  - Paths that don't correspond to any volumeMount (should be rejected)
  - Subpaths within a volumeMount (should be accepted, e.g., `/mnt/secret/token`)
  - Path traversal attempts (should be rejected, e.g., `/mnt/secret/../../etc/passwd`)
- VolumeMount validation logic
  - Rejection of any path or `fallbackPaths` entry containing `..` or not starting with `/`
  - Validation that the path stays within volumeMount boundaries
- Volume resolution logic
- Virtiofs mount configuration generation
- Path matching
  - `pathType: Exact` treats glob metacharacters literally
  - Pattern validation: invalid syntax, wildcard in the first component, `**`
  - Zero, one and multiple matches; reserved and ineligible volumeMounts are never matched
  - `fallbackPaths` order, skipping entries that match nothing, stopping on an ambiguous entry
  - A mount added by a later webhook changes the selection, and a pod whose shared path does not match resolution is not started
  - `resolvedPath` for exact paths, subpaths, patterns and fallbacks

### Functional Tests
- VM with single containerPath volume boots successfully
- VM can read files from containerPath-mounted filesystem
- Multiple containerPath volumes in single VM
- Read-only enforcement (write operations fail)
- VM with containerPath volume can be stopped and restarted
- Path validation errors are properly reported

### Integration Tests
- Simulated credential injection: Pre-populate paths in pod, verify VM can read them via containerPath (tests IRSA/Workload Identity pattern without requiring actual cloud infrastructure)
- Service account token pattern: VM reads Kubernetes SA token from standard `/var/run/secrets/kubernetes.io/serviceaccount` path
- Non-existent path results in appropriate error
- VM migration with containerPath volumes
- Large directory trees exposed via containerPath
- Dynamic file updates: Files updated in pod are visible in VM (tests token rotation scenarios)
- Glob pattern resolving to a per-pod mount injected by a test webhook, and `fallbackPaths` resolving to a later entry; `resolvedPath` reflects the selection
- Live migration where the source and target pods have different mount paths but the same file layout (simulates an injector upgrade): the guest reads a rotated token through the same file name after migration
- Live migration where the target cannot resolve a path: the migration fails and the VM keeps running on the source
- KubeVirt upgrade with a running containerPath VM: the VM stays synchronized and can be live migrated

### Security Tests
- Attempt to reference paths that don't correspond to volumeMounts is rejected (e.g., `/etc/passwd`, `/var/log`)
- Attempt to reference system paths like `/proc`, `/sys`, `/dev` is rejected (these should never be volumeMounts)
- Read-only volumes cannot be written to
- Subpaths within a valid volumeMount are accepted (e.g., if `/mnt/secret` is a volumeMount, `/mnt/secret/token` should work)
- Path traversal attempts to escape a valid volumeMount are rejected:
  - Example: `/mnt/secret/../../etc/passwd` where `/mnt/secret` is a valid volumeMount - should be rejected
  - Example: `/var/run/secrets/eks.amazonaws.com/serviceaccount/../../../etc/passwd` - should be rejected
  - Any path containing `..` is rejected at admission, in `path` and in `fallbackPaths`
- Glob patterns cannot be used to reach reserved paths: patterns such as `/var/run/*` or `/run/kube*` never resolve to `/var/run/kubevirt`, `/run/kubevirt` or other reserved volumeMounts
- Patterns with a wildcard in the first component (`/*`, `/v*/run`) are rejected

## Implementation History

- 2026-02-24: [kubevirt/kubevirt#16662](https://github.com/kubevirt/kubevirt/pull/16662) merged, implementing ContainerPath volumes behind the `ContainerPathVolumes` feature gate (alpha, v1.8)
- 2026-12-04: VEP updated with the path matching extension (opt-in glob patterns with `pathType: Glob`, `fallbackPaths`) under the existing `ContainerPathVolumes` feature gate, and with `resolvedPath` in VMI volume status, motivated by Azure Workload Identity changing its token mount path in v1.6.0 and v1.6.1

## Graduation Requirements

### Alpha

- [x] Feature gate `ContainerPathVolumes` guards all functionality
- [x] API validation ensures:
  - Absolute paths only
  - Paths correspond to volumeMounts in the virt-launcher compute container
  - Unique volume names
- [x] Basic implementation supporting read-only access via virtiofs
- [x] Unit tests covering API validation, volumeMount validation, and core logic
- [x] Functional tests covering basic use cases
- [x] Documentation for API fields and basic usage examples, including the volumeMount constraint

### Beta

- [ ] Feature gate enabled by default
- [ ] Comprehensive functional test coverage including:
  - Simulated credential injection patterns (mimics IRSA/Workload Identity without requiring cloud infrastructure)
  - Service account token access
  - Multiple containerPath volumes per VM
  - Dynamic file updates visible in VM (token rotation scenarios)
- [x] Migration support validated
- [x] User documentation with real-world examples for AWS IRSA and Azure Workload Identity scenarios
- [x] At least 2 releases of alpha testing with user feedback incorporated
- [ ] (Optional) Community validation of IRSA/Workload Identity patterns by users with cloud provider access
- [ ] `status.volumeStatus[].containerPathVolume.resolvedPath` reported for containerPath volumes

### Path Matching Extension (v1.11)

Path matching is added to the beta feature under the existing gate. Before it ships:

- [ ] `pathType`, `fallbackPaths` and their validation
- [ ] Resolution against the final pod
- [ ] Unit and functional tests for pattern matching, fallbacks and live migration across a layout change
- [ ] User documentation, including the Azure Workload Identity example

Before GA:

- [ ] At least one release with path matching available, with user feedback incorporated
- [ ] (Optional) Validation against a real Azure Workload Identity upgrade (v1.5 to v1.6.x) by users with cloud provider access

### GA

- [ ] Feature gate removed
- [ ] Production usage by at least 3 organizations
- [ ] No critical bugs reported in beta phase for at least 2 releases
- [ ] Comprehensive user guide and troubleshooting documentation
- [ ] Performance testing shows acceptable overhead
- [ ] (Optional) Write support added if user demand and security review support it
- [ ] (Optional) Hotplug support if there is demonstrated need

## Security Considerations

### VolumeMount-Only Constraint

The primary security control is that **ContainerPath volumes can only reference paths that correspond to volumeMounts** in the virt-launcher compute container. This design provides significant security benefits:

1. **Clear Security Boundary**: Only explicitly declared volumes in the pod spec can be exposed. No arbitrary filesystem paths, no accidental exposure of sensitive system paths
2. **Self-Documenting**: Security reviewers can look at the volumeMounts list to understand what data could potentially be exposed to VMs
3. **Simplified Path Traversal Validation**: Path validation only needs to ensure paths stay within volumeMount boundaries. Paths containing `..` are rejected at admission, which prevents escape attempts (e.g., `/mnt/secret/../../etc/passwd`)
4. **Aligns with Kubernetes Principles**: Everything is volumes, following standard Kubernetes resource patterns
5. **Reduced Attack Surface**: Attackers cannot attempt to expose arbitrary paths like `/var/log`, `/etc`, or other non-volume directories

### Additional Path Restrictions

ContainerPath volumes have additional restrictions:

1. **Pod-Scoped Only**: Paths are resolved within the virt-launcher pod container, not the host
2. **Absolute Paths Required**: Relative paths are rejected to prevent confusion
3. **VolumeMount Validation**: Paths must correspond to a volumeMount in the compute container (exact match or subpath), and that volumeMount must be backed by one of the supported volume types (ConfigMap, Secret, Projected, DownwardAPI, EmptyDir)
4. **Path Traversal Prevention**: Paths containing `..` are rejected at admission, and the path must remain within the volumeMount boundary. Attempts to escape via `..` or symlinks are rejected (e.g., `/mnt/secret/../../etc/passwd` is invalid even if `/mnt/secret` is a valid volumeMount)
5. **Coarse-Grained Exposure**: A containerPath volume exposes **all files** under the referenced path to the guest, not individual files. Cluster administrators should use RBAC and admission policy to control which ServiceAccounts and identities are paired with which VMs, since anything mounted under the exposed path becomes visible to the guest
6. **Reserved Paths**: Paths used by KubeVirt itself (for example `/var/run/kubevirt`, `/var/run/libvirt` and their `/run` equivalents) cannot be exposed. The check is applied both to the path in the spec and to the volumeMount it resolves to

### Glob Patterns and fallbackPaths

Glob patterns and `fallbackPaths` do not widen the security boundary:

- Patterns are opt-in with `pathType: Glob`. Existing paths keep their literal meaning
- Wildcards match volumeMount paths only, and every candidate must pass the same checks as an exact path, including the reserved-path check, so `/var/run/*` cannot reach `/var/run/kubevirt`
- A wildcard matches within one component and cannot appear in the first one, and an ambiguous match shares nothing
- What is shared must match resolution against the final pod

### Read-Only Default

The initial implementation enforces read-only access to:
- Prevent VMs from modifying pod filesystem state
- Protect credential files from being overwritten
- Reduce risk of privilege escalation attacks

### Audit Logging

ContainerPath volume usage should be logged for audit purposes:
- Volume source configuration (path)
- Mount operations
- Access denials

### Future Write Support Considerations

If write support is added in the future, additional protections will be required:
- Explicit write permission flag (opt-in)
- Additional validation of writable paths
- Consideration of SELinux/AppArmor contexts
- Clear documentation of security implications

## Use Case Deep Dive

### AWS IRSA (IAM Roles for Service Accounts)

**Background**: AWS EKS IRSA allows pods to assume IAM roles without long-lived credentials. The workflow:
1. Administrator creates a Kubernetes ServiceAccount with the annotation `eks.amazonaws.com/role-arn: arn:aws:iam::ACCOUNT:role/ROLE_NAME`
2. When a pod uses this ServiceAccount, the **EKS Pod Identity Webhook** (a mutating admission webhook) intercepts pod creation
3. The webhook automatically injects into the pod:
   - Environment variables: `AWS_ROLE_ARN`, `AWS_WEB_IDENTITY_TOKEN_FILE`, `AWS_REGION`
   - A projected volume mounted at `/var/run/secrets/eks.amazonaws.com/serviceaccount/` containing a web identity token
4. AWS SDKs automatically detect these environment variables and exchange the token for temporary IAM credentials

**Current Problem**: The webhook injects credentials into the virt-launcher pod, but:
- The VM guest doesn't have the environment variables
- The VM guest can't access the mounted token directory
- Applications running in VMs can't authenticate to AWS services
- Currently requires [irsa-mutation-webhook](https://github.com/kubevirt/irsa-mutation-webhook) to duplicate the credentials into the VM

**Solution with ContainerPath**:
1. The virt-launcher pod gets IRSA credentials injected at `/var/run/secrets/eks.amazonaws.com/serviceaccount/`
2. A ContainerPath volume exposes this path to the VM guest via virtiofs
3. Applications in the VM can read the token and environment variables from the mounted filesystem
4. The AWS SDK in the VM works automatically (with proper environment variable configuration)

**Benefit**: Removes need for custom mutating webhooks, simplifies deployment, and provides a declarative configuration

### Azure Workload Identity

**Background**: Azure AD Workload Identity allows pods to authenticate to Azure AD without long-lived credentials. The workflow:
1. Administrator creates a Kubernetes ServiceAccount annotated with `azure.workload.identity/client-id: <AZURE_CLIENT_ID>`
2. The pod is labeled `azure.workload.identity/use: "true"`
3. When such a pod is created, the **Azure Workload Identity mutating webhook** intercepts pod creation
4. The webhook automatically injects into the pod:
   - Environment variables: `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_FEDERATED_TOKEN_FILE`
   - A projected volume containing a federated identity token. Its location depends on the webhook version (see [the version table](#azure-workload-identity-across-webhook-versions)); `AZURE_FEDERATED_TOKEN_FILE` always points at it, but a fixed containerPath `path` does not follow it
5. Azure SDKs automatically detect these environment variables and exchange the token for an Azure AD access token

**Current Problem**: The webhook injects credentials into the virt-launcher pod, but the VM guest has no visibility into the environment variables or the mounted token directory, so applications running in VMs cannot authenticate to Azure services without custom tooling.

**Solution with ContainerPath**:
1. The virt-launcher pod gets a federated identity token injected by the webhook
2. A ContainerPath volume exposes the token directory to the VM guest via virtiofs. A glob pattern with `fallbackPaths` keeps it available across webhook upgrades (see [the example](#azure-workload-identity-across-webhook-versions))
3. Applications in the VM can read the token from the mounted filesystem, and set `AZURE_FEDERATED_TOKEN_FILE` and `AZURE_CLIENT_ID` to use it with the Azure SDK

**Benefit**: Removes need for custom mutating webhooks, simplifies deployment, and provides a declarative configuration

**Note on GKE**: GKE Workload Identity does not need ContainerPath support. Rather than mounting a token file into the pod, GKE runs a node-level metadata server proxy that intercepts pod requests to the metadata server and transparently exchanges the pod's Kubernetes ServiceAccount identity for GCP credentials. Since no token is ever written to the pod filesystem, there is nothing for a ContainerPath volume to expose.

### Confidential Computing / TEE

Confidential computing platforms (e.g., Azure Confidential Computing, AWS Nitro Enclaves integration, GCP Confidential VMs) often inject attestation tokens and runtime secrets into pods via init containers or CSI drivers. These secrets are mounted at platform-specific paths and need to be accessible to trusted workloads running in VMs.

### HashiCorp Vault Agent Injector

The [HashiCorp Vault Agent Injector](https://developer.hashicorp.com/vault/docs/platform/k8s/injector) mutating webhook automatically adds a vault-agent sidecar container and a shared emptyDir volume to pods. The sidecar authenticates to Vault and writes secrets to the emptyDir at a configurable path (typically `/vault/secrets/`), which application containers read from. ContainerPath volumes can expose these emptyDir-backed secret paths to VMs, allowing VM workloads to access dynamically-injected Vault secrets. This pattern works because the emptyDir is a volumeMount in the virt-launcher pod, satisfying the volumeMount-only constraint.

## Questions and Answers

**Q: Why not just use Secret or ConfigMap volumes?**
A: KubeVirt's Secret and ConfigMap volume types reference Kubernetes objects **by name**, and KubeVirt creates new mounts for the VM from those objects. ContainerPath is specifically for **implicitly-injected data** where external systems (webhooks, platform infrastructure) automatically mount data into your pod without your direct control:
- **Cloud provider credentials** injected by mutating webhooks (IRSA, Workload Identity, Azure Workload Identity)
- **TEE attestation tokens** injected by confidential computing platforms
- **Platform-injected secrets** mounted by infrastructure components you don't control

**When to use each:**
- Use Secret/ConfigMap volumes: When you want to reference a Kubernetes object by name and have KubeVirt mount it
- Use ContainerPath volumes: When data is implicitly injected into your pod by external systems and you want to expose it to the VM

**Q: Aren't IRSA/Workload Identity tokens just Kubernetes Secrets that we could reference by name?**
A: No. IRSA and similar systems use **projected volumes** with serviceAccountToken sources, not Secret objects. The tokens are:
- Generated dynamically by the Kubernetes TokenRequest API (not stored in etcd)
- Short-lived and automatically rotated
- Never stored as Secret objects that you could reference by name
- Injected into the pod by mutating webhooks as projected volume mounts

Even if you could create a Secret to hold the token, you'd need to constantly sync it and deal with rotation/expiration. ContainerPath lets you directly expose the dynamic mount that already exists in the pod.

**Q: Can I expose any path in the pod, like `/var/log` or `/etc`?**
A: No. ContainerPath volumes can **only reference paths that correspond to volumeMounts** in the virt-launcher compute container. This means:
- The path must match a volumeMount's mountPath (exact match or subpath)
- Arbitrary filesystem paths that aren't volumes cannot be exposed
- This provides a clear security boundary - only explicitly declared volumes can be shared with VMs

**Q: Can this access the host filesystem?**
A: No. Paths are resolved within the virt-launcher pod container filesystem only, and must correspond to volumeMounts.

**Q: What happens if the path doesn't correspond to a volumeMount?**
A: Paths are resolved when the virt-launcher pod is created, because injected mounts do not exist before that. If no entry resolves, nothing is shared, the VMI reports `Synchronized=False` with reason `MissingVirtiofsContainers`, and `resolvedPath` is empty. Static problems, such as a relative or reserved path, are rejected at admission.

**Q: How do I know which path was shared?**
A: `status.volumeStatus[].containerPathVolume.resolvedPath` on the VMI.

**Q: Can I use this for large data directories?**
A: While technically possible, ContainerPath is optimized for small configuration and credential files. For large datasets, use dedicated volume types (PVC, DataVolume, etc.).

**Q: Will this support hotplug?**
A: Not in the initial implementation. Hotplug support may be added in the future if there is user demand.

**Q: What about write access?**
A: Initial implementation is read-only. Write support may be added in future versions after security review and demonstrated use cases.

**Q: How is this different from HostPath volumes?**
A: HostPath volumes (if supported) would access the node's host filesystem. ContainerPath accesses the pod's container filesystem. This is a critical security distinction.

**Q: Can I use environment variable expansion in the path?**
A: No. Environment variable expansion would add complexity and potential security issues. With `pathType: Glob`, the path may contain glob wildcards, which are matched against volumeMount paths only.
