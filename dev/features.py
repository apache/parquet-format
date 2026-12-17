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

"""Apply feature lifecycle transitions to features.json (see Versioning.md).

Transitions made in a minor release of parquet-format:

  preview NAME              -> preview: introduce a forward incompatible feature
  forward-compatible NAME   add a named forward compatible feature (no lifecycle)
  cancel NAME               preview -> canceled (as of the current major version)

Transitions made in a major release of parquet-format:

  release [--keep-preview NAME] [--deprecate NAME] [--remove NAME]
      Increments currentMajorVersion and, as of that new version:
        preview    -> released    for every preview feature not kept in preview
        released   -> deprecated  for each --deprecate NAME
        deprecated -> removed     for each --remove NAME
      A feature that predates this formalism (not in the file yet) can be
      passed to --deprecate; it is added as deprecated, released since 1.

Other commands:

  show                      print the file and the read/write feature sets

The file is validated before it is written; nothing is written on error.
Use --dry-run to print the result instead of writing it.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check_features import (  # noqa: E402
    ROOT,
    NAME_RE,
    required_features_for_version_reading_support,
    validate,
    writable_features_for_version_compatibility,
)


class TransitionError(Exception):
    pass


def _find(doc, name):
    """Return the existing key matching name case-insensitively, or None."""
    for key in doc.get("features", {}):
        if key.lower() == name.lower():
            return key
    return None


def _get(doc, name, expected_status, transition):
    key = _find(doc, name)
    if key is None:
        raise TransitionError("%s: unknown feature %r" % (transition, name))
    f = doc["features"][key]
    status = "forward compatible" if f.get("forwardCompatible") else f["status"]
    if status != expected_status:
        raise TransitionError("%s: %r is %s, expected %s"
                              % (transition, key, status, expected_status))
    return key, f


def _new_name(doc, name, transition):
    if not NAME_RE.match(name):
        raise TransitionError("%s: invalid feature name %r (letters, digits and "
                              "underscore only)" % (transition, name))
    existing = _find(doc, name)
    if existing is not None:
        f = doc["features"][existing]
        raise TransitionError(
            "%s: %r already exists (%s); feature names are case insensitive and "
            "cannot be reused" % (transition, existing,
                                  "forward compatible" if f.get("forwardCompatible")
                                  else f["status"]))


def preview(doc, name):
    """-> preview"""
    _new_name(doc, name, "preview")
    doc.setdefault("features", {})[name] = {"status": "preview"}
    return ["%s: -> preview" % name]


def forward_compatible(doc, name):
    """Add a named forward compatible feature."""
    _new_name(doc, name, "forward-compatible")
    doc.setdefault("features", {})[name] = {"forwardCompatible": True}
    return ["%s: forward compatible" % name]


def cancel(doc, name):
    """preview -> canceled"""
    key, f = _get(doc, name, "preview", "cancel")
    f.clear()
    f.update(status="canceled", canceledAsOfVersion=doc["currentMajorVersion"])
    return ["%s: preview -> canceled (as of %d)" % (key, doc["currentMajorVersion"])]


def release(doc, keep_preview=(), deprecate=(), remove=()):
    """Major release: bump the version and apply the major-release transitions."""
    names = list(keep_preview) + list(deprecate) + list(remove)
    lowered = [n.lower() for n in names]
    dups = sorted({n for n in names if lowered.count(n.lower()) > 1})
    if dups:
        raise TransitionError("release: features listed more than once: %s"
                              % ", ".join(dups))
    keep = set()
    for name in keep_preview:
        keep.add(_get(doc, name, "preview", "release --keep-preview")[0])

    version = doc["currentMajorVersion"] + 1
    features = doc.setdefault("features", {})
    changes = []
    # Resolve everything before mutating so that errors leave doc untouched.
    to_deprecate = []
    for name in deprecate:
        if _find(doc, name) is None:
            if not NAME_RE.match(name):
                raise TransitionError("release --deprecate: invalid feature name %r" % name)
            to_deprecate.append((name, None))  # legacy feature, released since 1
        else:
            to_deprecate.append(_get(doc, name, "released", "release --deprecate"))
    to_remove = [_get(doc, name, "deprecated", "release --remove") for name in remove]

    doc["currentMajorVersion"] = version
    for key, f in features.items():
        if not f.get("forwardCompatible") and f["status"] == "preview" and key not in keep:
            f.clear()
            f.update(status="released", releasedAsOfVersion=version)
            changes.append("%s: preview -> released (as of %d)" % (key, version))
    for key in sorted(keep):
        changes.append("%s: stays in preview" % key)
    for key, f in to_deprecate:
        if f is None:
            features[key] = {"status": "deprecated", "deprecatedAsOfVersion": version}
            changes.append("%s: -> deprecated (as of %d, predates versioning)" % (key, version))
        else:
            f["status"] = "deprecated"
            f["deprecatedAsOfVersion"] = version
            changes.append("%s: released -> deprecated (as of %d)" % (key, version))
    for key, f in to_remove:
        f["status"] = "removed"
        f["removedAsOfVersion"] = version
        changes.append("%s: deprecated -> removed (as of %d)" % (key, version))
    changes.insert(0, "currentMajorVersion: %d -> %d" % (version - 1, version))
    return changes


def describe(doc):
    lines = []
    for v in range(1, doc["currentMajorVersion"] + 1):
        r = required_features_for_version_reading_support(doc, v)
        w = writable_features_for_version_compatibility(doc, v)
        lines.append("V%d  read requires: %-30s write allows: %s"
                     % (v, ", ".join(sorted(r)) or "-", ", ".join(sorted(w)) or "-"))
    return lines


def dumps(doc):
    return json.dumps(doc, indent=2) + "\n"


def self_test():
    doc = {"currentMajorVersion": 3}
    preview(doc, "ALP")
    preview(doc, "PFOR")
    forward_compatible(doc, "EmbeddedModularFooter")
    for bad in (lambda: preview(doc, "alp"), lambda: preview(doc, "A-B"),
                lambda: cancel(doc, "Nope"), lambda: cancel(doc, "EmbeddedModularFooter"),
                lambda: release(doc, deprecate=["ALP"]),
                lambda: release(doc, remove=["ALP"]),
                lambda: release(doc, keep_preview=["ALP"], deprecate=["alp"])):
        before = dumps(doc)
        try:
            bad()
            raise AssertionError("expected a TransitionError")
        except TransitionError:
            pass
        assert dumps(doc) == before, "failed transition modified the document"

    release(doc)  # 4: ALP, PFOR released
    assert doc["features"]["ALP"] == {"status": "released", "releasedAsOfVersion": 4}
    assert doc["features"]["EmbeddedModularFooter"] == {"forwardCompatible": True}
    preview(doc, "ModularFooter")
    preview(doc, "Experiment")
    release(doc, keep_preview=["modularfooter"], deprecate=["INT96"])  # 5
    assert doc["features"]["ModularFooter"] == {"status": "preview"}
    assert doc["features"]["Experiment"]["releasedAsOfVersion"] == 5
    assert doc["features"]["INT96"] == {"status": "deprecated", "deprecatedAsOfVersion": 5}
    cancel(doc, "ModularFooter")
    assert doc["features"]["ModularFooter"] == {"status": "canceled", "canceledAsOfVersion": 5}
    release(doc, deprecate=["PFOR"], remove=["INT96"])  # 6
    assert doc["features"]["PFOR"] == {"status": "deprecated", "releasedAsOfVersion": 4,
                                       "deprecatedAsOfVersion": 6}
    assert doc["features"]["INT96"]["status"] == "removed"
    release(doc, remove=["PFOR"])  # 7
    assert doc["currentMajorVersion"] == 7
    assert validate(doc) == [], validate(doc)
    assert required_features_for_version_reading_support(doc, 6) == {"ALP", "PFOR", "Experiment"}
    assert writable_features_for_version_compatibility(doc, 6) == {
        "ALP", "Experiment", "EmbeddedModularFooter"}
    print("self-test passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--features", default=os.path.join(ROOT, "features.json"),
                        help="path to features.json (default: %(default)s)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the resulting file instead of writing it")
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd, help_ in (("preview", "-> preview: introduce a forward incompatible feature"),
                       ("forward-compatible", "add a named forward compatible feature"),
                       ("cancel", "preview -> canceled")):
        sub.add_parser(cmd, help=help_).add_argument("name")
    rel = sub.add_parser("release", help="major release: increment currentMajorVersion and "
                                         "release all preview features")
    rel.add_argument("--keep-preview", action="append", default=[], metavar="NAME",
                     help="keep this preview feature in preview (repeatable)")
    rel.add_argument("--deprecate", action="append", default=[], metavar="NAME",
                     help="released -> deprecated (repeatable)")
    rel.add_argument("--remove", action="append", default=[], metavar="NAME",
                     help="deprecated -> removed (repeatable)")
    sub.add_parser("show", help="print the read/write feature sets for each version")
    sub.add_parser("self-test", help="run the built-in tests")
    args = parser.parse_args()

    if args.command == "self-test":
        self_test()
        return 0

    with open(args.features) as fh:
        doc = json.load(fh)
    errors = validate(doc)
    if errors:
        for e in errors:
            print("%s: %s" % (args.features, e), file=sys.stderr)
        return 1

    if args.command == "show":
        print(dumps(doc), end="")
        print("\n".join(describe(doc)))
        return 0

    try:
        if args.command == "preview":
            changes = preview(doc, args.name)
        elif args.command == "forward-compatible":
            changes = forward_compatible(doc, args.name)
        elif args.command == "cancel":
            changes = cancel(doc, args.name)
        else:
            changes = release(doc, args.keep_preview, args.deprecate, args.remove)
    except TransitionError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1

    errors = validate(doc)
    if errors:
        for e in errors:
            print("error: result would be invalid: %s" % e, file=sys.stderr)
        return 1
    print("\n".join(changes))
    if args.dry_run:
        print(dumps(doc), end="")
    else:
        with open(args.features, "w") as fh:
            fh.write(dumps(doc))
        print("wrote %s" % args.features)
    return 0


if __name__ == "__main__":
    sys.exit(main())
