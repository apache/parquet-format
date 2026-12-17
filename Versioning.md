<!--
  - Licensed to the Apache Software Foundation (ASF) under one
  - or more contributor license agreements.  See the NOTICE file
  - distributed with this work for additional information
  - regarding copyright ownership.  The ASF licenses this file
  - to you under the Apache License, Version 2.0 (the
  - "License"); you may not use this file except in compliance
  - with the License.  You may obtain a copy of the License at
  -
  -   http://www.apache.org/licenses/LICENSE-2.0
  -
  - Unless required by applicable law or agreed to in writing,
  - software distributed under the License is distributed on an
  - "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
  - KIND, either express or implied.  See the License for the
  - specific language governing permissions and limitations
  - under the License.
  -->

Parquet Versioning
====

## Scope

This document defines how Parquet major version numbers are used to roll out
forward incompatible features. It builds on the existing practice of releasing
new forward incompatible features disabled by default so that environments in
which readers and writers are upgraded independently keep working.

It formalizes:

- which forward incompatible features belong to each major version of Parquet,
- what it means for an implementation to support reading or writing a given
  version, and
- a simple mechanism to safely turn new features on by default.

Forward compatible features are not affected by this versioning. They can be
used while writing, or ignored while reading, in any version without changing
the semantics of the data, independently of when they were released.

Terminology (forward/backward compatible, correct partial read, ...) is defined
in [Changing the Format](FormatChanges.md). In short:

- **Forward incompatible**: old readers cannot read files written by new
  writers. This happens when a forward incompatible feature is added.
- **Backward incompatible**: new readers cannot read files written by old
  writers. This happens when a forward incompatible feature is removed.

## Summary

The lifecycle of every forward incompatible feature is recorded in the machine
readable [`features.json`](features.json) file in this repository. It is the
source of truth for which forward incompatible features may be used in a given
major version of Parquet. Its structure is defined by
[`features.schema.json`](features.schema.json).

A major release of the Parquet format releases a set of forward incompatible
features (each of them is *released as of* that version).

- To **write** files compatible with version N, an implementation must use no
  forward incompatible feature other than those released (and not deprecated)
  as of version N.
- To claim support for **reading** version N, an implementation must be able to
  read all forward incompatible features released (and not removed) as of
  version N.

## Feature names

Each forward incompatible feature is assigned an official feature name. It is a
case insensitive unique identifier made only of letters, digits and underscore
(`[A-Za-z0-9_]+`) so that it can be used in many contexts (environment
variables, configuration keys, API names, ...). For example:

- `ALP` for the [ALP encoding](Encodings.md#ALP)
- `ModularFooter` for a new footer format

Implementations should use these names consistently.

Forward compatible features may also be assigned a feature name, for example to
allow enabling or disabling them in writers. They are marked with
`"forwardCompatible": true` and have no lifecycle: they can be added and
removed without breaking compatibility and may be used while writing any
version of Parquet, including versions defined before they were introduced.

## Feature lifecycle

A forward incompatible feature is in exactly one of the following states:

| Status       | Meaning                                                                        |
|--------------|--------------------------------------------------------------------------------|
| `preview`    | Specified and stable, but not part of any released version yet. Disabled by default for writing. |
| `released`   | Part of every version starting at `releasedAsOfVersion`.                       |
| `deprecated` | Still required to read, but must not be written by default as of `deprecatedAsOfVersion`. |
| `removed`    | Optional to read, and must not be written as of `removedAsOfVersion`.          |
| `canceled`   | A preview feature that will never be released (as of `canceledAsOfVersion`).  |

Features in preview are expected to be stable: they must not incur incompatible
changes before they are released.

### Transitions

The only allowed transitions are:

- **→ `preview`**: forward incompatible features are introduced in preview in a
  minor release of parquet-format (e.g. `2.15`).
- **`preview` → `released`**: preview features are released in a new major
  release of parquet-format (e.g. `3.0`). They are released as of that version.
- **`released` → `deprecated`**: released features can optionally be deprecated
  in a major release of parquet-format. They are deprecated as of that version.
- **`deprecated` → `removed`**: deprecated features can be removed in a
  subsequent major release of parquet-format. This is a backward incompatible
  change.
- **`preview` → `canceled`**: if the community decides not to release a preview
  feature. This is not expected to happen and exists so that the state machine
  is fully defined.

Features that are `deprecated`, `removed` or `canceled` cannot be reinstated; a
new feature with a new name must be created instead.

Features that predate this formalism may be added directly with the
`deprecated` or `removed` status. When `releasedAsOfVersion` is absent they are
considered released as of version 1.

### Typical lifecycle

1. A feature is introduced in preview in a minor release of parquet-format and
   added to `features.json`:

   ```json
   "ALP": { "status": "preview" }
   ```

   Writers must not use it unless explicitly enabled with a feature flag (e.g.
   `feature.ALP=enabled`). Readers should start supporting it as soon as they
   can, but are not yet required to.

2. In a subsequent major release of parquet-format, the community votes to
   release the preview feature(s). `currentMajorVersion` is incremented and the
   features are updated:

   ```json
   "ALP": { "status": "released", "releasedAsOfVersion": 3 }
   ```

   Writers targeting the new version may use all released features by default.
   Readers claiming support for the new version must be able to read all of
   them.

## Rules for implementations supporting version N

| Status of the feature in version N | Requirement to support **reading** version N | Requirement to support **writing** version N | Feature flag default on write |
|---|---|---|---|
| `preview`    | Optional. | The feature must be disabled. | Disabled. It can be enabled with the feature flag; the file produced is then *not* compatible with version N. |
| `released`   | Required. | The feature should be enabled. | Enabled. It can be disabled with the feature flag; the file produced is still compatible with version N. |
| `deprecated` | Required (same as released). | The feature must be disabled by default in that version and later versions. | Disabled. It can be enabled with the feature flag if the writer allows it; the file produced is still compatible with version N. |
| `removed`    | Optional. | The feature must be completely disabled in that version and later versions. | Disabled. It cannot be enabled. |
| `canceled`   | Optional. | The feature must be completely disabled in that version and later versions. | Disabled. It cannot be enabled. |

The status of a feature "in version N" is derived from `features.json` using
the `*AsOfVersion` fields; for example a feature with
`"releasedAsOfVersion": 3` is in preview from the point of view of version 2.

## Writing

Implementations must document which versions of Parquet they support for
writing and which version they write by default. They are encouraged to write
the highest version they support unless a different one is specified with the
version flag.

### Flags

Implementations should provide two kinds of flags to configure how files are
written. Flags may be environment variables, configuration keys, API methods or
any mechanism appropriate to the implementation. They should refer to the
official version numbers and feature names defined in this repository rather
than introducing other names, for consistency across the ecosystem.

**Version flag**: specifies the Parquet version to be compatible with while
writing files. Examples: `write.parquet.version=3`, `writeParquetVersion(3)`.

When this flag is set and no preview feature is enabled, the implementation
produces a file compatible with that version: it uses no feature that is not
yet released or already deprecated as of that version. All feature flag
defaults are set as of that version (see the table above).

**Feature flags**: enable or disable a feature while writing. Examples:
`feature.ALP=enabled`, `writeFeatureALP(true)`.

Enabling a preview feature produces files that are not compatible with the
current version of Parquet. They are valid Parquet files, readable by
implementations that support that preview feature in addition to the current
version, but they are not compatible with any already released version. In
most cases they will be compatible with the next version.

Removed and canceled features cannot be enabled.

### Write support for a version

The set of features a writer may use to produce a file compatible with a given
version is computed from `features.json` as follows. Forward compatible
features are always allowed.

```
writable_features_for_version_compatibility(features, version):
  if version > features.currentMajorVersion or version < 1:
    fail("no information about this version")
  allowed = {}
  for name, f in features.features:
    if f.forwardCompatible:
      allowed.add(name)                    // always allowed
    else if f.status not in ("preview", "canceled"):
      released = f.releasedAsOfVersion or 1
      deprecated = f.deprecatedAsOfVersion or infinity
      if released <= version < deprecated:
        allowed.add(name)
  return allowed
```

To produce files compatible with several versions, a writer must only use the
intersection of the writable features of all those versions.

## Reading

Supporting reading version N requires being able to read all forward
incompatible features released, and not removed, as of version N. Forward
compatible features are not required to claim support for a version.

Adding support for the features released in a new version adds support for
that version in addition to the versions already supported. Conversely,
dropping read support for a newly removed feature drops support for all
earlier versions in which that feature was released or deprecated. Dropping
read support for removed features is not required.

### Read support for a version

The minimum set of features an implementation must be able to read to claim
read support for a given version is computed from `features.json` as follows:

```
required_features_for_version_reading_support(features, version):
  if version > features.currentMajorVersion or version < 1:
    fail("no information about this version")
  required = {}
  for name, f in features.features:
    if f.forwardCompatible or f.status in ("preview", "canceled"):
      continue                             // never required
    released = f.releasedAsOfVersion or 1
    removed = f.removedAsOfVersion or infinity
    if released <= version < removed:
      required.add(name)
  return required
```

To support reading several versions, an implementation must support the union
of the required features of all those versions.

### Reading files that are not fully supported

The metadata in a Parquet file, not its version, is the source of truth to
decide whether it can be read.

In a *correct partial read* (see [Changing the Format](FormatChanges.md)), a
file is read only if all the data accessed is fully supported. For example,
when encountering an unknown encoding, the read fails only if a column using
that encoding is accessed.

Implementations may optionally provide a *best effort* read mode that reads
only the data they understand and skips the rest. Such a mode must be clearly
distinct from correct partial reads to avoid silent data loss.

## Changing the magic number

In rare cases, the existing metadata cannot be used by an old reader to
determine whether the data can be read. For example, a new encoding or a new
enum value can be detected by old readers, which know which columns they cannot
read. A new footer format, however, leaves the magic number as the only
signal available to old readers.

Changing the magic number makes the entire file unreadable to old readers and
must remain a rare event. A forward incompatible feature that requires a new
magic number (e.g. `ModularFooter`) changes it when it is used: either by
writing a version in which the feature is released, or by enabling the feature
with its flag while it is in preview. A forward compatible variant of such a
feature (for example a new footer embedded at the end of the existing footer)
is a separate forward compatible feature with its own name and flag.

## Updating `features.json`

[`dev/features.py`](dev/features.py) applies the lifecycle transitions to
`features.json`. It checks that each transition is allowed and validates the
result before writing it (`--dry-run` prints the result instead).

In a minor release of parquet-format:

```
python3 dev/features.py preview ALP                  # -> preview
python3 dev/features.py forward-compatible NAME      # add a forward compatible feature
python3 dev/features.py cancel NAME                  # preview -> canceled
```

In a major release of parquet-format, `release` increments
`currentMajorVersion` and, as of the new version, releases every feature in
preview. Deprecations and removals, which also only happen in major releases,
are applied by the same command:

```
python3 dev/features.py release                      # preview -> released, version + 1
python3 dev/features.py release --keep-preview NAME  # exceptionally keep NAME in preview
python3 dev/features.py release --deprecate NAME     # released -> deprecated
python3 dev/features.py release --remove NAME        # deprecated -> removed
```

`--deprecate` also accepts a feature that predates this formalism and is not in
the file yet; it is added as deprecated (and considered released since version 1).

`python3 dev/features.py show` prints the read and write feature sets of each
version.

[`dev/test_features.py`](dev/test_features.py) runs the tool through the
example lifecycle used in the versioning proposal (ALP and PFOR released in
version 4, ModularFooter in version 5, feature X deprecated in version 6 and
removed in version 7) and checks the file and the read/write requirements after
each step.

## Validating `features.json`

[`dev/check_features.py`](dev/check_features.py) validates `features.json`
against the rules above (including the cross-field rules that JSON Schema
cannot express: case-insensitive name uniqueness and version ordering), and is
a reference implementation of the two functions above:

```
python3 dev/check_features.py                   # validate features.json
python3 dev/check_features.py --read 3 --write 3  # print feature sets for version 3
```
