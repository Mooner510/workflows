"""A promotion to the default branch reuses the result of a trusted dev push run of the same git tree.

The decision script (ci/reuse/verified_tree.py) is run against a throw-away git repository and a
local fake of the GitHub Actions API. Every condition that is not positively proven must end in
`reused=false` so the caller runs every job.
"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
ACTIONS = ROOT / ".github/actions"
WORKFLOWS = ROOT / ".github/workflows"
SCRIPT = ACTIONS / "ci/reuse/verified_tree.py"

REPO = "owner/repo"
CALLER = ".github/workflows/ci.yml"
OWN_RUN_ID = 900
CENTRAL = "Mooner510/workflows/.github/workflows/project-ci.yml"
CENTRAL_SHA = "6ee30d9701776035d1cad2abb7ade5c22373dd06"
OTHER_SHA = "1111111111111111111111111111111111111111"
CI_GROUPS = {"python-3.14.8": {"target": "python-3.14.8", "display_name": "Python 3.14.8"}}


def git(repo, *args, env_extra=None):
    env = dict(
        os.environ,
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.com",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.com",
    )
    env.update(env_extra or {})
    result = subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, text=True, check=True)
    return result.stdout.strip()


def workflow_run(run_id, sha, **overrides):
    run = {
        "id": run_id,
        "path": CALLER,
        "event": "push",
        "head_branch": "dev",
        "head_sha": sha,
        "status": "completed",
        "conclusion": "success",
        "html_url": f"https://github.com/{REPO}/actions/runs/{run_id}",
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
        "referenced_workflows": [{"path": f"{CENTRAL}@v1", "sha": CENTRAL_SHA, "ref": "refs/heads/v1"}],
    }
    run.update(overrides)
    return run


def job(name, conclusion="success", status="completed"):
    return {"name": f"Checks / {name}", "status": status, "conclusion": conclusion}


FULL_JOBS = [job("Contract"), job("Security"), job("Python 3.14.8"), job("Docker api"), job("Verify")]


class FakeGitHub:
    """Serves the few Actions API routes the script reads and records every request path."""

    def __init__(self):
        self.runs_by_sha = {}
        self.jobs_by_run = {}
        self.own_run = None
        self.requests = []
        self.status_override = None
        self.on_list = None
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                parsed = urlparse(self.path)
                with fake.lock:
                    fake.requests.append(self.path)
                    if fake.status_override:
                        return self.reply(fake.status_override, {"message": "refused"})
                    match = re.fullmatch(rf"/repos/{REPO}/actions/runs/(\d+)", parsed.path)
                    if match and int(match.group(1)) == OWN_RUN_ID:
                        return self.reply(200, fake.own_run)
                    match = re.fullmatch(rf"/repos/{REPO}/actions/runs/(\d+)/jobs", parsed.path)
                    if match:
                        return self.reply(200, {"jobs": fake.jobs_by_run.get(int(match.group(1)), [])})
                    if parsed.path == f"/repos/{REPO}/actions/runs":
                        if fake.on_list:
                            fake.on_list(fake)
                        sha = parse_qs(parsed.query).get("head_sha", [""])[0]
                        return self.reply(200, {"workflow_runs": fake.runs_by_sha.get(sha, [])})
                self.reply(404, {"message": "not found"})

            def reply(self, status, body):
                payload = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def api_requests(self):
        return [path for path in self.requests if "/actions/" in path]


class ReuseTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Path(self.directory.name) / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "master")
        self.commit("base.txt", "base\n", "base")
        self.base = git(self.repo, "rev-parse", "HEAD")
        # dev: one more commit on top of master, published as origin/dev.
        git(self.repo, "checkout", "-q", "-b", "dev")
        self.commit("feature.txt", "feature\n", "feature")
        self.dev = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "update-ref", "refs/remotes/origin/dev", self.dev)
        git(self.repo, "checkout", "-q", "master")
        # master after merging dev: a merge commit with dev's exact tree.
        tree = git(self.repo, "rev-parse", f"{self.dev}^{{tree}}")
        self.merge = git(self.repo, "commit-tree", tree, "-p", self.base, "-p", self.dev, "-m", "Merge dev")
        git(self.repo, "update-ref", "refs/heads/master", self.merge)
        git(self.repo, "reset", "-q", "--hard", self.merge)

        self.api = FakeGitHub()
        self.addCleanup(self.api.close)
        self.api.own_run = workflow_run(OWN_RUN_ID, self.merge, event="push", head_branch="master", status="in_progress", conclusion=None)
        self.add_dev_run(500)

    def commit(self, name, content, message):
        (self.repo / name).write_text(content, encoding="utf-8")
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", message)

    def add_dev_run(self, run_id, jobs=None, sha=None, **overrides):
        sha = sha or self.dev
        self.api.runs_by_sha.setdefault(sha, []).append(workflow_run(run_id, sha, **overrides))
        self.api.jobs_by_run[run_id] = FULL_JOBS if jobs is None else jobs

    def run_script(self, **overrides):
        output = Path(self.directory.name) / "github_output"
        summary = Path(self.directory.name) / "summary"
        output.write_text("", encoding="utf-8")
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": self.directory.name,
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(summary),
            "GITHUB_API_URL": self.api.url,
            "GITHUB_REPOSITORY": REPO,
            "GITHUB_RUN_ID": str(OWN_RUN_ID),
            "REUSE_API_TOKEN": "test-token",
            "REUSE_ENABLED": "true",
            "EVENT_NAME": "push",
            "REF_NAME": "master",
            "DEFAULT_BRANCH": "master",
            "HEAD_SHA": self.merge,
            "SECURITY_REQUIRED": "true",
            "CI_TARGETS": json.dumps(list(CI_GROUPS)),
            "CI_GROUPS": json.dumps(CI_GROUPS),
            "IMAGE_SERVICES": json.dumps(["api"]),
            "ALL_SERVICES": json.dumps([{"name": "api"}, {"name": "web"}]),
            "WAIT_SECONDS": "0",
            "POLL_SECONDS": "1",
        }
        env.update({key: value for key, value in overrides.items() if value is not None})
        for key, value in overrides.items():
            if value is None:
                env.pop(key, None)
        result = subprocess.run([sys.executable, "-I", str(SCRIPT)], env=env, cwd=self.repo, capture_output=True, text=True)
        outputs = {}
        for line in output.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            outputs[key] = value
        return result, outputs

    def assert_reused(self, outputs, scope):
        self.assertEqual(outputs.get("reused"), "true", outputs)
        self.assertEqual(outputs["scope"], scope)

    def assert_full_run(self, result, outputs, reason=None):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outputs.get("reused"), "false", outputs)
        self.assertEqual(outputs["scope"], "none")
        if reason:
            self.assertIn(reason, outputs["reason"])

    # --- reuse applies -------------------------------------------------------------------------

    def test_push_to_default_branch_reuses_security_and_language_ci(self):
        result, outputs = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_reused(outputs, "checks")
        self.assertEqual(outputs["run_id"], "500")
        self.assertEqual(outputs["tree"], git(self.repo, "rev-parse", f"{self.merge}^{{tree}}"))
        self.assertIn("https://github.com/owner/repo/actions/runs/500", outputs["run_url"])

    def test_pull_request_into_default_branch_also_reuses_image_jobs(self):
        self.api.own_run = workflow_run(OWN_RUN_ID, self.dev, event="pull_request", head_branch="dev", status="in_progress", conclusion=None)
        result, outputs = self.run_script(
            EVENT_NAME="pull_request", REF_NAME="1/merge", BASE_REF="master", HEAD_REPOSITORY=REPO, HEAD_SHA=self.dev
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_reused(outputs, "all")

    def test_pull_request_needs_every_docker_job_it_would_skip(self):
        self.api.jobs_by_run[500] = [job("Security"), job("Python 3.14.8")]
        self.api.own_run = workflow_run(OWN_RUN_ID, self.dev, event="pull_request", head_branch="dev", status="in_progress", conclusion=None)
        result, outputs = self.run_script(
            EVENT_NAME="pull_request", REF_NAME="1/merge", BASE_REF="master", HEAD_REPOSITORY=REPO, HEAD_SHA=self.dev
        )
        self.assert_full_run(result, outputs, "Docker api")

    def test_push_does_not_need_docker_jobs_of_the_verified_run(self):
        self.api.jobs_by_run[500] = [job("Security"), job("Python 3.14.8")]
        result, outputs = self.run_script()
        self.assert_reused(outputs, "checks")

    def test_waits_for_a_running_dev_run_and_then_reuses_it(self):
        self.api.runs_by_sha[self.dev][0]["status"] = "in_progress"
        self.api.runs_by_sha[self.dev][0]["conclusion"] = None
        polls = {"count": 0}

        def finish_after_two_polls(fake):
            polls["count"] += 1
            if polls["count"] >= 2:
                fake.runs_by_sha[self.dev][0]["status"] = "completed"
                fake.runs_by_sha[self.dev][0]["conclusion"] = "success"

        self.api.on_list = finish_after_two_polls
        result, outputs = self.run_script(WAIT_SECONDS="30")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_reused(outputs, "checks")
        self.assertIn("waiting", result.stdout)

    # --- image reuse ---------------------------------------------------------------------------

    def image_services(self, outputs):
        return json.loads(outputs["image_services"])

    def test_images_are_not_taken_over_unless_asked_for(self):
        result, outputs = self.run_script()
        self.assert_reused(outputs, "checks")
        self.assertEqual(self.image_services(outputs), [])

    def test_a_push_takes_over_the_images_the_verified_run_built(self):
        self.api.jobs_by_run[500] = [job("Security"), job("Python 3.14.8"), job("Docker api"), job("Docker web"), job("Verify")]
        result, outputs = self.run_script(REUSE_IMAGES="true")
        self.assert_reused(outputs, "checks")
        self.assertEqual(self.image_services(outputs), ["api", "web"])
        self.assertIn("taken over", result.stdout)

    def test_only_services_with_a_successful_docker_job_are_taken_over(self):
        for conclusion in ("failure", "skipped", "cancelled"):
            with self.subTest(conclusion=conclusion):
                self.api.jobs_by_run[500] = [job("Security"), job("Python 3.14.8"), job("Docker api"), job("Docker web", conclusion)]
                result, outputs = self.run_script(REUSE_IMAGES="true")
                self.assert_reused(outputs, "checks")
                self.assertEqual(self.image_services(outputs), ["api"])

    def test_a_verified_run_without_docker_jobs_takes_over_nothing(self):
        self.api.jobs_by_run[500] = [job("Security"), job("Python 3.14.8")]
        result, outputs = self.run_script(REUSE_IMAGES="true")
        self.assert_reused(outputs, "checks")
        self.assertEqual(self.image_services(outputs), [])

    def test_undeclared_services_are_never_taken_over(self):
        self.api.jobs_by_run[500] = [job("Security"), job("Python 3.14.8"), job("Docker ghost")]
        result, outputs = self.run_script(REUSE_IMAGES="true")
        self.assertEqual(self.image_services(outputs), [])

    def test_a_pull_request_reports_no_image_takeover(self):
        self.api.own_run = workflow_run(OWN_RUN_ID, self.dev, event="pull_request", head_branch="dev", status="in_progress", conclusion=None)
        result, outputs = self.run_script(
            REUSE_IMAGES="true", EVENT_NAME="pull_request", REF_NAME="1/merge", BASE_REF="master", HEAD_REPOSITORY=REPO, HEAD_SHA=self.dev
        )
        self.assert_reused(outputs, "all")
        self.assertEqual(self.image_services(outputs), [])

    def test_no_image_takeover_without_reuse_of_the_checks(self):
        self.api.runs_by_sha[self.dev][0]["conclusion"] = "failure"
        self.api.jobs_by_run[500] = FULL_JOBS
        result, outputs = self.run_script(REUSE_IMAGES="true")
        self.assert_full_run(result, outputs)
        self.assertEqual(self.image_services(outputs), [])

    def test_garbage_service_input_runs_everything(self):
        result, outputs = self.run_script(REUSE_IMAGES="true", ALL_SERVICES="not json")
        self.assert_full_run(result, outputs)
        self.assertEqual(self.image_services(outputs), [])

    # --- reuse must not apply ------------------------------------------------------------------

    def test_a_different_tree_runs_everything(self):
        self.commit("later.txt", "later\n", "master moved on")
        result, outputs = self.run_script(HEAD_SHA=git(self.repo, "rev-parse", "HEAD"))
        self.assert_full_run(result, outputs, "no dev commit has tree")
        self.assertEqual(self.api.api_requests(), [])

    def test_a_failed_dev_run_is_no_evidence(self):
        self.api.runs_by_sha[self.dev][0]["conclusion"] = "failure"
        result, outputs = self.run_script()
        self.assert_full_run(result, outputs)

    def test_a_cancelled_dev_run_is_no_evidence(self):
        self.api.runs_by_sha[self.dev][0]["conclusion"] = "cancelled"
        result, outputs = self.run_script()
        self.assert_full_run(result, outputs)

    def test_a_still_running_dev_run_is_not_evidence_without_waiting(self):
        self.api.runs_by_sha[self.dev][0]["status"] = "in_progress"
        self.api.runs_by_sha[self.dev][0]["conclusion"] = None
        result, outputs = self.run_script(WAIT_SECONDS="0")
        self.assert_full_run(result, outputs, "did not finish in time")

    def test_a_pull_request_run_is_no_evidence(self):
        self.api.runs_by_sha[self.dev][0]["event"] = "pull_request"
        result, outputs = self.run_script()
        self.assert_full_run(result, outputs)

    def test_a_run_of_another_branch_is_no_evidence(self):
        self.api.runs_by_sha[self.dev][0]["head_branch"] = "feature/x"
        result, outputs = self.run_script()
        self.assert_full_run(result, outputs)

    def test_a_run_from_a_fork_is_no_evidence(self):
        self.api.runs_by_sha[self.dev][0]["head_repository"] = {"full_name": "attacker/repo"}
        result, outputs = self.run_script()
        self.assert_full_run(result, outputs)

    def test_a_run_of_another_repository_is_no_evidence(self):
        self.api.runs_by_sha[self.dev][0]["repository"] = {"full_name": "other/repo"}
        result, outputs = self.run_script()
        self.assert_full_run(result, outputs)

    def test_a_different_caller_workflow_file_is_no_evidence(self):
        self.api.runs_by_sha[self.dev][0]["path"] = ".github/workflows/other.yml"
        result, outputs = self.run_script()
        self.assert_full_run(result, outputs)

    def test_a_different_central_workflow_version_is_no_evidence(self):
        self.api.runs_by_sha[self.dev][0]["referenced_workflows"][0]["sha"] = OTHER_SHA
        result, outputs = self.run_script()
        self.assert_full_run(result, outputs)

    def test_a_run_without_a_resolved_workflow_version_is_no_evidence(self):
        self.api.runs_by_sha[self.dev][0]["referenced_workflows"] = []
        result, outputs = self.run_script()
        self.assert_full_run(result, outputs)

    def test_the_current_run_without_a_resolved_workflow_version_runs_everything(self):
        self.api.own_run["referenced_workflows"] = None
        result, outputs = self.run_script()
        self.assert_full_run(result, outputs, "resolved reusable workflow version")

    def test_a_missing_job_means_everything_runs(self):
        for missing in ("Security", "Python 3.14.8"):
            with self.subTest(missing=missing):
                self.api.jobs_by_run[500] = [item for item in FULL_JOBS if not item["name"].endswith(missing)]
                result, outputs = self.run_script()
                self.assert_full_run(result, outputs, missing)

    def test_a_skipped_or_failed_job_is_not_coverage(self):
        for conclusion in ("skipped", "failure", "cancelled"):
            with self.subTest(conclusion=conclusion):
                self.api.jobs_by_run[500] = [
                    job("Security", conclusion),
                    job("Python 3.14.8"),
                ]
                result, outputs = self.run_script()
                self.assert_full_run(result, outputs, "Security")

    def test_a_fork_pull_request_never_reuses(self):
        result, outputs = self.run_script(
            EVENT_NAME="pull_request", BASE_REF="master", HEAD_REPOSITORY="attacker/repo", HEAD_SHA=self.dev
        )
        self.assert_full_run(result, outputs, "fork")
        self.assertEqual(self.api.api_requests(), [])

    def test_a_pull_request_into_dev_never_reuses(self):
        result, outputs = self.run_script(
            EVENT_NAME="pull_request", BASE_REF="dev", HEAD_REPOSITORY=REPO, HEAD_SHA=self.dev
        )
        self.assert_full_run(result, outputs, "default branch")
        self.assertEqual(self.api.api_requests(), [])

    def test_a_push_to_dev_or_a_dispatch_never_reuses(self):
        for event, ref in (("push", "dev"), ("workflow_dispatch", "master"), ("schedule", "master")):
            with self.subTest(event=event, ref=ref):
                result, outputs = self.run_script(EVENT_NAME=event, REF_NAME=ref)
                self.assert_full_run(result, outputs)
        self.assertEqual(self.api.api_requests(), [])

    def test_maintenance_runs_and_the_switch_never_reuse(self):
        for overrides in (
            {"FORCE_ALL": "true"},
            {"DIFF_BASE": self.base},
            {"REUSE_ENABLED": "false"},
        ):
            with self.subTest(overrides=overrides):
                result, outputs = self.run_script(**overrides)
                self.assert_full_run(result, outputs)
        self.assertEqual(self.api.api_requests(), [])

    def test_an_api_the_token_cannot_read_runs_everything(self):
        for status in (401, 403, 404):
            with self.subTest(status=status):
                self.api.status_override = status
                result, outputs = self.run_script()
                self.assert_full_run(result, outputs, "actions: read")

    def test_an_unreachable_api_runs_everything(self):
        result, outputs = self.run_script(GITHUB_API_URL="http://127.0.0.1:9")
        self.assert_full_run(result, outputs)

    def test_a_non_https_api_url_is_refused(self):
        result, outputs = self.run_script(GITHUB_API_URL="http://api.example.com")
        self.assert_full_run(result, outputs, "refusing")

    def test_a_checkout_without_the_dev_ref_runs_everything(self):
        git(self.repo, "update-ref", "-d", "refs/remotes/origin/dev")
        result, outputs = self.run_script()
        self.assert_full_run(result, outputs, "origin/dev")

    def test_garbage_input_runs_everything_instead_of_failing(self):
        result, outputs = self.run_script(CI_TARGETS="not json")
        self.assert_full_run(result, outputs)


def workflow_step_script(workflow, step):
    lines = (WORKFLOWS / workflow).read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        if line.strip() == f"- name: {step}":
            break
    else:
        raise AssertionError(f"step {step!r} not found in {workflow}")
    for index in range(index + 1, len(lines)):
        if lines[index].strip() == "run: |":
            prefix = len(lines[index]) - len(lines[index].lstrip()) + 2
            body = []
            for following in lines[index + 1 :]:
                if following.strip() and len(following) - len(following.lstrip()) < prefix:
                    break
                body.append(following[prefix:] if following.strip() else "")
            return "\n".join(body) + "\n"
    raise AssertionError(f"run block for {step!r} not found")


class ExecutionModeTest(unittest.TestCase):
    """The mode step of project-ci.yml turns the reuse scope into the jobs that still run."""

    SERVICES = json.dumps([{"name": "api"}, {"name": "web"}])

    def mode(self, event, reuse_scope, ref="master", base_ref="", reuse_images=None):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            output.write_text("", encoding="utf-8")
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "GITHUB_OUTPUT": str(output),
                "REF_NAME": ref,
                "BASE_REF": base_ref,
                "DEFAULT_BRANCH": "master",
                "EVENT_NAME": event,
                "AFFECTED_SERVICES": '["api"]',
                "AFFECTED_ARTIFACTS": "[]",
                "SERVICES_JSON": self.SERVICES,
                "ARTIFACTS_JSON": "[]",
                "CI_TARGETS": '["python-3.14.8"]',
                "HAS_CHANGES": "true",
                "REUSE_SCOPE": reuse_scope,
            }
            if reuse_images is not None:
                env["REUSE_IMAGE_SERVICES"] = reuse_images
            script = workflow_step_script("project-ci.yml", "Resolve branch execution mode")
            result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            values = dict(line.partition("=")[::2] for line in output.read_text(encoding="utf-8").splitlines())
        return values

    def test_without_reuse_everything_is_required(self):
        for scope in ("", "none"):
            values = self.mode("push", scope)
            self.assertEqual(values["security_required"], "true")
            self.assertEqual(values["ci_required"], "true")
            self.assertEqual(values["image_required"], "true")
            self.assertEqual(values["promotion_required"], "true")

    def test_push_reuse_skips_checks_but_keeps_the_promotion_images(self):
        values = self.mode("push", "checks")
        self.assertEqual(values["security_required"], "false")
        self.assertEqual(values["ci_required"], "false")
        self.assertEqual(values["image_required"], "true")
        self.assertEqual(values["promotion_required"], "true")
        self.assertEqual(json.loads(values["image_services"]), ["api", "web"])

    def test_pull_request_reuse_skips_checks_and_images(self):
        values = self.mode("pull_request", "all", ref="1/merge", base_ref="master")
        self.assertEqual(values["security_required"], "false")
        self.assertEqual(values["ci_required"], "false")
        self.assertEqual(values["image_required"], "false")
        self.assertEqual(values["promotion_required"], "false")

    def reused_images(self, *args, **kwargs):
        return json.loads(self.mode(*args, **kwargs)["reuse_image_services"])

    def test_images_are_built_unless_the_verified_run_covers_them(self):
        self.assertEqual(self.reused_images("push", "checks"), [])
        self.assertEqual(self.reused_images("push", "checks", reuse_images=""), [])
        self.assertEqual(self.reused_images("push", "none", reuse_images='["api"]'), [])
        self.assertEqual(self.reused_images("push", "", reuse_images='["api"]'), [])

    def test_a_push_with_reused_checks_takes_over_the_listed_services(self):
        values = self.mode("push", "checks", reuse_images='["web","api"]')
        self.assertEqual(json.loads(values["reuse_image_services"]), ["api", "web"])
        # the job (and its name) still exists for every service, and the promotion handoff is still required
        self.assertEqual(json.loads(values["image_services"]), ["api", "web"])
        self.assertEqual(values["image_required"], "true")
        self.assertEqual(values["promotion_required"], "true")

    def test_only_declared_well_formed_services_are_taken_over(self):
        self.assertEqual(self.reused_images("push", "checks", reuse_images='["api","ghost","Bad_Name",7,null]'), ["api"])
        for broken in ("not json", '{"api":1}', "["):
            with self.subTest(broken=broken):
                self.assertEqual(self.reused_images("push", "checks", reuse_images=broken), [])

    def test_a_pull_request_or_a_non_default_branch_never_takes_images_over(self):
        self.assertEqual(self.reused_images("pull_request", "all", ref="1/merge", base_ref="master", reuse_images='["api"]'), [])
        self.assertEqual(self.reused_images("push", "checks", ref="dev", reuse_images='["api"]'), [])
        self.assertEqual(self.reused_images("workflow_dispatch", "checks", reuse_images='["api"]'), [])

    def test_reuse_never_touches_ci_only_artifacts(self):
        script = workflow_step_script("project-ci.yml", "Resolve branch execution mode")
        reuse_case = script.split('case "$REUSE_SCOPE" in', 1)[1].split("esac", 1)[0]
        self.assertNotIn("artifact", reuse_case)


class WorkflowShapeTest(unittest.TestCase):
    def test_only_the_contract_job_inherits_the_caller_token_permissions(self):
        text = (WORKFLOWS / "project-ci.yml").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"(?m)^permissions:")
        jobs = re.split(r"(?m)^  (?=[a-z]+:\n)", text.split("\njobs:\n", 1)[1])
        names = {}
        for block in jobs:
            if not block.strip():
                continue
            name = block.split(":", 1)[0]
            names[name] = block
        self.assertEqual(set(names), {"contract", "security", "ci", "images", "artifacts", "verify"})
        for name, block in names.items():
            if name == "contract":
                self.assertNotIn("permissions:", block.split("steps:", 1)[0])
            else:
                self.assertRegex(block.split("steps:", 1)[0], r"permissions:\n      contents: read\n", name)

    def test_the_reuse_step_cannot_fail_the_contract_job(self):
        text = (WORKFLOWS / "project-ci.yml").read_text(encoding="utf-8")
        step = text.split("id: reuse", 1)[1].split("- name:", 1)[0]
        self.assertIn("continue-on-error: true", step)
        self.assertIn("ci/reuse@v1", step)

    def image_job(self):
        text = (WORKFLOWS / "project-ci.yml").read_text(encoding="utf-8")
        return text.split("\n  images:\n", 1)[1].split("\n  artifacts:\n", 1)[0]

    def test_image_reuse_is_off_by_default_and_passed_to_the_reuse_step(self):
        text = (WORKFLOWS / "project-ci.yml").read_text(encoding="utf-8")
        declaration = text.split("      reuse_images:\n", 1)[1].split("    secrets:", 1)[0]
        self.assertIn("type: boolean", declaration)
        self.assertIn("default: false", declaration)
        step = text.split("id: reuse", 1)[1].split("- name:", 1)[0]
        self.assertIn("reuse_images: ${{ inputs.reuse_images }}", step)

    def test_a_taken_over_image_job_keeps_its_name_and_builds_nothing(self):
        block = self.image_job()
        self.assertIn("name: Docker ${{ matrix.service }}", block)
        self.assertIn("service: ${{ fromJSON(needs.contract.outputs.image_services) }}", block)
        self.assertIn("gharp-reuse-{2}", block)
        guard = "contains(fromJSON(needs.contract.outputs.reuse_image_services), matrix.service)"
        steps = block.split("\n    steps:\n", 1)[1]
        for step in re.split(r"(?m)^      - name: ", steps)[1:]:
            title = step.split("\n", 1)[0]
            condition = re.search(r"(?m)^        if: (.*)$", step)
            self.assertIsNotNone(condition, title)
            if title == "Take over the verified dev image":
                self.assertEqual(condition.group(1), guard)
            else:
                self.assertIn("!" + guard, condition.group(1).strip('"'), title)

    def test_a_taken_over_job_cannot_carry_the_label_that_makes_gharp_expect_a_bundle(self):
        runs_on = next(line for line in self.image_job().splitlines() if "runs-on:" in line)
        reuse_labels = runs_on.split("&&", 1)[1].split("||", 1)[0]
        self.assertIn("gharp-reuse-{2}", reuse_labels)
        self.assertNotIn("gharp-service", reuse_labels)

    def test_the_semgrep_gate_keeps_its_pinned_image_and_per_run_nonce(self):
        text = (ACTIONS / "ci/security/action.yml").read_text(encoding="utf-8")
        self.assertRegex(text, r"FROM semgrep/semgrep@sha256:[0-9a-f]{64}")
        self.assertIn('--opt "build-arg:SCAN_NONCE=$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"', text)
        self.assertIn('RUN test -n "$SCAN_NONCE" && semgrep scan', text)


class ExpressionSyntaxTest(unittest.TestCase):
    """GitHub expressions have no arithmetic operators; one in a composite action breaks every caller at load time."""

    EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.S)

    def test_no_arithmetic_in_expressions(self):
        files = sorted(ACTIONS.rglob("action.yml")) + sorted(WORKFLOWS.glob("*.yml"))
        self.assertTrue(files)
        offenders = []
        for path in files:
            for expression in self.EXPRESSION.findall(path.read_text(encoding="utf-8")):
                bare = re.sub(r"'[^']*'", "''", expression)  # operators inside string literals are fine
                if re.search(r"[*/%]|\s\+\s", bare):
                    offenders.append(f"{path.relative_to(ROOT)}: ${{{{{expression.strip()}}}}}")
        self.assertEqual(offenders, [])

    def test_wait_minutes_become_seconds_in_the_shell(self):
        text = (ACTIONS / "ci/reuse/action.yml").read_text(encoding="utf-8")
        self.assertIn("WAIT_MINUTES: ${{ inputs.wait_minutes }}", text)
        self.assertIn("WAIT_SECONDS=$((WAIT_MINUTES * 60))", text)


if __name__ == "__main__":
    unittest.main()
