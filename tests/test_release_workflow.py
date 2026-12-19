"""Structure checks for the GitHub workflows: release job graph, publishing gates, pins and permissions.

Everything is evaluated from the YAML text alone (no network, no GitHub). Job-level `if:` expressions are
evaluated against a closed table, so a new or changed condition fails here until the table is updated on purpose.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
REAL_RELEASE = "github.event_name == 'release' && !github.event.release.prerelease"
BUILD_JOBS = {"build", "test", "binaries", "vsix-build", "manifests"}
PUBLISH_JOBS = {"pypi-publish", "vsix-publish"}
REQUIRED_CHECKS = {
    "Build & verify core wheel",
    "Build MCP App & VS Code extension",
    "macos-latest / Python 3.12",
    "ubuntu-latest / Python 3.12",
    "ubuntu-latest / Python 3.13",
    "windows-latest / Python 3.12",
    "windows-latest / Python 3.13",
}
# Each allowed job-level `if:` and whether the job is enabled per scenario.
IF_TABLE = {
    None: {"release": True, "prerelease": True, "dispatch": True, "pull_request": True},
    REAL_RELEASE: {"release": True, "prerelease": False, "dispatch": False, "pull_request": False},
}
USES_LINE = re.compile(r"^\s*(?:- )?uses: [\w.-]+/[\w.-]+(?:/[\w./-]+)?@[0-9a-f]{40} # v\d+\.\d+\.\d+$")
WORKFLOW_FILES = sorted(p.name for p in WORKFLOWS.glob("*.yml"))


def _text(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def _wf(name: str) -> dict:
    data = yaml.safe_load(_text(name))
    if True in data:  # YAML 1.1 reads the bare key `on` as True
        data["on"] = data.pop(True)
    return data


def _job(wf: dict, job_id: str) -> dict:
    assert job_id in wf["jobs"], f"job {job_id!r} is missing; jobs are {sorted(wf['jobs'])}"
    return wf["jobs"][job_id]


def _steps(wf: dict):
    for job_id, job in wf["jobs"].items():
        for step in job.get("steps", []):
            yield job_id, step


def _runs(job: dict) -> str:
    return "\n".join(step.get("run", "") for step in job.get("steps", []))


def _uses(wf: dict, prefix: str) -> list[dict]:
    return [step for _, step in _steps(wf) if step.get("uses", "").startswith(prefix)]


def _needs(job: dict) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else list(needs)


def _jobs_that_run(wf: dict, scenario: str) -> set[str]:
    jobs, ran = wf["jobs"], {}

    def runs(job_id: str) -> bool:
        if job_id not in ran:
            cond = jobs[job_id].get("if")
            assert cond in IF_TABLE, f"{job_id}: unexpected if: {cond!r}"
            ran[job_id] = IF_TABLE[cond][scenario] and all(runs(n) for n in _needs(jobs[job_id]))
        return ran[job_id]

    return {job_id for job_id in jobs if runs(job_id)}


def test_release_triggers_include_dispatch_dry_run() -> None:
    on = _wf("release.yml")["on"]
    assert on.get("release") == {"types": ["published"]}
    assert "workflow_dispatch" in on, "release.yml has no workflow_dispatch dry-run mode"
    tag = on["workflow_dispatch"]["inputs"]["tag"]
    assert tag["type"] == "string" and tag["required"] is False and tag["default"] == ""
    assert ".github/workflows/release.yml" in on.get("pull_request", {}).get("paths", [])
    assert not {"pull_request_target", "workflow_run", "push"} & set(on)


def test_release_job_graph_per_event() -> None:
    wf = _wf("release.yml")
    jobs = set(wf["jobs"])
    assert BUILD_JOBS | PUBLISH_JOBS | {"release-assets"} == jobs
    assert _jobs_that_run(wf, "release") == jobs
    assert _jobs_that_run(wf, "prerelease") == BUILD_JOBS
    for scenario in ("dispatch", "pull_request"):
        assert _jobs_that_run(wf, scenario) == BUILD_JOBS, scenario


def test_every_job_waits_only_for_what_it_publishes() -> None:
    wf = _wf("release.yml")
    expected = {
        "build": [],
        "test": [],
        "binaries": ["build"],
        "vsix-build": ["build"],
        "manifests": ["binaries", "build"],
        "pypi-publish": ["build", "test"],
        "vsix-publish": ["build", "test", "vsix-build"],
        "release-assets": ["binaries", "build", "manifests", "test", "vsix-build"],
    }
    assert {job_id: sorted(_needs(job)) for job_id, job in wf["jobs"].items()} == expected
    for job_id in ("pypi-publish", "vsix-publish", "release-assets"):
        assert _job(wf, job_id).get("if") == REAL_RELEASE, job_id
    for job_id in BUILD_JOBS:
        assert "if" not in _job(wf, job_id), job_id


def test_release_test_job_runs_the_offline_suite_itself() -> None:
    runs = _runs(_job(_wf("release.yml"), "test"))
    for needle in ("uv sync --locked --group dev", "ruff check .", "ruff format --check", "ai-wrap validate", "pytest"):
        assert needle in runs, needle
    assert "check-runs" not in _text("release.yml") and "gh api" not in _text("release.yml")


def test_environment_jobs_never_run_outside_a_real_release() -> None:
    wf = _wf("release.yml")
    envs = {job_id: job["environment"]["name"] for job_id, job in wf["jobs"].items() if "environment" in job}
    assert envs == {"pypi-publish": "pypi", "vsix-publish": "vsix-publish"}
    for scenario in ("prerelease", "dispatch", "pull_request"):
        assert not _jobs_that_run(wf, scenario) & set(envs), scenario


TOKEN_REF = re.compile(r"secrets\.\w+|github\.token")


def _token_refs(value: object) -> set[str]:
    return set(TOKEN_REF.findall(json.dumps(value)))


def test_publishing_tokens_only_in_the_vsix_publish_job() -> None:
    assert set(re.findall(r"secrets\.(\w+)", _text("release.yml"))) == {"VSCE_PAT", "OVSX_PAT"}
    for job_id, job in _wf("release.yml")["jobs"].items():
        dumped = yaml.safe_dump(job)
        assert ("secrets." in dumped) == (job_id == "vsix-publish"), job_id
        assert ("github.token" in dumped) == (job_id == "release-assets"), job_id
        assert "secrets." not in yaml.safe_dump(job.get("env", {})), job_id
    for name in WORKFLOW_FILES:
        if name != "release.yml":
            assert "secrets." not in _text(name), name


def test_each_token_is_set_only_in_the_steps_that_use_it() -> None:
    wf = _wf("release.yml")
    assert not _token_refs({key: value for key, value in wf.items() if key != "jobs"})
    for job_id, job in wf["jobs"].items():
        assert not _token_refs({key: value for key, value in job.items() if key != "steps"}), job_id
    found = [
        (job_id, step.get("name"), sorted(_token_refs({k: v for k, v in step.items() if k != "name"})))
        for job_id, step in _steps(wf)
        if _token_refs({k: v for k, v in step.items() if k != "name"})
    ]
    assert found == [
        ("vsix-publish", "Require publishing tokens", ["secrets.OVSX_PAT", "secrets.VSCE_PAT"]),
        ("vsix-publish", "Publish to VS Code Marketplace", ["secrets.VSCE_PAT"]),
        ("vsix-publish", "Publish to Open VSX", ["secrets.OVSX_PAT"]),
        ("release-assets", "Upload assets to the GitHub Release", ["github.token"]),
    ]


def test_missing_publishing_token_fails_the_job() -> None:
    job = _job(_wf("release.yml"), "vsix-publish")
    guard = job["steps"][0]
    assert guard["name"] == "Require publishing tokens"
    assert guard["env"] == {"VSCE_PAT": "${{ secrets.VSCE_PAT }}", "OVSX_PAT": "${{ secrets.OVSX_PAT }}"}
    assert "continue-on-error" not in job
    for step in job["steps"]:
        assert "if" not in step and "continue-on-error" not in step, step.get("name")
    assert "skipping" not in _text("release.yml").lower()


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None, reason="needs POSIX bash")
def test_publishing_token_guard_exits_nonzero_when_a_token_is_empty() -> None:
    script = _job(_wf("release.yml"), "vsix-publish")["steps"][0]["run"]
    for (vsce, ovsx), want in {("x", "y"): 0, ("", "y"): 1, ("x", ""): 1, ("", ""): 1}.items():
        env = {"PATH": os.environ.get("PATH", ""), "VSCE_PAT": vsce, "OVSX_PAT": ovsx}
        proc = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == want, (vsce, ovsx, proc.stdout)
        if want:
            assert "::error title=Missing publishing token::" in proc.stdout


@pytest.mark.parametrize("name", WORKFLOW_FILES)
def test_workflow_actions_pinned_by_full_sha(name: str) -> None:
    for line in _text(name).splitlines():
        if re.match(r"\s*(?:- )?uses:", line):
            assert USES_LINE.match(line), line


@pytest.mark.parametrize("name", WORKFLOW_FILES)
def test_workflow_checkouts_do_not_persist_credentials(name: str) -> None:
    for job_id, step in _steps(_wf(name)):
        if step.get("uses", "").startswith("actions/checkout@"):
            assert step.get("with", {}).get("persist-credentials") is False, job_id


@pytest.mark.parametrize("name", WORKFLOW_FILES)
def test_workflow_npm_is_lockfile_pinned_and_scriptless(name: str) -> None:
    for job_id, step in _steps(_wf(name)):
        for line in step.get("run", "").splitlines():
            assert not re.search(r"\bnpm (?:install|i|add|exec)\b|\bnpx (?:--yes|-y)\b", line), (job_id, line)
            if line.lstrip().startswith("npm ci"):
                assert shlex.split(line) == ["npm", "ci", "--ignore-scripts"], (job_id, line)
            assert "--ignore-scripts=" not in line and "npm rebuild" not in line, (job_id, line)
            if re.search(r"\bnpx\b", line):
                assert re.search(r"\bnpx --no-install \w", line), (job_id, line)


@pytest.mark.parametrize("name", WORKFLOW_FILES)
def test_workflow_permissions_and_timeouts(name: str) -> None:
    wf = _wf(name)
    assert wf.get("permissions") == {"contents": "read"}
    allowed = {
        "release.yml": {"pypi-publish": {"id-token": "write"}, "release-assets": {"contents": "write"}},
        "testpypi-rehearsal.yml": {"publish": {"id-token": "write"}},
    }.get(name, {})
    for job_id, job in wf["jobs"].items():
        assert isinstance(job.get("timeout-minutes"), int), job_id
        assert job.get("permissions", {}) == allowed.get(job_id, {}), job_id


def test_workflow_concurrency_never_cancels_a_release_or_main() -> None:
    release = _wf("release.yml").get("concurrency", {})
    assert release.get("cancel-in-progress") is False and "github.ref" in release.get("group", "")
    ci = _wf("ci.yml").get("concurrency", {})
    assert ci.get("cancel-in-progress") == "${{ github.event_name == 'pull_request' }}"
    assert ci.get("group") == "ci-${{ github.event.pull_request.number || github.sha }}"


def _check_setup_uv_steps(name: str) -> None:
    for job_id, step in _steps(_wf(name)):
        if step.get("uses", "").startswith("astral-sh/setup-uv@"):
            assert re.fullmatch(r"\d+\.\d+\.\d+", str(step["with"].get("version"))), (name, job_id)
            if name != "ci.yml":
                assert step["with"].get("enable-cache") is False, (name, job_id)
        run = step.get("run", "")
        if "uv sync" in run:
            assert "uv sync --locked" in run, (name, job_id)
        if "uv build" in run:
            assert "uv build --build-constraints .github/build-constraints.txt" in run, (name, job_id)
        assert "--with " not in run and "uvx " not in run, (name, job_id)


def test_toolchain_versions_pinned_and_locked() -> None:
    for name in WORKFLOW_FILES:
        _check_setup_uv_steps(name)
    binaries = _runs(_job(_wf("release.yml"), "binaries"))
    assert "uv run --locked --python 3.12 --group release python scripts/build_binary.py" in binaries
    assert 'SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)"' in binaries
    assert "export SOURCE_DATE_EPOCH" in [line.strip() for line in binaries.splitlines()]
    groups = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["dependency-groups"]
    release = groups.get("release", [])
    assert len(release) == 1 and re.fullmatch(r"pyinstaller==\d+\.\d+\.\d+", release[0]), release
    assert groups.get("lint") and all(re.fullmatch(r"[\w-]+==[\d.]+", req) for req in groups["lint"])
    constraints_file = ROOT / ".github" / "build-constraints.txt"
    assert constraints_file.is_file(), ".github/build-constraints.txt is missing"
    assert re.search(r"^hatchling==\d+\.\d+\.\d+$", constraints_file.read_text(encoding="utf-8"), re.MULTILINE)


def test_pypi_publish_job_is_trusted_publishing_compatible() -> None:
    job = _job(_wf("release.yml"), "pypi-publish")
    assert "uses" not in job  # a reusable workflow cannot be the trusted publisher
    assert job["environment"]["name"] == "pypi" and job["permissions"] == {"id-token": "write"}
    publish = [s for s in job["steps"] if s.get("uses", "").startswith("pypa/gh-action-pypi-publish@")]
    assert len(publish) == 1 and publish[0].get("with") == {"skip-existing": True}


def test_release_run_blocks_take_values_from_env() -> None:
    for name in WORKFLOW_FILES:
        if name == "ci.yml":  # the verify job keeps its matrix value in a run line
            continue
        for job_id, step in _steps(_wf(name)):
            assert "${{" not in step.get("run", ""), (name, job_id, step.get("name"))


def test_artifact_uploads_fail_when_empty_and_survive_reruns() -> None:
    uploads = _uses(_wf("release.yml"), "actions/upload-artifact@")
    assert len(uploads) == 4
    for step in uploads:
        assert step["with"].get("if-no-files-found") == "error" and step["with"].get("overwrite") is True


def test_release_jobs_do_not_shadow_required_checks() -> None:
    for name in WORKFLOW_FILES:
        if name != "ci.yml":
            assert not {job.get("name", j) for j, job in _wf(name)["jobs"].items()} & REQUIRED_CHECKS, name
    ci = _wf("ci.yml")["jobs"]
    assert ci["verify"]["name"] == "${{ matrix.os }} / Python ${{ matrix.python-version }}"
    matrix = ci["verify"]["strategy"]["matrix"]
    combos = {
        f"{os_} / Python {py}"
        for os_ in matrix["os"]
        for py in matrix["python-version"]
        if {"os": os_, "python-version": py} not in matrix.get("exclude", [])
    }
    assert combos | {ci["package-verify"]["name"], ci["node-checks"]["name"]} == REQUIRED_CHECKS


def test_ci_lints_workflows_and_checks_the_committed_mcp_app_build() -> None:
    ci = _wf("ci.yml")["jobs"]
    (lint,) = [s for s in ci["package-verify"]["steps"] if s.get("name") == "Lint GitHub workflows"]
    assert lint["run"].splitlines() == [
        "uv run --locked --only-group lint actionlint -color",
        "uv run --locked --only-group lint zizmor --offline --min-severity medium .github",
    ]
    steps = ci["node-checks"]["steps"]
    names = [step.get("name") for step in steps]
    diff_cmd = "git diff --exit-code -- src/aiorch/mcp/assets/status_app.html"
    diff = [i for i, step in enumerate(steps) if diff_cmd in step.get("run", "")]
    assert diff and diff[0] > names.index("Typecheck & build MCP App")
    asset = "src/aiorch/mcp/assets/status_app.html"
    assert steps[diff[0]]["run"].splitlines() == [
        f"if ! git diff --exit-code -- {asset}; then",
        f'  echo "::error file={asset}::The committed MCP App build is out of date.'
        f" Run 'npm ci --ignore-scripts && npm run build' in ui/mcp-app and commit {asset}.\"",
        "  exit 1",
        "fi",
    ]


def test_vscode_publishing_tools_are_exact_locked_dev_dependencies() -> None:
    ext = ROOT / "extensions" / "vscode"
    pkg = json.loads((ext / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((ext / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    dev = pkg["devDependencies"]
    for name in ("@vscode/vsce", "ovsx"):
        assert re.fullmatch(r"\d+\.\d+\.\d+", dev.get(name, "")), f"{name} is not an exact devDependency"
        entry = lock.get(f"node_modules/{name}", {})
        assert entry.get("version") == dev[name] and entry.get("integrity"), name
    engines = re.fullmatch(r"\^(\d+)\.(\d+)\.\d+", pkg["engines"]["vscode"])
    assert engines, pkg["engines"]["vscode"]
    assert dev["@types/vscode"] == f"~{engines.group(1)}.{engines.group(2)}.0"
    scripts = {key for key, value in lock.items() if value.get("hasInstallScript")}
    assert all(key.endswith("node_modules/@vscode/vsce-sign") for key in scripts), scripts


def test_dependabot_tracks_github_actions() -> None:
    config = ROOT / ".github" / "dependabot.yml"
    assert config.is_file(), ".github/dependabot.yml is missing"
    updates = yaml.safe_load(config.read_text(encoding="utf-8"))["updates"]
    assert any(u["package-ecosystem"] == "github-actions" and u["directory"] == "/" for u in updates)
    for update in updates:
        assert update.get("cooldown") == {"default-days": 7}, update["package-ecosystem"]


def test_testpypi_rehearsal_mirrors_the_release_publish_step() -> None:
    wf = _wf("testpypi-rehearsal.yml")
    assert set(wf["on"]) == {"workflow_dispatch"}
    job = _job(wf, "publish")
    assert job["environment"]["name"] == "testpypi"
    (step,) = _uses(wf, "pypa/gh-action-pypi-publish@")
    assert step["with"]["repository-url"] == "https://test.pypi.org/legacy/"
    (release_step,) = _uses(_wf("release.yml"), "pypa/gh-action-pypi-publish@")
    assert step["uses"] == release_step["uses"]


def _step(job: dict, name: str) -> dict:
    (step,) = [s for s in job["steps"] if s.get("name") == name]
    return step


PUBLISH_ENTRIES = {
    "@vscode/vsce": ("vsce", "node_modules/@vscode/vsce/vsce"),
    "ovsx": ("ovsx", "node_modules/ovsx/bin/ovsx"),
}
VSIX_PATH = "$GITHUB_WORKSPACE/dist/vsix/ai-wrap-vscode-${RELEASE_VERSION}.vsix"


def test_publish_steps_run_the_locked_tools_with_node_and_stay_rerunnable() -> None:
    job = _job(_wf("release.yml"), "vsix-publish")
    vsce = _step(job, "Publish to VS Code Marketplace")
    ovsx = _step(job, "Publish to Open VSX")
    assert shlex.split(vsce["run"]) == [
        "node",
        PUBLISH_ENTRIES["@vscode/vsce"][1],
        "publish",
        "--packagePath",
        VSIX_PATH,
        "--no-dependencies",
        "--skip-duplicate",
    ]
    assert shlex.split(ovsx["run"]) == ["node", PUBLISH_ENTRIES["ovsx"][1], "publish", VSIX_PATH, "--skip-duplicate"]
    release_version = {"RELEASE_VERSION": "${{ needs.build.outputs.version }}"}
    assert vsce["env"] == {"VSCE_PAT": "${{ secrets.VSCE_PAT }}", **release_version}
    assert ovsx["env"] == {"OVSX_PAT": "${{ secrets.OVSX_PAT }}", **release_version}
    assert vsce["working-directory"] == ovsx["working-directory"] == "extensions/vscode"


def test_publish_entry_files_are_the_lockfile_bin_targets() -> None:
    lock = json.loads((ROOT / "extensions" / "vscode" / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    for package, (bin_name, entry) in PUBLISH_ENTRIES.items():
        bins = lock[f"node_modules/{package}"]["bin"]
        assert entry == f"node_modules/{package}/{bins[bin_name]}", package


def test_steps_with_a_token_do_not_go_through_npm() -> None:
    job = _job(_wf("release.yml"), "vsix-publish")
    token_steps = [step for step in job["steps"] if _token_refs({k: v for k, v in step.items() if k != "name"})]
    assert len(token_steps) == 3
    for step in token_steps:
        assert not re.search(r"\bnpx?\b", step.get("run", "")), step["name"]
    install = _step(job, "Install the locked publishing tools")
    assert install["run"] == "npm ci --ignore-scripts" and "env" not in install
    runs = _runs(job)
    for needle in ("npm rebuild", "npm run", "npm exec", "--ignore-scripts="):
        assert needle not in runs, needle


def test_release_assets_runs_no_repository_code() -> None:
    job = _job(_wf("release.yml"), "release-assets")
    *downloads, upload = job["steps"]
    assert [(s["uses"].split("@")[0], s["with"]) for s in downloads] == [
        (
            "actions/download-artifact",
            {"pattern": "standalone-binary-*", "merge-multiple": True, "path": "dist/binaries"},
        ),
        ("actions/download-artifact", {"name": "vsix", "path": "dist/vsix"}),
        ("actions/download-artifact", {"name": "package-manifests", "path": "dist/manifests"}),
    ]
    assert set(upload) == {"name", "env", "run"}
    assert upload["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "RELEASE_TAG": "${{ github.event.release.tag_name }}",
        "RELEASE_VERSION": "${{ needs.build.outputs.version }}",
    }
    assert upload["run"] == (
        'gh release upload "$RELEASE_TAG" dist/binaries/* "dist/vsix/ai-wrap-vscode-${RELEASE_VERSION}.vsix" '
        '"dist/manifests/ai-wrap-${RELEASE_VERSION}-package-manifests.zip" --repo "$GITHUB_REPOSITORY" --clobber'
    )
    assert "env" not in job and "working-directory" not in job


def test_release_gates_run_the_exact_commands() -> None:
    wf = _wf("release.yml")
    build = _job(wf, "build")
    resolve = _step(build, "Resolve the release version")
    assert resolve["id"] == "version"
    assert resolve["env"] == {
        "EVENT_NAME": "${{ github.event_name }}",
        "RELEASE_TAG": "${{ github.event.release.tag_name }}",
        "INPUT_TAG": "${{ inputs.tag }}",
    }
    assert shlex.split(resolve["run"]) == ["python3", "scripts/bump_version.py", "resolve"]
    check = _step(build, "Check every version field")
    assert check["env"] == {"RELEASE_VERSION": "${{ steps.version.outputs.version }}"}
    assert shlex.split(check["run"]) == ["python3", "scripts/bump_version.py", "check", "$RELEASE_VERSION"]
    assert _step(_job(wf, "test"), "Run offline test suite")["run"] == "uv run --locked pytest"
    assert [s["run"] for s in _job(wf, "test")["steps"] if "pytest" in s.get("run", "")] == ["uv run --locked pytest"]
    assert _job(wf, "manifests").get("needs") == ["build", "binaries"]


def test_no_release_step_can_fail_without_failing_the_job() -> None:
    wf = _wf("release.yml")
    for job_id, job in wf["jobs"].items():
        assert "continue-on-error" not in job, job_id
    for job_id, step in _steps(wf):
        assert "continue-on-error" not in step, (job_id, step.get("name"))
        assert "if" not in step, (job_id, step.get("name"))
    assert "continue-on-error" not in _text("release.yml")


def test_release_setup_steps_never_restore_a_cache() -> None:
    wf = _wf("release.yml")
    node = _uses(wf, "actions/setup-node@")
    uv = _uses(wf, "astral-sh/setup-uv@")
    assert len(node) == 2 and len(uv) == 3
    for step in node:
        assert step["with"].get("package-manager-cache") is False
    for step in uv:
        assert step["with"].get("enable-cache") is False
