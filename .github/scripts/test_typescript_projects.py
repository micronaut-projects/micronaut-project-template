#!/usr/bin/env python3
"""Unit tests for typescript-projects.py. Run with: python3 .github/scripts/test_typescript_projects.py"""
import importlib.util
import os
import tempfile
import unittest

_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "typescript-projects.py")
_spec = importlib.util.spec_from_file_location("typescript_projects", _SCRIPT)
projects = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(projects)

PLUGIN = "io.micronaut.build.internal.typescript"


class MentionedTest(unittest.TestCase):

    def write(self, root, path, text):
        path = os.path.join(root, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as file:
            file.write(text)

    def test_wherever_a_build_names_the_plugin(self):
        for path, text in {
            "test-suite-typescript/build.gradle": f"plugins {{ id '{PLUGIN}' }}",
            "test-suite-typescript/build.gradle.kts": f'plugins {{ id("{PLUGIN}") }}',
            "gradle/libs.versions.toml": f'typescript = {{ id = "{PLUGIN}", version = "8.4.0" }}',
            "gradle/other.versions.toml": f'typescript = "{PLUGIN}:8.4.0"',
            "buildSrc/src/main/kotlin/example.gradle.kts": f"plugins {{ `{PLUGIN}` }}",
            "buildSrc/src/main/java/Example.java": f'project.getPluginManager().apply("{PLUGIN}");',
            "buildSrc/src/main/java/io/micronaut/build/Example.java": f'plugins.apply("{PLUGIN}");',
            "buildSrc/src/main/groovy/io/micronaut/build/example.gradle": f"plugins {{ id '{PLUGIN}' }}",
            "buildSrc/src/main/groovy/Example.groovy": "project.pluginManager.apply(MicronautTypeScriptPlugin)",
        }.items():
            with self.subTest(path), tempfile.TemporaryDirectory() as root:
                self.assertFalse(projects.mentioned(root))
                self.write(root, path, text)
                self.assertTrue(projects.mentioned(root))

    def test_what_is_no_mention(self):
        with tempfile.TemporaryDirectory() as root:
            self.write(root, "buildSrc/src/main/java/Versions.java", f"package {PLUGIN};")
            self.write(root, "build.gradle", f"import {PLUGIN}.TypeScriptTools\nplugins {{ id '{PLUGIN}-other' }}")
            self.write(root, "README.md", f'apply "{PLUGIN}"')
            self.write(root, "checkouts/other/build.gradle", f"plugins {{ id '{PLUGIN}' }}")
            self.write(root, "buildSrc/build/generated/Example.java", f'plugins.apply("{PLUGIN}");')
            self.assertFalse(projects.mentioned(root))


class RegisteredTest(unittest.TestCase):

    def test_the_task_of_the_plugin(self):
        self.assertTrue(projects.registered(
            "Verification tasks\n------------------\n"
            "check - Runs all checks.\ntypescriptCheck - Runs the checks of every project with TypeScript sources.\n"))

    def test_a_plugin_that_no_project_applies(self):
        """As with `apply false`: the build names it, and has no task of it."""
        self.assertFalse(projects.registered("Verification tasks\n------------------\ncheck - Runs all checks.\n"))
        self.assertFalse(projects.registered("check - Runs typescriptCheck too.\ntypescriptChecks - Another.\n"))


if __name__ == "__main__":
    unittest.main()
