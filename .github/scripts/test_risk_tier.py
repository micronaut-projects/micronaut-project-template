#!/usr/bin/env python3
"""Unit tests for risk-tier.py. Run with: python3 .github/scripts/test_risk_tier.py"""
import base64
import importlib.util
import json
import os
import sys
import unittest

sys.dont_write_bytecode = True

_spec = importlib.util.spec_from_file_location(
    "risk_tier", os.path.join(os.path.dirname(os.path.abspath(__file__)), "risk-tier.py"))
rt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rt)

_GLOBAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "risk-tiers.global.toml")
EMPTY = rt.load_rules(_GLOBAL, None)
CORE = rt.merge_rules(EMPTY, {"tiers": {"T2": {
    "paths": ["inject/src/main/**", "core-processor/src/main/**", "http*/src/main/**"]}}})

_TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "PULL_REQUEST_TEMPLATE.md")
TEMPLATE_BODY = open(_TEMPLATE, encoding="utf-8").read() if os.path.exists(_TEMPLATE) else None


def body(ai="assisted", tool="Claude Code", tier="T1", api="no"):
    return f"Some text\n\n## Review declaration\n\nAI use: {ai}\nAI tool: {tool}\nRisk tier: {tier}\nAPI or behaviour change: {api}\n"


class GlobTest(unittest.TestCase):
    def test_double_star(self):
        self.assertTrue(rt.matches_any("inject/src/test/java/A.java", ["**/src/test/**"]))
        self.assertTrue(rt.matches_any("src/test/java/A.java", ["**/src/test/**"]))
        self.assertFalse(rt.matches_any("inject/src/main/java/A.java", ["**/src/test/**"]))

    def test_unanchored_matches_any_depth(self):
        self.assertTrue(rt.matches_any("README.md", ["*.md"]))
        self.assertTrue(rt.matches_any("docs/notes/README.md", ["*.md"]))
        self.assertFalse(rt.matches_any("README.mdx", ["*.md"]))

    def test_anchored_does_not_match_nested(self):
        self.assertTrue(rt.matches_any("gradle/wrapper/gradle-wrapper.jar", ["gradle/**"]))
        self.assertFalse(rt.matches_any("inject/gradle/x", ["gradle/**"]))

    def test_single_star_does_not_cross_directories(self):
        self.assertTrue(rt.matches_any("http-client/src/main/A.java", ["http*/src/main/**"]))
        self.assertFalse(rt.matches_any("x/http/src/main/A.java", ["http*/src/main/**"]))

    def test_trailing_slash(self):
        self.assertTrue(rt.matches_any("buildSrc/a/b.gradle", ["buildSrc/"]))


class RulesTest(unittest.TestCase):
    def test_global_rules_are_valid(self):
        self.assertEqual(EMPTY["default_tier"], "T1")
        self.assertIn("type: breaking", EMPTY["tiers"]["T2"]["labels"])
        self.assertEqual(EMPTY["sources"], [_GLOBAL])

    def test_repository_values_overwrite_global_ones(self):
        merged = rt.merge_rules(EMPTY, {"jev": {"diff_t2_at": 0.7}, "tiers": {"T2": {"paths": ["a/**"], "labels": ["x"]}}})
        self.assertEqual(merged["jev"]["diff_t2_at"], 0.7)
        self.assertEqual(merged["jev"]["model"], EMPTY["jev"]["model"])
        self.assertEqual(merged["tiers"]["T2"]["paths"], ["a/**"])
        self.assertEqual(merged["tiers"]["T2"]["labels"], ["x"])
        self.assertEqual(merged["tiers"]["T2"]["description"], EMPTY["tiers"]["T2"]["description"])
        self.assertEqual(merged["tiers"]["T0"]["paths"], EMPTY["tiers"]["T0"]["paths"])

    def test_repository_can_loosen_global_rules(self):
        merged = rt.merge_rules(EMPTY, {"tiers": {"T0": {"paths": ["docs/**"]}, "T2": {"labels": []}}})
        self.assertEqual(merged["tiers"]["T0"]["paths"], ["docs/**"])
        self.assertEqual(merged["tiers"]["T2"]["labels"], [])

    def test_global_rules_name_no_module_areas(self):
        description = EMPTY["tiers"]["T2"]["description"].lower()
        for area in ("inject", "http", "security", "serialization"):
            self.assertNotIn(area, description)

    def test_description_replaces(self):
        merged = rt.merge_rules(EMPTY, {"tiers": {"T1": {"description": "Anything else."}}})
        self.assertEqual(merged["tiers"]["T1"]["description"], "Anything else.")

    def test_repository_file_is_merged(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as repo:
            repo.write('[tiers.T2]\npaths = ["inject/src/main/**"]\n')
        try:
            rules = rt.load_rules(_GLOBAL, repo.name)
        finally:
            os.unlink(repo.name)
        self.assertEqual(rules["tiers"]["T2"]["paths"], ["inject/src/main/**"])
        self.assertEqual(rules["sources"], [_GLOBAL, repo.name])
        self.assertEqual(rt.load_rules(_GLOBAL, "/nonexistent.toml")["sources"], [_GLOBAL])

    def test_invalid_rules_fail(self):
        with self.assertRaisesRegex(ValueError, "round_up_at"):
            rt.validate_rules(rt.merge_rules(EMPTY, {"jev": {"round_up_at": 2}}))
        with self.assertRaisesRegex(ValueError, "unknown tiers T3"):
            rt.validate_rules(rt.merge_rules(EMPTY, {"tiers": {"T3": {"description": "x"}}}))
        with self.assertRaisesRegex(ValueError, "default_tier"):
            rt.validate_rules(rt.merge_rules(EMPTY, {"default_tier": "T5"}))

    def test_state_fits_the_total_limit(self):
        files = [{"filename": f"module{i}/src/main/java/io/micronaut/some/long/package/name/Class{i}.java",
                  "status": "modified", "additions": 400, "deletions": 0,
                  "patch": "@@ -1 +1 @@\n" + "\n".join(f'+    String s{j} = "\\"quoted\\" {j}";' for j in range(400))}
                 for i in range(300)]
        state = rt.jev_state("t", "x" * 10000, set(), files, EMPTY)
        self.assertLessEqual(len(json.dumps(state)), rt.JEV_MAX_STATE)
        self.assertTrue(state["changed_files"])
        self.assertIn("main_source_diff_note", state)
        small = rt.jev_state("t", "b", set(), files[:1], EMPTY)
        self.assertNotIn("main_source_diff_note", small)
        self.assertEqual(len(small["changed_files"]), 1)

    def test_tier_rules_are_always_t2(self):
        loose = rt.merge_rules(EMPTY, {"tiers": {"T2": {"paths": []}, "T0": {"paths": [".github/**"]}}})
        for path in rt.CLASSIFIER_PATHS:
            self.assertEqual(rt.file_tier(path, loose), "T2", path)
        result = rt.compute([".github/risk-tiers.toml"], set(), "", loose, jev("T0", t0=1.0))
        self.assertEqual(result["tier"], "T2")
        self.assertEqual(rt.file_tier(".github/workflows/ci.yml", loose), "T2")
        self.assertEqual(rt.file_tier(".github/ISSUE_TEMPLATE/bug.yaml", loose), "T0")

    def test_relabelling_cannot_lower_rule_changes(self):
        def fresh(paths):
            return rt.compute(paths, set(), "", EMPTY, jev("T2", t2=1.0))
        rules_change = fresh([".github/risk-tiers.toml"])
        self.assertEqual(rt.apply_override(rules_change, "T0", [".github/risk-tiers.toml"])["tier"], "T2")
        self.assertIn("ignored", rules_change["reasons"][-1])
        other = fresh(["a/src/main/A.java"])
        self.assertEqual(rt.apply_override(other, "T0", ["a/src/main/A.java"])["tier"], "T0")
        renamed = fresh(["x.toml"])
        self.assertEqual(rt.apply_override(renamed, "T1", ["x.toml", ".github/workflows/risk-tier.yml"])["tier"], "T2")

    def test_only_write_access_may_lower(self):
        def fresh():
            return rt.compute(["a/src/main/A.java"], set(), "", EMPTY, jev("T2", t2=1.0))
        self.assertEqual(rt.apply_override(fresh(), "T0", ["a/src/main/A.java"], may_lower=False)["tier"], "T2")
        self.assertEqual(rt.apply_override(fresh(), "T0", ["a/src/main/A.java"], may_lower=True)["tier"], "T0")
        raised = rt.compute(["README.md"], set(), "", EMPTY, jev("T0", t0=1.0))
        self.assertEqual(rt.apply_override(raised, "T2", ["README.md"], may_lower=False)["tier"], "T2")
        workflow = fresh()
        self.assertEqual(rt.apply_override(workflow, "T0", [".github/workflows/ci.yml"])["tier"], "T2")

    def test_labels_of_the_configured_actor_are_our_own_only_when_recorded(self):
        import tempfile
        events = [{"event": "labeled", "label": {"name": "type: bug"}, "actor": {"login": "cliponaut[bot]"}},
                  {"event": "labeled", "label": {"name": "type: docs"}, "actor": {"login": "github-actions[bot]"}},
                  {"event": "labeled", "label": {"name": "risk-tier: T2"}, "actor": {"login": "cliponaut[bot]"}}]
        labels = {"type: bug", "type: docs", "risk-tier: T2"}
        environment = dict(os.environ)
        with tempfile.TemporaryDirectory() as directory:
            try:
                for name in ("RISK_TIER_ACTOR", "RISK_TIER_STATE"):
                    os.environ.pop(name, None)
                self.assertEqual(rt.type_label_owners(events, labels), ({"type: docs"}, {"type: bug"}))
                self.assertEqual(rt.relabelled(events, labels, rt.TIER_LABELS), "T2")
                os.environ.update({"RISK_TIER_ACTOR": "cliponaut[bot]", "RISK_TIER_STATE": directory})
                # The same account's AI reviewer raised the tier: nothing recorded, so it counts as a person's raise.
                self.assertEqual(rt.relabelled(events, labels, rt.TIER_LABELS), "T2")
                self.assertIsNone(rt.workflow_tier(events, labels))
                rt.remember_labels({"type: bug", "risk-tier: T2"})
                # Recorded as set by the script: its own, and labels the Actions bot set before the move still are.
                self.assertEqual(rt.type_label_owners(events, labels), ({"type: bug", "type: docs"}, set()))
                self.assertIsNone(rt.relabelled(events, labels, rt.TIER_LABELS))
                self.assertEqual(rt.workflow_tier(events, labels), "T2")
            finally:
                os.environ.clear()
                os.environ.update(environment)

    def test_cached_answer_reads_the_state_file_before_artifacts(self):
        import tempfile

        class Fake:
            def last_state(self, number):
                return {"answer": "artifact"}
        environment = dict(os.environ)
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.json")
            try:
                os.environ.pop("GITHUB_ACTIONS", None)
                self.assertIsNone(rt.cached_answer(Fake(), 7, path))
                self.assertIsNone(rt.cached_answer(Fake(), 7, None))
                os.environ["GITHUB_ACTIONS"] = "true"
                self.assertEqual(rt.cached_answer(Fake(), 7, path), {"answer": "artifact"})
                with open(path, "w") as state_file:
                    json.dump({"answer": "file"}, state_file)
                self.assertEqual(rt.cached_answer(Fake(), 7, path), {"answer": "file"})
            finally:
                os.environ.clear()
                os.environ.update(environment)

    def test_relabel_actor_and_permission(self):
        events = [{"event": "labeled", "label": {"name": "risk-tier: T0"}, "actor": {"login": "a"}},
                  {"event": "labeled", "label": {"name": "risk-tier: T0"}, "actor": {"login": "b"}}]
        self.assertEqual(rt.relabel_actor(events, {"risk-tier: T0"}, "risk-tier: T0"), "b")
        self.assertIsNone(rt.relabel_actor(events, set(), "risk-tier: T0"))

        class Fake(rt.GitHub):
            def request(self, method, path, data=None):
                if "nobody" in path:
                    raise rt.urllib.error.HTTPError(path, 404, "missing", {}, None)
                return {"permission": "write", "role_name": "maintain"}, ""
        github = Fake(None, "o/r")
        self.assertEqual(github.permission("someone"), "maintain")
        self.assertEqual(github.permission("nobody"), "none")
        self.assertEqual(github.permission(None), "none")

    def test_bot_authors(self):
        self.assertEqual(rt.bot_author({"login": "renovate[bot]", "type": "Bot"}, EMPTY), "renovate[bot]")
        self.assertEqual(rt.bot_author({"login": "dependabot[bot]"}, EMPTY), "dependabot[bot]")
        self.assertEqual(rt.bot_author({"login": "micronaut-build", "type": "User"}, EMPTY), "micronaut-build")
        self.assertIsNone(rt.bot_author({"login": "graemerocher", "type": "User"}, EMPTY))

    def test_version_update(self):
        self.assertEqual(rt.version_update("4.2.19.Final", "4.2.20.Final"), "patch")
        self.assertEqual(rt.version_update("9.7.1", "9.8.0"), "minor")
        self.assertEqual(rt.version_update("v5", "v6"), "major")
        self.assertEqual(rt.version_update("5.0.0-M1", "5.0.0-M2"), "patch")
        self.assertEqual(rt.version_update("1.2", "1.2.1"), "patch")
        self.assertEqual(rt.version_update("3e5f45b", "9000827"), "digest")
        self.assertIsNone(rt.version_update("latest", "stable"))

    RENOVATE_CHANGE = """This PR contains the following updates:

| Package | Change | [Age](https://x) | [Confidence](https://x) |
|---|---|---|---|
| [io.netty:netty-handler](https://netty.io) | `4.2.19.Final` → `4.2.20.Final` | ![age](https://x) | ![c](https://x) |
| [io.netty:netty-codec](https://netty.io) | `4.2.19.Final` -> `4.3.0.Final` | ![age](https://x) | ![c](https://x) |

---

| Not | Change |
|---|---|
| ignored | `1` → `9` |
"""
    RENOVATE_UPDATE = """This PR contains the following updates:

| Package | Type | Update | Change |
|---|---|---|---|
| [actions/setup-java](https://x) | action | major | `v5` → `v6` |
"""

    def test_renovate_tier(self):
        self.assertEqual(rt.renovate_updates(self.RENOVATE_CHANGE), ["patch", "minor"])
        self.assertEqual(rt.renovate_tier(self.RENOVATE_CHANGE, EMPTY), ("T1", "Renovate 2 updates: minor, patch"))
        self.assertEqual(rt.renovate_tier(self.RENOVATE_UPDATE, EMPTY), ("T2", "Renovate update: major"))
        digest = self.RENOVATE_UPDATE.replace("major", "digest").replace("`v5` → `v6`", "`3e5f45b` → `9000827`")
        self.assertEqual(rt.renovate_tier(digest, EMPTY)[0], "T0")
        self.assertEqual(rt.renovate_tier(self.RENOVATE_UPDATE.replace("major", "replacement"), EMPTY)[0], "T2")
        self.assertIsNone(rt.renovate_tier("Nothing to see", EMPTY))

    def test_bots_skip_jev(self):
        def fail(*args, **kwargs):
            raise AssertionError("Jev must not be asked")
        original, rt.ask_jev = rt.ask_jev, fail
        try:
            files = [{"filename": "gradle/libs.versions.toml"}]
            renovate = rt.classify({"user": {"login": "renovate[bot]", "type": "Bot"}, "body": self.RENOVATE_UPDATE.replace("major", "patch")},
                                   set(), files, EMPTY)
            self.assertEqual((renovate["tier"], renovate["bot"]), ("T0", "renovate[bot]"))
            major = rt.classify({"user": {"login": "renovate[bot]"}, "body": self.RENOVATE_UPDATE}, set(),
                                [{"filename": ".github/workflows/ci.yml"}], EMPTY)
            self.assertEqual(major["tier"], "T2")
            sync = rt.classify({"user": {"login": "micronaut-build"}, "body": "Update common files"}, set(),
                               [{"filename": ".github/workflows/ci.yml"}, {"filename": "gradlew"}], EMPTY)
            self.assertEqual(sync["tier"], "T2")
            docs = rt.classify({"user": {"login": "micronaut-build"}, "body": "Update common files"}, set(),
                               [{"filename": "MAINTAINING.md"}, {"filename": ".github/PULL_REQUEST_TEMPLATE.md"}], EMPTY)
            self.assertEqual(docs["tier"], "T0")
            unreadable = rt.classify({"user": {"login": "renovate[bot]"}, "body": "no table"}, set(), files, EMPTY)
            self.assertEqual(unreadable["tier"], "T1")
            kept = rt.classify({"user": {"login": "someone"}, "body": ""}, set(), files, EMPTY, previous="T1")
            self.assertEqual(kept["tier"], "T1")
            self.assertIn("nothing Jev reads changed", kept["reasons"][0])
        finally:
            rt.ask_jev = original

    GRADLE_PATCH = """| Package | Update | Change |
|---|---|---|
| [gradle](https://gradle.org) | patch | `9.9.3` → `9.9.4` |
"""
    WRAPPER_PROPERTIES = {
        "filename": "gradle/wrapper/gradle-wrapper.properties", "status": "modified",
        "patch": "@@ -1,6 +1,6 @@\n distributionBase=GRADLE_USER_HOME\n distributionPath=wrapper/dists\n"
                 "-distributionUrl=https\\://services.gradle.org/distributions/gradle-9.9.3-bin.zip\n"
                 "+distributionUrl=https\\://services.gradle.org/distributions/gradle-9.9.4-bin.zip\n networkTimeout=10000"}

    def renovate(self, files, body=None):
        return rt.classify({"user": {"login": "renovate[bot]", "type": "Bot"}, "body": body or self.GRADLE_PATCH},
                           set(), files, EMPTY)

    def properties(self, patch):
        return dict(self.WRAPPER_PROPERTIES, patch=patch)

    def test_renovate_gradle_wrapper_update_takes_its_update_type(self):
        # micronaut-aws#2642: Renovate's Gradle 9.9.3 -> 9.9.4 patch was T2 for the wrapper path alone.
        patch = self.renovate([self.WRAPPER_PROPERTIES])
        self.assertEqual(patch["tier"], "T0")
        self.assertIn("Gradle wrapper patch update from services.gradle.org (9.9.3 to 9.9.4)", patch["reasons"][0])
        old_sum, new_sum = "distributionSha256Sum=" + "a" * 64, "distributionSha256Sum=" + "b" * 64
        checksum = self.properties(self.WRAPPER_PROPERTIES["patch"] + f"\n-{old_sum}\n+{new_sum}")
        self.assertEqual(self.renovate([checksum])["tier"], "T0")
        self.assertEqual(self.renovate([self.properties(self.WRAPPER_PROPERTIES["patch"] + f"\n+{new_sum}")])["tier"], "T0")
        minor = self.renovate([self.WRAPPER_PROPERTIES], self.GRADLE_PATCH.replace("patch", "minor"))
        self.assertEqual(minor["tier"], "T1")

    def test_wrapper_versions_decide_over_the_description(self):
        # The description names a patch, but the wrapper moves Gradle to the next major.
        major = self.properties(self.WRAPPER_PROPERTIES["patch"].replace("gradle-9.9.4-bin", "gradle-10.0.0-bin"))
        result = self.renovate([major])
        self.assertEqual(result["tier"], "T2")
        self.assertIn("major update", result["reasons"][0])

    def test_other_wrapper_changes_stay_t2(self):
        patch = self.WRAPPER_PROPERTIES["patch"]
        for changed in (patch.replace("+distributionUrl=https\\://services.gradle.org", "+distributionUrl=https\\://example.com"),
                        patch + "\n+distributionPath=/tmp",
                        patch + "\n-validateDistributionUrl=true",
                        patch + "\n-distributionSha256Sum=" + "a" * 64,
                        patch.replace("+distributionUrl", " distributionUrl"),
                        # A rollback that the description calls a patch.
                        patch.replace("9.9.3-bin", "9.9.X-bin").replace("9.9.4-bin", "9.9.3-bin").replace("9.9.X-bin", "9.9.4-bin"),
                        patch.replace("9.9.4-bin", "9.9.3-bin"),
                        # Release candidates are not stable releases, in either direction.
                        patch.replace("9.9.3-bin", "9.9.4-bin").replace("+distributionUrl=https\\://services.gradle.org/distributions/gradle-9.9.4-bin",
                                                                       "+distributionUrl=https\\://services.gradle.org/distributions/gradle-9.9.4-rc-1-bin"),
                        patch.replace("9.9.4-bin", "9.10.0-rc-1-bin"),
                        # Content lines that look like diff headers are still content.
                        patch + "\n+++evil=true",
                        patch + "\n---distributionBase=GRADLE_USER_HOME"):
            self.assertEqual(self.renovate([self.properties(changed)])["tier"], "T2", changed)
        for files in ([self.WRAPPER_PROPERTIES, {"filename": ".github/workflows/ci.yml"}],
                      [self.WRAPPER_PROPERTIES, {"filename": "gradle/wrapper/gradle-wrapper.jar", "status": "modified"}],
                      [self.WRAPPER_PROPERTIES, {"filename": "gradlew", "status": "modified", "patch": "+# line"}],
                      [{"filename": "gradle/wrapper/gradle-wrapper.jar", "status": "modified"}],
                      [dict(self.WRAPPER_PROPERTIES, status="added")],
                      [dict(self.WRAPPER_PROPERTIES, patch=None)]):
            self.assertEqual(self.renovate(files)["tier"], "T2", files)
        self.assertEqual(self.renovate([self.WRAPPER_PROPERTIES], "no table")["tier"], "T2")
        person = rt.classify({"user": {"login": "someone"}, "body": self.GRADLE_PATCH}, set(), [self.WRAPPER_PROPERTIES],
                             EMPTY, use_jev=False)
        self.assertEqual(person["tier"], "T2")
        sync = rt.classify({"user": {"login": "micronaut-build"}, "body": self.GRADLE_PATCH}, set(),
                           [self.WRAPPER_PROPERTIES], EMPTY)
        self.assertEqual(sync["tier"], "T2")

    def test_cached_answer_is_reused_while_the_fingerprint_matches(self):
        calls, sleeps = [], []
        original_ask, original_sleep = rt.ask_jev, rt.time.sleep
        rt.ask_jev = lambda *args, **kwargs: calls.append(1) or jev("T1", t1=1.0)
        rt.time.sleep = sleeps.append
        try:
            pr = {"user": {"login": "someone"}, "title": "Fix", "body": "Body <!-- hidden -->"}
            files = [{"filename": "a/src/main/java/A.java", "patch": "+x"}]
            first = rt.classify(pr, set(), files, EMPTY, wait=180)
            self.assertEqual((first["tier"], len(calls), sleeps), ("T1", 1, [180]))
            cache = first["cache"]
            pushed = [{"filename": "a/src/main/java/A.java", "patch": "+y"}]
            again = rt.classify(dict(pr, body="Body"), set(), pushed, EMPTY, cache=cache, wait=180)
            self.assertEqual((again["tier"], len(calls), sleeps), ("T1", 1, [180]))
            self.assertIn("not asked again", again["reasons"][0])
            self.assertNotIn("cache", again)
            rt.classify(pr, set(), pushed + [{"filename": "b/B.java"}], EMPTY, cache=cache)
            rt.classify(dict(pr, title="Other"), set(), pushed, EMPTY, cache=cache)
            self.assertEqual(len(calls), 3)
        finally:
            rt.ask_jev, rt.time.sleep = original_ask, original_sleep

    def test_last_state_only_trusts_this_workflow(self):
        import io as _io, zipfile as _zip
        def archive(answer):
            buffer = _io.BytesIO()
            with _zip.ZipFile(buffer, "w") as zipped:
                zipped.writestr("state.json", json.dumps({"fingerprint": "f", "answer": answer}))
            return buffer.getvalue()

        class Fake(rt.GitHub):
            def __init__(self, artifacts, runs):
                super().__init__(None, "o/r")
                self.artifacts, self.runs = artifacts, runs

            def request(self, method, path, data=None):
                if path.startswith("actions/artifacts?name=risk-tier-state-7"):
                    return {"artifacts": self.artifacts}, ""
                return self.runs[int(path.rsplit("/", 1)[1])], ""

            def download(self, url):
                return archive(url)

        artifacts = [
            {"created_at": "2026-11-26T12:00:00Z", "workflow_run": {"id": 1}, "archive_download_url": "good"},
            {"created_at": "2026-11-26T13:00:00Z", "workflow_run": {"id": 2}, "archive_download_url": "forged"},
            {"created_at": "2026-11-26T14:00:00Z", "workflow_run": {"id": 3}, "archive_download_url": "old", "expired": True},
        ]
        runs = {1: {"event": "pull_request_target", "path": ".github/workflows/risk-tier.yml"},
                2: {"event": "pull_request", "path": ".github/workflows/risk-tier.yml"},
                3: {"event": "pull_request_target", "path": ".github/workflows/risk-tier.yml"}}
        self.assertEqual(Fake(artifacts, runs).last_state(7)["answer"], "good")
        self.assertIsNone(Fake(artifacts[1:2], runs).last_state(7))
        self.assertIsNone(Fake([], runs).last_state(7))

    def test_debounce_is_validated(self):
        with self.assertRaisesRegex(ValueError, "debounce_seconds"):
            rt.validate_rules(rt.merge_rules(EMPTY, {"jev": {"debounce_seconds": -1}}))
        self.assertEqual(EMPTY["jev"]["debounce_seconds"], 180)

    def test_input_unchanged(self):
        self.assertTrue(rt.input_unchanged({"action": "labeled", "label": {"name": "risk-tier: T1"}}, EMPTY))
        self.assertFalse(rt.input_unchanged({"action": "unlabeled", "label": {"name": "type: breaking"}}, EMPTY))
        self.assertFalse(rt.input_unchanged({"action": "ready_for_review"}, EMPTY))
        self.assertTrue(rt.input_unchanged({"action": "edited", "changes": {"base": {}}}, EMPTY))
        self.assertFalse(rt.input_unchanged({"action": "edited", "changes": {"body": {}}}, EMPTY))
        self.assertFalse(rt.input_unchanged({"action": "synchronize"}, EMPTY))
        self.assertFalse(rt.input_unchanged({"action": "opened"}, EMPTY))

    def test_workflow_tier(self):
        events = [{"event": "labeled", "label": {"name": "risk-tier: T1"}, "actor": {"login": rt.WORKFLOW_ACTOR}},
                  {"event": "labeled", "label": {"name": "risk-tier: T2"}, "actor": {"login": "sdelamo"}}]
        self.assertEqual(rt.workflow_tier(events, {"risk-tier: T1"}), "T1")
        self.assertIsNone(rt.workflow_tier(events, {"risk-tier: T2"}))
        self.assertIsNone(rt.workflow_tier([], set()))

    def test_questions_use_the_descriptions(self):
        rules = rt.merge_rules(EMPTY, {"tiers": {"T0": {"description": "Docs only."}}})
        questions = rt.jev_questions(rules)
        self.assertEqual(questions["tier"]["criteria"]["T0"], "Docs only.")
        self.assertIn(EMPTY["public_api"]["description"], questions["public_api"]["instructions"])
        self.assertEqual(questions["breaking"]["type"], "noul")


class FileTierTest(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(rt.file_tier("src/main/docs/guide/index.adoc", EMPTY), "T0")
        self.assertEqual(rt.file_tier(".github/workflows/gradle.yml", EMPTY), "T2")
        self.assertEqual(rt.file_tier(".github/release.yml", EMPTY), "T0")
        self.assertEqual(rt.file_tier("test-suite-kotlin/src/main/kotlin/A.kt", EMPTY), "T0")
        self.assertEqual(rt.file_tier("gradlew", EMPTY), "T2")
        self.assertEqual(rt.file_tier("module/src/main/java/A.java", EMPTY), "T1")
        self.assertEqual(rt.file_tier("module/build.gradle", EMPTY), "T1")

    def test_version_catalog_is_t1(self):
        self.assertEqual(rt.file_tier("gradle/libs.versions.toml", EMPTY), "T1")
        self.assertEqual(rt.file_tier("gradle/wrapper/gradle-wrapper.properties", EMPTY), "T2")
        self.assertEqual(rt.file_tier("buildSrc/src/main/groovy/x.gradle", EMPTY), "T2")
        self.assertEqual(rt.file_tier("settings.gradle", EMPTY), "T2")

    def test_repository_t2_wins(self):
        self.assertEqual(rt.file_tier("inject/src/main/java/A.java", CORE), "T2")
        self.assertEqual(rt.file_tier("inject/src/test/java/A.java", CORE), "T0")

    def test_repository_t0(self):
        self.assertEqual(rt.file_tier("benchmarks/A.java", rt.merge_rules(EMPTY, {"tiers": {"T0": {"paths": ["benchmarks/**"]}}})), "T0")


class DeclarationTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(rt.parse_declaration(body()), {
            "ai_use": "assisted", "ai_tool": "Claude Code", "risk_tier": "T1", "api_change": "no"})

    def test_table(self):
        text = """| Field | Value |
|---|---|
| AI use | agent-generated |
| **AI tool** | Claude Code |
| Risk tier | `T2` |
| API or behaviour change | yes |
"""
        self.assertEqual(rt.parse_declaration(text), {
            "ai_use": "agent-generated", "ai_tool": "Claude Code", "risk_tier": "T2", "api_change": "yes"})

    def test_unedited_table_row(self):
        self.assertIsNone(rt.parse_declaration("| Risk tier | T0 / T1 / T2 |")["risk_tier"])

    def test_case_insensitive_and_decorated(self):
        text = "ai use: Agent-Generated\n**AI tool:** Codex\n- RISK TIER: `t2`\nApi or behaviour change: YES\n"
        self.assertEqual(rt.parse_declaration(text), {
            "ai_use": "agent-generated", "ai_tool": "Codex", "risk_tier": "T2", "api_change": "yes"})

    def test_unedited_template_is_not_declared(self):
        self.assertIsNotNone(TEMPLATE_BODY, "the pull request template should exist")
        self.assertEqual(rt.parse_declaration(TEMPLATE_BODY), {
            "ai_use": None, "ai_tool": None, "risk_tier": None, "api_change": None})

    def test_comments_ignored(self):
        self.assertEqual(rt.parse_declaration("<!--\nRisk tier: T0\n-->\nRisk tier: T2\n")["risk_tier"], "T2")

    def test_missing_body(self):
        self.assertEqual(rt.parse_declaration(None)["risk_tier"], None)

    def test_na_tool(self):
        self.assertIsNone(rt.parse_declaration(body(ai="none", tool="n/a"))["ai_tool"])


class ComputeTest(unittest.TestCase):
    def test_highest_tier_wins(self):
        result = rt.compute(["README.md", "inject/src/main/java/A.java", "x/src/main/B.java"], set(), body(tier="T2"), CORE)
        self.assertEqual(result["tier"], "T2")
        self.assertFalse(result["declared_too_low"])

    def test_no_files_is_t0(self):
        self.assertEqual(rt.compute([], set(), "", EMPTY)["tier"], "T0")

    def test_breaking_label(self):
        result = rt.compute(["README.md"], {"type: breaking"}, body(tier="T0"), EMPTY)
        self.assertEqual(result["tier"], "T2")
        self.assertTrue(result["declared_too_low"])

    def test_declared_api_change(self):
        self.assertEqual(rt.compute(["a/src/main/A.java"], set(), body(api="yes", tier="T2"), EMPTY)["tier"], "T2")

    def test_declared_too_low(self):
        self.assertTrue(rt.compute(["a/src/main/A.java"], set(), body(tier="T0"), EMPTY)["declared_too_low"])

    def test_declared_higher_is_fine(self):
        self.assertFalse(rt.compute(["README.md"], set(), body(tier="T2"), EMPTY)["declared_too_low"])

    def test_undeclared_is_not_too_low(self):
        self.assertFalse(rt.compute(["a/src/main/A.java"], set(), "", EMPTY)["declared_too_low"])


AI = ["cliponaut[bot]"]


def tier_review(state, commit="head", body="", login="cliponaut[bot]"):
    return {"user": {"login": login}, "state": state, "commit_id": commit, "body": body}


def tier_marker(tier, reason=None):
    return f"Looks good.\n\n<!-- ai-risk-tier: {tier}" + (f"; reason: {reason}" if reason else "") + " -->"


class AiTierTest(unittest.TestCase):
    def test_assessment_from_approval_of_head(self):
        reviews = [tier_review("APPROVED", body=tier_marker("T0", "renames the Develocity server URL"))]
        self.assertEqual(rt.ai_tier_assessment(reviews, AI, "head"),
                         {"tier": "T0", "reason": "renames the Develocity server URL", "commit": "head"})

    def test_no_assessment_without_marker_or_approval(self):
        self.assertIsNone(rt.ai_tier_assessment([tier_review("APPROVED", body="ok")], AI, "head"))
        self.assertIsNone(rt.ai_tier_assessment([tier_review("CHANGES_REQUESTED", body=tier_marker("T0"))], AI, "head"))

    def test_later_change_request_takes_it_back(self):
        reviews = [tier_review("APPROVED", body=tier_marker("T0")), tier_review("CHANGES_REQUESTED")]
        self.assertIsNone(rt.ai_tier_assessment(reviews, AI, "head"))

    def test_push_takes_it_back_unless_same_changes(self):
        reviews = [tier_review("APPROVED", commit="old", body=tier_marker("T0"))]
        self.assertIsNone(rt.ai_tier_assessment(reviews, AI, "head"))
        self.assertEqual(rt.ai_tier_assessment(reviews, AI, "head", lambda commit: commit == "old")["tier"], "T0")

    def test_marker_of_anyone_else_is_ignored(self):
        reviews = [tier_review("APPROVED", body=tier_marker("T0"), login="mallory")]
        self.assertIsNone(rt.ai_tier_assessment(reviews, AI, "head"))

    def lowered(self, paths, assessed="T0", labels=(), declared=None, rules=EMPTY, may_write=True, jev_answer=None):
        result = rt.compute(paths, set(labels), declared or "", rules, jev_answer or jev("T2", t2=0.9))
        return rt.apply_ai_tier(result, {"tier": assessed, "reason": "trivial", "commit": "abcdef123"}, paths,
                                set(labels), rules, may_write)

    def test_lowers_build_logic_to_t0(self):
        result = self.lowered(["settings.gradle.kts", "plugins/src/main/java/Develocity.java"])
        self.assertEqual((result["tier"], result["provisional"]), ("T0", "T2"))
        self.assertIn("lowered from T2 to T0 by the AI review of abcdef1: trivial", result["reasons"])

    def test_never_below_t2_for_ci_and_classifier(self):
        for path in (".github/workflows/gradle.yml", ".github/risk-tiers.toml", "gradle/wrapper/gradle-wrapper.jar",
                     "gradlew"):
            result = self.lowered([path, "README.md"])
            self.assertEqual(result["tier"], "T2", path)
            self.assertNotIn("provisional", result)

    def test_never_below_t2_for_breaking_or_declared_change(self):
        self.assertEqual(self.lowered(["a/src/main/A.java"], labels={"type: breaking"})["tier"], "T2")
        self.assertEqual(self.lowered(["a/src/main/A.java"], declared=body(api="yes", tier="T2"))["tier"], "T2")

    def test_repository_areas_and_owners_floor_at_t1(self):
        self.assertEqual(self.lowered(["inject/src/main/java/A.java"], rules=CORE)["tier"], "T1")
        owners = rt.merge_rules(EMPTY, {"review": {"owners": [{"paths": ["security/**"], "owners": ["@a"]}]}})
        result = self.lowered(["security/src/main/A.java"], rules=owners)
        self.assertEqual(result["tier"], "T1")
        self.assertIn("no lower than T1", result["reasons"][-1])

    def test_authors_without_write_access_floor_at_t1(self):
        self.assertEqual(self.lowered(["a/src/main/A.java"], may_write=False)["tier"], "T1")

    def test_raises(self):
        result = self.lowered(["a/src/main/A.java"], assessed="T2", jev_answer=jev("T0", t0=0.9))
        self.assertEqual((result["tier"], result["provisional"]), ("T2", "T1"))
        self.assertTrue(result["reasons"][-1].startswith("raised from T1 to T2"))

    def test_maintainer_relabel_still_wins(self):
        result = self.lowered(["a/src/main/A.java"])
        rt.apply_override(result, "T1", ["a/src/main/A.java"])
        self.assertEqual(result["tier"], "T1")

    def test_review_events_change_nothing_jev_reads(self):
        self.assertTrue(rt.input_unchanged({"action": "submitted", "review": {}}, EMPTY))
        self.assertTrue(rt.input_unchanged({"action": "edited", "review": {}, "changes": {"body": {}}}, EMPTY))


def jev(choice, t0=0.0, t1=0.0, t2=0.0, confidence=0.9):
    return {"choice": choice, "probabilities": {"T0": t0, "T1": t1, "T2": t2}, "confidence": confidence,
            "model": "jev-test"}


class JevTest(unittest.TestCase):
    def test_choice_sets_tier(self):
        result = rt.compute(["README.md"], set(), body(tier="T0"), EMPTY, jev("T0", t0=0.9, t1=0.1))
        self.assertEqual(result["tier"], "T0")

    def test_path_rules_are_a_floor(self):
        result = rt.compute(["a/src/main/A.java"], set(), body(tier="T1"), EMPTY, jev("T0", t0=0.95, t1=0.05))
        self.assertEqual(result["tier"], "T1")
        self.assertIn("raised to T1 by the path rules", result["reasons"][-1])
        self.assertEqual(rt.compute(["a/src/main/A.java"], set(), "", EMPTY, jev("T2", t2=1.0))["tier"], "T2")
        self.assertEqual(result["rules_tier"], "T1")
        self.assertFalse(result["declared_too_low"])

    def test_unsure_answer_rounds_up(self):
        self.assertEqual(rt.jev_tier(jev("T0", t0=0.6, t1=0.3, t2=0.1), 0.25), "T1")
        self.assertEqual(rt.jev_tier(jev("T1", t0=0.2, t1=0.5, t2=0.3), 0.25), "T2")

    def test_choice_without_probabilities(self):
        self.assertEqual(rt.jev_tier({"choice": "T1", "confidence": 0.8}, 0.25), "T1")

    def test_unknown_choice_fails(self):
        with self.assertRaises(ValueError):
            rt.jev_tier({"choice": "medium"}, 0.25)

    def test_repository_t2_area_cannot_be_lowered(self):
        result = rt.compute(["inject/src/main/java/A.java"], set(), "", CORE, jev("T0", t0=1.0))
        self.assertEqual(result["tier"], "T2")

    def test_breaking_label_cannot_be_lowered(self):
        self.assertEqual(rt.compute(["README.md"], {"type: breaking"}, "", EMPTY, jev("T0", t0=1.0))["tier"], "T2")

    def test_declared_api_change_cannot_be_lowered(self):
        self.assertEqual(rt.compute(["README.md"], set(), body(api="yes"), EMPTY, jev("T0", t0=1.0))["tier"], "T2")

    def test_state(self):
        files = [{"filename": "inject/src/main/java/A.java", "status": "modified", "additions": 3, "deletions": 1},
                 {"filename": "README.md", "status": "added", "additions": 10, "deletions": 0}]
        state = rt.jev_state("Fix A", "Body<!-- hidden -->", {"type: bug"}, files, CORE)
        self.assertEqual(state["description"], "Body")
        self.assertEqual([f["path_rule_tier"] for f in state["changed_files"]], ["T2", "T0"])
        self.assertEqual(state["t2_areas"], rt.tier_paths(CORE, "T2"))
        self.assertNotIn("changed_files_note", state)

    def test_state_is_bounded(self):
        files = [{"filename": f"f{i}.java"} for i in range(rt.JEV_MAX_FILES + 5)]
        state = rt.jev_state("t", "x" * (rt.JEV_MAX_BODY + 10), set(), files, EMPTY)
        self.assertEqual(len(state["changed_files"]), rt.JEV_MAX_FILES)
        self.assertEqual(state["total_changed_files"], rt.JEV_MAX_FILES + 5)
        self.assertTrue(state["description"].endswith("[truncated]"))

    def test_ask_jev_request(self):
        sent = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({"model": "jev-1.14.0", "answers": {"tier": {
                    "type": "choice", "choice": "T1", "probabilities": {"T0": 0.1, "T1": 0.8, "T2": 0.1},
                    "confidence": 0.8}, "public_api": {"type": "noul", "noul": 0.1},
                    "breaking": {"type": "noul", "noul": 0.05}}}).encode()

        def opener(request, timeout):
            sent["url"] = request.full_url
            sent["auth"] = request.get_header("Authorization")
            sent["body"] = json.loads(request.data)
            return Response()

        answer = rt.ask_jev({"title": "t"}, "key", EMPTY, opener=opener)
        self.assertEqual((answer["choice"], answer["model"]), ("T1", "jev-1.14.0"))
        self.assertEqual(sent["url"], rt.JEV_URL)
        self.assertEqual(sent["auth"], "Bearer key")
        self.assertEqual(sent["body"]["questions"]["tier"]["type"], "choice")
        self.assertEqual(sorted(sent["body"]["questions"]["tier"]["criteria"]), list(rt.TIERS))
        self.assertEqual(sent["body"]["questions"]["public_api"]["type"], "noul")
        self.assertEqual((answer["public_api"], answer["breaking"]), (0.1, 0.05))

    def test_public_api_answer_raises_to_t2(self):
        answer = dict(jev("T1", t1=0.9, t0=0.1), public_api=0.8, breaking=0.1)
        result = rt.compute(["a/src/main/A.java"], set(), "", EMPTY, answer)
        self.assertEqual(result["tier"], "T2")
        self.assertIn("changes public API", result["reasons"][-1])

    def test_breaking_answer_raises_to_t2(self):
        answer = dict(jev("T0", t0=1.0), public_api=0.1, breaking=0.6)
        self.assertEqual(rt.compute(["a/src/main/A.java"], set(), "", EMPTY, answer)["tier"], "T2")

    def test_unlikely_api_change_keeps_tier(self):
        answer = dict(jev("T1", t1=0.9, t0=0.1), public_api=0.3, breaking=0.2)
        self.assertEqual(rt.compute(["a/src/main/A.java"], set(), "", EMPTY, answer)["tier"], "T1")

    def test_diff_keeps_main_sources_and_changed_lines(self):
        files = [
            {"filename": "a/src/main/java/A.java", "status": "modified", "additions": 1, "deletions": 1,
             "patch": "@@ -1,3 +1,3 @@\n context\n-public void a()\n+public void b()"},
            {"filename": "a/src/test/java/ATest.java", "status": "modified", "additions": 1, "deletions": 0,
             "patch": "@@ -1 +1,2 @@\n+test"},
            {"filename": "inject/src/main/java/B.java", "status": "added", "additions": 50, "deletions": 0,
             "patch": "@@ -0,0 +1 @@\n+class B {}"},
        ]
        diff, omitted = rt.main_source_diff(files, CORE)
        self.assertEqual(omitted, 0)
        self.assertNotIn("ATest", diff)
        self.assertNotIn("context", diff)
        self.assertLess(diff.index("inject/src/main/java/B.java"), diff.index("a/src/main/java/A.java"))
        self.assertIn("+public void b()", diff)

    def test_diff_is_bounded(self):
        big = "\n".join("+" + "x" * 99 for _ in range(rt.JEV_MAX_DIFF // 100 + 10))
        files = [{"filename": "a/src/main/A.java", "patch": big}, {"filename": "a/src/main/B.java", "patch": "+b"}]
        diff, omitted = rt.main_source_diff(files, EMPTY)
        self.assertEqual(omitted, 1)
        self.assertIn("B.java", diff)
        state = rt.jev_state("t", "", set(), files, EMPTY)
        self.assertIn("main_source_diff_note", state)

    def test_retries_rate_limit(self):
        import io
        import urllib.error
        calls = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return (b'{"answers": {"tier": {"choice": "T0"}, "public_api": {"noul": 0.0},'
                        b' "breaking": {"noul": 0.0}}}')

        def opener(request, timeout):
            calls.append(1)
            if len(calls) == 1:
                raise urllib.error.HTTPError(rt.JEV_URL, 429, "slow down", {"retry-after": "0"}, io.BytesIO(b""))
            return Response()

        self.assertEqual(rt.ask_jev({}, "key", EMPTY, opener=opener)["choice"], "T0")
        self.assertEqual(len(calls), 2)

    def test_error_fails(self):
        import io
        import urllib.error

        def opener(request, timeout):
            raise urllib.error.HTTPError(rt.JEV_URL, 401, "bad key", {}, io.BytesIO(b"invalid key"))

        with self.assertRaisesRegex(RuntimeError, "401"):
            rt.ask_jev({}, "key", EMPTY, opener=opener)

    def test_missing_key_fails(self):
        with self.assertRaises(RuntimeError):
            rt.ask_jev({}, None, EMPTY)

    def test_summary_names_the_model(self):
        result = rt.compute(["a/src/main/A.java"], set(), "", EMPTY, jev("T1", t1=0.9, t0=0.1))
        text = rt.summary(result, [])
        self.assertIn("jev-test", text)
        self.assertIn("path rules alone give T1", text)


def labeled(name, login):
    return {"event": "labeled", "label": {"name": name}, "actor": {"login": login}}


class RelabelledTest(unittest.TestCase):
    def test_reviewer_label_wins(self):
        events = [labeled("risk-tier: T1", "github-actions[bot]"), labeled("risk-tier: T2", "micronaut-reviewer[bot]")]
        self.assertEqual(rt.relabelled(events, {"risk-tier: T1", "risk-tier: T2"}, rt.TIER_LABELS), "T2")

    def test_lowering_is_allowed(self):
        events = [labeled("risk-tier: T2", "github-actions[bot]"), labeled("risk-tier: T1", "alvarosanchez")]
        self.assertEqual(rt.relabelled(events, {"risk-tier: T1"}, rt.TIER_LABELS), "T1")

    def test_own_label_is_not_a_relabel(self):
        self.assertIsNone(rt.relabelled([labeled("risk-tier: T2", "github-actions[bot]")], {"risk-tier: T2"},
                                        rt.TIER_LABELS))

    def test_last_labeled_event_counts(self):
        events = [labeled("risk-tier: T2", "alvarosanchez"), labeled("risk-tier: T2", "github-actions[bot]")]
        self.assertIsNone(rt.relabelled(events, {"risk-tier: T2"}, rt.TIER_LABELS))

    def test_removed_label_is_ignored(self):
        self.assertIsNone(rt.relabelled([labeled("risk-tier: T2", "alvarosanchez")], set(), rt.TIER_LABELS))

    def test_most_recent_relabel_wins(self):
        events = [labeled("risk-tier: T2", "alvarosanchez"), labeled("risk-tier: T0", "sdelamo")]
        self.assertEqual(rt.relabelled(events, {"risk-tier: T0", "risk-tier: T2"}, rt.TIER_LABELS), "T0")

    def test_ai_use_relabel(self):
        events = [labeled("ai-use: agent-generated", "graemerocher")]
        self.assertEqual(rt.relabelled(events, {"ai-use: agent-generated"}, rt.AI_LABELS), "agent-generated")

    def test_label_names(self):
        self.assertEqual(rt.TIER_LABELS["T0"], "risk-tier: T0")
        self.assertEqual(rt.AI_LABELS["agent-generated"], "ai-use: agent-generated")


def typed(choice, probability, **tier):
    """A Jev answer with a type answer: the tier of jev() plus ``type``."""
    answer = jev(**tier) if tier else jev("T1", t1=0.9)
    answer["type"] = {"choice": choice, "probabilities": {choice: probability}}
    return answer


class TypeTest(unittest.TestCase):
    def test_global_type_rules(self):
        criteria = EMPTY["types"]["criteria"]
        self.assertEqual(sorted(criteria), ["bug", "dependency-upgrade", "docs", "enhancement", "improvement", "task"])
        self.assertNotIn("breaking", criteria)
        self.assertEqual(EMPTY["bots"]["renovate"]["type"], "dependency-upgrade")
        labels = {label["name"] for label in json.load(open(os.path.join(os.path.dirname(_GLOBAL), "labels.json")))}
        for name in list(criteria) + [EMPTY["bots"]["renovate"]["type"]]:
            self.assertIn(rt.TYPE_PREFIX + name, labels)

    def test_breaking_cannot_be_a_choice(self):
        with self.assertRaisesRegex(ValueError, "breaking"):
            rt.validate_rules(rt.merge_rules(EMPTY, {"types": {"criteria": {"breaking": "Breaks users."}}}))
        with self.assertRaisesRegex(ValueError, "renovate"):
            rt.validate_rules(rt.merge_rules(EMPTY, {"bots": {"renovate": {"type": "breaking"}}}))
        with self.assertRaisesRegex(ValueError, "min_probability"):
            rt.validate_rules(rt.merge_rules(EMPTY, {"types": {"min_probability": 0}}))

    def test_type_question_only_when_asked(self):
        self.assertNotIn("type", rt.jev_questions(EMPTY))
        question = rt.jev_questions(EMPTY, ask_type=True)["type"]
        self.assertEqual(question["type"], "choice")
        self.assertEqual(question["criteria"], EMPTY["types"]["criteria"])
        self.assertTrue(question["instructions"].endswith(rt.UNTRUSTED))
        self.assertNotIn("type", rt.jev_questions(dict(EMPTY, types={}), ask_type=True))

    def test_ask_jev_reads_the_type_answer(self):
        sent = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({"answers": {
                    "tier": {"type": "choice", "choice": "T1", "probabilities": {"T1": 0.9}, "confidence": 0.9},
                    "public_api": {"noul": 0.1}, "breaking": {"noul": 0.0},
                    "type": {"type": "choice", "choice": "bug", "probabilities": {"bug": 0.8, "docs": 0.2}}}}).encode()

        def opener(request, timeout):
            sent["body"] = json.loads(request.data)
            return Response()

        answer = rt.ask_jev({"title": "t"}, "key", EMPTY, opener=opener, ask_type=True)
        self.assertIn("type", sent["body"]["questions"])
        self.assertEqual(answer["type"], {"choice": "bug", "probabilities": {"bug": 0.8, "docs": 0.2}})

    def test_unsure_or_unknown_type_sets_no_label(self):
        self.assertEqual(rt.jev_type({"choice": "bug", "probabilities": {"bug": 0.8}}, EMPTY)[0], "type: bug")
        self.assertIsNone(rt.jev_type({"choice": "bug", "probabilities": {"bug": 0.5}}, EMPTY)[0])
        self.assertIsNone(rt.jev_type({"choice": "breaking", "probabilities": {"breaking": 1.0}}, EMPTY)[0])
        self.assertIsNone(rt.jev_type({"choice": None}, EMPTY)[0])

    def test_type_rides_on_the_tier_request(self):
        calls = []
        original = rt.ask_jev
        rt.ask_jev = lambda *args, **kwargs: calls.append(kwargs.get("ask_type")) or typed("docs", 0.9)
        try:
            pr = {"user": {"login": "someone"}, "title": "Docs", "body": ""}
            files = [{"filename": "src/main/docs/guide/a.adoc"}]
            first = rt.classify(pr, set(), files, EMPTY, ask_type=True)
            self.assertEqual((first["type"], first["type_kept"], calls), ("type: docs", False, [True]))
            again = rt.classify(pr, set(), files, EMPTY, cache=first["cache"], ask_type=True)
            self.assertEqual((again["type"], calls), ("type: docs", [True]))
            untyped = {"fingerprint": first["cache"]["fingerprint"], "answer": jev("T0", t0=1.0)}
            kept = rt.classify(pr, set(), files, EMPTY, cache=untyped, ask_type=True)
            self.assertEqual((kept["type"], kept["type_kept"], calls), (None, True, [True]))
            previous = rt.classify(pr, set(), files, EMPTY, previous="T0", ask_type=True)
            self.assertTrue(previous["type_kept"])
            labelled = rt.classify(pr, set(), files, EMPTY, ask_type=False)
            self.assertEqual((labelled["type"], labelled["type_kept"], calls), (None, True, [True, False]))
        finally:
            rt.ask_jev = original

    def test_bots_get_their_type_without_jev(self):
        def fail(*args, **kwargs):
            raise AssertionError("Jev must not be asked")
        original, rt.ask_jev = rt.ask_jev, fail
        try:
            files = [{"filename": "gradle/libs.versions.toml"}]
            renovate = rt.classify({"user": {"login": "renovate[bot]"}, "body": ""}, set(), files, EMPTY, ask_type=True)
            self.assertEqual((renovate["type"], renovate["type_kept"]), ("type: dependency-upgrade", False))
            sync = rt.classify({"user": {"login": "micronaut-build"}, "body": ""}, set(), files, EMPTY, ask_type=True)
            self.assertEqual((sync["type"], sync["type_kept"]), (None, True))
        finally:
            rt.ask_jev = original

    def test_only_the_workflows_own_type_labels_change(self):
        events = [labeled("type: docs", rt.WORKFLOW_ACTOR), labeled("type: bug", "sdelamo")]
        ours, theirs = rt.type_label_owners(events, {"type: docs", "type: bug", "risk-tier: T1"})
        self.assertEqual((ours, theirs), ({"type: docs"}, {"type: bug"}))
        # Someone's type: label wins, and the workflow takes its own away.
        self.assertEqual(rt.type_labels({"type": "type: task", "type_kept": False}, ours, theirs),
                         (set(), {"type: docs"}))
        # Jev's new answer replaces the workflow's label, and an unsure one removes it.
        self.assertEqual(rt.type_labels({"type": "type: task", "type_kept": False}, ours, set()),
                         ({"type: task"}, {"type: docs", "type: task"}))
        self.assertEqual(rt.type_labels({"type": None, "type_kept": False}, ours, set()), (set(), {"type: docs"}))
        self.assertEqual(rt.type_labels({"type": None, "type_kept": True}, ours, set()), (set(), set()))
        # A type: label nobody can be traced to counts as a person's.
        self.assertEqual(rt.type_label_owners([], {"type: bug"}), (set(), {"type: bug"}))

    def test_summary_names_the_type(self):
        result = rt.compute(["README.md"], set(), "", EMPTY, jev("T0", t0=1.0))
        rt.with_type(result, typed("docs", 0.9), EMPTY, True)
        self.assertIn("Type: `type: docs`, Jev answered docs (90%).", rt.summary(result, []))


class ApiLocationTest(unittest.TestCase):
    def test_paths_and_next_pages_stay_on_the_api_host(self):
        github = rt.GitHub(None, "micronaut-projects/micronaut-core")
        self.assertEqual(github.api_location("pulls/1/files"),
                         "https://api.github.com/repos/micronaut-projects/micronaut-core/pulls/1/files")
        next_page = "https://api.github.com/repositories/1/pulls/1/files?per_page=100&page=2"
        self.assertEqual(github.api_location(next_page), next_page)
        enterprise = rt.GitHub(None, "o/r", "https://ghe.example.com/api/v3")
        self.assertEqual(enterprise.api_location("labels/x"), "https://ghe.example.com/api/v3/repos/o/r/labels/x")

    def test_other_hosts_and_climbing_paths_are_refused(self):
        github = rt.GitHub("token", "micronaut-projects/micronaut-core")
        for path in ("https://example.com/repos/o/r/pulls", "http://api.github.com/repos/o/r/pulls",
                     "https://api.github.com.example.com/x", "../../../user", "labels/%2E%2E/%2E%2E/user"):
            with self.subTest(path=path):
                self.assertRaises(ValueError, github.api_location, path)
        enterprise = rt.GitHub(None, "o/r", "https://ghe.example.com/api/v3")
        self.assertRaises(ValueError, enterprise.api_location, "https://ghe.example.com/admin")


def http_error(code, headers=None):
    import email.message
    import urllib.error
    message = email.message.Message()
    for name, value in (headers or {}).items():
        message[name] = value
    return urllib.error.HTTPError("https://api.github.com/x", code, "Forbidden", message, None)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode()


class GitHubRateLimitTest(unittest.TestCase):
    def github(self, answers):
        calls, waits = [], []

        def opener(request):
            calls.append(request.full_url)
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return FakeResponse(answer)
        return rt.GitHub("token", "o/r", opener=opener, sleep=waits.append), calls, waits

    def test_retries_a_secondary_limit_after_retry_after(self):
        github, calls, waits = self.github([http_error(403, {"retry-after": "5"}), {"ok": True}])
        self.assertEqual(github.request("GET", "pulls/1"), ({"ok": True}, ""))
        self.assertEqual((len(calls), waits), (2, [5.0]))

    def test_retries_the_primary_limit_until_its_reset(self):
        reset = str(int(rt.time.time()) + 10)
        github, calls, waits = self.github([http_error(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset}),
                                            {"ok": True}])
        github.request("GET", "pulls/1")
        self.assertEqual(len(waits), 1)
        self.assertTrue(1 <= waits[0] <= 12)

    def test_a_429_without_headers_waits_a_minute(self):
        self.assertEqual(rt.rate_limit_wait(http_error(429), 0), 60.0)

    def test_a_far_reset_stops_the_run_at_once_with_the_reset_time(self):
        reset = int(rt.time.time()) + 1800
        github, calls, waits = self.github([http_error(403, {"x-ratelimit-remaining": "0",
                                                             "x-ratelimit-reset": str(reset)})])
        with self.assertRaises(rt.GitHubRateLimited) as raised:
            github.request("GET", "pulls/1")
        self.assertEqual(waits, [])
        self.assertIn("rate limit reached", str(raised.exception))
        self.assertIn(rt.time.strftime("%Y-%m-%dT%H:%M", rt.time.gmtime(reset + 1)), str(raised.exception))

    def test_retries_are_bounded(self):
        github, calls, waits = self.github([http_error(429, {"retry-after": "1"})] * (rt.GITHUB_RETRIES + 1))
        self.assertRaises(rt.GitHubRateLimited, github.request, "GET", "pulls/1")
        self.assertEqual(len(calls), rt.GITHUB_RETRIES + 1)
        self.assertEqual(len(waits), rt.GITHUB_RETRIES)

    def test_a_rate_limit_is_not_swallowed_as_a_missing_answer(self):
        github, _, _ = self.github([http_error(429, {"retry-after": "3600"})])
        self.assertRaises(rt.GitHubRateLimited, github.permission, "someone")

    def test_a_permission_403_is_not_retried(self):
        github, calls, waits = self.github([http_error(403)])
        with self.assertRaises(rt.urllib.error.HTTPError):
            github.request("GET", "pulls/1")
        self.assertEqual((len(calls), waits), (1, []))


class FakeGitHub:
    def __init__(self, existing):
        self.existing = existing
        self.added, self.removed = [], []

    def label_exists(self, name):
        return name in self.existing

    def add_label(self, number, name):
        self.added.append(name)

    def remove_label(self, number, name):
        self.removed.append(name)


class SyncLabelsTest(unittest.TestCase):
    MANAGED = {"risk-tier: T0", "risk-tier: T1", "risk-tier: T2"}

    def test_replaces_tier(self):
        github = FakeGitHub(self.MANAGED)
        warnings = rt.sync_labels(github, 1, {"risk-tier: T0", "type: bug"}, {"risk-tier: T2"}, self.MANAGED)
        self.assertEqual((github.added, github.removed, warnings), (["risk-tier: T2"], ["risk-tier: T0"], []))

    def test_missing_label_is_not_created(self):
        github = FakeGitHub(set())
        warnings = rt.sync_labels(github, 1, set(), {"risk-tier: T1"}, self.MANAGED)
        self.assertEqual(github.added, [])
        self.assertEqual(len(warnings), 1)

    def test_no_change(self):
        github = FakeGitHub(self.MANAGED)
        rt.sync_labels(github, 1, {"risk-tier: T1"}, {"risk-tier: T1"}, self.MANAGED)
        self.assertEqual((github.added, github.removed), ([], []))


class IssueTest(unittest.TestCase):
    def issue(self, association="NONE", labels=(), title="NPE when a record has no constructor", body="Steps..."):
        return {"number": 7, "title": title, "body": body, "author_association": association,
                "user": {"login": "reporter", "type": "User"}, "labels": [{"name": name} for name in labels]}

    def fake(self, type_answer=None):
        calls = []

        def request(model, state, questions, api_key):
            calls.append({"model": model, "state": state, "questions": questions})
            answers = {}
            if "type" in questions:
                answers["type"] = type_answer or {"choice": "bug", "probabilities": {"bug": 0.9}}
            return {"model": "jev-test", "answers": answers}
        return calls, request

    def test_global_issue_rules(self):
        criteria = EMPTY["issues"]["criteria"]
        self.assertNotIn("breaking", criteria)
        with open(os.path.join(os.path.dirname(_GLOBAL), "labels.json"), encoding="utf-8") as labels_file:
            labels = {label["name"] for label in json.load(labels_file)}
        for name in criteria:
            self.assertIn(rt.TYPE_PREFIX + name, labels)
        with self.assertRaisesRegex(ValueError, "issues.criteria"):
            rt.validate_rules(rt.merge_rules(EMPTY, {"issues": {"criteria": {"breaking": "Breaks users."}}}))
        with self.assertRaisesRegex(ValueError, "min_probability"):
            rt.validate_rules(rt.merge_rules(EMPTY, {"issues": {"min_probability": 2}}))
        with self.assertRaisesRegex(ValueError, "must be a table"):
            rt.validate_rules(dict(EMPTY, issues=[]))

    def test_any_issue_is_asked_only_its_type(self):
        for association in ("NONE", "MEMBER"):
            calls, request = self.fake()
            result = rt.classify_issue(self.issue(association), [], EMPTY, "key", request)
            self.assertEqual(len(calls), 1)
            self.assertEqual(list(calls[0]["questions"]), ["type"])
            self.assertEqual(calls[0]["questions"]["type"]["criteria"], EMPTY["issues"]["criteria"])
            self.assertTrue(calls[0]["questions"]["type"]["instructions"].endswith(rt.ISSUE_UNTRUSTED))
            self.assertEqual(calls[0]["state"]["title"], "NPE when a record has no constructor")
            self.assertEqual(result["type"], "type: bug")
            self.assertEqual(result["wanted"], {"type: bug"})
            self.assertNotIn("safe", rt.issue_summary(7, result, []).lower())

    def test_person_set_type_is_kept_and_nothing_asked(self):
        calls, request = self.fake()
        events = [{"event": "labeled", "label": {"name": "type: docs"}, "actor": {"login": "sdelamo"}}]
        result = rt.classify_issue(self.issue("MEMBER", ["type: docs"]), events, EMPTY, "key", request)
        self.assertEqual(calls, [], "no question left to ask")
        self.assertEqual((result["wanted"], result["managed"]), (set(), set()))

    def test_person_set_type_removes_our_own(self):
        events = [{"event": "labeled", "label": {"name": "type: bug"}, "actor": {"login": rt.WORKFLOW_ACTOR}},
                  {"event": "labeled", "label": {"name": "type: docs"}, "actor": {"login": "sdelamo"}}]
        result = rt.classify_issue(self.issue("MEMBER", ["type: bug", "type: docs"]), events, EMPTY, "key", self.fake()[1])
        self.assertEqual((result["wanted"], result["managed"]), (set(), {"type: bug"}))
        self.assertIn("type: docs", result["type_reason"])

    def test_own_type_is_replaced_and_hidden_from_jev(self):
        calls, request = self.fake(type_answer={"choice": "regression", "probabilities": {"regression": 0.8}})
        events = [{"event": "labeled", "label": {"name": "type: bug"}, "actor": {"login": rt.WORKFLOW_ACTOR}}]
        result = rt.classify_issue(self.issue("MEMBER", ["type: bug"]), events, EMPTY, "key", request)
        self.assertEqual(calls[0]["state"]["labels"], [])
        self.assertEqual(result["wanted"], {"type: regression"})
        self.assertEqual(result["managed"], {"type: bug", "type: regression"})

    def test_unsure_type_removes_our_label(self):
        _, request = self.fake(type_answer={"choice": "bug", "probabilities": {"bug": 0.4}})
        events = [{"event": "labeled", "label": {"name": "type: bug"}, "actor": {"login": rt.WORKFLOW_ACTOR}}]
        result = rt.classify_issue(self.issue("OWNER", ["type: bug"]), events, EMPTY, "key", request)
        self.assertIsNone(result["type"])
        self.assertEqual((result["wanted"], result["managed"]), (set(), {"type: bug"}))

    def test_missing_key_fails_instead_of_guessing(self):
        with self.assertRaisesRegex(RuntimeError, "TYPESAFE_API_KEY"):
            rt.classify_issue(self.issue(), [], EMPTY, "", self.fake()[1])

    def test_only_title_or_body_edits_count(self):
        self.assertTrue(rt.issue_edit_changes_input({"action": "opened"}))
        self.assertTrue(rt.issue_edit_changes_input({"action": "edited", "changes": {"body": {"from": "x"}}}))
        self.assertFalse(rt.issue_edit_changes_input({"action": "edited", "changes": {"milestone": {}}}))



class ReviewPolicyTest(unittest.TestCase):
    CODEOWNERS = rt.parse_codeowners("""
# Core
inject/src/main/**   @graemerocher @dstepanov
http*/src/main/**    @graemerocher @dstepanov @yawkat
http/src/main/java/io/micronaut/http/internal/
docs/** @micronaut-projects/docs
""")

    def test_global_review_rules(self):
        policy = rt.review_rules(EMPTY)
        self.assertNotIn("maintainers", policy)
        self.assertTrue(policy["enforce"])
        self.assertFalse(rt.review_rules(rt.merge_rules(EMPTY, {"review": {"enforce": False}}))["enforce"])

    def test_invalid_review_rules(self):
        with self.assertRaises(ValueError):
            rt.review_rules({"review": {"enforce": "yes"}})

    def test_last_matching_codeowners_pattern_wins(self):
        self.assertEqual(rt.owners_of("inject/src/main/java/A.java", self.CODEOWNERS), ["graemerocher", "dstepanov"])
        self.assertEqual(rt.owners_of("http-client/src/main/A.java", self.CODEOWNERS),
                         ["graemerocher", "dstepanov", "yawkat"])
        self.assertEqual(rt.owners_of("http/src/main/java/io/micronaut/http/internal/X.java", self.CODEOWNERS), [])
        self.assertEqual(rt.owners_of("inject/src/test/A.java", self.CODEOWNERS), [])
        self.assertEqual(rt.owners_of("docs/guide.adoc", self.CODEOWNERS), ["micronaut-projects/docs"])

    def test_directory_patterns_own_everything_below(self):
        entries = rt.parse_codeowners("/inject @Graemerocher\nhttp/src @Yawkat\n")
        self.assertEqual(rt.owners_of("inject/src/main/A.java", entries), ["graemerocher"])
        self.assertEqual(rt.owners_of("http/src/main/A.java", entries), ["yawkat"])
        self.assertEqual(rt.owners_of("injector/A.java", entries), [])

    def test_logins_compare_case_insensitively(self):
        entries = rt.parse_codeowners("http/** @Yawkat\n")
        approvers = set(rt.latest_reviews([{"user": {"login": "YawKat"}, "state": "APPROVED"}], "x"))
        self.assertTrue(rt.review_verdict("T2", ["http/A.java"], entries, approvers, set())[0])

    def test_root_codeowners_is_t2(self):
        self.assertEqual(rt.file_tier("CODEOWNERS", EMPTY), "T2")
        self.assertEqual(rt.file_tier("docs/CODEOWNERS", EMPTY), "T2")
        self.assertEqual(rt.file_tier("project/CODEOWNERS", EMPTY), "T1")

    def test_global_renovate_rules_are_t2(self):
        self.assertEqual(rt.file_tier(".github/renovate-global.json", EMPTY), "T2")

    def test_latest_review_per_person_counts(self):
        reviews = [
            {"user": {"login": "sdelamo"}, "state": "CHANGES_REQUESTED"},
            {"user": {"login": "sdelamo"}, "state": "COMMENTED"},
            {"user": {"login": "sdelamo"}, "state": "APPROVED"},
            {"user": {"login": "yawkat"}, "state": "APPROVED"},
            {"user": {"login": "yawkat"}, "state": "DISMISSED"},
            {"user": {"login": "author"}, "state": "APPROVED"},
            {"user": {"login": "copilot-pull-request-reviewer[bot]", "type": "Bot"}, "state": "CHANGES_REQUESTED"},
        ]
        self.assertEqual(rt.latest_reviews(reviews, "author"), {"sdelamo": "APPROVED"})

    def test_t0_needs_nobody(self):
        self.assertTrue(rt.review_verdict("T0", ["README.md"], [], set(), set())[0])

    def test_no_tier_waits(self):
        self.assertFalse(rt.review_verdict(None, ["README.md"], [], {"sdelamo"}, set())[0])

    def test_t1_needs_one_approval(self):
        self.assertFalse(rt.review_verdict("T1", ["a/src/main/A.java"], [], set(), set())[0])
        self.assertTrue(rt.review_verdict("T1", ["a/src/main/A.java"], [], {"sdelamo"}, set())[0])

    def test_changes_requested_blocks(self):
        passed, reasons = rt.review_verdict("T0", ["README.md"], [], {"sdelamo"}, {"yawkat"})
        self.assertFalse(passed)
        self.assertIn("yawkat", reasons[0])

    def test_t2_needs_an_owner_of_each_owned_area(self):
        paths = ["inject/src/main/A.java", "http-netty/src/main/B.java"]
        self.assertFalse(rt.review_verdict("T2", paths, self.CODEOWNERS, {"sdelamo"}, set())[0])
        passed, reasons = rt.review_verdict("T2", paths, self.CODEOWNERS, {"yawkat"}, set())
        self.assertFalse(passed)
        self.assertTrue(any("graemerocher or dstepanov" in reason for reason in reasons))
        self.assertTrue(rt.review_verdict("T2", paths, self.CODEOWNERS, {"dstepanov"}, set())[0])

    def test_t2_without_codeowners_needs_any_maintainer(self):
        self.assertTrue(rt.review_verdict("T2", ["inject/src/main/A.java"], [], {"sdelamo"}, set())[0])

    def test_team_owners_accept_any_approval(self):
        self.assertTrue(rt.review_verdict("T2", ["docs/guide.adoc"], self.CODEOWNERS, {"sdelamo"}, set())[0])


    def test_unowned_t2_files(self):
        self.assertEqual(rt.unowned_t2_files(["inject/src/main/A.java", "router/src/main/R.java"],
                                             rt.merge_rules(EMPTY, {"tiers": {"T2": {"paths": [
                                                 "inject/src/main/**", "router/src/main/**"]}}}), self.CODEOWNERS),
                         ["router/src/main/R.java"])


class FakeIssueGitHub:
    def __init__(self, labels=()):
        self.posts, self.added, self.removed, self.existing = [], [], [], set(labels)

    def request(self, method, path, data=None):
        self.posts.append((method, path, data))
        return {}, ""

    def events(self, number):
        return []

    def label_exists(self, name):
        return True

    def add_label(self, number, name):
        self.added.append(name)

    def remove_label(self, number, name):
        self.removed.append(name)


class RunIssueTest(unittest.TestCase):
    def run_issue(self, event, codeowners="* @sdelamo @graemerocher\n"):
        import tempfile
        github = FakeIssueGitHub()
        sent = []

        def request(model, state, questions, api_key, *args):
            sent.append(questions)
            answers = {"type": {"choice": "bug", "probabilities": {"bug": 0.9}}} if "type" in questions else {}
            return {"answers": answers}

        with tempfile.TemporaryDirectory() as directory:
            event_path = os.path.join(directory, "event.json")
            with open(event_path, "w") as event_file:
                json.dump(event, event_file)
            os.makedirs(os.path.join(directory, ".github"))
            with open(os.path.join(directory, ".github", "CODEOWNERS"), "w") as codeowners_file:
                codeowners_file.write(codeowners)
            originals = rt.GitHub, rt.jev_request
            rt.GitHub, rt.jev_request = (lambda *args: github), request
            environment = dict(os.environ)
            os.environ.update({"GITHUB_EVENT_PATH": event_path, "GITHUB_REPOSITORY": "micronaut-projects/x",
                               "TYPESAFE_API_KEY": "key"})
            os.environ.pop("GITHUB_STEP_SUMMARY", None)
            cwd = os.getcwd()
            os.chdir(directory)
            try:
                self.assertEqual(rt.main(["--rules", _GLOBAL, "--repository-rules", "", "issue"]), 0)
            finally:
                os.chdir(cwd)
                rt.GitHub, rt.jev_request = originals
                os.environ.clear()
                os.environ.update(environment)
        return github, sent

    def opened(self, association, action="opened", **extra):
        return {"action": action, "issue": {"number": 9, "title": "NPE", "body": "Steps", "labels": [],
                                            "author_association": association,
                                            "user": {"login": "reporter", "type": "User"}}, **extra}

    def test_external_issue_is_only_labelled_and_nobody_assigned(self):
        # Even with a `*` owner in CODEOWNERS, nobody is assigned: people triage outside issues as before.
        for event in (self.opened("NONE"), self.opened("MEMBER"),
                      self.opened("NONE", "edited", changes={"title": {"from": "x"}})):
            github, sent = self.run_issue(event)
            self.assertEqual(list(sent[0]), ["type"])
            self.assertEqual(github.added, ["type: bug"])
            self.assertEqual(github.posts, [])

    def test_bots_and_unchanged_edits_are_skipped(self):
        bot = self.opened("NONE")
        bot["issue"]["user"] = {"login": "renovate[bot]", "type": "Bot"}
        self.assertEqual(self.run_issue(bot)[1], [])
        self.assertEqual(self.run_issue(self.opened("NONE", "edited", changes={"labels": {}}))[1], [])


class FakeBackfillGitHub(FakeIssueGitHub):
    def __init__(self, issues, current=None):
        super().__init__()
        self.issues, self.current, self.labelled, self.pages = issues, current or {}, [], 0

    def request(self, method, path, data=None):
        if method == "GET" and path.startswith("issues?"):
            self.pages += 1
            return self.issues, ""
        if method == "GET" and path.startswith("issues/"):
            number = int(path.split("/")[1])
            return self.current.get(number, next(issue for issue in self.issues if issue["number"] == number)), ""
        return super().request(method, path, data)

    def add_label(self, number, name):
        self.labelled.append((number, name))


class RunBackfillTest(unittest.TestCase):
    def issue(self, number, labels=(), user="reporter", user_type="User", pull_request=False, state="open",
              created=None):
        issue = {"number": number, "title": f"Issue {number}", "body": "Steps", "author_association": "NONE",
                 "state": state, "labels": [{"name": name} for name in labels], "user": {"login": user, "type": user_type},
                 "created_at": created or f"2026-01-{number + 1:02d}T00:00:00Z"}
        if pull_request:
            issue["pull_request"] = {"url": f"https://api.github.com/repos/micronaut-projects/x/pulls/{number}"}
        return issue

    def run_backfill(self, issues, *extra, current=None, answer="bug"):
        github = FakeBackfillGitHub(issues, current)
        sent, printed = [], []

        def request(model, state, questions, api_key, *args):
            sent.append(questions)
            return {"answers": {"type": {"choice": answer, "probabilities": {answer: 0.9 if answer else 0.3}}}}

        originals = rt.GitHub, rt.jev_request
        rt.GitHub, rt.jev_request = (lambda *args: github), request
        environment = dict(os.environ)
        os.environ.update({"GITHUB_REPOSITORY": "micronaut-projects/x", "TYPESAFE_API_KEY": "key"})
        os.environ.pop("GITHUB_STEP_SUMMARY", None)
        import contextlib, io
        output = io.StringIO()
        try:
            with contextlib.redirect_stdout(output):
                self.assertEqual(rt.main(["--rules", _GLOBAL, "--repository-rules", "", "backfill", *extra]), 0)
        finally:
            rt.GitHub, rt.jev_request = originals
            os.environ.clear()
            os.environ.update(environment)
        return github, sent, output.getvalue()

    def test_labels_untyped_issues_up_to_the_limit_and_asks_the_type_only(self):
        issues = [self.issue(5), self.issue(4, ["type: docs"]), self.issue(3, user="renovate[bot]", user_type="Bot"),
                  self.issue(2, pull_request=True), self.issue(1, ["status: acknowledged"]), self.issue(0)]
        github, sent, _ = self.run_backfill(issues, "--limit", "2")
        self.assertEqual(github.labelled, [(5, "type: bug"), (1, "type: bug")])
        self.assertEqual([list(questions) for questions in sent], [["type"], ["type"]])
        self.assertEqual([post for post in github.posts if post[0] != "GET"], [], "nobody is assigned")
        self.assertEqual(github.pages, 1, "the next page is not fetched once the batch is full")

    def test_an_issue_typed_or_closed_meanwhile_is_left_alone(self):
        typed = self.issue(5, ["type: docs"])
        closed = self.issue(4, state="closed")
        github, _, output = self.run_backfill([self.issue(5), self.issue(4)], current={5: typed, 4: closed})
        self.assertEqual(github.labelled, [])
        self.assertIn("#5: skipped, closed or typed meanwhile", output)

    def test_after_continues_in_listing_order_past_an_issue_that_stays_untyped(self):
        # #12 was transferred in: a higher number than #9, but created earlier, so it is listed after it.
        issues = [self.issue(9, created="2026-03-01T00:00:00Z"), self.issue(12, created="2026-02-01T00:00:00Z")]
        github, _, output = self.run_backfill(issues, "--limit", "1", answer=None)
        self.assertEqual(github.labelled, [])
        self.assertIn("Next run: --after 2026-03-01T00:00:00Z,9", output)
        github, _, output = self.run_backfill(issues, "--limit", "1", "--after", "2026-03-01T00:00:00Z,9")
        self.assertEqual(github.labelled, [(12, "type: bug")])
        self.assertIn("Next run: --after 2026-02-01T00:00:00Z,12", output)

    def test_a_full_batch_does_not_fetch_further_pages(self):
        github = FakeBackfillGitHub([])
        pages = [[self.issue(5), self.issue(3)], [self.issue(4, ["type: docs"])] * 3]

        def request(method, path, data=None):
            if method == "GET" and path.startswith(("issues?", "https://")):
                github.pages += 1
                return pages[github.pages - 1], ('<https://api.github.com/next>; rel="next"' if github.pages == 1 else "")
            return FakeBackfillGitHub.request(github, method, path, data)

        github.request = request
        github.issues = pages[0]
        originals = rt.GitHub, rt.jev_request
        rt.GitHub = lambda *args: github
        rt.jev_request = lambda *args: {"answers": {"type": {"choice": "bug", "probabilities": {"bug": 0.9}}}}
        environment = dict(os.environ)
        os.environ.update({"GITHUB_REPOSITORY": "micronaut-projects/x", "TYPESAFE_API_KEY": "key"})
        os.environ.pop("GITHUB_STEP_SUMMARY", None)
        import contextlib, io
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rt.main(["--rules", _GLOBAL, "--repository-rules", "", "backfill", "--limit", "1"])
        finally:
            rt.GitHub, rt.jev_request = originals
            os.environ.clear()
            os.environ.update(environment)
        self.assertEqual(github.pages, 1)
        self.assertEqual(github.labelled, [(5, "type: bug")])

    def test_after_must_be_a_cursor(self):
        for text in ("123", "typo,9", "2026-03-01,9", "2026-03-01T00:00:00Z,x", "2026-3-01T00:00:00Z,9",
                     "2026-02-30T00:00:00Z,9",
                     "\uff12\uff10\uff12\uff16-03-01T00:00:00Z,9", "2026-03-01T00:00:00Z,\uff19"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                rt.parse_backfill_cursor(text)
        self.assertEqual(rt.parse_backfill_cursor("2026-03-01T00:00:00Z,9"), ("2026-03-01T00:00:00Z", 9))

    def test_issues_created_in_the_same_second_continue_in_number_order_across_pages(self):
        # The API lists #9 before #12 although both were created in the same second, and the pair spans two pages.
        same = "2026-03-01T00:00:00Z"
        pages = [[self.issue(9, created=same)], [self.issue(12, created=same), self.issue(1)]]

        def paged(github):
            def request(method, path, data=None):
                if method == "GET" and path.startswith(("issues?", "https://")):
                    page = 0 if path.startswith("issues?") else 1
                    return pages[page], ('<https://api.github.com/next>; rel="next"' if page == 0 else "")
                return FakeBackfillGitHub.request(github, method, path, data)
            github.request = request
            github.issues = pages[0] + pages[1]
            return github

        originals = FakeBackfillGitHub.__init__
        def init(github, issues, current=None):
            originals(github, issues, current)
            paged(github)
        FakeBackfillGitHub.__init__ = init
        try:
            github, _, output = self.run_backfill([], "--limit", "1", answer=None)
            self.assertIn(f"Next run: --after {same},12", output)
            github, _, output = self.run_backfill([], "--limit", "1", "--after", f"{same},12")
            self.assertEqual(github.labelled, [(9, "type: bug")])
            self.assertIn(f"Next run: --after {same},9", output)
        finally:
            FakeBackfillGitHub.__init__ = originals

    def test_dry_run_changes_nothing(self):
        github, sent, _ = self.run_backfill([self.issue(5)], "--dry-run")
        self.assertEqual(len(sent), 1)
        self.assertEqual((github.labelled, github.removed), ([], []))
        self.assertEqual([post for post in github.posts if post[0] != "GET"], [])


class FakeReviewGitHub:
    def __init__(self, pull_request, reviews, files, load=None, checks=None, statuses=None, commit_pulls=None,
                 commits=None, contents=None):
        self.contents = contents or {}
        self.pull_request, self.reviews, self.files, self.load = pull_request, reviews, files, load or {}
        self.commits = commits or {}
        self.checks, self.statuses, self.commit_pulls = checks or [], statuses or [], commit_pulls or []
        self.api_url = "https://api.github.com"
        self.repository = "micronaut-projects/x"
        self.posts = []
        self.deletes = []
        self.gets = []

    def request(self, method, path, data=None):
        if method == "POST":
            self.posts.append((path, data))
            return {}, ""
        if method == "DELETE":
            self.deletes.append((path, data))
            return {}, ""
        self.gets.append(path)
        if "/check-runs" in path:
            return {"check_runs": self.checks, "total_count": len(self.checks)}, ""
        if path.endswith("/status") or "/status?" in path:
            return {"statuses": self.statuses, "total_count": len(self.statuses)}, ""
        if path.endswith("/pulls") or path.startswith("pulls?"):
            return self.commit_pulls, ""
        if path.startswith("commits/"):
            return self.commits.get(path.split("/", 1)[1], {}), ""
        if path.startswith("contents/") and path.split("/", 1)[1] in self.contents:
            return {"content": base64.b64encode(self.contents[path.split("/", 1)[1]].encode()).decode()}, ""
        if "search/issues" in path:
            login = path.split("review-requested%3A", 1)[1].split("%20", 1)[0]
            return {"total_count": self.load.get(login, 0)}, ""
        return self.pull_request, ""

    def paginate(self, path):
        return self.reviews

    def changed_files(self, number):
        return [{"filename": name} for name in self.files]

    def permission(self, login):
        return "write" if login == "committer" else "read"

    def same_changes(self, reviewed, head, base):
        return reviewed == "merged-base" and base == "5.0.x"


class RunReviewTest(unittest.TestCase):
    def run_review(self, github, enforce, request=True, tier="T1", extra_rules="", classification=None, result=None,
                   rules_path=None, repository_rules_text=None):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            state_dir = os.path.join(directory, "state")
            os.makedirs(state_dir)
            if classification is not None:
                with open(os.path.join(state_dir, "classification.json"), "w") as classification_file:
                    if isinstance(classification, str):
                        classification_file.write(classification)
                    else:
                        json.dump(classification, classification_file)
            event_path = os.path.join(directory, "event.json")
            with open(event_path, "w") as event_file:
                json.dump({"pull_request": {"number": 7}}, event_file)
            repository_rules = os.path.join(directory, "risk-tiers.toml")
            with open(repository_rules, "w") as rules_file:
                rules_file.write(repository_rules_text if repository_rules_text is not None
                                 else f"[review]\nenforce = {'true' if enforce else 'false'}\n{extra_rules}")
            github.pull_request.setdefault("labels", [{"name": f"risk-tier: {tier}"}])
            original, rt.GitHub = rt.GitHub, lambda *args: github
            environment = dict(os.environ)
            os.environ.update({"GITHUB_EVENT_PATH": event_path, "GITHUB_REPOSITORY": "micronaut-projects/x",
                               "RISK_TIER_STATE": state_dir})
            if result is not None:
                os.environ["RISK_TIER_RESULT"] = os.path.join(directory, "result.json")
            os.environ.pop("GITHUB_STEP_SUMMARY", None)
            cwd = os.getcwd()
            os.chdir(directory)
            try:
                args = ["--rules", rules_path or _GLOBAL, "--repository-rules", repository_rules, "review"]
                code = rt.main(args + (["--request"] if request else []))
                if result is not None:
                    with open(os.path.join(directory, "result.json")) as result_file:
                        result.update(json.load(result_file))
                return code
            finally:
                os.chdir(cwd)
                rt.GitHub = original
                os.environ.clear()
                os.environ.update(environment)

    def test_reviewer_pull_request_without_required_ai_pass_needs_only_a_maintainer(self):
        pull = {"user": {"login": "cliponaut[bot]", "type": "Bot"}, "requested_reviewers": [{"login": "x"}],
                "requested_teams": [], "head": {"sha": HEAD}}
        approved = [{"user": {"login": "committer"}, "state": "APPROVED", "commit_id": HEAD}]
        self.assertEqual(self.run_review(FakeReviewGitHub(pull, approved, ["a/src/main/A.java"]), enforce=True,
                                         extra_rules="require_ai_pass = false\n"), 0)
        self.assertEqual(self.run_review(FakeReviewGitHub(dict(pull), approved, ["a/src/main/A.java"]),
                                         enforce=True), 1)

    def approved_pull(self):
        pull = {"user": {"login": "someone"}, "requested_reviewers": [], "requested_teams": [], "head": {"sha": HEAD}}
        reviews = [{"user": {"login": "committer"}, "state": "APPROVED", "commit_id": HEAD}]
        return FakeReviewGitHub(pull, reviews, ["a/src/main/A.java"])

    def test_review_policy_shows_why_the_tier(self):
        result = {}
        classification = {"head": HEAD, "summary": "## Risk tier: T1\n\nWhy: 1 changed file(s) are T1 by the path rules."}
        self.assertEqual(self.run_review(self.approved_pull(), enforce=True, extra_rules="require_ai_pass = false\n",
                                         classification=classification, result=result), 0)
        self.assertIn("<details><summary>Why T1 risk tier</summary>", result["summary"])
        self.assertIn("Why: 1 changed file(s) are T1 by the path rules.", result["summary"])
        self.assertNotIn("## Risk tier", result["summary"])

    def test_review_policy_waits_when_the_latest_commit_could_not_be_classified(self):
        result = {}
        self.assertEqual(self.run_review(self.approved_pull(), enforce=True, extra_rules="require_ai_pass = false\n",
                                         classification={"head": HEAD, "error": "RuntimeError: Jev did not answer"},
                                         result=result), 1)
        self.assertEqual(result["conclusion"], "pending")
        self.assertIn("could not be classified", result["title"])
        self.assertIn("RuntimeError: Jev did not answer", result["summary"])

    def test_review_policy_waits_for_the_classification_of_a_new_push(self):
        result = {}
        self.assertEqual(self.run_review(self.approved_pull(), enforce=True, extra_rules="require_ai_pass = false\n",
                                         classification={"head": "older", "summary": "## Risk tier: T0\n\nWhy: docs."},
                                         result=result), 1)
        self.assertIn("waiting for the risk tier of the latest commit", result["title"])

    def test_review_result_carries_a_status_line_and_a_comment(self):
        result = {}
        note = "The review declaration says T0, but this pull request is T1: path rules."
        self.run_review(self.approved_pull(), enforce=True, extra_rules="require_ai_pass = false\n", result=result,
                        classification={"head": HEAD, "summary": "## Risk tier: T1\n\nWhy: x.", "note": note})
        self.assertEqual(result["description"], "Reviews done")
        self.assertEqual(result["comment"], note)
        result = {}
        self.run_review(self.approved_pull(), enforce=True, extra_rules="require_ai_pass = false\n", result=result,
                        classification={"head": HEAD, "error": "RuntimeError: Jev did not answer"})
        self.assertTrue(result["description"].startswith("The risk tier of the latest commit could not be classified"))
        self.assertLessEqual(len(result["description"]), rt.STATUS_DESCRIPTION_LIMIT)
        self.assertIn("RuntimeError: Jev did not answer", result["comment"])
        result = {}
        self.run_review(self.approved_pull(), enforce=True, extra_rules="require_ai_pass = false\n", result=result)
        self.assertIsNone(result["comment"])

    def test_the_review_status_does_not_hold_back_its_own_review_request(self):
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [], "requested_teams": [], "head": {"sha": HEAD}}
        github = FakeReviewGitHub(dict(pull), [ai_review()], ["a/src/main/A.java"],
                                  statuses=[{"context": rt.REVIEW_STATUS_CONTEXT, "state": "pending"}])
        self.run_review(github, enforce=True)
        self.assertEqual(github.posts, [("pulls/7/requested_reviewers", {"team_reviewers": ["reviewers"]})])

    @staticmethod
    def gave_up():
        return {"user": {"login": "cliponaut[bot]", "type": "Bot"}, "state": "COMMENTED", "commit_id": HEAD,
                "body": "AI review could not finish: this pull request had its 4 AI reviews, so a maintainer decides."}

    def draft_pull(self, requested_teams=()):
        # Drafts are not classified, so they carry no risk-tier label.
        return {"user": {"login": "sdelamo"}, "draft": True, "requested_reviewers": [],
                "requested_teams": [{"slug": slug} for slug in requested_teams], "head": {"sha": HEAD}, "labels": []}

    def test_a_draft_the_ai_reviewer_gave_up_on_asks_people_at_once(self):
        # micronaut-gradle-plugin#1422: four AI reviews, then a draft that nobody was asked to review.
        result = {}
        github = FakeReviewGitHub(self.draft_pull(), [ai_review(commit="older"), self.gave_up()], ["a/src/main/A.java"],
                                  statuses=[{"context": "build", "state": "pending"}])
        self.run_review(github, enforce=True, result=result)
        self.assertEqual(github.posts, [("pulls/7/requested_reviewers", {"team_reviewers": ["reviewers"]})])
        self.assertEqual(github.deletes, [])
        self.assertIn("could not finish its review of this draft", result["summary"])

    def test_an_unlabelled_given_up_draft_asks_the_owners_of_its_t2_files(self):
        github = FakeReviewGitHub(self.draft_pull(), [self.gave_up()], [".github/workflows/ci.yml"])
        self.run_review(github, enforce=True,
                        extra_rules='[[review.owners]]\npaths = [".github/workflows/**"]\nowners = ["ci-owner"]\n')
        self.assertEqual(github.posts, [("pulls/7/requested_reviewers", {"reviewers": ["ci-owner"]})])

    def test_a_draft_still_under_ai_review_asks_nobody_and_keeps_taking_requests_back(self):
        github = FakeReviewGitHub(self.draft_pull(["reviewers"]), [ai_review(commit="older")], ["a/src/main/A.java"])
        self.run_review(github, enforce=True)
        self.assertEqual(github.posts, [])
        self.assertEqual(github.deletes, [("pulls/7/requested_reviewers", {"reviewers": [], "team_reviewers": ["reviewers"]})])

    def test_a_given_up_draft_keeps_its_request(self):
        github = FakeReviewGitHub(self.draft_pull(["reviewers"]), [self.gave_up()], ["a/src/main/A.java"])
        self.run_review(github, enforce=True)
        self.assertEqual(github.posts, [])
        self.assertEqual(github.deletes, [])

    def test_review_policy_waits_on_an_unreadable_classification(self):
        result = {}
        self.assertEqual(self.run_review(self.approved_pull(), enforce=True, extra_rules="require_ai_pass = false\n",
                                         classification='{"head": "' + HEAD, result=result), 1)
        self.assertEqual(result["conclusion"], "pending")
        self.assertIn("could not be classified", result["title"])

    def test_review_policy_waits_on_a_record_without_a_result(self):
        result = {}
        self.assertEqual(self.run_review(self.approved_pull(), enforce=True, extra_rules="require_ai_pass = false\n",
                                         classification={"head": HEAD}, result=result), 1)
        self.assertEqual(result["conclusion"], "pending")

    def test_invalid_review_settings_leave_review_policy_pending(self):
        result = {}
        self.assertEqual(self.run_review(self.approved_pull(), enforce=True, extra_rules='team = ["a", "b"]\n',
                                         result=result), 1)
        self.assertEqual(result["conclusion"], "pending")
        self.assertIn("the risk tier rules could not be read", result["title"])
        self.assertTrue(result["description"].startswith("The risk tier rules could not be read"))
        self.assertIn("The review policy cannot run", result["comment"])

    def test_a_review_setting_that_is_not_a_table_leaves_review_policy_pending(self):
        result = {}
        self.assertEqual(self.run_review(self.approved_pull(), enforce=True, result=result,
                                         repository_rules_text="review = false\n"), 1)
        self.assertEqual(result["conclusion"], "pending")
        self.assertIn("review must be a table", result["title"])

    def test_no_review_request_on_a_tier_that_may_be_out_of_date(self):
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [], "requested_teams": [], "head": {"sha": HEAD}}
        for classification in ({"head": "older", "summary": "## Risk tier: T1\n\nWhy: x."},
                               {"head": HEAD, "error": "RuntimeError: Jev did not answer"}):
            github = FakeReviewGitHub(dict(pull), [ai_review()], ["a/src/main/A.java"])
            self.assertEqual(self.run_review(github, enforce=True, classification=classification), 1)
            self.assertEqual(github.posts, [])
        github = FakeReviewGitHub(dict(pull), [ai_review()], ["a/src/main/A.java"])
        self.run_review(github, enforce=True, classification={"head": HEAD, "summary": "## Risk tier: T1\n\nWhy: x."})
        self.assertEqual(github.posts, [("pulls/7/requested_reviewers", {"team_reviewers": ["reviewers"]})])

    def test_an_older_classification_is_not_shown_as_the_current_one(self):
        result = {}
        self.run_review(self.approved_pull(), enforce=True, extra_rules="require_ai_pass = false\n",
                        classification={"head": "older", "summary": "## Risk tier: T0\n\nWhy: docs."}, result=result)
        self.assertNotIn("Why: docs.", result["summary"])

    def test_invalid_rules_leave_review_policy_pending(self):
        import tempfile
        result = {}
        with tempfile.TemporaryDirectory() as directory:
            broken = os.path.join(directory, "broken.toml")
            with open(broken, "w") as rules_file:
                rules_file.write("[tiers\n")
            self.assertEqual(self.run_review(self.approved_pull(), enforce=True, result=result, rules_path=broken), 1)
        self.assertEqual(result["conclusion"], "pending")
        self.assertIn("the risk tier rules could not be read", result["title"])

    def test_review_policy_without_a_recorded_classification_keeps_the_label(self):
        self.assertEqual(self.run_review(self.approved_pull(), enforce=True, extra_rules="require_ai_pass = false\n"), 0)

    def test_files_sync_pull_request_needs_no_review(self):
        github = FakeReviewGitHub({"user": {"login": "micronaut-build"}, "requested_reviewers": [],
                                   "requested_teams": [], "head": {"sha": HEAD}},
                                  [], [".github/workflows/gradle.yml"], {"alvarosanchez": 0})
        self.assertEqual(self.run_review(github, enforce=True, tier="T2"), 0)
        self.assertEqual(github.posts, [])

    def test_app_files_sync_branch_needs_no_review_but_its_other_branches_do(self):
        app_commit = {"author": {"login": "cliponaut[bot]"}, "commit": {"verification": {"verified": True}}}

        def run(ref, commit=app_commit):
            github = FakeReviewGitHub({"user": {"login": "cliponaut[bot]"}, "requested_reviewers": [],
                                       "requested_teams": [], "head": {"sha": HEAD, "ref": ref}},
                                      [], [".github/workflows/gradle.yml"], {"alvarosanchez": 0},
                                      commits={HEAD: commit})
            return self.run_review(github, enforce=True, tier="T2")
        self.assertEqual(run("sync-files-5.0.x"), 0)
        self.assertEqual(run("fix-issue-12"), 1)
        # Someone else's commit pushed onto the App's sync branch, or an unsigned one, needs review.
        self.assertEqual(run("sync-files-5.0.x", {"author": {"login": "someone"},
                                                  "commit": {"verification": {"verified": True}}}), 1)
        self.assertEqual(run("sync-files-5.0.x", {"author": {"login": "cliponaut[bot]"},
                                                  "commit": {"verification": {"verified": False}}}), 1)

    def test_skip_authors_take_an_optional_branch_prefix(self):
        policy = rt.review_rules({"review": {"skip_authors": ["Micronaut-Build", "cliponaut[bot]:sync-files-"]}})
        signed = {"author": {"login": "cliponaut[bot]"}, "commit": {"verification": {"verified": True}}}
        self.assertTrue(rt.skipped_author(policy, "micronaut-build", "anything"))
        self.assertTrue(rt.skipped_author(policy, "cliponaut[bot]", "sync-files-master", lambda: signed))
        self.assertFalse(rt.skipped_author(policy, "cliponaut[bot]", "fix-issue-12", lambda: signed))
        self.assertFalse(rt.skipped_author(policy, "cliponaut[bot]", None, lambda: signed))

    def test_skip_authors_reject_an_empty_branch_prefix(self):
        for entry in ("cliponaut[bot]:", ":sync-files-"):
            with self.assertRaises(ValueError):
                rt.review_rules({"review": {"skip_authors": [entry]}})

    def test_maintainer_change_request_still_blocks_skipped_author(self):
        github = FakeReviewGitHub({"user": {"login": "micronaut-build"}, "requested_reviewers": [],
                                   "requested_teams": [], "head": {"sha": HEAD}},
                                  [{"user": {"login": "committer"}, "state": "CHANGES_REQUESTED", "commit_id": HEAD}],
                                  [".github/workflows/gradle.yml"])
        self.assertEqual(self.run_review(github, enforce=True, tier="T2"), 1)

    def test_skip_ai_labels_need_no_ai_review_but_still_the_tier_reviews(self):
        def pull(*labels):
            return {"user": {"login": "sdelamo"}, "requested_reviewers": [{"login": "x"}], "requested_teams": [],
                    "head": {"sha": HEAD}, "labels": [{"name": "risk-tier: T1"}] + [{"name": name} for name in labels]}
        approved = [{"user": {"login": "committer"}, "state": "APPROVED", "commit_id": HEAD}]
        self.assertEqual(self.run_review(FakeReviewGitHub(pull("type: merge-up"), approved, ["a/src/main/A.java"]),
                                         enforce=True), 0)
        self.assertEqual(self.run_review(FakeReviewGitHub(pull("type: merge-up"), [], ["a/src/main/A.java"]),
                                         enforce=True), 1)
        self.assertEqual(self.run_review(FakeReviewGitHub(pull(), approved, ["a/src/main/A.java"]), enforce=True), 1)

    def test_skip_ai_labels_must_be_labels(self):
        with self.assertRaises(ValueError):
            rt.review_rules({"review": {"skip_ai_labels": "type: merge-up"}})

    def test_skip_authors_must_be_logins(self):
        with self.assertRaises(ValueError):
            rt.review_rules({"review": {"skip_authors": "micronaut-build"}})

    def test_requests_the_team_once_the_ai_review_is_in(self):
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [], "requested_teams": [], "head": {"sha": HEAD}}
        for state in ("APPROVED", "COMMENTED"):
            github = FakeReviewGitHub(dict(pull), [ai_review(state=state)], ["a/src/main/A.java"])
            self.assertEqual(self.run_review(github, enforce=True), 1)
            self.assertEqual(github.posts, [("pulls/7/requested_reviewers", {"team_reviewers": ["reviewers"]})])

    def test_requests_the_team_when_the_ai_review_gives_up_after_an_earlier_approval(self):
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [], "requested_teams": [], "head": {"sha": HEAD}}
        reviews = [ai_review(commit="older"), ai_review("COMMENTED", body="AI review could not finish: timed out")]
        github = FakeReviewGitHub(dict(pull), reviews, ["a/src/main/A.java"])
        self.assertEqual(self.run_review(github, enforce=True), 1)
        self.assertEqual(github.posts, [("pulls/7/requested_reviewers", {"team_reviewers": ["reviewers"]})])
        # A reply in a review thread on the new head is not a verdict and asks nobody.
        reviews = [ai_review(commit="older"), ai_review("COMMENTED", body="Thanks, that answers it.")]
        github = FakeReviewGitHub(dict(pull), reviews, ["a/src/main/A.java"])
        self.run_review(github, enforce=True)
        self.assertEqual(github.posts, [])

    def test_no_request_before_the_ai_review_or_after_its_change_request(self):
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [], "requested_teams": [], "head": {"sha": HEAD}}
        for reviews in ([], [ai_review(state="CHANGES_REQUESTED")], [ai_review(commit="older")]):
            github = FakeReviewGitHub(dict(pull), reviews, ["a/src/main/A.java"])
            self.run_review(github, enforce=True)
            self.assertEqual(github.posts, [], reviews)

    def test_no_request_on_t0_or_when_a_team_or_owner_is_asked(self):
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [], "requested_teams": [], "head": {"sha": HEAD}}
        github = FakeReviewGitHub(dict(pull), [ai_review()], ["README.md"])
        self.run_review(github, enforce=True, tier="T0")
        self.assertEqual(github.posts, [])
        github = FakeReviewGitHub(dict(pull, requested_teams=[{"slug": "reviewers"}]), [ai_review()], ["a/A.java"])
        self.run_review(github, enforce=True)
        self.assertEqual(github.posts, [])

    def test_takes_back_requests_made_before_the_ai_review(self):
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [{"login": "graemerocher"}],
                "requested_teams": [{"slug": "reviewers"}], "head": {"sha": HEAD}}
        for reviews in ([], [ai_review(state="CHANGES_REQUESTED")]):
            github = FakeReviewGitHub(dict(pull), reviews, ["a/src/main/A.java"])
            self.assertEqual(self.run_review(github, enforce=True), 1)
            self.assertEqual(github.deletes, [("pulls/7/requested_reviewers",
                                               {"reviewers": ["graemerocher"], "team_reviewers": ["reviewers"]})])
            self.assertEqual(github.posts, [])

    def test_takes_back_requests_while_a_check_failed(self):
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [{"login": "graemerocher"}],
                "requested_teams": [], "head": {"sha": HEAD}}
        failed = [{"id": 1, "name": "build", "app": {"id": 15368}, "status": "completed", "conclusion": "failure"}]
        github = FakeReviewGitHub(dict(pull), [ai_review()], ["a/src/main/A.java"], checks=failed)
        self.run_review(github, enforce=True)
        self.assertEqual(github.deletes, [("pulls/7/requested_reviewers",
                                           {"reviewers": ["graemerocher"], "team_reviewers": []})])

    def test_failed_ci_leads_the_title_and_tells_cancelled_from_failed(self):
        import tempfile
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [], "requested_teams": [], "head": {"sha": HEAD}}
        runs = [{"id": 1, "name": "guide A", "app": {"id": 15368}, "status": "completed", "conclusion": "failure"}]
        runs += [{"id": 2 + index, "name": f"guide {index}", "app": {"id": 15368}, "status": "completed",
                  "conclusion": "cancelled"} for index in range(17)]
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "result.json")
            os.environ["RISK_TIER_RESULT"] = path
            try:
                github = FakeReviewGitHub(dict(pull), [ai_review()], ["a/src/main/A.java"], checks=runs)
                self.assertEqual(self.run_review(github, enforce=True), 1)
                with open(path) as result_file:
                    result = json.load(result_file)
            finally:
                os.environ.pop("RISK_TIER_RESULT", None)
        self.assertEqual(github.posts, [])
        self.assertEqual(result["title"], "Review policy not met yet: waiting for CI before asking for a review: "
                                          "guide A failed, and 17 other checks were cancelled")
        self.assertIn("Risk tier: T1. Waiting for CI", result["summary"])
        self.assertIn("Rerun the failed or cancelled jobs", result["summary"])

    def test_keeps_requests_once_ready_or_while_waiting_or_already_reviewed(self):
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [{"login": "graemerocher"}],
                "requested_teams": [{"slug": "reviewers"}], "head": {"sha": HEAD}}
        running = [{"id": 1, "name": "build", "app": {"id": 15368}, "status": "in_progress", "conclusion": None}]
        cases = [([ai_review()], []),  # ready for people
                 ([ai_review()], running),  # checks still running
                 ([ai_review(commit="older")], []),  # the AI pass of the newest push is still to come
                 ([{"user": {"login": "graemerocher"}, "state": "COMMENTED", "commit_id": HEAD}], [])]  # re-requested
        for reviews, checks in cases:
            github = FakeReviewGitHub(dict(pull), reviews, ["a/src/main/A.java"], checks=checks)
            self.run_review(github, enforce=True)
            self.assertEqual(github.deletes, [], reviews)

    def test_takes_back_nothing_where_the_policy_is_not_enforced_or_met(self):
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [{"login": "graemerocher"}],
                "requested_teams": [], "head": {"sha": HEAD}}
        github = FakeReviewGitHub(dict(pull), [], ["a/src/main/A.java"])
        self.run_review(github, enforce=False)
        self.assertEqual(github.deletes, [])
        github = FakeReviewGitHub(dict(pull), [], ["a/src/main/A.java"])
        self.run_review(github, enforce=True, request=False)
        self.assertEqual(github.deletes, [])

    def test_bot_pull_request_without_ai_review_asks_the_team(self):
        pull = {"user": {"login": "renovate[bot]", "type": "Bot"}, "requested_reviewers": [], "requested_teams": [],
                "head": {"sha": HEAD}}
        github = FakeReviewGitHub(pull, [], ["build.gradle"])
        self.run_review(github, enforce=True)
        self.assertEqual(github.posts, [("pulls/7/requested_reviewers", {"team_reviewers": ["reviewers"]})])

    def test_no_request_when_someone_is_asked(self):
        github = FakeReviewGitHub({"user": {"login": "x"}, "requested_reviewers": [{"login": "yawkat"}],
                                   "requested_teams": []}, [], ["a/src/main/A.java"])
        self.assertEqual(self.run_review(github, enforce=True), 1)
        self.assertEqual(github.posts, [])
        # Even with the AI review in, a pending individual reviewer means nobody else is asked.
        github = FakeReviewGitHub({"user": {"login": "x"}, "requested_reviewers": [{"login": "yawkat"}],
                                   "requested_teams": [], "head": {"sha": HEAD}}, [ai_review()], ["a/src/main/A.java"])
        self.assertEqual(self.run_review(github, enforce=True), 1)
        self.assertEqual(github.posts, [])

    def test_committer_approval_passes(self):
        github = FakeReviewGitHub({"user": {"login": "x"}, "requested_reviewers": [], "requested_teams": [],
                                   "head": {"sha": HEAD}},
                                  [ai_review(state="COMMENTED"), {"user": {"login": "committer"}, "state": "APPROVED"}],
                                  ["a/src/main/A.java"])
        self.assertEqual(self.run_review(github, enforce=True), 0)

    def test_committer_approval_without_ai_pass_fails(self):
        github = FakeReviewGitHub({"user": {"login": "x"}, "requested_reviewers": [], "requested_teams": [],
                                   "head": {"sha": HEAD}},
                                  [{"user": {"login": "committer"}, "state": "APPROVED"}], ["a/src/main/A.java"])
        self.assertEqual(self.run_review(github, enforce=True), 1)

    def test_ai_pass_before_a_merge_of_the_base_counts(self):
        github = FakeReviewGitHub({"user": {"login": "x"}, "requested_reviewers": [], "requested_teams": [],
                                   "head": {"sha": HEAD}},
                                  [ai_review(commit="merged-base"), {"user": {"login": "committer"}, "state": "APPROVED"}],
                                  ["a/src/main/A.java"])
        github.pull_request["base"] = {"ref": "5.0.x"}
        self.assertEqual(self.run_review(github, enforce=True), 0)
        github.reviews[0] = ai_review(commit="pushed-since")
        self.assertEqual(self.run_review(github, enforce=True), 1)

    def test_bot_pull_requests_need_no_ai_pass(self):
        github = FakeReviewGitHub({"user": {"login": "renovate[bot]", "type": "Bot"}, "requested_reviewers": [],
                                   "requested_teams": [], "head": {"sha": HEAD}},
                                  [{"user": {"login": "committer"}, "state": "APPROVED"}], ["build.gradle"])
        self.assertEqual(self.run_review(github, enforce=True), 0)

    def test_t0_needs_ai_approval_when_enforced(self):
        pull = {"user": {"login": "x"}, "requested_reviewers": [], "requested_teams": [], "head": {"sha": HEAD}}
        self.assertEqual(self.run_review(FakeReviewGitHub(dict(pull), [], ["README.md"]), enforce=True, tier="T0"), 1)
        self.assertEqual(self.run_review(FakeReviewGitHub(dict(pull), [ai_review()], ["README.md"]), enforce=True,
                                         tier="T0"), 0)
        self.assertEqual(self.run_review(FakeReviewGitHub(dict(pull), [], ["README.md"]), enforce=False, tier="T0"), 0)

    def test_outsider_review_does_not_stop_the_request(self):
        github = FakeReviewGitHub({"user": {"login": "x"}, "requested_reviewers": [], "requested_teams": [],
                                   "head": {"sha": HEAD}},
                                  [ai_review(), {"user": {"login": "someone"}, "state": "APPROVED"}],
                                  ["a/src/main/A.java"])
        self.assertEqual(self.run_review(github, enforce=True), 1)
        self.assertEqual(len(github.posts), 1)

    def test_approval_counts_by_write_access_alone(self):
        # Nobody's approval counts by name: someone who lost write access no longer approves.
        pull = {"user": {"login": "x"}, "requested_reviewers": [{"login": "y"}], "requested_teams": [],
                "head": {"sha": HEAD}}
        github = FakeReviewGitHub(pull, [ai_review(), {"user": {"login": "graemerocher"}, "state": "APPROVED"}],
                                  ["a/src/main/A.java"])
        self.assertEqual(self.run_review(github, enforce=True), 1)

    def test_reader_approval_does_not_count(self):
        github = FakeReviewGitHub({"user": {"login": "x"}, "requested_reviewers": [], "requested_teams": []},
                                  [{"user": {"login": "someone"}, "state": "APPROVED"}], ["a/src/main/A.java"])
        self.assertEqual(self.run_review(github, enforce=True, request=False), 1)

    def test_no_request_until_every_check_passed(self):
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [], "requested_teams": [], "head": {"sha": HEAD}}
        running = [check("Java CI passed", status="in_progress"), check("review-policy", conclusion="failure")]
        failed = [check("Java CI passed"), check("SonarCloud Code Analysis", conclusion="failure", app=SONAR)]
        for checks, statuses in ((running, []), (failed, []), ([], [{"context": "license/cla", "state": "pending"}])):
            github = FakeReviewGitHub(dict(pull), [ai_review()], ["a/src/main/A.java"], checks=checks,
                                      statuses=statuses)
            self.assertEqual(self.run_review(github, enforce=True), 1)
            self.assertEqual(github.posts, [], checks or statuses)
        # The review-policy check itself fails until the reviews are in, so it never holds the request back.
        github = FakeReviewGitHub(dict(pull), [ai_review()], ["a/src/main/A.java"],
                                  checks=[check("Java CI passed"), check("review-policy", conclusion="failure"),
                                          check("SonarCloud Code Analysis", app=SONAR)],
                                  statuses=[{"context": "license/cla", "state": "success"}])
        self.run_review(github, enforce=True)
        self.assertEqual(github.posts, [("pulls/7/requested_reviewers", {"team_reviewers": ["reviewers"]})])

    def test_t2_asks_the_owners_from_the_rules_not_the_team(self):
        owners = ('[[review.owners]]\npaths = ["a/src/main/**"]\nowners = ["graemerocher", "@dstepanov"]\n'
                  '[[review.owners]]\npaths = ["b/src/main/**"]\nowners = ["sdelamo"]\n')
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [], "requested_teams": [], "head": {"sha": HEAD}}
        github = FakeReviewGitHub(dict(pull), [ai_review()], ["a/src/main/A.java", "b/src/main/B.java", "c/C.java"])
        self.assertEqual(self.run_review(github, enforce=True, tier="T2", extra_rules=owners), 1)
        # The author owns b alone, so only a's owners are asked.
        self.assertEqual(github.posts, [("pulls/7/requested_reviewers",
                                         {"reviewers": ["dstepanov", "graemerocher"]})])
        # One of them asked already: nobody else is asked, and the check still needs an owner's approval.
        github = FakeReviewGitHub(dict(pull, requested_reviewers=[{"login": "dstepanov"}]), [ai_review()],
                                  ["a/src/main/A.java"])
        self.assertEqual(self.run_review(github, enforce=True, tier="T2", extra_rules=owners), 1)
        self.assertEqual(github.posts, [])
        # A maintainer who is not an owner approved: the owners are still asked, and still needed.
        approved = [ai_review(), {"user": {"login": "committer"}, "state": "APPROVED", "commit_id": HEAD}]
        github = FakeReviewGitHub(dict(pull), approved, ["a/src/main/A.java"])
        self.assertEqual(self.run_review(github, enforce=True, tier="T2", extra_rules=owners), 1)
        self.assertEqual(github.posts, [("pulls/7/requested_reviewers",
                                         {"reviewers": ["dstepanov", "graemerocher"]})])
        # T2 files without owners go to the team.
        github = FakeReviewGitHub(dict(pull), [ai_review()], ["c/src/main/C.java"])
        self.run_review(github, enforce=True, tier="T2", extra_rules=owners)
        self.assertEqual(github.posts, [("pulls/7/requested_reviewers", {"team_reviewers": ["reviewers"]})])

    def test_owner_who_reviewed_or_author_alone_is_not_asked_again(self):
        owners = ('[[review.owners]]\npaths = ["a/src/main/**"]\nowners = ["graemerocher", "dstepanov"]\n'
                  '[[review.owners]]\npaths = ["b/src/main/**"]\nowners = ["sdelamo"]\n')
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [], "requested_teams": [], "head": {"sha": HEAD}}
        # GitHub drops a reviewer from the requests once they comment: that still counts as asked.
        commented = [ai_review(), {"user": {"login": "dstepanov"}, "state": "COMMENTED", "commit_id": HEAD}]
        github = FakeReviewGitHub(dict(pull), commented, ["a/src/main/A.java"])
        github.permission = lambda login: "write"
        self.assertEqual(self.run_review(github, enforce=True, tier="T2", extra_rules=owners), 1)
        self.assertEqual(github.posts, [])
        # Files the author owns alone go to the team, and any maintainer's approval covers them.
        github = FakeReviewGitHub(dict(pull), [ai_review()], ["b/src/main/B.java"])
        self.run_review(github, enforce=True, tier="T2", extra_rules=owners)
        self.assertEqual(github.posts, [("pulls/7/requested_reviewers", {"team_reviewers": ["reviewers"]})])
        approved = [ai_review(), {"user": {"login": "committer"}, "state": "APPROVED", "commit_id": HEAD}]
        github = FakeReviewGitHub(dict(pull), approved, ["b/src/main/B.java"])
        self.assertEqual(self.run_review(github, enforce=True, tier="T2", extra_rules=owners), 0)

    def test_branch_waits_for_sonar_and_required_checks_to_report(self):
        repo = {"full_name": "micronaut-projects/x"}
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [], "requested_teams": [],
                "head": {"sha": HEAD, "repo": repo}, "base": {"ref": "5.0.x", "repo": repo}}
        github = FakeReviewGitHub(dict(pull), [ai_review()], ["a/src/main/A.java"], checks=[check("Java CI passed")])
        self.run_review(github, enforce=True)
        self.assertEqual(github.posts, [])
        github = FakeReviewGitHub(dict(pull), [ai_review()], ["a/src/main/A.java"],
                                  checks=[check("Java CI passed"), check("SonarCloud Code Analysis", app=SONAR)])
        self.run_review(github, enforce=True)
        self.assertEqual(len(github.posts), 1)
        # A fork gets no Sonar analysis on its own, so it does not wait for it.
        fork = dict(pull, head={"sha": HEAD, "repo": {"full_name": "someone/x"}})
        github = FakeReviewGitHub(fork, [ai_review()], ["a/src/main/A.java"], checks=[check("Java CI passed")])
        self.run_review(github, enforce=True)
        self.assertEqual(len(github.posts), 1)
        # A check the branch requires waits until it reports, such as the CLA.
        github = FakeReviewGitHub(dict(fork), [ai_review()], ["a/src/main/A.java"], checks=[check("Java CI passed")])
        github.paginate = lambda path: ([{"type": "required_status_checks", "parameters": {
            "required_status_checks": [{"context": "license/cla"}, {"context": "review-policy"}]}}]
            if path.startswith("rules/") else github.reviews)
        self.run_review(github, enforce=True)
        self.assertEqual(github.posts, [])

    def test_runs_sonar_reads_the_task_of_the_workflow(self):
        for workflow, expected in (
                ("run: ./gradlew sonar --continue", True),
                ("run: ./gradlew check sonarqube", True),
                ("run: gradle sonar", True),
                ("run: |\n  \"./gradlew\" sonar", True),
                ("run: ./gradlew sonar -x test && echo done", True),
                ("run: \"./gradlew sonar\"", True),
                ("run: '\"./gradlew\" sonar'", True),
                ("run: ./gradlew check sonar -x sonar", False),
                ("run: ./gradlew check -x sonar; ./gradlew sonar", True),
                ("run: ./gradlew check -x sonar", False),
                ("run: ./gradlew check && echo sonar", False),
                ("run: |\n  ./gradlew \\\n    :sonar", True),
                ("run: >-\n  ./gradlew\n  sonar", True),
                ("steps:\n  - name: Analyse\n    run: |\n      ./gradlew check\n\n      ./gradlew sonar\n    env: x", True),
                ("run: ./gradlew check", False),
                ("steps:\n  - run: ./gradlew check\n    name: Build without sonar", False),
                ("steps:\n  - name: Build without sonar\n    run: |\n      ./gradlew check\n      echo no sonar", False),
                ("run: ./gradlew check # sonar is disabled", False),
                ("# run: ./gradlew sonar\nrun: ./gradlew check", False),
                ("env:\n  SONAR_TOKEN: ${{ secrets.SONAR_TOKEN }}\nrun: ./gradlew check -Dsonar.skip=true", False)):
            github = FakeReviewGitHub({}, [], [], contents={".github/workflows/gradle.yml?ref=5.0.x": workflow})
            self.assertEqual(rt.runs_sonar(github, "5.0.x"), expected, workflow)
        # Unknown: wait.
        self.assertTrue(rt.runs_sonar(FakeReviewGitHub({}, [], []), "5.0.x"))

    def test_branch_without_a_sonar_step_waits_for_ci_only(self):
        repo = {"full_name": "micronaut-projects/x"}
        pull = {"user": {"login": "sdelamo"}, "requested_reviewers": [], "requested_teams": [],
                "head": {"sha": HEAD, "repo": repo}, "base": {"ref": "5.0.x", "repo": repo}}
        no_sonar = "run: ./gradlew check"
        ci, cla = check("build (17)"), [{"context": "license/cla", "state": "success"}]
        more = '[review]\nwait_for_checks = ["SonarCloud Code Analysis", "Other"]\n'
        for workflow, checks, rules, posts in (
                (no_sonar, [ci], None, 1),
                ("run: ./gradlew sonar --continue", [ci], None, 0),
                # CI has not started, or was skipped: nobody is asked yet.
                (no_sonar, [], None, 0),
                (no_sonar, [check("build (17)", conclusion="skipped")], None, 0),
                (no_sonar, [ci, check("build (21)", status="in_progress")], None, 0),
                # Other checks to wait for still count.
                (no_sonar, [ci], more, 0),
                (no_sonar, [ci, check("Other", app=1)], more, 1)):
            github = FakeReviewGitHub(dict(pull), [ai_review()], ["a/src/main/A.java"], checks=checks, statuses=cla,
                                      contents={".github/workflows/gradle.yml?ref=5.0.x": workflow})
            self.run_review(github, enforce=True, repository_rules_text=rules)
            self.assertEqual(len(github.posts), posts, (workflow, checks, rules))

    def test_rule_owners_replace_codeowners(self):
        policy = rt.review_rules({"review": {"owners": [{"paths": ["a/**"], "owners": ["x"]}]}})
        self.assertEqual(rt.owner_entries(policy, [("*", ["y"])]), [("a/**", ["x"])])
        self.assertEqual(rt.owner_entries(rt.review_rules({}), [("*", ["y"])]), [("*", ["y"])])
        for owners in ([{"paths": "a/**", "owners": ["x"]}], [{"paths": ["a/**"], "owners": ["org/team"]}],
                       [{"paths": [], "owners": ["x"]}], [{"paths": ["a/**"]}], [{"paths": ["a/**"], "owners": ["@"]}],
                       "x"):
            with self.assertRaises(ValueError, msg=owners):
                rt.review_rules({"review": {"owners": owners}})

    def test_result_file_carries_the_check_conclusion(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "result.json")
            os.environ["RISK_TIER_RESULT"] = path
            try:
                github = FakeReviewGitHub({"user": {"login": "x"}, "requested_reviewers": [], "requested_teams": []},
                                          [], ["a/src/main/A.java"])
                self.assertEqual(self.run_review(github, enforce=True, request=False), 1)
                with open(path) as result_file:
                    result = json.load(result_file)
            finally:
                os.environ.pop("RISK_TIER_RESULT", None)
        self.assertEqual(result["conclusion"], "pending")
        self.assertTrue(result["title"].startswith("Review policy not met yet: "), result["title"])
        self.assertIn("Risk tier: T1", result["summary"])

    def test_not_enforced_reports_only(self):
        github = FakeReviewGitHub({"user": {"login": "x"}, "requested_reviewers": [], "requested_teams": []},
                                  [], ["a/src/main/A.java"])
        self.assertEqual(self.run_review(github, enforce=False), 0)
        self.assertEqual(github.posts, [])


HEAD = "abc123"
SONAR = 198288


def check(name, status="completed", conclusion="success", app=15368):
    return {"id": len(name), "name": name, "status": status, "conclusion": conclusion, "app": {"id": app}}


def t0_pull(labels=("risk-tier: T0",), author="committer", draft=False, user_type="User"):
    return {"number": 7, "draft": draft, "user": {"login": author, "type": user_type},
            "labels": [{"name": name} for name in labels], "head": {"sha": HEAD}, "base": {"ref": "5.0.x"}}


def ai_review(state="APPROVED", commit=HEAD, login="cliponaut[bot]", body=""):
    return {"user": {"login": login, "type": "Bot"}, "state": state, "commit_id": commit, "body": body}


def t0_labelled(actor="github-actions[bot]"):
    return [{"event": "labeled", "label": {"name": "risk-tier: T0"}, "actor": {"login": actor}}]


def passed(*names, app=rt.GITHUB_ACTIONS_APP_ID):
    return [{"id": index, "name": name, "status": "completed", "conclusion": "success", "app": {"id": app}}
            for index, name in enumerate(names)]


GREEN = passed("review-policy", app=rt.CLIPONAUT_APP_ID) + passed("build (25)")


class SameChangesTest(unittest.TestCase):
    def github(self, files):
        github = rt.GitHub("token", "micronaut-projects/x")
        github.request = lambda method, path, data=None: ({"files": files[path.rsplit("...", 1)[1]]}, "")
        return github

    def test_clean_merge_keeps_the_changes(self):
        change = {"filename": "A.java", "status": "modified", "patch": "@@ -1,2 +1,3 @@\n a\n+b"}
        self.assertTrue(self.github({"old": [change], "new": [dict(change)]}).same_changes("old", "new", "5.0.x"))

    def test_moved_change_is_not_the_same(self):
        change = {"filename": "A.java", "status": "modified", "patch": "@@ -1,2 +1,3 @@\n a\n+b"}
        moved = dict(change, patch="@@ -10,2 +12,3 @@\n a\n+b")
        self.assertFalse(self.github({"old": [change], "new": [moved]}).same_changes("old", "new", "5.0.x"))

    def test_new_change_in_a_merge_is_seen(self):
        change = {"filename": "A.java", "status": "modified", "patch": "@@ -1,2 +1,3 @@\n a\n+b"}
        edited = {"filename": "A.java", "status": "modified", "patch": "@@ -1,2 +1,3 @@\n a\n+c"}
        extra = {"filename": "B.java", "status": "added", "patch": "@@ -0,0 +1 @@\n+x"}
        self.assertFalse(self.github({"old": [change], "new": [edited]}).same_changes("old", "new", "5.0.x"))
        self.assertFalse(self.github({"old": [change], "new": [change, extra]}).same_changes("old", "new", "5.0.x"))

    def test_binary_or_unreadable_is_not_the_same(self):
        binary = {"filename": "a.png", "status": "modified"}
        self.assertFalse(self.github({"old": [binary], "new": [binary]}).same_changes("old", "new", "5.0.x"))
        github = rt.GitHub("token", "micronaut-projects/x")

        def fail(method, path, data=None):
            raise rt.urllib.error.HTTPError(path, 404, "Not Found", {}, None)
        github.request = fail
        self.assertFalse(github.same_changes("old", "new", "5.0.x"))


class AiPassTest(unittest.TestCase):
    AI = ["cliponaut[bot]"]

    def ai_check(self, conclusion, status="completed", run_id=1, slug="cliponaut"):
        return {"id": run_id, "name": "AI review", "status": status, "conclusion": conclusion,
                "app": {"slug": slug}, "output": {"title": "Diff too large"}}

    def test_declined_review_needs_a_maintainer_in_every_tier(self):
        ai = rt.ai_unavailable([self.ai_check("neutral")], self.AI)
        self.assertTrue(ai["reviewed"])
        self.assertIn("Diff too large", ai["reason"])
        self.assertFalse(rt.review_verdict("T0", [], [], set(), set(), ai)[0])
        self.assertTrue(rt.review_verdict("T0", [], [], {"sdelamo"}, set(), ai)[0])
        self.assertFalse(rt.review_verdict("T1", [], [], set(), set(), ai)[0])
        self.assertTrue(rt.review_verdict("T1", [], [], {"sdelamo"}, set(), ai)[0])

    def test_only_a_finished_neutral_check_of_the_ai_reviewer_declines(self):
        self.assertIsNone(rt.ai_unavailable([], self.AI))
        self.assertIsNone(rt.ai_unavailable([self.ai_check("success")], self.AI))
        self.assertIsNone(rt.ai_unavailable([self.ai_check(None, status="in_progress")], self.AI))
        self.assertIsNone(rt.ai_unavailable([self.ai_check("neutral", slug="other")], self.AI))
        self.assertIsNone(rt.ai_unavailable([self.ai_check("neutral"), self.ai_check(None, "queued", 2)], self.AI))

    def test_no_review_waits(self):
        state = rt.ai_review_state([], self.AI, HEAD)
        self.assertFalse(state["reviewed"])
        self.assertIsNone(state["state"])

    def test_any_verdict_on_the_head_is_a_pass(self):
        for verdict in ("APPROVED", "CHANGES_REQUESTED", "COMMENTED"):
            state = rt.ai_review_state([ai_review(state=verdict)], self.AI, HEAD)
            self.assertTrue(state["reviewed"], verdict)
            self.assertEqual(state["state"], verdict)

    def test_last_verdict_counts_and_replies_or_dismissed_ones_do_not(self):
        state = rt.ai_review_state([ai_review(), ai_review(state="DISMISSED", commit="later")], self.AI, HEAD)
        self.assertEqual((state["reviewed"], state["state"]), (True, "APPROVED"))
        state = rt.ai_review_state([ai_review(), ai_review(state="COMMENTED", commit="old")], self.AI, HEAD)
        self.assertEqual((state["reviewed"], state["state"]), (True, "APPROVED"))
        state = rt.ai_review_state([ai_review(), ai_review(state="CHANGES_REQUESTED", commit="old")], self.AI, HEAD)
        self.assertFalse(state["reviewed"])
        state = rt.ai_review_state([ai_review(state="COMMENTED", commit="old"), ai_review(state="COMMENTED")], self.AI,
                                   HEAD)
        self.assertEqual((state["reviewed"], state["state"]), (True, "COMMENTED"))

    def test_earlier_commit_counts_only_when_merges_follow(self):
        self.assertFalse(rt.ai_review_state([ai_review(commit="old")], self.AI, HEAD)["reviewed"])
        self.assertTrue(rt.ai_review_state([ai_review(commit="old")], self.AI, HEAD,
                                           lambda commit: commit == "old")["reviewed"])

    def test_other_reviewers_are_not_the_ai_pass(self):
        reviews = [ai_review(login="copilot-pull-request-reviewer[bot]"),
                   {"user": {"login": "sdelamo"}, "state": "APPROVED", "commit_id": HEAD}]
        self.assertFalse(rt.ai_review_state(reviews, self.AI, HEAD)["reviewed"])

    def test_verdict_waits_for_ai_pass_on_every_tier(self):
        waiting = rt.ai_review_state([], self.AI, HEAD)
        for tier in rt.TIERS:
            self.assertFalse(rt.review_verdict(tier, ["README.md"], [], {"sdelamo"}, set(), waiting)[0], tier)

    def test_t0_needs_ai_or_maintainer_approval(self):
        verdict = lambda state, approvers=(): rt.review_verdict(
            "T0", ["README.md"], [], set(approvers), set(),
            rt.ai_review_state([ai_review(state=state)], self.AI, HEAD))[0]
        self.assertTrue(verdict("APPROVED"))
        self.assertFalse(verdict("COMMENTED"))
        self.assertFalse(verdict("CHANGES_REQUESTED"))
        self.assertTrue(verdict("CHANGES_REQUESTED", {"sdelamo"}))

    def test_unfinished_review_on_the_head_replaces_an_older_verdict(self):
        unfinished = ai_review("COMMENTED", body="AI review could not finish: the diff could not be read")
        state = rt.ai_review_state([ai_review(commit="older"), unfinished], self.AI, HEAD)
        self.assertTrue(state["reviewed"] and state["unavailable"])
        self.assertFalse(rt.review_verdict("T0", ["README.md"], [], set(), set(), state)[0])
        self.assertTrue(rt.review_verdict("T0", ["README.md"], [], {"sdelamo"}, set(), state)[0])
        # A verdict on the head still wins, and an unfinished review on an older commit covers nothing.
        self.assertEqual(rt.ai_review_state([unfinished, ai_review()], self.AI, HEAD)["state"], "APPROVED")
        older = ai_review("COMMENTED", commit="older", body="AI review could not finish: x")
        self.assertFalse(rt.ai_review_state([ai_review(commit="older"), older], self.AI, HEAD)["reviewed"])
        reply = ai_review("COMMENTED", body="Answered in the thread.")
        self.assertFalse(rt.ai_review_state([ai_review(commit="older"), reply], self.AI, HEAD)["reviewed"])

    def test_ai_change_request_does_not_block_t1(self):
        ai = rt.ai_review_state([ai_review(state="CHANGES_REQUESTED")], self.AI, HEAD)
        self.assertTrue(rt.review_verdict("T1", ["a/src/main/A.java"], [], {"sdelamo"}, set(), ai)[0])
        self.assertFalse(rt.review_verdict("T1", ["a/src/main/A.java"], [], set(), set(), ai)[0])

    def test_rules_require_the_ai_pass(self):
        policy = rt.review_rules(EMPTY)
        self.assertTrue(policy["require_ai_pass"])
        self.assertEqual(policy["ai_reviewers"], ["cliponaut[bot]"])
        with self.assertRaises(ValueError):
            rt.review_rules({"review": {"require_ai_pass": True, "ai_reviewers": []}})


def ai_check(conclusion="success", status="completed", run_id=500, name="AI review", slug="cliponaut", pulls=(7,)):
    return {"id": run_id, "name": name, "status": status, "conclusion": conclusion, "app": {"slug": slug, "id": 5956191},
            "pull_requests": [{"number": number} for number in pulls]}


class AiAuthoredTest(unittest.TestCase):
    AI = ["cliponaut[bot]"]
    NAMES = ["AI review"]

    def test_check_conclusion_is_the_verdict(self):
        self.assertEqual(rt.ai_check_state([ai_check()], self.AI, self.NAMES)["state"], "APPROVED")
        failed = rt.ai_check_state([ai_check("failure")], self.AI, self.NAMES)
        self.assertTrue(failed["blocking"])
        self.assertFalse(rt.ai_check_state([ai_check(None, "in_progress")], self.AI, self.NAMES)["reviewed"])
        self.assertFalse(rt.ai_check_state([], self.AI, self.NAMES)["reviewed"])
        self.assertTrue(rt.ai_check_state([ai_check("neutral")], self.AI, self.NAMES)["unavailable"])
        for conclusion in ("cancelled", "timed_out", "skipped", "stale"):
            state = rt.ai_check_state([ai_check(conclusion)], self.AI, self.NAMES)
            self.assertFalse(state["reviewed"] or state.get("blocking"), conclusion)

    def test_only_the_reviewer_app_and_named_checks_count(self):
        self.assertFalse(rt.ai_check_state([ai_check(slug="other")], self.AI, self.NAMES)["reviewed"])
        self.assertFalse(rt.ai_check_state([ai_check(name="build")], self.AI, self.NAMES)["reviewed"])
        newest = [ai_check("success", run_id=1), ai_check("failure", run_id=2)]
        self.assertEqual(rt.ai_check_state(newest, self.AI, self.NAMES)["state"], "CHANGES_REQUESTED")

    def test_failing_check_blocks_even_with_a_maintainer_approval(self):
        failed = rt.ai_check_state([ai_check("failure")], self.AI, self.NAMES)
        self.assertFalse(rt.review_verdict("T1", [], [], {"sdelamo"}, set(), failed)[0])
        passed = rt.ai_check_state([ai_check()], self.AI, self.NAMES)
        self.assertTrue(rt.review_verdict("T0", [], [], set(), set(), passed)[0])
        self.assertFalse(rt.review_verdict("T1", [], [], set(), set(), passed)[0])
        self.assertTrue(rt.review_verdict("T1", [], [], {"sdelamo"}, set(), passed)[0])

    def test_t0_pull_request_by_the_reviewer_merges_after_its_check(self):
        pull = t0_pull(author="cliponaut[bot]", user_type="Bot")
        verdict = lambda runs, reviews=(): rt.t0_merge_verdict(pull, ["docs/a.adoc"], list(reviews), runs, [], [],
                                                                EMPTY, lambda login: False, t0_labelled())
        self.assertEqual(verdict(GREEN + [ai_check()])[0], "merge")
        self.assertEqual(verdict(GREEN + [ai_check("failure")])[0], "waiting")
        self.assertEqual(verdict(GREEN)[0], "waiting")
        # The global rules name only "AI review": the retired check name approves nothing.
        self.assertEqual(verdict(GREEN + [ai_check(name="AI first pass")])[0], "waiting")
        blocked = [{"user": {"login": "sdelamo", "type": "User"}, "state": "CHANGES_REQUESTED", "commit_id": HEAD}]
        self.assertEqual(verdict(GREEN + [ai_check()], blocked)[0], "skip")

    def test_check_must_belong_to_this_pull_request_alone(self):
        shared = rt.ai_check_state([ai_check(pulls=(7, 8))], self.AI, self.NAMES, 7)
        self.assertTrue(shared["unavailable"])
        self.assertIsNone(shared["state"])
        self.assertTrue(rt.ai_check_state([ai_check(pulls=())], self.AI, self.NAMES, 7)["unavailable"])
        self.assertEqual(rt.ai_check_state([ai_check()], self.AI, self.NAMES, 7)["state"], "APPROVED")
        pull = t0_pull(author="cliponaut[bot]", user_type="Bot")
        state = rt.t0_merge_verdict(pull, ["docs/a.adoc"], [], GREEN + [ai_check(pulls=(7, 8))], [], [], EMPTY,
                                    lambda login: False, t0_labelled())
        self.assertEqual(state[0], "waiting")

    def test_other_bots_still_do_not_auto_merge(self):
        pull = t0_pull(author="renovate[bot]", user_type="Bot")
        state = rt.t0_merge_verdict(pull, ["docs/a.adoc"], [], GREEN + [ai_check()], [], [], EMPTY,
                                    lambda login: True, t0_labelled())
        self.assertEqual(state[0], "skip")


class ChecksVerdictTest(unittest.TestCase):
    @staticmethod
    def run_of(run_id, name, conclusion, status="completed"):
        return {"id": run_id, "name": name, "app": {"id": 1}, "status": status, "conclusion": conclusion}

    def test_cancelled_checks_are_not_called_failed(self):
        runs = [self.run_of(1, "a", "failure"), self.run_of(2, "b", "cancelled")]
        self.assertEqual(rt.checks_verdict(runs, [], set()), ("failed", "a failed, and 1 other check was cancelled"))
        runs = [self.run_of(1, "a", "cancelled"), self.run_of(2, "b", "cancelled")]
        self.assertEqual(rt.checks_verdict(runs, [], set()), ("failed", "a, b were cancelled"))

    def test_a_cancelled_run_is_counted_beside_a_failed_one_of_the_same_name(self):
        runs = [self.run_of(1, "build", "failure"), dict(self.run_of(2, "build", "cancelled"), app={"id": 2})]
        self.assertEqual(rt.checks_verdict(runs, [], set()),
                         ("failed", "build failed, and 1 other check was cancelled"))

    def test_a_rerun_replaces_a_cancelled_run(self):
        runs = [self.run_of(1, "a", "cancelled"), self.run_of(2, "a", "success")]
        self.assertEqual(rt.checks_verdict(runs, [], set()), ("passed", "every check passed"))

    def test_long_lists_are_shortened(self):
        runs = [self.run_of(index, f"c{index}", None, status="in_progress") for index in range(8)]
        self.assertEqual(rt.checks_verdict(runs, [], set()),
                         ("waiting", "c0, c1, c2, c3, c4 and 3 more still running"))


class AutomergeTest(unittest.TestCase):
    def verdict(self, pull_request=None, paths=("docs/a.adoc",), reviews=None, runs=None, statuses=(), required=(),
                writers=("committer", "sdelamo"), events=None):
        return rt.t0_merge_verdict(pull_request or t0_pull(), list(paths),
                                   [ai_review()] if reviews is None else reviews, GREEN if runs is None else runs,
                                   list(statuses), list(required), EMPTY, lambda login: login in writers,
                                   t0_labelled() if events is None else events)

    def test_t0_label_must_come_from_the_check_or_another_maintainer(self):
        self.assertEqual(self.verdict(events=t0_labelled("committer"))[0], "skip")
        self.assertEqual(self.verdict(events=t0_labelled("outsider"))[0], "skip")
        self.assertEqual(self.verdict(events=[])[0], "skip")
        self.assertEqual(self.verdict(events=t0_labelled("sdelamo"))[0], "merge")
        self.assertEqual(self.verdict(events=t0_labelled("sdelamo") + t0_labelled("committer"))[0], "skip")

    def test_required_check_must_come_from_its_app(self):
        forged = GREEN + passed("Java CI passed", app=999)
        self.assertEqual(self.verdict(runs=forged, required=[("Java CI passed", rt.GITHUB_ACTIONS_APP_ID)])[0],
                         "waiting")
        self.assertEqual(self.verdict(runs=GREEN + passed("Java CI passed"),
                                      required=[("Java CI passed", rt.GITHUB_ACTIONS_APP_ID)])[0], "merge")
        self.assertEqual(self.verdict(runs=passed("build (25)") + passed("review-policy", app=999))[0], "waiting")
        # The policy check comes from the Cliponaut app now: an Actions job of the same name does not count.
        self.assertEqual(self.verdict(runs=passed("review-policy", "build (25)"))[0], "waiting")
        self.assertEqual(self.verdict(statuses=[{"context": "license/cla", "state": "success"}],
                                      required=[("license/cla", None)])[0], "merge")

    def test_the_review_status_of_the_app_counts(self):
        runs = passed("build (25)")
        status = {"context": rt.REVIEW_STATUS_CONTEXT, "state": "success", "creator": {"login": "cliponaut[bot]"}}
        self.assertEqual(self.verdict(runs=runs, statuses=[status],
                                      required=[(rt.REVIEW_STATUS_CONTEXT, rt.CLIPONAUT_APP_ID)])[0], "merge")
        forged = dict(status, creator={"login": "someone"})
        self.assertEqual(self.verdict(runs=runs, statuses=[forged])[0], "waiting")
        self.assertEqual(self.verdict(runs=runs, statuses=[dict(status, state="pending")])[0], "waiting")

    def test_the_review_status_wins_over_an_older_check_run(self):
        pending = {"context": rt.REVIEW_STATUS_CONTEXT, "state": "pending", "creator": {"login": "cliponaut[bot]"}}
        self.assertEqual(self.verdict(statuses=[pending]), ("waiting", f"{rt.REVIEW_STATUS_CONTEXT} not met yet"))

    def test_policy_checks_must_succeed_not_skip(self):
        skipped = [dict(run, conclusion="skipped") if run["name"] == "review-policy" else run for run in GREEN]
        self.assertEqual(self.verdict(runs=skipped)[0], "skip")
        neutral = [dict(run, conclusion="neutral") if run["name"] == "review-policy" else run for run in GREEN]
        self.assertEqual(self.verdict(runs=neutral)[0], "skip")
        other = GREEN + [{"id": 50, "name": "native", "status": "completed", "conclusion": "skipped",
                          "app": {"id": rt.GITHUB_ACTIONS_APP_ID}}]
        self.assertEqual(self.verdict(runs=other)[0], "merge")

    def test_author_needs_write_even_when_listed_as_maintainer(self):
        state = rt.t0_merge_verdict(t0_pull(author="sdelamo"), ["docs/a.adoc"], [ai_review()], GREEN, [], [], EMPTY,
                                    lambda login: True, t0_labelled(), has_write=lambda login: False)
        self.assertEqual(state[0], "skip")

    def test_runs_of_other_apps_do_not_hide_a_failure(self):
        runs = GREEN + [{"id": 1, "name": "build", "status": "completed", "conclusion": "failure", "app": {"id": 1}},
                        {"id": 2, "name": "build", "status": "completed", "conclusion": "success", "app": {"id": 2}}]
        self.assertEqual(self.verdict(runs=runs)[0], "skip")
        runs = GREEN + [{"id": 9, "name": "license/cla", "status": "completed", "conclusion": "failure"}]
        self.assertEqual(self.verdict(runs=runs, statuses=[{"context": "license/cla", "state": "success"}])[0], "skip")

    def test_rules_have_pilot_repositories(self):
        self.assertEqual(EMPTY["automerge"]["repositories"], ["*"])
        self.assertEqual(EMPTY["automerge"]["merge_method"], "squash")

    def test_invalid_automerge_rules_fail(self):
        with self.assertRaises(ValueError):
            rt.validate_rules(rt.merge_rules(EMPTY, {"automerge": {"merge_method": "fast-forward"}}))
        with self.assertRaises(ValueError):
            rt.validate_rules(rt.merge_rules(EMPTY, {"automerge": {"repositories": "micronaut-core"}}))

    def test_merges_approved_green_t0(self):
        state, reason = self.verdict()
        self.assertEqual(state, "merge", reason)

    def test_other_tiers_and_mixed_labels_are_skipped(self):
        self.assertEqual(self.verdict(t0_pull(labels=("risk-tier: T1",)))[0], "skip")
        self.assertEqual(self.verdict(t0_pull(labels=("risk-tier: T0", "risk-tier: T2")))[0], "skip")
        self.assertEqual(self.verdict(t0_pull(labels=()))[0], "skip")

    def test_drafts_bots_and_outside_authors_are_skipped(self):
        self.assertEqual(self.verdict(t0_pull(draft=True))[0], "skip")
        self.assertEqual(self.verdict(t0_pull(author="renovate[bot]", user_type="Bot"))[0], "skip")
        self.assertEqual(self.verdict(t0_pull(author="micronaut-build"), writers=("micronaut-build",))[0], "skip")
        self.assertEqual(self.verdict(t0_pull(author="outsider"))[0], "skip")

    def test_protected_paths_never_merge(self):
        for path in (".github/workflows/gradle.yml", "gradle/wrapper/gradle-wrapper.properties", "settings.gradle.kts",
                     ".github/risk-tiers.toml"):
            self.assertEqual(self.verdict(paths=("docs/a.adoc", path))[0], "skip", path)

    def test_needs_ai_approval_of_head_commit(self):
        self.assertEqual(self.verdict(reviews=[]), ("waiting", "no AI reviewer has approved it"))
        self.assertEqual(self.verdict(reviews=[ai_review(state="COMMENTED")])[0], "waiting")
        self.assertEqual(self.verdict(reviews=[ai_review(commit="old")]),
                         ("waiting", "the AI reviewer approved an earlier commit"))
        self.assertEqual(self.verdict(reviews=[ai_review(), ai_review(state="CHANGES_REQUESTED")])[0], "waiting")
        self.assertEqual(self.verdict(reviews=[ai_review(state="CHANGES_REQUESTED", commit="old"), ai_review()])[0],
                         "merge")
        self.assertEqual(self.verdict(reviews=[ai_review(), ai_review(state="COMMENTED")])[0], "merge")

    def test_approval_from_other_bots_or_people_is_not_the_ai_pass(self):
        self.assertEqual(self.verdict(reviews=[ai_review(login="copilot-pull-request-reviewer[bot]")])[0], "waiting")
        self.assertEqual(self.verdict(reviews=[{"user": {"login": "sdelamo"}, "state": "APPROVED",
                                                "commit_id": HEAD}])[0], "waiting")

    def test_maintainer_change_request_blocks(self):
        reviews = [ai_review(), {"user": {"login": "sdelamo"}, "state": "CHANGES_REQUESTED", "commit_id": HEAD}]
        self.assertEqual(self.verdict(reviews=reviews), ("skip", "changes requested by sdelamo"))
        reviews = [ai_review(), {"user": {"login": "outsider"}, "state": "CHANGES_REQUESTED", "commit_id": HEAD}]
        self.assertEqual(self.verdict(reviews=reviews)[0], "skip")

    def test_checks_must_all_pass(self):
        runs = GREEN + [{"id": 9, "name": "native", "status": "in_progress", "conclusion": None}]
        self.assertEqual(self.verdict(runs=runs), ("waiting", "native still running"))
        runs = GREEN + [{"id": 9, "name": "native", "status": "completed", "conclusion": "failure"}]
        self.assertEqual(self.verdict(runs=runs), ("skip", "native failed"))
        self.assertEqual(self.verdict(statuses=[{"context": "license/cla", "state": "pending"}])[0], "waiting")
        self.assertEqual(self.verdict(statuses=[{"context": "license/cla", "state": "failure"}])[0], "skip")
        self.assertEqual(self.verdict(statuses=[{"context": "license/cla", "state": "success"}])[0], "merge")

    def test_newest_run_of_a_check_counts(self):
        runs = GREEN + [{"id": 10, "name": "build (25)", "status": "completed", "conclusion": "failure",
                         "app": {"id": rt.GITHUB_ACTIONS_APP_ID}}]
        self.assertEqual(self.verdict(runs=runs)[0], "skip")
        runs = [{"id": -1, "name": "build (25)", "status": "completed", "conclusion": "failure",
                 "app": {"id": rt.GITHUB_ACTIONS_APP_ID}}] + GREEN
        self.assertEqual(self.verdict(runs=runs)[0], "merge")

    def test_required_and_tier_checks_must_have_run(self):
        self.assertEqual(self.verdict(required=[("Java CI passed", None)]),
                         ("waiting", "Java CI passed not reported yet"))
        self.assertEqual(self.verdict(runs=passed("build (25)")), ("waiting", "review-policy not reported yet"))


ORG_REPOSITORIES = [{"name": "micronaut-core"}, {"name": "micronaut-views"}, {"name": "micronaut-old", "archived": True}]
ORG_ACTIVE = 2


class FakeAutomergeGitHub:
    def __init__(self, pulls, reviews, runs, files=("docs/a.adoc",), merge_error=None, classic=("Java CI passed",),
                 run_pages=1, statuses=(), permission_error=None, fresh=None):
        self.pulls, self.reviews, self.runs, self.files, self.merge_error = pulls, reviews, runs, files, merge_error
        self.classic, self.run_pages, self.statuses = classic, run_pages, list(statuses)
        self.listed = []
        self.permission_error, self.fresh = permission_error, fresh
        self.merges = []

    def events(self, number):
        return t0_labelled()

    def same_changes(self, reviewed, head, base):
        return False

    def paginate(self, path):
        if "/orgs/" in path:
            return ORG_REPOSITORIES
        if path.startswith("pulls?"):
            return self.pulls
        if path.endswith("/reviews"):
            return self.reviews
        return [{"type": "required_status_checks",
                 "parameters": {"required_status_checks": [{"context": "build (25)"}]}}]

    def request(self, method, path, data=None):
        if method == "PUT":
            if self.merge_error:
                raise self.merge_error
            self.merges.append((path, data))
            return {"merged": True}, ""
        if "/check-runs?" in path:
            page = int(path.rsplit("page=", 1)[1])
            size = -(-len(self.runs) // self.run_pages)
            return {"total_count": len(self.runs), "check_runs": self.runs[(page - 1) * size:page * size]}, ""
        if path.endswith("protection/required_status_checks"):
            if self.classic is None:
                import urllib.error
                raise urllib.error.HTTPError(path, 404, "Not Found", {}, None)
            return {"contexts": list(self.classic)}, ""
        if "/permission" in path:
            if self.permission_error:
                raise self.permission_error
            return {"role_name": "write" if "committer" in path else "read"}, ""
        if "/status?" in path:
            page = int(path.rsplit("page=", 1)[1])
            # The combined status leaves out who set each status.
            entries = [{key: value for key, value in status.items() if key != "creator"} for status in self.statuses]
            return {"total_count": len(entries), "statuses": entries[(page - 1) * 100:page * 100]}, ""
        if "/statuses?" in path:
            listed = list(self.listed) + list(reversed(self.statuses))
            page = int(path.rsplit("page=", 1)[1])
            return listed[(page - 1) * 100:page * 100], ""
        if path.startswith("pulls/"):
            return (self.fresh or self.pulls[0]), ""
        raise AssertionError(path)

    def changed_files(self, number):
        return [{"filename": name} for name in self.files]

    def permission(self, login):
        return "write" if login == "committer" else "read"


class AutomergeRepositoryTest(unittest.TestCase):
    def test_names_and_patterns(self):
        self.assertTrue(rt.automerge_repository("micronaut-views", ["*"]))
        self.assertTrue(rt.automerge_repository("micronaut-core", ["micronaut-core"]))
        self.assertFalse(rt.automerge_repository("micronaut-views", ["micronaut-core", "micronaut-data*"]))
        self.assertTrue(rt.automerge_repository("micronaut-data-security", ["micronaut-data*"]))


class RunAutomergeTest(unittest.TestCase):
    def run_automerge(self, github, dry_run=False, extra=()):
        original, rt.GitHub = rt.GitHub, lambda *args: github
        environment = dict(os.environ)
        os.environ.pop("GITHUB_STEP_SUMMARY", None)
        try:
            args = ["--rules", _GLOBAL, "automerge"] + (["--dry-run"] if dry_run else []) + list(extra)
            return rt.main(args)
        finally:
            rt.GitHub = original
            os.environ.clear()
            os.environ.update(environment)

    def test_merges_with_head_sha_in_every_pilot_repository(self):
        github = FakeAutomergeGitHub([t0_pull(), t0_pull(labels=("risk-tier: T1",))], [ai_review()],
                                     GREEN + passed("Java CI passed"))
        self.assertEqual(self.run_automerge(github), 0)
        self.assertEqual(len(github.merges), ORG_ACTIVE)
        self.assertEqual(github.merges[0], ("pulls/7/merge", {"sha": HEAD, "merge_method": "squash"}))

    def test_one_pull_request_of_one_listed_repository(self):
        pull = dict(t0_pull(), state="open")
        github = FakeAutomergeGitHub([pull], [ai_review()], GREEN + passed("Java CI passed"))
        self.assertEqual(self.run_automerge(github, extra=["--repository", "micronaut-core", "--number", "7"]), 0)
        self.assertEqual(github.merges, [("pulls/7/merge", {"sha": HEAD, "merge_method": "squash"})])
        github = FakeAutomergeGitHub([pull], [ai_review()], GREEN + passed("Java CI passed"))
        self.assertEqual(self.run_automerge(github, extra=["--repository", "micronaut-views", "--number", "7"]), 0)
        self.assertEqual(github.merges, [("pulls/7/merge", {"sha": HEAD, "merge_method": "squash"})])
        github = FakeAutomergeGitHub([dict(pull, state="closed")], [ai_review()], GREEN + passed("Java CI passed"))
        self.assertEqual(self.run_automerge(github, extra=["--repository", "micronaut-core", "--number", "7"]), 0)
        self.assertEqual(github.merges, [])

    def test_reads_who_set_the_review_status(self):
        status = {"context": rt.REVIEW_STATUS_CONTEXT, "state": "success", "creator": {"login": "cliponaut[bot]"}}
        github = FakeAutomergeGitHub([t0_pull()], [ai_review()], passed("build (25)") + passed("Java CI passed"),
                                     statuses=[status])
        statuses = rt.commit_statuses(github, "head")
        self.assertEqual(statuses[0]["creator"], {"login": "cliponaut[bot]"})
        self.assertEqual(rt.review_policy_state([], statuses)[0], "passed")
        github = FakeAutomergeGitHub([t0_pull()], [ai_review()], [], statuses=[dict(status, creator={"login": "x"})])
        self.assertEqual(rt.review_policy_state([], rt.commit_statuses(github, "head"))[0], "waiting")
        # The newest review status is on page 11 of the list, behind 1000 newer statuses of other contexts.
        github = FakeAutomergeGitHub([t0_pull()], [ai_review()], [], statuses=[status])
        github.listed = [{"context": "license/cla", "state": "success"}] * 1000
        self.assertEqual(rt.review_policy_state([], rt.commit_statuses(github, "head"))[0], "passed")

    def test_a_review_status_set_by_someone_else_never_falls_back_to_the_old_check(self):
        forged = {"context": rt.REVIEW_STATUS_CONTEXT, "state": "success", "creator": {"login": "someone"}}
        self.assertEqual(rt.review_policy_state(GREEN, [forged]),
                         ("waiting", f"{rt.REVIEW_STATUS_CONTEXT} not set by the app"))

    def test_classic_required_check_must_run(self):
        github = FakeAutomergeGitHub([t0_pull()], [ai_review()], GREEN)
        self.assertEqual(self.run_automerge(github), 0)
        self.assertEqual(github.merges, [])
        github = FakeAutomergeGitHub([t0_pull()], [ai_review()], GREEN, classic=None)
        self.assertEqual(self.run_automerge(github), 0)
        self.assertEqual(len(github.merges), ORG_ACTIVE)

    def test_reads_every_page_of_check_runs(self):
        runs = GREEN + passed("Java CI passed") + [{"id": 99, "name": "native", "status": "completed",
                                                    "conclusion": "failure"}]
        github = FakeAutomergeGitHub([t0_pull()], [ai_review()], runs, run_pages=3)
        self.assertEqual(self.run_automerge(github), 0)
        self.assertEqual(github.merges, [])

    def test_reads_every_page_of_statuses(self):
        statuses = [{"context": f"s{index}", "state": "success"} for index in range(120)]
        statuses[110]["state"] = "failure"
        github = FakeAutomergeGitHub([t0_pull()], [ai_review()], GREEN + passed("Java CI passed"), statuses=statuses)
        self.assertEqual(self.run_automerge(github), 0)
        self.assertEqual(github.merges, [])

    def test_unreadable_permission_leaves_it_open(self):
        import urllib.error
        error = urllib.error.HTTPError("u", 502, "Bad Gateway", {}, None)
        github = FakeAutomergeGitHub([t0_pull()], [ai_review()], GREEN + passed("Java CI passed"),
                                     permission_error=error)
        self.assertEqual(self.run_automerge(github), 1)
        self.assertEqual(github.merges, [])

    def test_check_failing_just_before_merge_waits(self):
        github = FakeAutomergeGitHub([t0_pull()], [ai_review()], GREEN + passed("Java CI passed"))
        reads = []
        request = github.request

        def flaky(method, path, data=None):
            if "/check-runs?" in path:
                reads.append(path)
                if len(reads) > 1:
                    failing = GREEN + passed("Java CI passed") + [{"id": 99, "name": "native", "status": "completed",
                                                                   "conclusion": "failure", "app": {"id": 1}}]
                    return {"total_count": len(failing), "check_runs": failing}, ""
            return request(method, path, data)
        github.request = flaky
        self.assertEqual(self.run_automerge(github), 0)
        self.assertEqual(github.merges, [])
        self.assertGreater(len(reads), 1)

    def test_raised_tier_just_before_merge_waits(self):
        github = FakeAutomergeGitHub([t0_pull()], [ai_review()], GREEN + passed("Java CI passed"),
                                     fresh=t0_pull(labels=("risk-tier: T1",)))
        self.assertEqual(self.run_automerge(github), 0)
        self.assertEqual(github.merges, [])

    def test_unexpected_error_is_reported_and_others_continue(self):
        github = FakeAutomergeGitHub([{"number": 1, "labels": [{"name": "risk-tier: T0"}]}], [], GREEN)
        self.assertEqual(self.run_automerge(github), 1)

    def test_dry_run_merges_nothing(self):
        github = FakeAutomergeGitHub([t0_pull()], [ai_review()], GREEN + passed("Java CI passed"))
        self.assertEqual(self.run_automerge(github, dry_run=True), 0)
        self.assertEqual(github.merges, [])

    def test_waits_without_ai_approval(self):
        github = FakeAutomergeGitHub([t0_pull()], [], GREEN)
        self.assertEqual(self.run_automerge(github), 0)
        self.assertEqual(github.merges, [])

    def test_refused_merge_leaves_it_open(self):
        import urllib.error
        error = urllib.error.HTTPError("u", 405, "Method Not Allowed", {}, None)
        github = FakeAutomergeGitHub([t0_pull()], [ai_review()], GREEN + passed("Java CI passed"), merge_error=error)
        self.assertEqual(self.run_automerge(github), 0)
        error = urllib.error.HTTPError("u", 500, "Server Error", {}, None)
        github = FakeAutomergeGitHub([t0_pull()], [ai_review()], GREEN + passed("Java CI passed"), merge_error=error)
        self.assertEqual(self.run_automerge(github), 1)


def comment(login, body, at, path=None, user_type="User"):
    item = {"user": {"login": login, "type": user_type}, "body": body, "created_at": at}
    if path:
        item["path"] = path
    return item


def review(login, state, at, body="", user_type="User"):
    return {"user": {"login": login, "type": user_type}, "state": state, "body": body, "submitted_at": at,
            "commit_id": HEAD}


class Kpi2Test(unittest.TestCase):
    AI = ["cliponaut[bot]"]
    PULL = {"user": {"login": "author"}, "title": "Fix it"}

    def test_no_ai_review_does_not_count(self):
        reviews = [review("sdelamo", "APPROVED", "2026-12-01T10:00:00Z", "LGTM")]
        self.assertIsNone(rt.review_conversation(self.PULL, reviews, [], self.AI, EMPTY))

    def test_only_comments_by_people_after_the_first_ai_review(self):
        reviews = [review("sdelamo", "COMMENTED", "2026-12-01T09:00:00Z", "before the AI"),
                   review("cliponaut[bot]", "CHANGES_REQUESTED", "2026-12-01T10:00:00Z", "Null check missing",
                          "Bot"),
                   review("yawkat", "CHANGES_REQUESTED", "2026-12-01T11:00:00Z", "This races"),
                   review("author", "COMMENTED", "2026-12-01T12:00:00Z", "Fixed")]
        comments = [comment("cliponaut[bot]", "Here", "2026-12-01T10:00:01Z", "A.java", "Bot"),
                    comment("dstepanov", "Wrong default", "2026-12-01T11:30:00Z", "B.java"),
                    comment("renovate[bot]", "noise", "2026-12-01T11:40:00Z", user_type="Bot"),
                    comment("graemerocher", "", "2026-12-01T11:50:00Z")]
        conversation = rt.review_conversation(self.PULL, reviews, comments, self.AI, EMPTY)
        self.assertEqual(conversation["ai"], ["[2026-12-01T10:00:00Z] Null check missing",
                                              "[2026-12-01T10:00:01Z] A.java: Here"])
        self.assertEqual(conversation["human"], ["[2026-12-01T11:00:00Z] This races",
                                                 "[2026-12-01T11:30:00Z] B.java: Wrong default"])

    def test_later_ai_comment_keeps_its_time(self):
        reviews = [review("cliponaut[bot]", "COMMENTED", "2026-12-01T10:00:00Z", "Looks fine", "Bot"),
                   review("yawkat", "CHANGES_REQUESTED", "2026-12-01T11:00:00Z", "This races"),
                   review("cliponaut[bot]", "CHANGES_REQUESTED", "2026-12-01T12:00:00Z", "This races", "Bot")]
        conversation = rt.review_conversation(self.PULL, reviews, [], self.AI, EMPTY)
        self.assertEqual(conversation["ai"][-1], "[2026-12-01T12:00:00Z] This races")
        self.assertLess(conversation["human"][0], conversation["ai"][-1])
        self.assertIn("no AI reviewer comment made before it", rt.KPI2_INSTRUCTIONS)

    def test_fit_keeps_main_ai_review_and_last_comment(self):
        state = rt.fit_conversation("t", {"ai": ["a" * 50, "b" * 50], "human": ["c" * 50, "d" * 50]}, limit=250)
        self.assertLessEqual(len(json.dumps(state)), 250)
        self.assertEqual(state["ai_reviewer_comments"], ["a" * 50])
        self.assertIn("d" * 50, state["comments_by_people_after_the_ai_review"])

    def test_fit_cuts_long_comments(self):
        state = rt.fit_conversation("t", {"ai": ["a" * 10], "human": ["x" * 90000]})
        self.assertLessEqual(len(json.dumps(state)), rt.JEV_MAX_STATE)
        self.assertTrue(state["comments_by_people_after_the_ai_review"][0].endswith("[cut]"))

    def test_ask_correctness(self):
        sent = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({"answers": {"correctness": {"type": "noul", "noul": 0.8}}}).encode()

        def opener(request, timeout):
            sent["body"] = json.loads(request.data)
            return Response()

        self.assertEqual(rt.ask_correctness({"title": "t"}, "key", EMPTY, opener=opener), 0.8)
        self.assertEqual(sent["body"]["questions"]["correctness"]["type"], "noul")
        with self.assertRaises(RuntimeError):
            rt.ask_correctness({}, None, EMPTY)

    def test_summary_shares_by_tier(self):
        results = [{"url": "u1", "tier": "T1", "ai_pass": True, "finding": True, "probability": 0.9},
                   {"url": "u2", "tier": "T1", "ai_pass": True, "finding": False, "probability": 0.1},
                   {"url": "u3", "tier": "T2", "ai_pass": True, "finding": False, "probability": 0.0},
                   {"url": "u4", "tier": None, "ai_pass": False, "finding": False, "probability": 0.0}]
        text = rt.kpi2_summary(results)
        self.assertIn("| All tiers | 3 | 1 | 33.3% |", text)
        self.assertIn("| T1 | 2 | 1 | 50.0% |", text)
        self.assertIn("| T0 | 0 | 0 | n/a |", text)
        self.assertIn("- u1 (T1, 0.90)", text)

    def test_invalid_threshold_fails(self):
        with self.assertRaises(ValueError):
            rt.validate_rules(rt.merge_rules(EMPTY, {"kpi": {"correctness_at": 2}}))
        self.assertEqual(EMPTY["kpi"]["correctness_at"], 0.5)


class FakeKpiGitHub:
    def __init__(self, items, reviews, comments):
        self.items, self.reviews, self.comments = items, reviews, comments

    def request(self, method, path, data=None):
        return {"items": self.items if path.endswith("&page=1") else []}, ""

    def paginate(self, path):
        if path.endswith("/reviews"):
            return self.reviews
        return self.comments if path.startswith("issues/") else []


class RunKpi2Test(unittest.TestCase):
    def run_kpi2(self, github, asked, extra=()):
        import tempfile
        original, rt.GitHub = rt.GitHub, lambda *args: github
        ask, rt.ask_correctness = rt.ask_correctness, lambda state, key, rules: asked.append(state) or 0.7
        sleep, rt.time.sleep = rt.time.sleep, lambda seconds: None
        environment = dict(os.environ)
        os.environ.pop("GITHUB_STEP_SUMMARY", None)
        with tempfile.TemporaryDirectory() as directory:
            output = os.path.join(directory, "kpi2.json")
            try:
                rt.main(["--rules", _GLOBAL, "kpi2", "--since", "2026-12-01", "--until", "2026-12-01",
                         "--output", output] + list(extra))
                with open(output) as output_file:
                    return json.load(output_file)
            finally:
                rt.GitHub, rt.ask_correctness, rt.time.sleep = original, ask, sleep
                os.environ.clear()
                os.environ.update(environment)

    ITEMS = [{"number": 1, "title": "Fix", "html_url": "u1", "user": {"login": "author"},
              "repository_url": "https://api.github.com/repos/micronaut-projects/micronaut-core",
              "labels": [{"name": "risk-tier: T1"}]},
             {"number": 2, "title": "Bump", "html_url": "u2", "user": {"login": "renovate[bot]", "type": "Bot"},
              "repository_url": "https://api.github.com/repos/micronaut-projects/micronaut-core", "labels": []}]
    REVIEWS = [review("cliponaut[bot]", "COMMENTED", "2026-12-01T10:00:00Z", "Looks fine", "Bot"),
               review("yawkat", "CHANGES_REQUESTED", "2026-12-01T11:00:00Z", "This races")]

    def test_classifies_people_comments_after_ai_pass_and_skips_bots(self):
        asked = []
        results = self.run_kpi2(FakeKpiGitHub(self.ITEMS, self.REVIEWS, []), asked)
        self.assertEqual(len(results), 1)
        self.assertEqual((results[0]["tier"], results[0]["ai_pass"], results[0]["finding"]), ("T1", True, True))
        self.assertEqual(asked[0]["comments_by_people_after_the_ai_review"], ["[2026-12-01T11:00:00Z] This races"])

    def test_no_jev_only_counts(self):
        asked = []
        results = self.run_kpi2(FakeKpiGitHub(self.ITEMS, self.REVIEWS, []), asked, ["--no-jev"])
        self.assertEqual(asked, [])
        self.assertEqual(results[0]["comments_after_ai"], 1)
        summary = rt.kpi2_summary(results, measured=False)
        self.assertIn("| All tiers | 1 | 1 | not measured |", summary)
        self.assertNotIn("0.0%", summary)

    def test_searches_public_repositories_only(self):
        github = FakeKpiGitHub(self.ITEMS, self.REVIEWS, [])
        searched = []
        request = github.request
        github.request = lambda method, path, data=None: searched.append(path) or request(method, path, data)
        self.run_kpi2(github, [])
        self.assertTrue(searched and all("is%3Apublic" in path for path in searched))

    def test_conversation_comments_count(self):
        asked = []
        comments = [comment("yawkat", "This breaks null handling", "2026-12-01T11:00:00Z")]
        results = self.run_kpi2(FakeKpiGitHub(self.ITEMS, self.REVIEWS[:1], comments), asked)
        self.assertEqual(asked[0]["comments_by_people_after_the_ai_review"],
                         ["[2026-12-01T11:00:00Z] This breaks null handling"])

    def test_unreadable_pull_request_is_reported_not_fatal(self):
        class Broken(FakeKpiGitHub):
            def paginate(self, path):
                raise rt.urllib.error.HTTPError(path, 403, "Forbidden", {}, None)
        results = self.run_kpi2(Broken(self.ITEMS, [], []), [])
        self.assertIn("error", results[0])
        self.assertIn("could not be read", rt.kpi2_summary(results))

    def test_no_comments_after_ai_is_no_finding_without_asking(self):
        asked = []
        results = self.run_kpi2(FakeKpiGitHub(self.ITEMS, self.REVIEWS[:1], []), asked)
        self.assertEqual(asked, [])
        self.assertFalse(results[0]["finding"])



class FakeEventGitHub:
    def __init__(self, reviews, author_permission="write"):
        self.reviews, self.author_permission = reviews, author_permission
        self.added, self.removed = [], []

    def events(self, number):
        return []

    def paginate(self, path):
        return self.reviews if path.endswith("/reviews") else []

    def changed_files(self, number):
        return [{"filename": "settings.gradle.kts"}, {"filename": "plugins/src/main/java/Develocity.java"}]

    def permission(self, login):
        return self.author_permission

    def same_changes(self, reviewed, head, base):
        return False

    def label_exists(self, name):
        return True

    def add_label(self, number, name):
        self.added.append(name)

    def remove_label(self, number, name):
        self.removed.append(name)


class RunEventAiTierTest(unittest.TestCase):
    def run_event(self, github, state, pr_body=""):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            pull_request = {"number": 7, "title": "Develocity server rename", "body": pr_body, "user": {"login": "sdelamo"},
                            "head": {"sha": "head"}, "base": {"ref": "8.3.x"},
                            "labels": [{"name": "risk-tier: T2"}]}
            event_path = os.path.join(directory, "event.json")
            with open(event_path, "w") as event_file:
                json.dump({"action": "submitted", "review": {}, "pull_request": pull_request}, event_file)
            state_dir = os.path.join(directory, "state")
            os.makedirs(state_dir)
            with open(os.path.join(state_dir, "state.json"), "w") as state_file:
                json.dump(state, state_file)
            result_path = os.path.join(directory, "result.json")
            original, rt.GitHub = rt.GitHub, lambda *args: github
            environment = dict(os.environ)
            os.environ.update({"GITHUB_EVENT_PATH": event_path, "GITHUB_REPOSITORY": "micronaut-projects/x",
                               "RISK_TIER_STATE": state_dir, "RISK_TIER_RESULT": result_path,
                               "RISK_TIER_ACTOR": "cliponaut[bot]"})
            for name in ("GITHUB_STEP_SUMMARY", "GITHUB_OUTPUT", "GITHUB_ACTIONS"):
                os.environ.pop(name, None)
            try:
                try:
                    code = rt.main(["--rules", _GLOBAL, "event"])
                finally:
                    path = os.path.join(state_dir, "classification.json")
                    if os.path.exists(path):
                        with open(path) as classification_file:
                            self.classification = json.load(classification_file)
                with open(os.path.join(state_dir, "state.json")) as state_file:
                    saved = json.load(state_file)
                with open(result_path) as result_file:
                    outcome = json.load(result_file)
                return code, saved, outcome
            finally:
                rt.GitHub = original
                os.environ.clear()
                os.environ.update(environment)

    STATE = None

    def cached(self, pr_body=""):
        files = [{"filename": "settings.gradle.kts"}, {"filename": "plugins/src/main/java/Develocity.java"}]
        pull_request = {"title": "Develocity server rename", "body": pr_body}
        return {"fingerprint": rt.fingerprint(pull_request, files, EMPTY), "answer": jev("T1", t1=0.47, t2=0.34)}

    def test_ai_approval_lowers_to_t0_and_is_remembered(self):
        github = FakeEventGitHub([tier_review("APPROVED", body=tier_marker("T0", "only renames the server URL"))])
        code, saved, outcome = self.run_event(github, self.cached())
        self.assertEqual(code, 0)
        self.assertEqual((github.added, github.removed), (["risk-tier: T0"], ["risk-tier: T2"]))
        self.assertEqual(saved["ai"], {"tier": "T0", "provisional": "T2"})
        self.assertIn("lowered from T2 to T0 by the AI review of head: only renames the server URL", outcome["summary"])

    def test_without_ai_approval_the_classification_stands(self):
        state = dict(self.cached(), ai={"tier": "T0", "provisional": "T2"})
        github = FakeEventGitHub([tier_review("CHANGES_REQUESTED")])
        code, saved, outcome = self.run_event(github, state)
        self.assertEqual(github.added, [])
        self.assertNotIn("ai", saved)

    def test_declared_tier_below_the_classified_one_passes(self):
        declared = body(tier="T0")
        github = FakeEventGitHub([tier_review("APPROVED", body=tier_marker("T1", "changes the build plugin"))])
        code, saved, outcome = self.run_event(github, self.cached(declared), declared)
        self.assertEqual(code, 0)
        self.assertEqual(outcome["conclusion"], "success")
        self.assertEqual(outcome["title"], "Risk tier T1")
        self.assertIn("The review declaration says T0; the classified tier T1 applies.", outcome["summary"])
        self.assertEqual(self.classification["head"], "head")
        self.assertEqual(self.classification["summary"], outcome["summary"])
        self.assertTrue(self.classification["note"].startswith("The review declaration says T0, but this pull request "
                                                              "is T1: "), self.classification["note"])

    def test_a_failed_classification_is_recorded_for_review_policy(self):
        github = FakeEventGitHub([])

        def unavailable(number):
            raise RuntimeError("GitHub did not answer")
        github.changed_files = unavailable
        with self.assertRaises(RuntimeError):
            self.run_event(github, self.cached())
        self.assertEqual(self.classification, {"head": "head", "error": "RuntimeError: GitHub did not answer"})

if __name__ == "__main__":
    unittest.main()
