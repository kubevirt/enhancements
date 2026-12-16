# VEP #256: OCI Artifact Export for VirtualMachines and VirtualMachineTemplates

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version: v1.9, v1.10
- This VEP targets beta for version: v1.11
- This VEP targets GA for version:

## Release Signoff Checklist

Items marked with (R) are required *prior to targeting a milestone / release*.

- [x] (R) Enhancement issue created, which links to VEP dir
  in [kubevirt/enhancements] (not the initial VEP PR)
- [x] (R) Target version is explicitly mentioned and approved
- [x] (R) Graduation criteria filled

## Overview

`VirtualMachineExport` does not support packaging exports into a single
distributable artifact, and it does not support `VirtualMachineTemplate`
(VEP #76) as a source kind.

This proposal defines two OCI artifact formats -
`application/vnd.kubevirt.virtualmachine.v1` for `VirtualMachines` and
`application/vnd.kubevirt.virtualmachinetemplate.v1` for
`VirtualMachineTemplates` - and extends `VirtualMachineExport` with
`spec.format: OCI`. An export in this format serves the artifact through a
read-only OCI registry endpoint on the export server, and as an OCI image
layout archive from `/export.oci.tar`.

Registry clients (skopeo, oras, podman, crane, CDI registry import) pull the
artifact directly from the endpoint, so it can be copied to any OCI-compliant
registry or imported into another cluster without an intermediate download.

Pushing an artifact to a registry is done by a separate controller in
[kubevirt/virt-registry-export](https://github.com/kubevirt/virt-registry-export).
Its `VirtualMachineRegistryExport` resource creates a `VirtualMachineExport`
and orchestrates a Pod that copies the served artifact to the target
registry. `VirtualMachineExport` itself never holds registry credentials.

## Motivation

By packaging VMs and VM templates as OCI artifacts, we get:

* **Registry-native distribution** - push/pull using existing registry
  infrastructure
* **Content-addressable deduplication** - shared disk images are stored once
  in the registry, even when referenced by multiple artifacts
* **Standard tooling** - oras, skopeo, podman, crane
* **Signing and verification** - artifacts in registries can be signed with
  cosign or notation out of the box
* **Lossless round-tripping** - the full CRD object is stored in the config
  blob, preserving all fields including template parameters
* **Native disk format** - raw disk images are stored directly as OCI blobs
  without any conversion

## Goals

### Phase 1 - `VirtualMachine` export

* Define an OCI artifact format for `VirtualMachine` that stores the
  resource definition in the config blob and disk images as individual layers
* Use an OCI Image Index as the top-level object to support
  multi-architecture VMs from the start
* Serve the artifact from the export server
* Extend `virtctl vmexport` with `--format=oci`

### Phase 2 - `VirtualMachineTemplate` export

* Extend the OCI artifact format to `VirtualMachineTemplate`
* Extend `VirtualMachineExport` to accept `VirtualMachineTemplate` as a
  source kind, with the export controller resolving template volume sources

### Phase 3 - Beta

* Select the export format with `spec.format: Volumes | OCI` so that only OCI
  exports compute OCI digests
* Serve the artifact through a read-only OCI Distribution API, authenticated
  with the export token
* Push exports to an OCI registry with the `VirtualMachineRegistryExport`
  resource of a separate controller

## Non Goals

* Registry push or registry credentials in `VirtualMachineExport`
* Proxy configuration for the registry push egress
* Import of OCI artifacts into the cluster (covered by VEP #395)
* Support for multi-VM appliances (single VM or template per artifact)
* Guest-level operations such as sysprep or sealing during export
* Live export of running VMs
* Cross-hypervisor portability (the OCI format is KubeVirt-native)

## User Stories

* As a VM owner, I want to export my `VirtualMachine` including all its
  disks to an OCI artifact so I can migrate it to another cluster.
* As a VM owner, I want to pull the exported artifact straight from the
  export endpoint with skopeo, oras or CDI registry import (export token as
  password), without an intermediate registry.
* As a VM or template owner, I want to push my export to a private OCI
  registry that requires credentials and uses a custom CA, so another cluster
  can pull and import it.
* As a VM owner, I want to download the raw disk images of my VM as soon as
  the export server is up, without waiting for the OCI digest computation.
* As a VM template owner, I want to download a template as a file so I can
  transfer it to an air-gapped cluster.
* As a VM template owner, I want template parameters preserved in the
  artifact so the receiving cluster can re-import the template with its
  parameterization intact.

## Repos

* [kubevirt/kubevirt](https://github.com/kubevirt/kubevirt)
* [kubevirt/virt-registry-export](https://github.com/kubevirt/virt-registry-export)
  (new)

## Design

### Feature Gate

The OCI export functionality is gated behind the `OCIExport` feature gate
in the `KubeVirt` CR. The gate is Alpha in v1.9 and v1.10 and Beta in v1.11.
When disabled, `VirtualMachineExport` rejects `spec.format: OCI` and
`VirtualMachineTemplate` as a source kind, and the export server does not
serve the registry endpoint or `/export.oci.tar`.

### OCI Artifact Format Specification

`VirtualMachines` and `VirtualMachineTemplates` are packaged as OCI
artifacts using the standard OCI image manifest with custom media types. The
top-level object is always an OCI Image Index, even for single-architecture
exports, for forward compatibility.

Two artifact types are defined:

| Artifact Type                                        | Source Kind              |
|------------------------------------------------------|--------------------------|
| `application/vnd.kubevirt.virtualmachine.v1`         | `VirtualMachine`         |
| `application/vnd.kubevirt.virtualmachinetemplate.v1` | `VirtualMachineTemplate` |

The version suffix refers to the artifact format version, not the CRD API
version. The actual CRD API version is recorded inside the config blob.
`VirtualMachineSnapshot` exports use the `virtualmachine.v1` artifact type
since a snapshot represents VM state.

#### Image Index

```json
{
  "schemaVersion": 2,
  "mediaType": "application/vnd.oci.image.index.v1+json",
  "artifactType": "application/vnd.kubevirt.virtualmachine.v1",
  "manifests": [
    {
      "mediaType": "application/vnd.oci.image.manifest.v1+json",
      "digest": "sha256:abc...",
      "size": 1234,
      "platform": {
        "architecture": "amd64",
        "os": "linux"
      }
    }
  ],
  "annotations": {
    "org.opencontainers.image.created": "2026-04-09T12:00:00Z"
  }
}
```

The `platform.architecture` field maps to `spec.template.spec.architecture`,
defaulting to `amd64` when unset. The `platform.os` field is always `linux`.

The index carries a single annotation, `org.opencontainers.image.created`, an
RFC 3339 UTC timestamp recording when the export server prepared the artifact.
The resource name and the rest of the object metadata live in the config blob.

#### Image Manifest

Each manifest in the index describes one architecture variant:

```json
{
  "schemaVersion": 2,
  "mediaType": "application/vnd.oci.image.manifest.v1+json",
  "artifactType": "application/vnd.kubevirt.virtualmachine.v1",
  "config": {
    "mediaType": "application/vnd.kubevirt.virtualmachine.config.v1+json",
    "digest": "sha256:def...",
    "size": 4096
  },
  "layers": [
    {
      "mediaType": "application/vnd.kubevirt.disk.raw+zstd",
      "digest": "sha256:111...",
      "size": 2147483648,
      "annotations": {
        "io.kubevirt.disk.name": "rootdisk",
        "io.kubevirt.disk.size": "10Gi",
        "org.opencontainers.image.title": "rootdisk.raw.zst"
      }
    },
    {
      "mediaType": "application/vnd.kubevirt.disk.raw+zstd",
      "digest": "sha256:222...",
      "size": 1073741824,
      "annotations": {
        "io.kubevirt.disk.name": "datadisk",
        "io.kubevirt.disk.size": "5Gi",
        "org.opencontainers.image.title": "datadisk.raw.zst"
      }
    }
  ]
}
```

Annotations are set on the layer descriptors only; the manifest itself carries
none.

#### Config Blob

The config blob contains the source CRD object serialized as JSON, with
cluster-specific fields (`namespace`, `uid`, `resourceVersion`,
`creationTimestamp`, `generation`, `managedFields`) stripped.

Non-PVC volumes (cloud-init, `ConfigMap`, `Secret`, etc.) remain inline in
the spec. ContainerDisk volumes keep their image reference as-is - the
referenced image is not re-packaged into the artifact.

#### Disk Layers

Each PVC-backed disk image is stored as a separate layer (blob) in the
manifest. Layers are raw OCI blobs - not tar-wrapped.

For `VirtualMachine` exports, `dataVolumeTemplates` are stripped from the
spec and DataVolume volume sources in `spec.template.spec.volumes` are
replaced with PersistentVolumeClaim volume sources. The actual disk data
is already captured in the layers, so the exported VM definition only
needs plain PVC references.

For `VirtualMachineTemplate` exports, `DataVolumeTemplates` backed by PVCs
are resolved and exported as layers. The `io.kubevirt.disk.name` annotation
on each layer links it to the corresponding volume in the VM spec
(`spec.template.spec.volumes[].name`).

Layers are keyed by PersistentVolumeClaim. A source referencing the same
claim from several volumes has no single name for its layer and is rejected
on export, so every layer belongs to exactly one volume.

#### Media Types

| Media Type                                                       | Usage                                    |
|------------------------------------------------------------------|------------------------------------------|
| `application/vnd.kubevirt.virtualmachine.v1`                     | `artifactType`: `VirtualMachine`         |
| `application/vnd.kubevirt.virtualmachine.config.v1+json`         | Config blob: VM definition               |
| `application/vnd.kubevirt.virtualmachinetemplate.v1`             | `artifactType`: `VirtualMachineTemplate` |
| `application/vnd.kubevirt.virtualmachinetemplate.config.v1+json` | Config blob: VM template definition      |
| `application/vnd.kubevirt.disk.raw+zstd`                         | Layer: zstd-compressed raw disk          |

Raw disks are always compressed with zstd during export. Zstd is provided
by the external Go library
[`github.com/klauspost/compress/zstd`](https://github.com/klauspost/compress).

#### Layer Annotations

| Annotation                       | Description                                            |
|----------------------------------|--------------------------------------------------------|
| `io.kubevirt.disk.name`          | Volume name from the VM spec                           |
| `io.kubevirt.disk.size`          | Uncompressed disk image size, binary SI (e.g. `10Gi`)  |
| `org.opencontainers.image.title` | Filename, `<volume name>.raw.zst`                      |

`io.kubevirt.disk.name` is the name the volume has in the VM spec, which is
what an importer wires to the PersistentVolumeClaim restored from the layer.
It survives the round trip, unlike the claim name, which the importer
regenerates on the target cluster.

The descriptor `size` field is the compressed blob size, so
`io.kubevirt.disk.size` is what an importer needs to size the target PVC
without decompressing the layer first.

### Export Format

`VirtualMachineExport` gets a `spec.format` field in both
`export.kubevirt.io/v1` and `export.kubevirt.io/v1beta1`:

```go
// +kubebuilder:validation:Enum=Volumes;OCI
type VirtualMachineExportFormat string

const (
    VirtualMachineExportFormatVolumes VirtualMachineExportFormat = "Volumes"
    VirtualMachineExportFormatOCI     VirtualMachineExportFormat = "OCI"
)

// +kubebuilder:validation:XValidation:rule="self.source.kind != 'VirtualMachineTemplate' || self.format == 'OCI'",message="a VirtualMachineTemplate source requires format OCI"
// +kubebuilder:validation:XValidation:rule="self.format != 'OCI' || self.source.kind in ['VirtualMachine', 'VirtualMachineSnapshot', 'VirtualMachineTemplate']",message="format OCI requires a VirtualMachine, VirtualMachineSnapshot or VirtualMachineTemplate source"
type VirtualMachineExportSpec struct {
    // ... existing fields

    // Format selects what the export serves. Defaults to Volumes.
    // +kubebuilder:default=Volumes
    // +optional
    Format VirtualMachineExportFormat `json:"format,omitempty"`
}
```

The rules are CEL rules in the CRD schema; only the `OCIExport` feature gate
check is done in the admission webhook.

| Format    | Serves                                                     | Source kinds                                   |
|-----------|------------------------------------------------------------|------------------------------------------------|
| `Volumes` | Per-volume raw/gzip downloads and manifests (unchanged)    | `VirtualMachine`, `VirtualMachineSnapshot`, `PersistentVolumeClaim` |
| `OCI`     | The OCI artifact as a registry endpoint and a TAR archive  | `VirtualMachine`, `VirtualMachineSnapshot`, `VirtualMachineTemplate` |

`Ready` has a single meaning for both formats: the export is servable. For
`OCI` it becomes `True` once the OCI descriptors are computed and the
registry endpoint answers.

### OCI Descriptor Computation

The manifest can only be served once every blob digest and size is known, and
the digest of a compressed disk is only known after compressing it. For `format:
OCI` the exporter pod therefore runs an init container that computes all
descriptors, and the export server serves blobs on demand afterwards.

**Init container (runs once per pod start):**

1. Generate the config blob (VM or template JSON), compute its digest/size
2. Stat each disk file to determine its size
3. Read each disk file sequentially, compressing with zstd, and compute the
   SHA-256 digest of the output (only a running hash state is needed, no
   scratch space)
4. Write the config blob, the manifest and the index JSON with all digests
   and sizes to a shared `emptyDir` volume

**Export server (runs for each blob request):**

5. Serve the index, manifest and config blobs from the `emptyDir`
6. Re-read the requested disk file from the mounted PVC, compress it with
   zstd and stream it as the blob

Zstd compression must be deterministic so that the init container and the
export server produce byte-identical output. This is achieved by using a fixed
compression level and the same `zstd.Encoder` configuration in both.

`Volumes` exports have no init container and compute nothing. A failure of the
init container is reported in its termination message. The export controller
already observes the exporter pod and sets `Ready` to `False` with reason
`DigestsFailed` and the message. When the exporter pod is recreated, for
example on certificate rotation, the init container runs again and `Ready`
returns to `False` until it finishes.

### OCI Registry Endpoint (export server)

The export server serves a read-only subset of the
[OCI Distribution API](https://github.com/opencontainers/distribution-spec)
for `format: OCI` exports:

| Method       | Path                                  | Response                             |
|--------------|---------------------------------------|--------------------------------------|
| `GET`        | `/v2/`                                | API version check                    |
| `GET`, `HEAD`| `/v2/<namespace>/<name>/manifests/<reference>` | Image index (tag or digest) or image manifest (digest) |
| `GET`, `HEAD`| `/v2/<namespace>/<name>/blobs/<digest>` | Config blob or disk layer          |

The repository is `<namespace>/<export name>` and the artifact is tagged
`latest`. Pushing, blob uploads, deletion, tag listing and catalog requests are
not implemented and return the corresponding OCI error codes.

The server answers every request without credentials, including `GET /v2/`, with
`401` and `WWW-Authenticate: Basic`. Registry clients take the authentication
scheme from the unauthenticated `GET /v2/` response and only send credentials
when it carries a challenge. The username is ignored and the password is the
export token, the same token that authorizes the volume downloads of a `Volumes`
export. The endpoint is served on the existing TLS port with the export
certificate.

The blob digest and size from the descriptor computation are returned in the
`Docker-Content-Digest` and `Content-Length` headers. A request with
`Range: bytes=N-` is answered with `206` and a `Content-Range` header: the
server compresses the layer from its start and discards the first N bytes.
Registry clients use this to resume a blob read after a dropped connection.

### OCI Layout Streaming Endpoint (export server)

The `/export.oci.tar` endpoint of a `format: OCI` export streams an OCI image
layout archive directly from the mounted PVCs without intermediate storage,
authorized with the export token like the volume downloads.

```
export.oci.tar
  oci-layout                        {"imageLayoutVersion": "1.0.0"}
  index.json                        -> Image Index
  blobs/
    sha256/
      <index-digest>                Image Index JSON
      <manifest-digest>             Image Manifest JSON
      <config-digest>               VM or VirtualMachineTemplate JSON
      <disk-digest>                 disk image (streamed from PVC)
```

TAR headers need the size and digest of a file before its data. Both come from
the descriptor computation, and the disks are compressed again while streaming.

### Status Links Integration

`format: OCI` exports publish two `ExportManifestType` links in `status.links`,
both internal and external:

* `oci`: the URL of `/export.oci.tar`
* `ociRegistry`: a registry reference without scheme, usable as
  `docker://<value>` with skopeo or `oci://<value>` with oras:
  * Internal: `virt-export-<name>.<namespace>.svc/<namespace>/<name>:latest`
  * External: `<virt-exportproxy host>/<namespace>/<name>:latest`

The links are present while `Ready` is `True`. `format: OCI` exports publish no
volume links.

#### `virt-exportproxy`

Registry clients call `/v2/` at the root of the host, while `virt-exportproxy`
routes under `/api/export.kubevirt.io/...`. The proxy additionally serves:

* `GET /v2/`, answered by the proxy itself with `401` and the Basic challenge
* `/v2/<namespace>/<name>/...`, forwarded unchanged to the export service of
  the `VirtualMachineExport` `<name>` in `<namespace>`, using the same backend
  lookup as the existing path

### `VirtualMachineTemplate` Source Kind

`VirtualMachineExport` accepts `VirtualMachineTemplate` as `spec.source.kind`
(with `apiGroup: template.kubevirt.io`). Template exports only support
`format: OCI`, since individual disk images without the template definition
are not useful for distribution. A new source handler implementing the
`ExportSource` interface:

1. Fetch the `VirtualMachineTemplate` and validate it has `Ready=True`
2. Extract the embedded VM spec from `spec.virtualMachine`
3. Resolve volume sources:
    - DataVolumeTemplates with a direct PVC source -> resolve to PVCs,
      export disk data as layers
    - DataVolumeTemplates with `sourceRef` or other non-PVC sources -> kept
      as-is in the config blob, no layer
    - Non-PVC volumes (cloudInit, configMap, containerDisk, etc.) -> kept
      inline in config blob, no layer
4. If any resolved PVC does not exist, the export stays in `Pending` phase.
   If a PVC is in use by another pod (RWO), the export stays `Pending`
   until the PVC becomes available. This matches the existing VM export
   behavior.
5. Create a ConfigMap with the serialized `VirtualMachineTemplate`
   (cluster-specific fields stripped)
6. Create the exporter pod with resolved PVCs and ConfigMap mounted

### `VirtualMachineRegistryExport`

`VirtualMachineRegistryExport` is a namespaced resource of the
`registryexport.kubevirt.io` API group, served by a controller in
[kubevirt/virt-registry-export](https://github.com/kubevirt/virt-registry-export).
It pushes the OCI artifact of a `VirtualMachine`, `VirtualMachineSnapshot` or
`VirtualMachineTemplate` to an OCI registry. Like `VirtualMachineBackup` it
creates and owns a `VirtualMachineExport`, and it bounds the lifetime of that
export.

#### API

```go
// +kubebuilder:validation:XValidation:rule="self == oldSelf",message="spec is immutable"
type VirtualMachineRegistryExportSpec struct {
    // +kubebuilder:validation:XValidation:rule="self.kind in ['VirtualMachine', 'VirtualMachineSnapshot', 'VirtualMachineTemplate']",message="source must be a VirtualMachine, VirtualMachineSnapshot or VirtualMachineTemplate"
    Source corev1.TypedLocalObjectReference `json:"source"`
    Target VirtualMachineRegistryExportTarget `json:"target"`
    // TTLDuration limits the lifetime of the owned VirtualMachineExport,
    // including the copy. Defaults to 2h.
    // +optional
    TTLDuration *metav1.Duration `json:"ttlDuration,omitempty"`
}

// +kubebuilder:validation:XValidation:rule="has(self.registry)",message="registry is required"
type VirtualMachineRegistryExportTarget struct {
    // +optional
    Registry *VirtualMachineRegistryExportRegistryTarget `json:"registry,omitempty"`
}

type VirtualMachineRegistryExportRegistryTarget struct {
    // URL is the target reference, e.g. docker://registry.example.com/vms/fedora:v1.
    // The tag defaults to latest.
    // +kubebuilder:validation:MaxLength=2048
    // +kubebuilder:validation:XValidation:rule="self.startsWith('docker://')",message="url must use the docker:// scheme"
    URL string `json:"url"`
    // SecretRef names a Secret in the resource namespace with the keys
    // accessKeyId and secretKey.
    // +optional
    // +kubebuilder:validation:XValidation:rule="!format.dns1123Subdomain().validate(self).hasValue()",message="secretRef must be a valid Secret name"
    SecretRef *string `json:"secretRef,omitempty"`
    // CertConfigMap names a ConfigMap in the resource namespace with CA
    // certificates for the registry.
    // +optional
    // +kubebuilder:validation:XValidation:rule="!format.dns1123Subdomain().validate(self).hasValue()",message="certConfigMap must be a valid ConfigMap name"
    CertConfigMap *string `json:"certConfigMap,omitempty"`
    // InsecureSkipTLSVerify disables TLS verification and allows plain HTTP.
    // +optional
    InsecureSkipTLSVerify *bool `json:"insecureSkipTLSVerify,omitempty"`
}

type VirtualMachineRegistryExportStatus struct {
    Conditions []metav1.Condition `json:"conditions,omitempty"`
    // ExportName is the name of the owned VirtualMachineExport.
    ExportName string `json:"exportName,omitempty"`
    // URL is the reference the artifact was pushed to.
    URL string `json:"url,omitempty"`
    // Digest is the digest of the pushed image index.
    Digest string `json:"digest,omitempty"`
}
```

The URL scheme and the credential Secret format match the CDI registry
source, so the same Secret can be used to push an artifact and to import it
again.

**Condition types and reasons:**

| Condition     | Status  | Reasons                                        |
|---------------|---------|------------------------------------------------|
| `Progressing` | `True`  | `CreatingExport`, `WaitingForExport`, `Copying`|
| `Progressing` | `False` | `Pushed`, `PushFailed`, `ExportFailed`         |
| `Ready`       | `True`  | `Pushed`                                       |
| `Ready`       | `False` | `PushFailed`, `ExportFailed`                   |

`ExportFailed` covers a failed or rejected export and an expired TTL. The
message of `PushFailed` holds the error.

#### Flow

1. The controller creates a `VirtualMachineExport` with `format: OCI` and the
   resource as owner, without `tokenSecretRef`, so the export controller
   generates the token Secret and owns it. The export gets the `ttlDuration`
   of the `VirtualMachineRegistryExport` unchanged.
2. When the export is `Ready`, the controller reads the internal `ociRegistry`
   link, the CA from `status.links.internal.cert` and the token Secret name from
   `status.tokenSecretRef`.
3. The controller creates the copy Pod. It copies all image instances of the
   index from `docker://<internal ociRegistry link>` to
   `spec.target.registry.url`.
   The token Secret is mounted as source password, the export CA is passed as
   an environment variable (a public certificate) as source trust, and the
   referenced Secret and ConfigMap are mounted for the target. The Pod has a
   required pod affinity to the exporter pod (selector on the export service
   label, `topologyKey: kubernetes.io/hostname`), so the data read stays on
   the node and only the push to the registry crosses the network.
4. On success the Pod writes the index digest to its termination message and
   exits. The copier retries transient errors (network errors, `5xx`, an export
   that is not ready) with backoff until the export TTL ends. Permanent errors
   (authentication, authorization, TLS, unknown repository) end the Pod with the
   error in its termination message. A retry reuses the layers already in the
   registry and restarts the layers that were in flight from their first byte.
   When the exporter pod restarts, for example on certificate rotation, the
   retries wait until the export is `Ready` again.
5. The controller sets `status.url` and `status.digest`, `Ready` to `True`
   and deletes the owned export, which deletes the token Secret. On failure it
   sets `Ready` to `False` with reason `PushFailed` and deletes the owned
   export, which releases the PVCs. When the TTL expires before the push
   finishes, `Ready` is `False` with reason `ExportFailed`.

Deleting a `VirtualMachineRegistryExport` deletes its export and copy Pod
through owner references, and the export deletes its token Secret.

#### Credentials

The credential Secret and CA ConfigMap must be in the namespace of the
`VirtualMachineRegistryExport`. They are only mounted into the copy Pod and
never read by the controller. This is the same trust model as the CDI registry
source `secretRef`. The controller has no permission on Secrets or
ConfigMaps.

The copy Pod needs network access to the target registry and to the export
service.

#### Deployment

`kubevirt/virt-registry-export` is deployed like `kubevirt/virt-import`
(VEP #395): kubebuilder v4 scaffolding, a released manifest bundle for
standalone installation, and a `csv-generator` that HCO folds into its merged
CSV. It has no `KubeVirt` CR feature gate. The `OCIExport` gate of the
`KubeVirt` CR controls the `VirtualMachineExport` it relies on, and the
controller reports `ExportFailed` when the export is rejected.

Two images are built: `virt-registry-export-controller` and
`virt-registry-export-copier`, the program of the copy Pod. The copier copies
the artifact with the registry client library `go.podman.io/image/v5`, the
library behind skopeo, and writes the index digest or the error to the
termination message. The controller receives the copier image as a command
line flag.

The controller needs `get`, `list`, `watch`, `create` and `delete` on
`virtualmachineexports` and Pods in the namespaces it serves, and no
permission on Secrets or ConfigMaps.

### CLI: virtctl vmexport

```shell
# Export a VirtualMachine as OCI artifact and download it as OCI archive
$ virtctl vmexport create my-vm-export --vm=my-vm --format=oci
$ virtctl vmexport download my-vm-export \
    --output my-vm.oci.tar --format=oci

# Export a VirtualMachineTemplate (always OCI)
$ virtctl vmexport create my-tpl-export --vmtemplate=fedora-template

# Or copy from the registry endpoint with any registry client, using the
# ociRegistry link from status.links and the export token as password:
$ skopeo copy --all --src-creds any:<export token> --src-cert-dir ./ca \
    docker://<ociRegistry link> \
    docker://registry.example.com/vms/my-vm:v1
```

**New flags on `virtctl vmexport create`:**

| Flag           | Default   | Description                                                                                  |
|----------------|-----------|----------------------------------------------------------------------------------------------|
| `--vmtemplate` | -         | Source `VirtualMachineTemplate` name (mutually exclusive with `--vm`, `--snapshot`, `--pvc`) |
| `--format`     | `volumes` | Export format, sets `spec.format`: `volumes` or `oci`. `--vmtemplate` implies `oci`          |

`virtctl vmexport download --format=oci` downloads `/export.oci.tar` and works
with `--port-forward`. Pushing to a registry is done by creating a
`VirtualMachineRegistryExport` (`kubectl apply`). A dedicated CLI is not part of
this proposal.

### RBAC

Additional permissions for the new source kind, added to the existing
export controller `ClusterRole`:

```yaml
- apiGroups: [ "template.kubevirt.io" ]
  resources: [ "virtualmachinetemplates" ]
  verbs: [ "get", "list", "watch" ]
```

## API Examples

### Export a `VirtualMachineTemplate`

```yaml
apiVersion: export.kubevirt.io/v1
kind: VirtualMachineExport
metadata:
  name: my-template-export
  namespace: my-templates
spec:
  format: OCI
  source:
    apiGroup: template.kubevirt.io
    kind: VirtualMachineTemplate
    name: fedora-template
  ttlDuration: 4h
```

### Push a `VirtualMachine` to a registry with credentials

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: registry-credentials
  namespace: my-vms
type: Opaque
stringData:
  accessKeyId: myuser
  secretKey: mypassword
---
apiVersion: registryexport.kubevirt.io/v1alpha1
kind: VirtualMachineRegistryExport
metadata:
  name: my-vm-push
  namespace: my-vms
spec:
  source:
    apiGroup: kubevirt.io
    kind: VirtualMachine
    name: my-vm
  target:
    registry:
      url: docker://registry.example.com/vms/my-vm:v1
      secretRef: registry-credentials
      certConfigMap: registry-ca
  ttlDuration: 1h
```

## Alternatives

### Use OVA/OVF format

OVA (TAR archive with OVF XML descriptor + VMDK disk images) is the
traditional format for VM portability across hypervisors. It was not chosen
because:

* OVA cannot be pushed to OCI registries - it requires separate distribution
  infrastructure
* VMDK conversion from raw is CPU-intensive
* Mapping KubeVirt resources to OVF is lossy - template parameters and
  KubeVirt-specific fields have no OVF equivalent
* The OVF "standard" varies in practice across hypervisors
* No built-in content-addressable deduplication or signing

OCI artifacts reuse existing registry infrastructure and preserve the full
CRD object without conversion.

### Use ContainerDisks

ContainerDisks are OCI images that embed a single disk in a container
image. They were not chosen because:

* A ContainerDisk can only contain a single disk image and no VM
  definition - multi-disk VMs cannot be represented, and resource
  metadata is lost
* While it would be theoretically possible to export each disk as a
  separate ContainerDisk, this would require external orchestration to
  track which images belong together and how to reassemble them into a
  VM - multiple artifacts to reproduce what a single OCI artifact
  achieves

OCI artifacts store the complete resource definition alongside
arbitrarily many disk layers in one self-contained artifact.

### Add a separate `VirtualMachineTemplateExport` CRD in virt-template

* Unnecessary indirection - users would need to learn a new CRD that wraps
  `VirtualMachineExport`
* The export controller already handles multiple source kinds; adding one
  more is a natural extension
* Avoids cross-repo version coordination

### Push to the registry from `VirtualMachineExport`

A `spec.target.registry` field on `VirtualMachineExport` would make the export
pod push the artifact. It was rejected because:

* The API would hold registry credentials, CA handling and TLS settings, which
  is outside its purpose of exposing artifacts
* A push gives the export a job-shaped lifecycle inside an object that
  otherwise is a server

### Generate OCI artifact client-side in virtctl

The CLI could download raw disks via the existing VMExport mechanism and
package them into an OCI artifact locally. This was rejected because:

* It would not provide an in-cluster export URL for programmatic access
* Large disk downloads to the client and re-push to a registry would be
  slow and waste bandwidth (two transfers instead of one for the push case)
* It would not integrate with cluster ingress for external access

### Store resource definition as a layer instead of config blob

The VM or template definition could be stored as a layer alongside disk
images, with an empty config blob. This was rejected because:

* The config blob is the natural place for metadata - tools can inspect it
  without pulling disk layers
* `oras manifest fetch` and similar commands show config blob details,
  making inspection fast and bandwidth-efficient
* It follows the OCI convention where config describes the content and
  layers contain the data

### Single-pass streaming with scratch space

The export server could write the compressed blobs to a scratch volume first,
then serve them directly. The tradeoff is scratch space equal to the total
export size. Computing descriptors in an init container and compressing again
while serving is preferred because it needs no additional storage.

### Use gzip instead of zstd for disk layer compression

Gzip is available in Go's standard library (`compress/gzip`) and is already
used by the existing raw/gzip export links. Zstd was chosen because it
offers faster compression and decompression at equal or better ratios,
which matters for large disk images. The tradeoff is an external dependency
(`github.com/klauspost/compress/zstd`), but this library is widely used and
well-maintained.

## Scalability

Minimal impact. The export controller adds one new source handler for
`VirtualMachineTemplate`. The actual export work is handled by the existing
per-export pod infrastructure with TTL-based cleanup.

`OCI` exports read each disk once in the init container, once per pulled layer
and once per archive download. `Volumes` exports are not affected.

## Update/Rollback Compatibility

All changes are additive:

* `spec.format` defaults to `Volumes`, so existing exports behave as before.
  After a rollback the older schema drops `spec.format`, and an older
  controller handles a stored `OCI` export as a `Volumes` export.
* The `VirtualMachineTemplate` source kind is rejected as unknown on
  rollback. Existing VM, snapshot, and PVC exports are unaffected.
* `/export.oci.tar` is only served by `format: OCI` exports. Alpha clients
  need to set the format when creating the export.
* `VirtualMachineRegistryExport` is versioned and released independently of
  KubeVirt. It requires a KubeVirt version with `spec.format`.

The OCI artifact format is versioned via the `artifactType` media type.
Format changes are handled by introducing a new artifact type version.

## Functional Testing Approach

* Unit tests: manifest/index generation, config blob serialization, descriptor
  computation, registry endpoint (manifests, blobs, Basic authentication, error
  codes), TAR layout structure, template source handler resolution, `format`
  validation, `VirtualMachineRegistryExport` reconciliation. A test compresses a disk as the
  init container and as the export server do and asserts that both digests equal
  the descriptor digest, and a ranged blob request returns the bytes of the full
  blob from the offset
* Functional tests: VM and template export, TTL expiration,
  error cases (missing/unready template, inaccessible PVCs)
* Functional tests for Beta cover the Beta graduation criteria, with the
  registry endpoint pulled by skopeo, oras and CDI registry import through the
  internal service and `virt-exportproxy`, and `VirtualMachineRegistryExport`
  pushing to a registry with and without credentials, with a custom CA and with
  TLS verification disabled, and resuming after a dropped connection and after
  an exporter pod restart

## Graduation Requirements

### Alpha (Phase 1 - `VirtualMachine` OCI export)

- [ ] `OCIExport` feature gate added, disabled by default
- [ ] `/export.oci.tar` endpoint generates valid OCI image layout archives
  for `VirtualMachine` and `VirtualMachineSnapshot` sources
- [ ] OCI manifest uses Image Index with per-architecture manifests
- [ ] Config blob contains VM definition with cluster-specific fields
  stripped, `dataVolumeTemplates` removed, and DataVolume volume sources
  replaced with PVC references
- [ ] Artifact type `application/vnd.kubevirt.virtualmachine.v1` set correctly
- [ ] Disk images stored as individual layers with correct media types and
  annotations
- [ ] `virtctl vmexport download --format=oci` functional
- [ ] Downloaded archives can be pushed to a registry with common tools
- [ ] Unit and functional tests pass

### Alpha (Phase 2 - `VirtualMachineTemplate` source kind)

- [ ] `VirtualMachineTemplate` accepted as source kind in
  `VirtualMachineExport` with correct artifact type
  (`virtualmachinetemplate.v1`)
- [ ] Template source handler resolves DataVolumeTemplate PVCs
- [ ] `virtctl vmexport create --vmtemplate` functional
- [ ] Unit and functional tests pass

### Beta (v1.11)

- [ ] `spec.format` with `Volumes` default, validated with CEL, `Ready`
  independent of descriptor computation for `Volumes` exports
- [ ] Descriptors computed in an init container, failures reported as
  `DigestsFailed`
- [ ] Registry endpoint serves VM, snapshot and template exports to skopeo,
  oras and CDI registry import, authenticated with the export token, and is
  served externally by `virt-exportproxy`
- [ ] `/export.oci.tar` and `virtctl vmexport download --format=oci` work with
  `format: OCI` exports, `virtctl vmexport create --format` functional
- [ ] `VirtualMachineRegistryExport` pushes VM, snapshot and template exports
  with and without credentials, with a custom CA and with TLS verification
  disabled, runs its copy Pod on the node of the exporter pod, and reports
  failures as `PushFailed`
- [ ] `kubevirt/virt-registry-export` released as standalone bundle and
  integrated in HCO
- [ ] Import mechanism implemented (VEP #395), round-trip export/import
  tested for both VMs and templates
- [ ] OCI export functional tests gating on CI
- [ ] User guide documentation published
- [ ] `OCIExport` feature gate moved to Beta

### GA

- [ ] No API changes during Beta
- [ ] Feedback from production use
- [ ] Import mechanism (VEP #395) ready for production round trips
