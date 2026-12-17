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

"""End-to-end test of dev/features.py on the lifecycle example of the
Parquet versioning proposal ("Formalization in parquet-format").

Each step runs the command line tool on a temporary features.json, then checks
the resulting file and the read/write requirements described for that step.
Feature names and version numbers are illustrative only.

Run with: python3 dev/test_features.py
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

DEV = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, DEV)
from check_features import (  # noqa: E402
    required_features_for_version_reading_support as required_to_read,
    validate,
    writable_features_for_version_compatibility as writable,
)

FC = "EmbeddedModularFooter"  # forward compatible, allowed when writing any version


class DocLifecycleExample(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "features.json")
        self.addCleanup(shutil.rmtree, self.tmp)

    def cli(self, *args, ok=True):
        proc = subprocess.run(
            [sys.executable, os.path.join(DEV, "features.py"), "--features", self.path]
            + list(args),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        if ok:
            self.assertEqual(proc.returncode, 0, proc.stderr)
        else:
            self.assertNotEqual(proc.returncode, 0, "expected %s to fail" % (args,))
        return proc

    def load(self):
        with open(self.path) as fh:
            return json.load(fh)

    def check(self, expected, read, write):
        """Check the file content and, per version, the read/write feature sets."""
        doc = self.load()
        self.assertEqual(doc, expected)
        self.assertEqual(validate(doc), [])
        for version, names in read.items():
            self.assertEqual(required_to_read(doc, version), set(names),
                             "read requirements for V%d" % version)
        for version, names in write.items():
            self.assertEqual(writable(doc, version), set(names),
                             "allowed features when writing V%d" % version)

    def test_lifecycle(self):
        # Initial state (release parquet-format 3.2)
        with open(self.path, "w") as fh:
            json.dump({"currentMajorVersion": 3}, fh)
        self.check({"currentMajorVersion": 3}, read={3: []}, write={3: []})

        # Introduction of ALP as a preview feature (release parquet-format 3.3)
        # ALP is disabled by default; implementers of V3 can start reading ALP.
        self.cli("preview", "ALP")
        self.check(
            {"currentMajorVersion": 3,
             "features": {"ALP": {"status": "preview"}}},
            read={3: []}, write={3: []})

        # Introduction of PFOR as a preview feature (release parquet-format 3.4)
        self.cli("preview", "PFOR")
        self.check(
            {"currentMajorVersion": 3,
             "features": {"ALP": {"status": "preview"},
                          "PFOR": {"status": "preview"}}},
            read={3: []}, write={3: []})

        # Official release of ALP and PFOR in version 4 (release parquet-format 4.0)
        # ALP and PFOR are enabled by default; V4 readers must read ALP and PFOR.
        self.cli("release")
        self.check(
            {"currentMajorVersion": 4,
             "features": {"ALP": {"status": "released", "releasedAsOfVersion": 4},
                          "PFOR": {"status": "released", "releasedAsOfVersion": 4}}},
            read={3: [], 4: ["ALP", "PFOR"]},
            write={3: [], 4: ["ALP", "PFOR"]})

        # Introduction of the modular footer as a preview feature, and of the
        # forward compatible embedded footer (release parquet-format 4.1)
        self.cli("preview", "ModularFooter")
        self.cli("forward-compatible", FC)
        self.check(
            {"currentMajorVersion": 4,
             "features": {"ALP": {"status": "released", "releasedAsOfVersion": 4},
                          "PFOR": {"status": "released", "releasedAsOfVersion": 4},
                          "ModularFooter": {"status": "preview"},
                          FC: {"forwardCompatible": True}}},
            read={3: [], 4: ["ALP", "PFOR"]},
            write={3: [FC], 4: ["ALP", "PFOR", FC]})

        # Official release of the modular footer in version 5 (parquet-format 5.0)
        # ModularFooter is enabled by default; V5 readers must read the new footer.
        self.cli("release")
        self.check(
            {"currentMajorVersion": 5,
             "features": {"ALP": {"status": "released", "releasedAsOfVersion": 4},
                          "PFOR": {"status": "released", "releasedAsOfVersion": 4},
                          "ModularFooter": {"status": "released", "releasedAsOfVersion": 5},
                          FC: {"forwardCompatible": True}}},
            read={4: ["ALP", "PFOR"], 5: ["ALP", "PFOR", "ModularFooter"]},
            write={4: ["ALP", "PFOR", FC], 5: ["ALP", "PFOR", "ModularFooter", FC]})

        # Deprecation of feature X in version 6. X predates the formalism, so it
        # is added at the deprecated status (considered released since 1).
        # V6 readers must still read X; X is not allowed to be written anymore.
        self.cli("release", "--deprecate", "X")
        self.check(
            {"currentMajorVersion": 6,
             "features": {"ALP": {"status": "released", "releasedAsOfVersion": 4},
                          "PFOR": {"status": "released", "releasedAsOfVersion": 4},
                          "ModularFooter": {"status": "released", "releasedAsOfVersion": 5},
                          FC: {"forwardCompatible": True},
                          "X": {"status": "deprecated", "deprecatedAsOfVersion": 6}}},
            read={3: ["X"], 5: ["ALP", "PFOR", "ModularFooter", "X"],
                  6: ["ALP", "PFOR", "ModularFooter", "X"]},
            write={3: ["X", FC], 5: ["ALP", "PFOR", "ModularFooter", "X", FC],
                   6: ["ALP", "PFOR", "ModularFooter", FC]})

        # Removal of feature X in version 7.
        # V7 readers can read X but don't have to; X still cannot be written.
        self.cli("release", "--remove", "X")
        self.check(
            {"currentMajorVersion": 7,
             "features": {"ALP": {"status": "released", "releasedAsOfVersion": 4},
                          "PFOR": {"status": "released", "releasedAsOfVersion": 4},
                          "ModularFooter": {"status": "released", "releasedAsOfVersion": 5},
                          FC: {"forwardCompatible": True},
                          "X": {"status": "removed", "deprecatedAsOfVersion": 6,
                                "removedAsOfVersion": 7}}},
            read={6: ["ALP", "PFOR", "ModularFooter", "X"],
                  7: ["ALP", "PFOR", "ModularFooter"]},
            write={6: ["ALP", "PFOR", "ModularFooter", FC],
                   7: ["ALP", "PFOR", "ModularFooter", FC]})

        # Removed, deprecated, released and forward compatible names cannot be
        # reused, case insensitively, and invalid transitions leave the file as is.
        before = self.load()
        for args in (("preview", "x"), ("preview", "alp"), ("forward-compatible", "X"),
                     ("cancel", "ALP"), ("release", "--remove", "ALP"),
                     ("release", "--deprecate", "X"), ("release", "--keep-preview", "ALP")):
            self.cli(*args, ok=False)
        self.assertEqual(self.load(), before)

    def test_cancel(self):
        # A preview feature that is never released (preview -> canceled).
        with open(self.path, "w") as fh:
            json.dump({"currentMajorVersion": 4}, fh)
        self.cli("preview", "Y")
        self.cli("preview", "Z")
        self.cli("cancel", "Y")
        self.check(
            {"currentMajorVersion": 4,
             "features": {"Y": {"status": "canceled", "canceledAsOfVersion": 4},
                          "Z": {"status": "preview"}}},
            read={4: []}, write={4: []})
        # A canceled feature is not released by the next major release.
        self.cli("release")
        self.check(
            {"currentMajorVersion": 5,
             "features": {"Y": {"status": "canceled", "canceledAsOfVersion": 4},
                          "Z": {"status": "released", "releasedAsOfVersion": 5}}},
            read={4: [], 5: ["Z"]}, write={4: [], 5: ["Z"]})
        self.cli("preview", "Y", ok=False)

    def test_keep_preview(self):
        # Exceptionally, a preview feature can stay in preview for one more version.
        with open(self.path, "w") as fh:
            json.dump({"currentMajorVersion": 3}, fh)
        self.cli("preview", "ALP")
        self.cli("preview", "PFOR")
        self.cli("release", "--keep-preview", "PFOR")
        self.check(
            {"currentMajorVersion": 4,
             "features": {"ALP": {"status": "released", "releasedAsOfVersion": 4},
                          "PFOR": {"status": "preview"}}},
            read={4: ["ALP"]}, write={4: ["ALP"]})
        self.cli("release")
        self.check(
            {"currentMajorVersion": 5,
             "features": {"ALP": {"status": "released", "releasedAsOfVersion": 4},
                          "PFOR": {"status": "released", "releasedAsOfVersion": 5}}},
            read={4: ["ALP"], 5: ["ALP", "PFOR"]}, write={4: ["ALP"], 5: ["ALP", "PFOR"]})

    def test_dry_run_does_not_write(self):
        with open(self.path, "w") as fh:
            json.dump({"currentMajorVersion": 3}, fh)
        self.cli("--dry-run", "preview", "ALP")
        self.assertEqual(self.load(), {"currentMajorVersion": 3})


if __name__ == "__main__":
    unittest.main()
