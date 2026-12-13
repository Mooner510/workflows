#!/usr/bin/env python3
"""Decide whether this run may reuse the result of a trusted run that verified the same git tree.

A promotion to the default branch (a pull request into it, or a push to it) carries the very tree
that a `dev` push already verified. When a trusted run for that tree exists, the Security and
language CI jobs (and, for the pull request, the Docker image jobs) have nothing new to check.

Everything below is fail-safe: any condition that is not positively proven makes the script report
`reused=false`, and the caller then runs every job exactly as before. The evidence is only what the
GitHub Actions API reports about runs of this repository:

* the run is a `push` run of the same caller workflow file on the trusted branch (`dev`) of this repository,
* it completed with `success`,
* its head commit has the same git tree hash as the commit being validated,
* it ran the same version (resolved commit) of the central reusable workflow, and
* it contains a successful job for every job this run would skip.

A push to the default branch can additionally take over the Docker images of that run
(`image_services`). That is only reported when the caller asks for it (`REUSE_IMAGES`), the checks above
are all reused, and the run has a successful `Docker <service>` job for the service. The decision is a
request, not a proof: gharp (the trusted deployer) re-derives every fact from GitHub and from its own
promotion records and refuses the promotion otherwise.

Pull request runs, other branches, other events, failed or cancelled runs, and anything that cannot
be read are never evidence. A run that is still in progress is waited for (bounded).
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

TRUSTED_BRANCH_DEFAULT = "dev"
JOB_PAGE_SIZE = 100


class NoReuse(Exception):
    """A reuse condition is not met (the reason is reported, the run proceeds in full)."""


def env(name, default=""):
    return os.environ.get(name, default)


def log(message):
    print(message, flush=True)


class Api:
    def __init__(self, base, token, timeout=20):
        parsed = urllib.parse.urlparse(base)
        loopback = parsed.hostname in ("127.0.0.1", "localhost", "::1")
        if not (parsed.scheme == "https" or (parsed.scheme == "http" and loopback)):
            raise NoReuse(f"refusing GitHub API base URL {base!r}")
        self.base = base.rstrip("/")
        self.token = token
        self.timeout = timeout

    def get(self, path, **query):
        url = self.base + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "workflows-verified-tree-reuse",
            },
        )
        last = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.load(response)
            except urllib.error.HTTPError as error:
                if error.code in (401, 403, 404):
                    raise NoReuse(
                        f"the GitHub API refused {path} (HTTP {error.code}); grant `actions: read` to the "
                        "caller workflow's GITHUB_TOKEN so verified runs can be read"
                    )
                last = error
            except (urllib.error.URLError, TimeoutError, OSError) as error:
                last = error
            time.sleep(1 + attempt)
        raise NoReuse(f"the GitHub API did not answer for {path}: {last}")


def git(*args):
    result = subprocess.run(["git", *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise NoReuse(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def tree_of(commit):
    return git("rev-parse", "--verify", f"{commit}^{{tree}}")


def trusted_commits(branch, tree, limit=500):
    """Commits of the trusted branch (newest first) whose git tree equals TREE."""
    ref = f"refs/remotes/origin/{branch}"
    result = subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref], capture_output=True, text=True)
    if result.returncode != 0:
        raise NoReuse(f"the checkout has no {ref}")
    listing = git("log", "--format=%H %T", "-n", str(limit), ref)
    return [line.split()[0] for line in listing.splitlines() if line.split()[1:] == [tree]]


def workflow_identity(run):
    """The caller workflow file and the exact commits of every reusable workflow the run resolved."""
    references = run.get("referenced_workflows") or []
    resolved = sorted(
        (str(item.get("path", "")).partition("@")[0], str(item.get("sha", ""))) for item in references
    )
    if not resolved or any(not path or not sha for path, sha in resolved):
        raise NoReuse("the run does not report the resolved reusable workflow version")
    return run.get("path"), resolved


def job_short_name(name):
    return name.rsplit(" / ", 1)[-1].strip()


def successful_jobs(api, repository, run_id):
    names = set()
    page = 1
    while True:
        data = api.get(f"/repos/{repository}/actions/runs/{run_id}/jobs", per_page=JOB_PAGE_SIZE, page=page)
        jobs = data.get("jobs") or []
        for job in jobs:
            if job.get("status") == "completed" and job.get("conclusion") == "success":
                names.add(job_short_name(job.get("name", "")))
        if len(jobs) < JOB_PAGE_SIZE:
            return names
        page += 1


def required_job_names(scope, security_required, ci_names, image_services):
    names = set(ci_names)
    if security_required:
        names.add("Security")
    if scope == "all":
        names.update(f"Docker {service}" for service in image_services)
    return names


def reusable_image_services(settings, have):
    """Services of a default-branch push whose image the verified dev run built (and gharp promoted)."""
    if not settings["reuse_images"]:
        return []
    names = {str(item.get("name", "")) for item in settings["all_services"] if isinstance(item, dict)}
    return sorted(name for name in names if name and f"Docker {name}" in have)


def trusted_runs(api, repository, commits, branch, own_identity):
    """Runs that qualify as evidence, partitioned into succeeded and still running."""
    succeeded, running = [], []
    for commit in commits:
        data = api.get(
            f"/repos/{repository}/actions/runs",
            head_sha=commit,
            event="push",
            branch=branch,
            per_page=30,
        )
        for run in data.get("workflow_runs") or []:
            if run.get("event") != "push" or run.get("head_branch") != branch or run.get("head_sha") != commit:
                continue
            if (run.get("repository") or {}).get("full_name") != repository:
                continue
            if (run.get("head_repository") or {}).get("full_name") != repository:
                continue
            try:
                identity = workflow_identity(run)
            except NoReuse:
                continue
            if identity != own_identity:
                continue
            if run.get("status") != "completed":
                running.append(run)
            elif run.get("conclusion") == "success":
                succeeded.append(run)
    return succeeded, running


def decide(api, settings):
    repository = settings["repository"]
    branch = settings["trusted_branch"]

    if not settings["enabled"]:
        raise NoReuse("verified-tree reuse is disabled for this run")
    if settings["force_all"] or settings["diff_base"]:
        raise NoReuse("an explicit maintenance run (force_all/diff_base) always validates everything")

    event, default_branch = settings["event"], settings["default_branch"]
    if not default_branch:
        raise NoReuse("the default branch is unknown")
    if event == "pull_request":
        if settings["base_ref"] != default_branch:
            raise NoReuse("not a pull request into the default branch")
        if settings["head_repository"] != repository:
            raise NoReuse("fork pull requests never reuse results")
        scope = "all"
    elif event == "push":
        if settings["ref_name"] != default_branch:
            raise NoReuse("not a push to the default branch")
        scope = "checks"
    else:
        raise NoReuse(f"event {event!r} never reuses results")

    required = required_job_names(
        scope, settings["security_required"], settings["ci_names"], settings["image_services"]
    )
    if not required:
        raise NoReuse("there is nothing to reuse")

    head_sha = settings["head_sha"]
    tree = tree_of(head_sha)
    commits = trusted_commits(branch, tree)
    if not commits:
        raise NoReuse(f"no {branch} commit has tree {tree}")

    own_run = api.get(f"/repos/{repository}/actions/runs/{settings['run_id']}")
    own_identity = workflow_identity(own_run)
    if own_run.get("event") != event:
        raise NoReuse("the current run event does not match the workflow context")

    deadline = time.monotonic() + settings["wait_seconds"]
    announced = False
    while True:
        succeeded, running = trusted_runs(api, repository, commits, branch, own_identity)
        coverage_gaps = []
        for run in succeeded:
            have = successful_jobs(api, repository, run["id"])
            missing = sorted(required - have)
            if not missing:
                return {
                    "image_services": reusable_image_services(settings, have) if scope == "checks" else [],
                    "scope": scope,
                    "tree": tree,
                    "run_id": run["id"],
                    "run_url": run.get("html_url", ""),
                    "head_sha": run["head_sha"],
                    "required": sorted(required),
                }
            coverage_gaps.append((run["id"], missing))
        if running and time.monotonic() < deadline:
            if not announced:
                log(
                    f"A {branch} run of this tree is still running ({', '.join(str(r['id']) for r in running)}); "
                    f"waiting up to {settings['wait_seconds']}s for it."
                )
                announced = True
            time.sleep(settings["poll_seconds"])
            continue
        if coverage_gaps:
            run_id, missing = coverage_gaps[0]
            raise NoReuse(f"the verified run {run_id} did not run: {', '.join(missing)}")
        if running:
            raise NoReuse(f"the {branch} run of this tree did not finish in time")
        raise NoReuse(f"no successful {branch} push run of tree {tree} with the same workflow version")


def settings_from_environment():
    def flag(name):
        return env(name).strip().lower() == "true"

    def json_list(name):
        text = env(name, "[]").strip() or "[]"
        value = json.loads(text)
        if not isinstance(value, list):
            raise NoReuse(f"{name} must be a JSON array")
        return value

    groups = json.loads(env("CI_GROUPS", "{}").strip() or "{}")
    ci_names = []
    for target in json_list("CI_TARGETS"):
        group = groups.get(target) or {}
        ci_names.append(group.get("display_name") or target)
    return {
        "enabled": flag("REUSE_ENABLED"),
        "force_all": flag("FORCE_ALL"),
        "diff_base": env("DIFF_BASE").strip(),
        "trusted_branch": env("TRUSTED_BRANCH", TRUSTED_BRANCH_DEFAULT) or TRUSTED_BRANCH_DEFAULT,
        "repository": env("GITHUB_REPOSITORY"),
        "run_id": env("GITHUB_RUN_ID"),
        "event": env("EVENT_NAME"),
        "ref_name": env("REF_NAME"),
        "base_ref": env("BASE_REF"),
        "head_repository": env("HEAD_REPOSITORY"),
        "default_branch": env("DEFAULT_BRANCH"),
        "head_sha": env("HEAD_SHA"),
        "security_required": flag("SECURITY_REQUIRED"),
        "ci_names": ci_names,
        "image_services": json_list("IMAGE_SERVICES"),
        "all_services": json_list("ALL_SERVICES"),
        "reuse_images": flag("REUSE_IMAGES"),
        "wait_seconds": max(0, int(env("WAIT_SECONDS", "0") or 0)),
        "poll_seconds": max(1, int(env("POLL_SECONDS", "15") or 15)),
    }


def write_outputs(values):
    path = env("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            handle.write(f"{key}={value}\n")


def write_summary(lines):
    path = env("GITHUB_STEP_SUMMARY")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def main():
    try:
        settings = settings_from_environment()
        api = Api(env("GITHUB_API_URL", "https://api.github.com"), env("REUSE_API_TOKEN"))
        outcome = decide(api, settings)
    except NoReuse as reason:
        log(f"Verified-tree reuse: not applied ({reason}). Every required job runs.")
        write_outputs({"reused": "false", "scope": "none", "image_services": "[]", "reason": str(reason).replace("\n", " ")})
        return 0
    except Exception as error:  # fail-safe: an unexpected problem must never skip validation
        log(f"Verified-tree reuse: not applied (unexpected {type(error).__name__}: {error}). Every required job runs.")
        write_outputs({"reused": "false", "scope": "none", "image_services": "[]", "reason": f"unexpected {type(error).__name__}"})
        return 0

    covers = "Security, language CI" + (" and Docker image build/scan" if outcome["scope"] == "all" else "")
    if outcome["image_services"]:
        covers += f"; Docker images taken over from the verified run: {', '.join(outcome['image_services'])}"
    log(
        f"Verified-tree reuse: tree {outcome['tree']} was verified by {settings['trusted_branch']} push run "
        f"{outcome['run_id']} ({outcome['head_sha']}) with the same workflow version. Skipping {covers}."
    )
    write_outputs(
        {
            "reused": "true",
            "scope": outcome["scope"],
            "image_services": json.dumps(outcome["image_services"], separators=(",", ":")),
            "tree": outcome["tree"],
            "run_id": outcome["run_id"],
            "run_url": outcome["run_url"],
            "reason": "verified tree",
        }
    )
    write_summary(
        [
            "### Reused verified result",
            f"- tree `{outcome['tree']}` was verified by the {settings['trusted_branch']} push run "
            f"[{outcome['run_id']}]({outcome['run_url']}) at `{outcome['head_sha']}`",
            f"- skipped: {covers}",
        ]
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
