#!/usr/bin/env python3
#
# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
#

"""Validate features.json and compute per-version feature sets.

This is a reference implementation of the rules in Versioning.md. It only
uses the Python standard library. If the `jsonschema` package is installed,
features.json is additionally validated against features.schema.json.

Usage:
  python3 dev/check_features.py [--features PATH] [--read N] [--write N] [--require-schema]
  python3 dev/check_features.py --self-test
"""

import argparse
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
STATUSES = ("preview", "released", "deprecated", "removed", "canceled")
VERSION_FIELDS = (
    "releasedAsOfVersion",
    "deprecatedAsOfVersion",
    "removedAsOfVersion",
    "canceledAsOfVersion",
)
# For each status: (required version fields, allowed version fields).
STATUS_FIELDS = {
    "preview": ((), ()),
    "released": (("releasedAsOfVersion",), ("releasedAsOfVersion",)),
    "deprecated": (
        ("deprecatedAsOfVersion",),
        ("releasedAsOfVersion", "deprecatedAsOfVersion"),
    ),
    "removed": (
        ("deprecatedAsOfVersion", "removedAsOfVersion"),
        ("releasedAsOfVersion", "deprecatedAsOfVersion", "removedAsOfVersion"),
    ),
    "canceled": (("canceledAsOfVersion",), ("canceledAsOfVersion",)),
}
INFINITY = float("inf")


def _is_version(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 1


def validate(doc):
    """Return a list of error messages (empty if doc is valid)."""
    errors = []
    if not isinstance(doc, dict):
        return ["top level must be an object"]
    for key in doc:
        if key not in ("currentMajorVersion", "features"):
            errors.append("unknown top level field: %r" % key)
    current = doc.get("currentMajorVersion")
    if not _is_version(current):
        errors.append("currentMajorVersion must be an integer >= 1")
        current = None
    features = doc.get("features", {})
    if not isinstance(features, dict):
        return errors + ["features must be an object"]

    seen = {}
    for name, f in features.items():
        where = "feature %r" % name
        if not NAME_RE.match(name):
            errors.append("%s: name must match %s" % (where, NAME_RE.pattern))
        other = seen.setdefault(name.lower(), name)
        if other != name:
            errors.append("%s: duplicates %r (names are case insensitive)" % (where, other))
        if not isinstance(f, dict):
            errors.append("%s: must be an object" % where)
            continue
        for key in f:
            if key not in ("forwardCompatible", "status") + VERSION_FIELDS:
                errors.append("%s: unknown field %r" % (where, key))
        if "forwardCompatible" in f and not isinstance(f["forwardCompatible"], bool):
            errors.append("%s: forwardCompatible must be a boolean" % where)
        for key in VERSION_FIELDS:
            if key in f and not _is_version(f[key]):
                errors.append("%s: %s must be an integer >= 1" % (where, key))
            elif key in f and current is not None and f[key] > current:
                errors.append("%s: %s=%d is after currentMajorVersion=%d"
                              % (where, key, f[key], current))

        if f.get("forwardCompatible") is True:
            present = [k for k in ("status",) + VERSION_FIELDS if k in f]
            if present:
                errors.append("%s: forward compatible features have no lifecycle, "
                              "found %s" % (where, ", ".join(present)))
            continue

        status = f.get("status")
        if status not in STATUSES:
            errors.append("%s: status must be one of %s" % (where, ", ".join(STATUSES)))
            continue
        required, allowed = STATUS_FIELDS[status]
        for key in required:
            if key not in f:
                errors.append("%s: status %r requires %s" % (where, status, key))
        for key in VERSION_FIELDS:
            if key in f and key not in allowed:
                errors.append("%s: status %r does not allow %s" % (where, status, key))

        ordered = [f[k] for k in VERSION_FIELDS[:3] if _is_version(f.get(k))]
        if ordered != sorted(set(ordered)):
            errors.append("%s: versions must be strictly increasing: releasedAsOfVersion "
                          "< deprecatedAsOfVersion < removedAsOfVersion" % where)
    return errors


def _check_version(features, version):
    if version < 1 or version > features["currentMajorVersion"]:
        raise ValueError("no information about version %d (currentMajorVersion is %d)"
                         % (version, features["currentMajorVersion"]))


def writable_features_for_version_compatibility(features, version):
    """Features a writer may use to produce a file compatible with `version`."""
    _check_version(features, version)
    allowed = set()
    for name, f in features.get("features", {}).items():
        if f.get("forwardCompatible"):
            allowed.add(name)  # always allowed
        elif f["status"] not in ("preview", "canceled"):  # never allowed
            released = f.get("releasedAsOfVersion", 1)
            deprecated = f.get("deprecatedAsOfVersion", INFINITY)
            if released <= version < deprecated:
                allowed.add(name)
    return allowed


def required_features_for_version_reading_support(features, version):
    """Features a reader must support to claim read support for `version`."""
    _check_version(features, version)
    required = set()
    for name, f in features.get("features", {}).items():
        if f.get("forwardCompatible") or f["status"] in ("preview", "canceled"):
            continue  # never required
        released = f.get("releasedAsOfVersion", 1)
        removed = f.get("removedAsOfVersion", INFINITY)
        if released <= version < removed:
            required.add(name)
    return required


def _validate_with_jsonschema(doc, schema_path):
    try:
        import jsonschema
    except ImportError:
        return None
    with open(schema_path) as fh:
        schema = json.load(fh)
    validator = jsonschema.Draft202012Validator(schema)
    return ["schema: %s at /%s" % (e.message, "/".join(map(str, e.absolute_path)))
            for e in validator.iter_errors(doc)]


def self_test():
    """Check the reference functions on the lifecycle example in Versioning.md."""
    example = {
        "currentMajorVersion": 7,
        "features": {
            "ALP": {"status": "released", "releasedAsOfVersion": 4},
            "PFOR": {"status": "released", "releasedAsOfVersion": 4},
            "ModularFooter": {"status": "released", "releasedAsOfVersion": 5},
            "EmbeddedModularFooter": {"forwardCompatible": True},
            "X": {"status": "removed", "deprecatedAsOfVersion": 6, "removedAsOfVersion": 7},
            "Y": {"status": "preview"},
            "Z": {"status": "canceled", "canceledAsOfVersion": 6},
        },
    }
    assert validate(example) == [], validate(example)
    w = writable_features_for_version_compatibility
    r = required_features_for_version_reading_support
    assert w(example, 3) == {"EmbeddedModularFooter", "X"}
    assert w(example, 4) == {"EmbeddedModularFooter", "X", "ALP", "PFOR"}
    assert w(example, 6) == {"EmbeddedModularFooter", "ALP", "PFOR", "ModularFooter"}
    assert w(example, 7) == w(example, 6)
    assert r(example, 3) == {"X"}
    assert r(example, 5) == {"X", "ALP", "PFOR", "ModularFooter"}
    assert r(example, 6) == r(example, 5)  # deprecated is still required to read
    assert r(example, 7) == {"ALP", "PFOR", "ModularFooter"}
    for bad in (0, 8):
        try:
            w(example, bad)
            raise AssertionError("expected failure for version %d" % bad)
        except ValueError:
            pass

    invalid = [
        {"currentMajorVersion": 2, "features": {"alp": {"status": "preview"},
                                                "ALP": {"status": "preview"}}},
        {"currentMajorVersion": 2, "features": {"A-B": {"status": "preview"}}},
        {"currentMajorVersion": 2, "features": {"A": {"status": "released"}}},
        {"currentMajorVersion": 2, "features": {"A": {"status": "released",
                                                      "releasedAsOfVersion": 3}}},
        {"currentMajorVersion": 5, "features": {"A": {"status": "removed",
                                                      "deprecatedAsOfVersion": 4,
                                                      "removedAsOfVersion": 4}}},
        {"currentMajorVersion": 5, "features": {"A": {"status": "preview",
                                                      "releasedAsOfVersion": 4}}},
        {"currentMajorVersion": 5, "features": {"A": {"forwardCompatible": True,
                                                      "status": "released"}}},
        {"currentMajorVersion": 5, "features": {"A": {}}},
    ]
    for doc in invalid:
        assert validate(doc), "expected errors for %r" % doc
    print("self-test passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--features", default=os.path.join(ROOT, "features.json"))
    parser.add_argument("--schema", default=os.path.join(ROOT, "features.schema.json"))
    parser.add_argument("--read", type=int, metavar="N",
                        help="print the features required to support reading version N")
    parser.add_argument("--write", type=int, metavar="N",
                        help="print the features allowed when writing version N")
    parser.add_argument("--require-schema", action="store_true",
                        help="fail if jsonschema is not installed")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        self_test()
        return 0

    with open(args.features) as fh:
        doc = json.load(fh)
    errors = validate(doc)
    schema_errors = _validate_with_jsonschema(doc, args.schema)
    if schema_errors is None and args.require_schema:
        errors.append("jsonschema is not installed (--require-schema)")
    errors += schema_errors or []
    if errors:
        for e in errors:
            print("%s: %s" % (args.features, e), file=sys.stderr)
        return 1
    print("%s is valid (currentMajorVersion=%d%s)" % (
        args.features, doc["currentMajorVersion"],
        "" if schema_errors is not None else "; jsonschema not installed, schema not checked"))

    try:
        if args.read is not None:
            names = required_features_for_version_reading_support(doc, args.read)
            print("read V%d requires: %s" % (args.read, ", ".join(sorted(names)) or "(none)"))
        if args.write is not None:
            names = writable_features_for_version_compatibility(doc, args.write)
            print("write V%d allows: %s" % (args.write, ", ".join(sorted(names)) or "(none)"))
    except ValueError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
