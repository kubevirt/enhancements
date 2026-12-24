# VEP #100: Introduce Custom Metadata to Cloud-init

## VEP Status Metadata

### Target releases

- This VEP targets alpha for version:
- This VEP targets beta for version:
- This VEP targets GA for version: v1.11

### Rationale for targeting GA directly

This VEP extends the existing cloud-init metadata generation with optional fields that
are interpreted only after strict validation. A feature gate would not provide a useful
partial rollout state, and disabling it after a VM spec had stored `metaData` could
prevent that VM from restarting.

### Release Signoff Checklist
Items marked with (R) are required *prior to targeting to a milestone / release*.
- [X] (R) Enhancement issue created, which links to VEP dir in [kubevirt/enhancements] (not the initial VEP PR)
- [ ] (R) Alpha target version is explicitly mentioned and approved
- [ ] (R) Beta target version is explicitly mentioned and approved
- [X] (R) GA target version is explicitly mentioned and approved

## Overview
This VEP proposes enhancing KubeVirt's cloud-init metadata support by enabling users to add
custom metadata to cloud-init.
It adds `metaData` and `metaDataSecretRef` to NoCloud and ConfigDrive, and supports flat and nested values.

## Motivation
KubeVirt currently generates a fixed set of cloud-init metadata fields. Users can
pass application-specific values through cloud-init user data by writing an
environment file in the guest. Applications that already retrieve those values
with `cloud-init query` would need code changes to read the file. Custom metadata
lets those applications migrate to KubeVirt and keep using their existing queries.

See [kubevirt/kubevirt#15836](https://github.com/kubevirt/kubevirt/issues/15836).

## Goals
- Let VM owners supply custom metadata inline or through a Secret for both `NoCloud` and `ConfigDrive`
- Provide safeguards that prevent custom metadata from overriding generated or reserved metadata
- Keep inline metadata bounded so it cannot exhaust API or compute resources
- Preserve existing behavior for VMs that do not use the new fields

## Non Goals


## Definition of Users
VM owners and workload developers who need to pass custom metadata to their virtual machines 
through cloud-init for application configuration, environment-specific settings, or runtime parameters. 
This includes developers deploying applications that require custom configuration data
accessible via cloud-init metadata,
such as environment variables, application settings, or deployment-specific parameters.

## User Stories
- As a VM owner, I want to add custom metadata fields to my cloud-init configuration 
so that my applications can access application-specific configuration data.
- As a VM owner, I want to reference a Kubernetes Secret containing custom
metadata so that the payload is not stored in the VM specification.

## Security
Secret-backed metadata keeps the payload out of the VM specification, but it is not
secret inside the guest. Cloud-init writes metadata to
`/run/cloud-init/instance-data.json`, where guest users can read it.

## Repos
- kubevirt/kubevirt (core API)

## Design
Enhance `CloudInitNoCloudSource` and `CloudInitConfigDriveSource` with a `MetaData`
field of type `string` and a `MetaDataSecretRef` field for secret references. The inline
value is YAML, matching the existing `userData` and `networkData` model, and may contain
nested values. `metaData` and `metaDataSecretRef` are mutually exclusive, following the existing
`userData`/`userDataSecretRef` behavior.

KubeVirt strictly validates the supplied YAML. For `NoCloud`, it adds custom keys to the
root of `meta-data`. For `ConfigDrive`, it follows the OpenStack format by writing custom
keys under `meta` and generated keys at the root of `openstack/latest/meta_data.json`.

### Validation and Limits
The following validation rules and limits are enforced:

- **Payload limit**: Inline metadata is limited to **2 KiB**, measured as the byte length
  of the `metaData` string. There is no KubeVirt-specific limit for Secret-backed metadata;
  the normal Kubernetes Secret size constraints apply.
- **Reserved keys** are rejected at the root of the supplied YAML.
  - For `NoCloud`, the reserved keys are `cloud-name`, `dsmode`, `instance-id`,
    `instance-type`, `local-hostname`, `network-interfaces`, `public-keys`, and `seedfrom`.
  - For `ConfigDrive`, `dsmode` is reserved because cloud-init uses `meta.dsmode`
    to choose the datasource mode.
- **Inline validation**: The admitting webhook parses `metaData` with `yaml.UnmarshalStrict`
and rejects invalid YAML, duplicate keys, a non-mapping top level, reserved keys, and
metadata above the inline byte limit.
- **Secret validation**: The Secret must contain a `metaData` key. The admitting webhook does
not read the Secret. It is mounted into virt-launcher, which reads the mounted `metaData`
key and applies the same strict YAML and reserved-key checks; the KubeVirt-specific
inline byte limit does not apply. If the key is missing or its content is invalid, the VMI
sync fails, virt-handler emits a warning `SyncFailed` event, and sets the VMI's
`Synchronized` condition to `False` with the validation error. The VMI remains non-running.

This approach provides resource protection while allowing users flexibility within reasonable bounds.

## API Examples
```yaml
volumes:
- name: cloudinitdisk
  cloudInitNoCloud:
    userData: |
      #cloud-config
      package_update: true
    metaData: |
      app_name: "my-application"
      environment: "production"
      cost_center:
        id: "12345"
        location: "Brno"
```

```yaml
volumes:
- name: cloudinitdisk
  cloudInitNoCloud:
    userData: |
      #cloud-config
      package_update: true
    metaDataSecretRef:
      name: my-metadata-secret
---
apiVersion: v1
kind: Secret
metadata:
  name: my-metadata-secret
type: Opaque
stringData:
  metaData: |
    app_name: "my-application"
    environment: "production"
    cost_center:
      id: "12345"
      location: "Brno"
```

## Alternatives

An API map such as `map[string]any` was rejected because it is not supported by
KubeVirt's `deepcopy-gen` and `openapi-gen` tooling. A YAML string supports nested
values and can be strictly validated before use.

Cloud-init user data can write application-specific values to an environment
file in the guest. Applications that use `cloud-init query` would need code
changes to read the file.

## Scalability
- **Payload limits**: Inline metadata is limited to **2 KiB**; Secret-backed metadata follows
  the normal Kubernetes Secret size constraints
- **API validation**: Inline limits are enforced during API validation; Secret-backed metadata
  is validated when `virt-launcher` resolves the Secret
- **Performance impact**: Validation and cloud-init processing remain bounded by the
  payload limit and normal Secret size constraints
- **Resource protection**: Limits protect against both accidental misconfiguration and
  intentional abuse of the metadata feature

## Update/Rollback Compatibility
- The new fields are optional on upgrade.
- Once a downgrade restores a VM CRD schema that predates this feature, the
  Kubernetes API server prunes `metaData` and `metaDataSecretRef` when reading
  the VM. The VM can still start with its existing user data or network data,
  and newly generated cloud-init disks omit custom metadata. The pruned fields
  are lost from storage if the VM is written back under the older schema.

## Functional Testing Approach
- Unit tests: API validation, struct marshaling, metadata merging.
  Cover reserved top-level keys, the 2 KiB inline payload limit, and rejection when both
  `metaData` and `metaDataSecretRef` are set.
- Integration tests deploy a VM/VMI with custom metadata and verify that the supplied
  keys and values are available in the guest under `ds.meta_data` for `NoCloud` and
  `ds.meta_data.meta` for `ConfigDrive`.
  Verify that missing or invalid `metaData` in a referenced Secret prevents the
  VMI from starting and triggers a `SyncFailed` warning.
## Implementation History
- October 17, 2025: Implementation completed and PR submitted.
- October 19, 2025: VEP drafted (after reviewer feedback indicated VEP was required for API changes).
- November 2026: Updated for nested values and revised limits.

## Does it belong to core KubeVirt?

Yes. KubeVirt already owns cloud-init datasource generation, VM and VMI admission, Secret mounting, and ISO creation.

## Graduation Requirements
### Alpha

Not applicable; see "Rationale for targeting GA directly".

### Beta

Not applicable; see "Rationale for targeting GA directly".

#### On-By-Default Readiness

Not applicable; see "Rationale for targeting GA directly".

### GA
- [ ] Inline and Secret-backed metadata work on both datasources
- [ ] Reserved keys and validation limits are enforced
- [ ] Documentation describes supported formats and bounds
