"""A stacks contract change only affects the entries that changed (ci/detect + config/load yq_path)."""

import json
import os
import subprocess
import textwrap
import unittest

from test_stacks_contract import Workspace, run_block


DETECT_STEP = "Validate, detect, and normalize affected components"
ALL_COMPONENTS = ["a", "b", "c"]
ALL_SERVICES = ["svc-a", "svc-b"]


def component(name, **extra):
    entry = {"name": name, "type": "python", "path": name}
    entry.update(extra)
    return entry


def service(name, owner, **extra):
    entry = {"name": name, "path": owner, "component": owner, "expose": False}
    entry.update(extra)
    return entry


def contract(**overrides):
    base = {
        "version": 1,
        "components": [component("a"), component("b"), component("c")],
        "services": [service("svc-a", "a"), service("svc-b", "b", watch=["b/sub"])],
    }
    base.update(overrides)
    return base


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    result = subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, text=True, check=True)
    return result.stdout.strip()


class StacksDiffTest(unittest.TestCase):
    def detect(self, base, head, event="push", provide_yq=True, base_files=None, head_files=None):
        """Commit BASE (a contract: dict or YAML text, None = no contract file) and then HEAD and run the detector."""
        workspace = Workspace(self)
        repo = workspace.repo
        git(repo, "init", "-q", "-b", "master")
        for relative in ("a", "b", "c", "b/sub"):
            workspace.write(f"{relative}/pyproject.toml")
            workspace.write(f"{relative}/uv.lock")
            workspace.write(f"{relative}/Dockerfile")
        workspace.write("t/Containerfile")
        workspace.write("README.md", "base\n")

        def commit(contract_value, files, message):
            for relative, content in (files or {}).items():
                workspace.write(relative, content)
            stacks = repo / ".github/stacks.yml"
            if contract_value is None:
                stacks.unlink(missing_ok=True)
            else:
                text = contract_value if isinstance(contract_value, str) else json.dumps(contract_value)
                workspace.write(".github/stacks.yml", text)
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "--allow-empty", "-m", message)
            return git(repo, "rev-parse", "HEAD")

        base_sha = commit(base, base_files, "base")
        head_sha = commit(head, head_files, "head")

        # The real loader supplies the normalized components (with the service mapping) and the yq path.
        workspace.write(".github/stacks.yml", head if isinstance(head, str) else json.dumps(head))
        loaded, outputs = workspace.run(run_block("config/load", "Load project contract"))
        self.assertEqual(loaded.returncode, 0, loaded.stdout + loaded.stderr)
        self.assertTrue(outputs["yq_path"], "config/load must publish yq_path")

        env = {
            "COMPONENTS_JSON": outputs["components"],
            "ARTIFACTS_JSON": outputs["artifacts"],
            "FORCE_ALL": "false",
            "EVENT_NAME": event,
            "HEAD_SHA": head_sha,
        }
        if provide_yq:
            env["YQ_BIN"] = outputs["yq_path"]
        env["PUSH_BEFORE_SHA" if event == "push" else "PR_BASE_SHA"] = base_sha
        result, detected = workspace.run(run_block("ci/detect", DETECT_STEP), env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        selected = {
            "components": sorted(entry["name"] for entry in json.loads(detected["all_components"])),
            "services": json.loads(detected["affected_services"]),
            "artifacts": json.loads(detected["affected_artifacts"]),
            "has_changes": detected["has_changes"],
            "log": result.stdout + result.stderr,
        }
        return selected

    def assert_everything(self, selected, services=ALL_SERVICES):
        self.assertEqual(selected["components"], ALL_COMPONENTS, selected["log"])
        self.assertEqual(selected["services"], services, selected["log"])
        self.assertIn("every configured component and service is affected", selected["log"])

    def test_consumer_workflow_edit_validates_components_but_builds_no_image(self):
        selected = self.detect(contract(), contract(), head_files={".github/workflows/ci.yml": "permissions: {}\n"})
        self.assertEqual(selected["components"], ALL_COMPONENTS, selected["log"])
        self.assertEqual(selected["services"], [], selected["log"])
        self.assertEqual(selected["artifacts"], [], selected["log"])
        self.assertEqual(selected["has_changes"], "true")

    def test_local_action_edit_still_affects_every_service(self):
        selected = self.detect(contract(), contract(), head_files={".github/actions/x/action.yml": "name: x\n"})
        self.assertEqual(selected["components"], ALL_COMPONENTS, selected["log"])
        self.assertEqual(selected["services"], ALL_SERVICES, selected["log"])

    def test_new_service_affects_only_its_component_and_itself(self):
        head = contract(services=contract()["services"] + [service("svc-c", "c")])
        selected = self.detect(contract(), head)
        self.assertEqual(selected["components"], ["c"], selected["log"])
        self.assertEqual(selected["services"], ["svc-c"], selected["log"])
        self.assertEqual(selected["has_changes"], "true")
        self.assertNotIn("every configured component", selected["log"])
        self.assertIn("Stacks contract affected: c", selected["log"])

    def test_new_service_with_watch_is_affected_even_though_its_watch_did_not_change(self):
        head = contract(services=contract()["services"] + [service("svc-w", "b", watch=["b/sub"])])
        selected = self.detect(contract(), head)
        self.assertEqual(selected["components"], ["b"], selected["log"])
        self.assertEqual(selected["services"], ["svc-w"], selected["log"])

    def test_component_field_change_affects_only_that_component(self):
        head = contract(components=[component("a"), component("b", python_version="3.13.9"), component("c")])
        selected = self.detect(contract(), head)
        self.assertEqual(selected["components"], ["b"], selected["log"])
        # svc-b only watches b/sub, which did not change, but its component's build settings did.
        self.assertEqual(selected["services"], ["svc-b"], selected["log"])
        self.assertNotIn("every configured component", selected["log"])

    def test_changed_service_entry_affects_its_component(self):
        head = contract(services=[service("svc-a", "a"), service("svc-b", "b", watch=["b/sub"], manual=True)])
        selected = self.detect(contract(), head)
        self.assertEqual(selected["components"], ["b"], selected["log"])
        self.assertEqual(selected["services"], ["svc-b"], selected["log"])

    def test_service_moved_to_another_component_affects_both(self):
        head = contract(services=[service("svc-a", "a"), service("svc-b", "c", path="b")])
        selected = self.detect(contract(), head)
        self.assertEqual(selected["components"], ["b", "c"], selected["log"])
        self.assertEqual(selected["services"], ["svc-b"], selected["log"])

    def test_new_component_affects_only_itself(self):
        head = contract(components=contract()["components"] + [component("d")])
        selected = self.detect(contract(), head, head_files={"d/pyproject.toml": "", "d/uv.lock": ""})
        self.assertEqual(selected["components"], ["d"], selected["log"])
        self.assertEqual(selected["services"], [], selected["log"])

    def test_global_key_change_affects_everything(self):
        selected = self.detect(contract(), contract(go_private_patterns="example.com/*"))
        self.assert_everything(selected)
        self.assertIn("a top-level contract setting changed", selected["log"])

    def test_version_key_change_affects_everything(self):
        # Only the base is version 2 (the loader reads the current contract, which must be version 1).
        self.assert_everything(self.detect(contract(version=2), contract()))

    def test_base_without_a_contract_affects_everything(self):
        selected = self.detect(None, contract())
        self.assert_everything(selected)
        self.assertIn("does not exist at the diff base", selected["log"])

    def test_unparseable_base_affects_everything(self):
        selected = self.detect("components: [\n  - {name: a\n", contract())
        self.assert_everything(selected)

    def test_non_object_base_affects_everything(self):
        selected = self.detect("- just\n- a list\n", contract())
        self.assert_everything(selected)

    def test_missing_yq_affects_everything(self):
        head = contract(services=contract()["services"] + [service("svc-c", "c")])
        selected = self.detect(contract(), head, provide_yq=False)
        self.assert_everything(selected, services=["svc-a", "svc-b", "svc-c"])
        self.assertIn("yq binary was not provided", selected["log"])

    def test_removed_service_does_not_force_everything(self):
        head = contract(services=[service("svc-a", "a")])
        selected = self.detect(contract(), head)
        self.assertEqual(selected["components"], [], selected["log"])
        self.assertEqual(selected["services"], [], selected["log"])
        self.assertEqual(selected["has_changes"], "false")
        self.assertNotIn("every configured component", selected["log"])

    def test_removed_component_does_not_force_everything(self):
        head = contract(components=[component("a"), component("b")], services=[service("svc-a", "a"), service("svc-b", "b", watch=["b/sub"])])
        selected = self.detect(contract(), head)
        self.assertEqual(selected["components"], [], selected["log"])
        self.assertEqual(selected["has_changes"], "false")

    def test_reordering_and_comments_change_nothing(self):
        base = textwrap.dedent(
            """\
            version: 1
            components:
              - {name: a, type: python, path: a}
              - {name: b, type: python, path: b}
            """
        )
        head = textwrap.dedent(
            """\
            # contract
            components:
              - path: a
                name: a
                type: python   # unchanged
              - {type: python, name: b, path: b}
            version: 1
            """
        )
        selected = self.detect(base, head, head_files={"README.md": "head\n"})
        self.assertEqual(selected["components"], [], selected["log"])
        self.assertEqual(selected["has_changes"], "false")

    def test_new_artifact_affects_only_that_artifact(self):
        head = contract(artifacts=[{"name": "tools", "path": "t"}])
        selected = self.detect(contract(), head)
        self.assertEqual(selected["components"], [], selected["log"])
        self.assertEqual(selected["artifacts"], ["tools"], selected["log"])
        self.assertEqual(selected["has_changes"], "true")

    def test_changed_artifact_affects_only_that_artifact(self):
        base = contract(artifacts=[{"name": "tools", "path": "t"}, {"name": "other", "path": "t"}])
        head = contract(artifacts=[{"name": "tools", "path": "t", "watch": ["a"]}, {"name": "other", "path": "t"}])
        selected = self.detect(base, head)
        self.assertEqual(selected["artifacts"], ["tools"], selected["log"])
        self.assertEqual(selected["components"], [], selected["log"])

    def test_contract_change_adds_to_regular_path_detection(self):
        head = contract(services=contract()["services"] + [service("svc-c", "c")])
        selected = self.detect(contract(), head, head_files={"a/main.py": "print(1)\n"})
        self.assertEqual(selected["components"], ["a", "c"], selected["log"])
        self.assertEqual(selected["services"], ["svc-a", "svc-c"], selected["log"])

    def test_pull_request_event_uses_the_merge_base(self):
        head = contract(components=[component("a", python_version="3.13.9"), component("b"), component("c")])
        selected = self.detect(contract(), head, event="pull_request")
        self.assertEqual(selected["components"], ["a"], selected["log"])
        self.assertEqual(selected["services"], ["svc-a"], selected["log"])


if __name__ == "__main__":
    unittest.main()
