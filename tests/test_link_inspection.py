import csv
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from splitwitness import AuditError, audit

RECORDS = [
    ("A", "train"),
    ("B", "train"),
    ("C", "train"),
    ("D", "test"),
    ("E", "test"),
    ("Z", "validation"),
]
LINKS = [
    ("A", "B", "link"),
    ("A", "C", "link"),
    ("B", "D", "link"),
    ("C", "D", "link"),
    ("D", "E", "link"),
]


def manifests(root, records, links):
    paths = root / "records.csv", root / "links.csv"
    for p, header, rows in zip(
        paths, [("id", "split"), ("left_id", "right_id", "relation")], [records, links]
    ):
        with p.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(header)
            writer.writerows(rows)
    return paths


class LinkInspectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.paths = manifests(self.root, RECORDS, LINKS)

    def test_diamond_and_bridge_do_not_change_original_audit(self):
        plain = audit(*self.paths, examples=1)
        self.assertEqual(plain["examples"][0]["witness"]["path"][1]["left_id"], "B")
        self.assertNotIn("link_inspection", plain)
        for row, kind, hops, removed, sizes in (
            (4, "REDUNDANT", 3, 0, [5]),
            (6, "BRIDGE", None, 3, [4, 1]),
        ):
            inspected = audit(*self.paths, examples=1, inspect_link=row)
            evidence = inspected.pop("link_inspection")
            self.assertEqual(plain, inspected)
            self.assertEqual(evidence["link_record"], row)
            self.assertEqual(evidence["classification"], kind)
            self.assertEqual(evidence["remaining_endpoint_hops"], hops)
            self.assertEqual(evidence["cross_split_pairs_disconnected"], removed)
            self.assertEqual(
                [part["records"] for part in evidence["remaining_components"]], sizes
            )
            self.assertEqual(
                evidence["whole_audit_remaining_cross_split_pairs"], 6 - removed
            )
            self.assertFalse(inspected["passed"])

    def test_exact_row_distinguishes_parallel_rows_and_quoted_newlines(self):
        paths = manifests(
            self.root,
            RECORDS[:3],
            [
                ("A", "B", "multiline\nrelation"),
                ("B", "A", "different"),
                ("C", "C", "loop"),
            ],
        )
        for row, hops in ((2, 1), (3, 1), (4, 0)):
            evidence = audit(*paths, inspect_link=row)["link_inspection"]
            self.assertEqual(
                evidence["classification"], "SELF_LINK" if hops == 0 else "REDUNDANT"
            )
            self.assertEqual(evidence["remaining_endpoint_hops"], hops)
        raw = json.dumps(audit(*paths, inspect_link=2))
        self.assertNotIn("multiline", raw)
        self.assertNotIn("different", raw)
        self.assertNotIn('"A"', raw)
        self.assertNotIn('"B"', raw)

    def test_diagnostic_never_clears_a_violation(self):
        records = [("A", "train"), ("B", "test"), ("C", "train"), ("D", "test")]
        paths = manifests(self.root, records, [("A", "B", "r"), ("C", "D", "r")])
        result = audit(*paths, inspect_link=2)
        info = result["link_inspection"]
        self.assertFalse(result["passed"])
        self.assertEqual(info["whole_audit_remaining_cross_split_pairs"], 1)
        self.assertEqual(info["whole_audit_remaining_violating_components"], 1)
        self.assertEqual(result["counts"]["violating_components"], 2)

    def test_seeded_removal_oracle(self):
        rng = random.Random(52631)
        for _ in range(75):
            names = ["node" + str(i) for i in range(rng.randint(2, 9))]
            labels = {name: str(rng.randrange(4)) for name in names}
            links = [
                (a, b, str(i))
                for i, (a, b) in enumerate(
                    zip(rng.choices(names, k=12), rng.choices(names, k=12))
                )
            ]
            paths = manifests(self.root, labels.items(), links)
            index = rng.randrange(len(links))
            left, right, _ = links[index]
            report = audit(*paths, inspect_link=index + 2)
            remaining = links[:index] + links[index + 1 :]
            endpoint_sets = []
            for start in (left, right):
                expanded = {start}
                while True:
                    previous = set(expanded)
                    for a, b, _ in remaining:
                        if a in previous or b in previous:
                            expanded.update((a, b))
                    if previous == expanded:
                        break
                if expanded not in endpoint_sets:
                    endpoint_sets.append(expanded)
            actual = report["link_inspection"]
            self.assertEqual(
                actual["classification"],
                "SELF_LINK"
                if left == right
                else "BRIDGE"
                if len(endpoint_sets) == 2
                else "REDUNDANT",
            )
            self.assertEqual(
                [row["records"] for row in actual["remaining_components"]],
                [len(group) for group in endpoint_sets],
            )
            for group, row in zip(endpoint_sets, actual["remaining_components"]):
                expected = {
                    split: sum(labels[n] == split for n in group)
                    for split in set(labels[n] for n in group)
                }
                self.assertEqual(row["split_counts"], expected)
            # The separately recomputed reference audit is run on a synthetic
            # file after dropping exactly the selected logical row.
            true_after = audit(*manifests(self.root, labels.items(), remaining))
            for field in ["cross_split_record_pairs", "violating_components"]:
                diagnostic = (
                    "whole_audit_remaining_cross_split_pairs"
                    if field == "cross_split_record_pairs"
                    else "whole_audit_remaining_violating_components"
                )
                self.assertEqual(actual[diagnostic], true_after["counts"][field])

    def test_bad_selection_or_invalid_later_input_fails_closed(self):
        for row in (True, 0, 1, 7, 10.5, "4"):
            with self.subTest(row=row), self.assertRaises(AuditError):
                audit(*self.paths, inspect_link=row)
        bad = manifests(self.root, RECORDS, LINKS + [("private-missing", "A", "r")])
        with self.assertRaisesRegex(
            AuditError, r"^links: unknown endpoint at record 7$"
        ):
            audit(*bad, inspect_link=2)

    def test_cli_scope_error_and_original_exit_code(self):
        def run(*args):
            return subprocess.run(
                [sys.executable, "-m", "splitwitness", *map(str, self.paths), *args],
                capture_output=True,
                check=False,
                timeout=6,
            )

        result = run("--inspect-link", "6")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            json.loads(result.stdout)["link_inspection"]["classification"], "BRIDGE"
        )
        for args in [
            ("--inspect-link", "700"),
            ("--memberships", "--inspect-link", "2"),
        ]:
            result = run(*args)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, b"")
