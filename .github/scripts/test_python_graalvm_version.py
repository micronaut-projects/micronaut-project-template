#!/usr/bin/env python3
"""Unit tests for python-graalvm-version.py. Run with: python3 .github/scripts/test_python_graalvm_version.py"""
import http.client
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error

sys.dont_write_bytecode = True

_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "python-graalvm-version.py")
_spec = importlib.util.spec_from_file_location("python_graalvm_version", _SCRIPT)
pgv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pgv)

RELEASE_POM = f"{pgv.RELEASES}/5.2.23/micronaut-core-bom-5.2.23.pom"
SNAPSHOT_BASE = f"{pgv.SNAPSHOTS}/5.3.0-SNAPSHOT"
SNAPSHOT_POM = f"{SNAPSHOT_BASE}/micronaut-core-bom-5.3.0-20261201.233851-386.pom"


def pom(graalpy):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <properties>
    <micronaut.version>5.2.23</micronaut.version>
    <graalpy.version>{graalpy}</graalpy.version>
  </properties>
</project>"""


SNAPSHOT_METADATA = """<?xml version="1.0" encoding="UTF-8"?>
<metadata modelVersion="1.1.0">
  <versioning>
    <snapshotVersions>
      <snapshotVersion><extension>toml</extension><value>5.3.0-20261201.233851-386</value></snapshotVersion>
      <snapshotVersion><classifier>sources</classifier><extension>pom</extension><value>5.3.0-1-1</value></snapshotVersion>
      <snapshotVersion><extension>pom</extension><value>5.3.0-20261201.233851-386</value></snapshotVersion>
    </snapshotVersions>
  </versioning>
</metadata>"""

REPOSITORY = {
    RELEASE_POM: pom("25.4.4.1.1"),
    f"{SNAPSHOT_BASE}/maven-metadata.xml": SNAPSHOT_METADATA,
    SNAPSHOT_POM: pom("25.6.5.1"),
}


def fake_fetch(url):
    if url not in REPOSITORY:
        raise pgv.ResolutionError(f"Cannot download {url}: 404")
    return REPOSITORY[url]


def no_fetch(url):
    raise AssertionError(f"unexpected download of {url}")


class ResolveTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.root = self._dir.name
        os.mkdir(os.path.join(self.root, "gradle"))

    def tearDown(self):
        self._dir.cleanup()

    def write(self, path, text):
        with open(os.path.join(self.root, path), "w", encoding="utf-8") as f:
            f.write(text)

    def resolve(self, fetch=no_fetch):
        version, java_version, _ = pgv.resolve(self.root, fetch)
        return version, java_version

    def test_override_wins(self):
        self.write("gradle.properties", "projectVersion=1.0.0\npython-ci-graalvm-version = 24.2\n")
        self.write("gradle/libs.versions.toml", '[versions]\nmanaged-graalpy = "25.6.5.1"\n')
        self.assertEqual(("24.2", "24"), self.resolve())

    def test_override_last_value_wins(self):
        self.write("gradle.properties", "python-ci-graalvm-version=25.4\npython-ci-graalvm-version=25.6\n")
        self.assertEqual(("25.6", "25"), self.resolve())

    def test_commented_override_ignored(self):
        self.write("gradle.properties", "#python-ci-graalvm-version=24.2\n")
        self.write("gradle/libs.versions.toml", '[versions]\nmanaged-graalpy = "25.6.5.1"\n')
        self.assertEqual(("25.6", "25"), self.resolve())

    def test_managed_graalpy(self):
        self.write("gradle/libs.versions.toml",
                   '[versions]\nmicronaut = "5.2.23"\nmanaged-graalpy = "25.6.5.1"\n')
        self.assertEqual(("25.6", "25"), self.resolve())

    def test_indented_managed_graalpy(self):
        self.write("gradle/libs.versions.toml",
                   '[versions]\n  micronaut = "5.2.23"\n  managed-graalpy = "25.6.5.1"\n')
        self.assertEqual(("25.6", "25"), self.resolve())

    def test_managed_graalpy_outside_versions_ignored(self):
        self.write("gradle/libs.versions.toml",
                   '[versions]\nmicronaut = "5.2.23"\n\n[libraries]\n'
                   'managed-graalpy = { module = "org.graalvm.python:python", version = "25.6.5.1" }\n')
        self.assertEqual(("25.4", "25"), self.resolve(fake_fetch))

    def test_rich_version(self):
        self.write("gradle/libs.versions.toml", '[versions]\nmanaged-graalpy = { strictly = "25.6.5.1" }\n')
        self.assertEqual(("25.6", "25"), self.resolve())

    def test_release_bom(self):
        self.write("gradle/libs.versions.toml", "[versions]\nmicronaut = '5.2.23'\n")
        self.assertEqual(("25.4", "25"), self.resolve(fake_fetch))

    def test_platform_bom(self):
        self.write("gradle/libs.versions.toml", '[versions]\nmanaged-micronaut-core = "5.2.23"\n')
        self.assertEqual(("25.4", "25"), self.resolve(fake_fetch))

    def test_snapshot_bom(self):
        self.write("gradle/libs.versions.toml", '[versions]\nmicronaut = "5.3.0-SNAPSHOT"\n')
        self.assertEqual(("25.6", "25"), self.resolve(fake_fetch))

    def test_missing_version(self):
        self.write("gradle/libs.versions.toml", '[versions]\nother = "1.0"\n')
        with self.assertRaisesRegex(pgv.ResolutionError, "python-ci-graalvm-version"):
            self.resolve()

    def test_missing_catalog(self):
        with self.assertRaisesRegex(pgv.ResolutionError, "python-ci-graalvm-version"):
            self.resolve()

    def test_unknown_core_version(self):
        self.write("gradle/libs.versions.toml", '[versions]\nmicronaut = "9.9.9"\n')
        with self.assertRaisesRegex(pgv.ResolutionError, "Cannot download"):
            self.resolve(fake_fetch)

    def test_bom_without_graalpy(self):
        REPOSITORY[f"{pgv.RELEASES}/5.0.0/micronaut-core-bom-5.0.0.pom"] = "<project><properties/></project>"
        self.write("gradle/libs.versions.toml", '[versions]\nmicronaut = "5.0.0"\n')
        with self.assertRaisesRegex(pgv.ResolutionError, "has no graalpy.version"):
            self.resolve(fake_fetch)

    def test_invalid_override(self):
        self.write("gradle.properties", "python-ci-graalvm-version=latest\n")
        with self.assertRaisesRegex(pgv.ResolutionError, "is not a GraalVM version"):
            self.resolve()


class FakeResponse(io.BytesIO):
    pass


class FetchTest(unittest.TestCase):
    MIRRORED_POM = ("https://maven-central.storage-download.googleapis.com/maven2/"
                    "io/micronaut/micronaut-core-bom/5.2.23/micronaut-core-bom-5.2.23.pom")

    def urlopen(self, answers):
        """A fake urlopen that answers each URL from answers: a body, or an exception, per request in turn."""
        self.requests = []

        def urlopen(request, timeout):
            url = request.full_url
            self.requests.append(url)
            answer = answers[url].pop(0)
            if isinstance(answer, Exception):
                raise answer
            return FakeResponse(answer.encode("utf-8"))
        return urlopen

    @staticmethod
    def http_error(url, code):
        return urllib.error.HTTPError(url, code, "error", {}, None)

    def test_central_goes_to_mirror_first(self):
        urlopen = self.urlopen({self.MIRRORED_POM: ["mirrored"]})
        self.assertEqual("mirrored", pgv.fetch(RELEASE_POM, urlopen))
        self.assertEqual([self.MIRRORED_POM], self.requests)

    def test_falls_back_to_central_when_mirror_lacks_file(self):
        urlopen = self.urlopen({self.MIRRORED_POM: [self.http_error(self.MIRRORED_POM, 404)],
                                RELEASE_POM: ["central"]})
        self.assertEqual("central", pgv.fetch(RELEASE_POM, urlopen))
        self.assertEqual([self.MIRRORED_POM, RELEASE_POM], self.requests)

    def test_retries_mirror_before_falling_back(self):
        error = urllib.error.URLError("timed out")
        urlopen = self.urlopen({self.MIRRORED_POM: [error, error, error], RELEASE_POM: ["central"]})
        self.assertEqual("central", pgv.fetch(RELEASE_POM, urlopen))
        self.assertEqual([self.MIRRORED_POM] * 3 + [RELEASE_POM], self.requests)

    def test_falls_back_to_central_when_mirror_cuts_responses_short(self):
        short = http.client.IncompleteRead(b"<proj", 100)
        urlopen = self.urlopen({self.MIRRORED_POM: [short, short, short], RELEASE_POM: ["central"]})
        self.assertEqual("central", pgv.fetch(RELEASE_POM, urlopen))
        self.assertEqual([self.MIRRORED_POM] * 3 + [RELEASE_POM], self.requests)

    def test_retries_rate_limit(self):
        urlopen = self.urlopen({self.MIRRORED_POM: [self.http_error(self.MIRRORED_POM, 429), "mirrored"]})
        self.assertEqual("mirrored", pgv.fetch(RELEASE_POM, urlopen))
        self.assertEqual([self.MIRRORED_POM] * 2, self.requests)

    def test_reports_every_source(self):
        urlopen = self.urlopen({self.MIRRORED_POM: [self.http_error(self.MIRRORED_POM, 404)],
                                RELEASE_POM: [self.http_error(RELEASE_POM, 429)] * 3})
        with self.assertRaisesRegex(pgv.ResolutionError, "googleapis.*404.*repo.maven.apache.org.*429"):
            pgv.fetch(RELEASE_POM, urlopen)

    def test_snapshots_have_no_mirror(self):
        url = f"{SNAPSHOT_BASE}/maven-metadata.xml"
        urlopen = self.urlopen({url: ["metadata"]})
        self.assertEqual("metadata", pgv.fetch(url, urlopen))
        self.assertEqual([url], self.requests)


class MainTest(unittest.TestCase):
    def run_script(self, root, catalog):
        os.mkdir(os.path.join(root, "gradle"))
        with open(os.path.join(root, "gradle", "libs.versions.toml"), "w", encoding="utf-8") as f:
            f.write(catalog)
        output = os.path.join(root, "output")
        env = dict(os.environ, GITHUB_OUTPUT=output)
        result = subprocess.run([sys.executable, _SCRIPT], cwd=root, env=env, capture_output=True, text=True)
        written = ""
        if os.path.exists(output):
            with open(output, encoding="utf-8") as f:
                written = f.read()
        return result, written

    def test_writes_github_output(self):
        with tempfile.TemporaryDirectory() as root:
            result, written = self.run_script(root, '[versions]\nmanaged-graalpy = "25.6.5.1"\n')
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertEqual("version=25.6\njava-version=25\n", written)

    def test_error_annotation(self):
        with tempfile.TemporaryDirectory() as root:
            result, written = self.run_script(root, "[versions]\n")
            self.assertEqual(1, result.returncode)
            self.assertIn("::error::", result.stdout)
            self.assertEqual("", written)


if __name__ == "__main__":
    unittest.main()
