import hashlib
import ipaddress
import json
import os
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import database as db
import sync


class Tests(unittest.TestCase):
    def setUp(self):
        quiet = patch("builtins.print")
        quiet.start()
        self.addCleanup(quiet.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_repo_corrections(self):
        db.corrections(sync.ROOT / "overrides")

    def test_rules(self):
        cn = self.root / "CN.txt"
        cn.write_text("1.0.0.0/24 # note\n+1.0.0.0/24\n-2400::/32")
        rules = db.corrections(self.root)
        self.assertEqual(len(rules[4]), 1)
        self.assertTrue(rules[6][0][3])
        hk = self.root / "HK.txt"
        hk.write_text("1.0.0.1/32")
        with self.assertRaisesRegex(ValueError, "重叠"):
            db.corrections(self.root)
        for text in ("10.0.0.1/32", "0.0.0.0/0", "::/0", "::ffff:101:101/128",
                     "1.0.0.1/24", "1.1.1.1", "2001:db8::/32", "fd00::/8", "abc"):
            hk.write_text(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                db.corrections(self.root)

    def test_reassign_exclude_and_bridge_gap(self):
        source = [(1, 7, "US"), (9, 12, "SG"), (13, 18, "HK")]
        changes = [(4, 10, "CN", False), (11, 14, "SG", True), (20, 21, "HK", False)]
        self.assertEqual(list(db.merged(db.overlay(source, changes))),
                         [(1, 3, "US"), (4, 10, "CN"), (13, 18, "HK"), (20, 21, "HK")])

    def test_sweep_against_per_address_model(self):
        rand = random.Random(42)
        for _ in range(500):
            def intervals():
                boundaries = sorted(rand.sample(range(80), 20))
                return [(a, b, rand.choice(["CN", "HK"])) for a, b in
                        zip(boundaries[::2], boundaries[1::2])]
            source = intervals()
            rules = [(*r, rand.choice([True, False])) for r in intervals()]
            expected = {i: cc for a, b, cc in source for i in range(a, b + 1)}
            for lo, hi, cc, remove in rules:
                for i in range(lo, hi + 1):
                    if not remove:
                        expected[i] = cc
                    elif expected.get(i) == cc:
                        del expected[i]
            actual = list(db.merged(db.overlay(source, rules)))
            self.assertEqual({i: cc for a, b, cc in actual for i in range(a, b + 1)}, expected)

    def test_cidr_conversion(self):
        rand = random.Random(123)
        for bits, cls in [(32, ipaddress.IPv4Address), (128, ipaddress.IPv6Address)]:
            for _ in range(80):
                a, b = sorted(rand.sample(range(1 << 30), 2))
                offset = rand.getrandbits(bits - 30) << 30
                lo, hi = offset + a, offset + b
                expected = [(int(n.network_address), n.prefixlen)
                            for n in ipaddress.summarize_address_range(cls(lo), cls(hi))]
                self.assertEqual(list(db.prefixes(lo, hi, bits)), expected)

    def test_bad_input(self):
        path = self.root / "a.csv"
        for invalid in ["1.1.1.0,1.1.1.9,CN\n1.1.1.9,1.1.1.10,US", "1.0.0.2,1.0.0.1,CN",
                        "1.0.0.1,1.0.0.2,XX", "2400::,2400::1,SG", "9.0.0.1,11.0.0.1,CN",
                        "1.0.0.0,1.0.0.1,CN,extra", "<html>", ""]:
            path.write_text(invalid)
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                list(db.rows(path, 4))

    def test_quality(self):
        regions = {cc: {"addresses": "1200", "cidrs": 120} for cc in "CN HK MO TW SG US".split()}
        current = {"countries": regions, "rows": 200000}
        db.quality(4, current, None)
        with self.assertRaises(ValueError):
            db.quality(4, dict(current, rows=100000), current)
        with self.assertRaises(ValueError):
            db.quality(6, current, dict(current, countries={"CN": {"addresses": "800", "cidrs": 120}}))
        del regions["MO"]
        with self.assertRaises(ValueError):
            db.quality(4, current, None)

    def test_skip_before_download_and_detect_rule_only_change(self):
        current = {k: {"sha256": k, "updated_at": "2026-12-01"} for k in ("4", "6")}
        rules = sync.digest(db.corrections(sync.ROOT / "overrides"))
        previous = {"overrides_sha256": rules, "upstream": current}
        with patch("sync.upstream", return_value=current), patch("sync.fetch") as fetch:
            self.assertIsNone(sync.build(self.root, previous, False))
            fetch.assert_not_called()
        self.assertFalse(sync.unchanged(current, "different", previous))
        older = {k: dict(item, updated_at="2026-11-30") for k, item in current.items()}
        with self.assertRaisesRegex(ValueError, "回退"):
            sync.unchanged(older, rules, previous)

    def test_integrity_and_snapshot_race(self):
        def get(url, path, limit):
            path.write_bytes(b"data")
            return "Tue, 15 Dec 2020 16:30:27 GMT"
        current = {k: {"sha256": hashlib.sha256(b"data").hexdigest(), "size": 4}
                   for k in ("4", "6")}
        with patch("sync.get", side_effect=get), patch("sync.upstream", return_value={}):
            with self.assertRaisesRegex(ValueError, "变化"):
                sync.fetch(self.root, current, None)
            current["6"]["sha256"] = "wrong"
            with self.assertRaisesRegex(ValueError, "摘要不符"):
                sync.fetch(self.root, current, None)

    def test_package_and_tamper(self):
        info = {"families": {}, "last_modified": {"4": 100, "6": 101}}
        for k in (4, 6):
            csv = self.root / db.csv_name(k)
            csv.write_text("sample")
            cidr = self.root / f"cn{k}.txt"
            cidr.write_text("sample")
            info["families"][str(k)] = {"sha256": db.sha(csv), "countries": {"CN": {"sha256": db.sha(cidr)}}}
        folder = self.root / "release"
        sync.package(self.root, folder, info)
        self.assertEqual((folder / sync.VERSION).read_text(), "100\n101\n")
        (folder / sync.WORLD).write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            sync.verify(folder)

    def test_public_repo_only(self):
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": sync.REPO,
                                     "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": "aaa"}):
            with patch("sync.gh", return_value="private"), self.assertRaises(ValueError):
                sync.check_repo()
            with patch("sync.gh", side_effect=["public", "bbb"]), self.assertRaises(ValueError):
                sync.check_repo()
            with patch("sync.gh", side_effect=["public", "aaa"]):
                sync.check_repo()

    def test_no_release_and_incompatible_manifest(self):
        with patch("sync.gh", return_value="[]"):
            self.assertIsNone(sync.latest(self.root))
        (self.root / sync.INDEX).write_text(json.dumps({"schema": 999}))
        with patch("sync.gh", side_effect=['[{"tagName":"old"}]', ""]), self.assertRaises(ValueError):
            sync.latest(self.root)

    def test_release_requires_valid_draft(self):
        meta = {"version": "db-test", "families": {}}
        for name in sync.ASSETS:
            (self.root / name).write_bytes(b"test")
        (self.root / "local-only.txt").write_bytes(b"local")
        draft = json.dumps({"isDraft": True, "tagName": "db-test", "databaseId": 42})
        for valid in (True, False):
            remote = {"assets": [{"state": "uploaded", "name": name,
                                  "digest": "sha256:" + db.sha(self.root / name) if valid else "sha256:bad"}
                                 for name in sync.ASSETS]}
            with patch.dict(os.environ, {"GITHUB_SHA": "a"}), patch("sync.check_repo"), \
                 patch("sync.gh", side_effect=["draft", draft, json.dumps(remote), "published"]) as gh:
                if valid:
                    sync.publish(self.root, meta)
                else:
                    with self.assertRaisesRegex(ValueError, "附件校验失败"):
                        sync.publish(self.root, meta)
                self.assertNotIn("local-only.txt", str(gh.call_args_list))
                self.assertEqual(any("PATCH" in call.args for call in gh.call_args_list), valid)
