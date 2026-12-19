#!/usr/bin/env python3
"""Render the Battlegrounds-Development fleet report (profile/FLEET.md).

Stdlib only. Every API call shells out to `gh api`, so it authenticates with
GH_TOKEN (the workflow's GITHUB_TOKEN in CI, `gh auth token` locally).

Usage: python3 scripts/fleet_report.py [--output profile/FLEET.md] [--org ORG]

The file is only rewritten when something other than the "Generated" line
changed, so scheduled runs do not create empty commits.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys

ORG = "Battlegrounds-Development"
BUILD_LOGIC = "build-logic"
CORE = "core"
# (repo, CI workflow file). Order = order in the report.
REPOS = [
    ("core", "ci.yml"),
    ("perks", "ci.yml"),
    ("bunker", "ci.yml"),
    ("reputation", "ci.yml"),
    ("armor", "ci.yml"),
    ("adventure", "ci.yml"),
    ("items", "ci.yml"),
    ("slop", "ci.yml"),
    ("build-logic", "self-test.yml"),
]
# Gradle build files that may pin core-api / the convention plugin.
BUILD_FILES = [
    "build.gradle", "build.gradle.kts",
    "core-plugin/build.gradle", "core-api/build.gradle",
]
CALLER_WORKFLOWS = [".github/workflows/ci.yml", ".github/workflows/release.yml"]
GENERATED_PREFIX = "_Generated "

SEMVER = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
CORE_API_RE = re.compile(r"""me\.remag501:core-api:([\w.\-+]+)""")
CONVENTION_RE = re.compile(
    r"""id[ (]*["']me\.remag501\.bgs\.(?:paper-plugin|java-library)["'][ )]*version[ (]*["']([\w.\-+]+)["']""")
WORKFLOW_REF_RE = re.compile(r"build-logic/\.github/workflows/[\w.\-]+\.ya?ml@([\w.\-/]+)")


def gh(path: str, raw: bool = False, paginate: bool = False):
    """GET an API path via gh. Returns parsed JSON (or text when raw), None on error."""
    cmd = ["gh", "api", "-H", "X-GitHub-Api-Version: 2022-11-28"]
    if raw:
        cmd += ["-H", "Accept: application/vnd.github.raw"]
    if paginate:
        cmd += ["--paginate", "--slurp"]
    cmd.append(path)
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        return None
    if raw:
        return res.stdout
    data = json.loads(res.stdout or "null")
    if paginate and isinstance(data, list):  # --slurp wraps pages in a list
        return [item for page in data for item in page]
    return data


def semver_key(tag: str):
    m = SEMVER.match(tag)
    return tuple(int(x) for x in m.groups()) if m else None


def latest_release(repo: str):
    """Highest stable vX.Y.Z release (ignores drafts, prereleases and stray tags)."""
    rels = gh(f"repos/{ORG}/{repo}/releases?per_page=100", paginate=True) or []
    stable = [r for r in rels
              if not r["draft"] and not r["prerelease"] and semver_key(r["tag_name"])]
    return max(stable, key=lambda r: semver_key(r["tag_name"]), default=None)


def last_ci_run(repo: str, workflow: str):
    data = gh(f"repos/{ORG}/{repo}/actions/workflows/{workflow}/runs?branch=main&per_page=1")
    runs = (data or {}).get("workflow_runs") or []
    return runs[0] if runs else None


def open_prs(repo: str):
    prs = gh(f"repos/{ORG}/{repo}/pulls?state=open&per_page=100", paginate=True) or []
    bots = sum(1 for p in prs if p["user"]["login"] == "dependabot[bot]")
    return len(prs), bots


def ahead_of(repo: str, tag: str):
    data = gh(f"repos/{ORG}/{repo}/compare/{tag}...main")
    return data.get("ahead_by") if data else None


def first_match(repo: str, paths, regex):
    for path in paths:
        text = gh(f"repos/{ORG}/{repo}/contents/{path}", raw=True)
        if text:
            m = regex.search(text)
            if m:
                return m.group(1)
    return None


def workflow_refs(repo: str):
    refs = set()
    for path in CALLER_WORKFLOWS:
        text = gh(f"repos/{ORG}/{repo}/contents/{path}", raw=True) or ""
        refs.update(WORKFLOW_REF_RE.findall(text))
    return sorted(refs)


def major(version: str | None):
    m = re.match(r"v?(\d+)", version or "")
    return int(m.group(1)) if m else None


def when(iso: str | None, with_time: bool = False) -> str:
    """Absolute UTC timestamps (not "3h ago") so unchanged data renders identically."""
    if not iso:
        return "—"
    t = dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return f"{t:%Y-%m-%d %H:%M}" if with_time else f"{t:%Y-%m-%d}"


def human_size(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB" if n >= 1024 * 1024 else f"{n / 1024:.0f} KB"


CI_ICON = {"success": "✅ passing", "failure": "❌ failing", "cancelled": "⚪ cancelled",
           "timed_out": "❌ timed out", "action_required": "⚠️ action required",
           "startup_failure": "❌ startup failure", "skipped": "⚪ skipped"}


def collect(now):
    bl_rel = latest_release(BUILD_LOGIC)
    core_rel = latest_release(CORE)
    latest = {
        "convention": bl_rel["tag_name"][1:] if bl_rel else None,
        "core_api": core_rel["tag_name"][1:] if core_rel else None,
        "workflow": f"v{major(bl_rel['tag_name'])}" if bl_rel else None,
    }
    rows = []
    for repo, wf in REPOS:
        rel = bl_rel if repo == BUILD_LOGIC else core_rel if repo == CORE else latest_release(repo)
        jars = [a for a in (rel or {}).get("assets", []) if a["name"].endswith(".jar")]
        run = last_ci_run(repo, wf)
        prs, deps = open_prs(repo)
        row = {
            "repo": repo, "release": rel, "jars": jars, "run": run,
            "prs": prs, "dependabot": deps,
            "unreleased": ahead_of(repo, rel["tag_name"]) if rel else None,
            "core_api": None, "convention": None, "workflows": [],
        }
        if repo != BUILD_LOGIC:
            row["convention"] = first_match(repo, BUILD_FILES, CONVENTION_RE)
            row["workflows"] = workflow_refs(repo)
            if repo != CORE:  # core *is* core-api
                row["core_api"] = first_match(repo, BUILD_FILES, CORE_API_RE)
        row["drift"] = drift(row, latest)
        rows.append(row)
    return latest, rows


def drift(row, latest):
    if row["repo"] == BUILD_LOGIC:
        return []
    issues = []
    rel = row["release"]
    if not rel:
        issues.append("no release")
    elif major(rel["tag_name"]) != 1 and row["repo"] != BUILD_LOGIC:
        issues.append(f"off 1.x ({rel['tag_name']})")
    if rel and not row["jars"]:
        issues.append("release has no jar")
    if row["repo"] != CORE:
        if not row["core_api"]:
            issues.append("core-api not pinned")
        elif latest["core_api"] and row["core_api"] != latest["core_api"]:
            issues.append(f"core-api {row['core_api']} → {latest['core_api']}")
    if not row["convention"]:
        issues.append("no convention plugin")
    elif latest["convention"] and row["convention"] != latest["convention"]:
        issues.append(f"convention {row['convention']} → {latest['convention']}")
    wfs = row["workflows"]
    if not wfs:
        issues.append("not on build-logic workflows")
    elif latest["workflow"] and any(major(w) != major(latest["workflow"]) for w in wfs):
        issues.append(f"workflows {'/'.join(wfs)} → {latest['workflow']}")
    return issues


def render(latest, rows, now) -> str:
    base = f"https://github.com/{ORG}"
    out = [
        "# Fleet report",
        "",
        f"{GENERATED_PREFIX}{now:%Y-%m-%d %H:%M} UTC by "
        f"[fleet-report.yml]({base}/.github/actions/workflows/fleet-report.yml) "
        "(every 6 hours). Do not edit by hand._",
        "",
        f"Latest: **core-api {latest['core_api'] or '?'}**, "
        f"**convention plugin {latest['convention'] or '?'}**, "
        f"**workflows @{latest['workflow'] or '?'}**.",
        "",
        "## Health",
        "",
        "| Repo | Latest release | Jar | CI on main (UTC) | Open PRs (Dependabot) | Unreleased commits |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        repo, rel, run = r["repo"], r["release"], r["run"]
        rel_cell = (f"[{rel['tag_name']}]({rel['html_url']}) · {when(rel['published_at'])}"
                    if rel else "—")
        jar_cell = "<br>".join(
            f"[{a['name']}]({a['browser_download_url']}) ({human_size(a['size'])})"
            for a in r["jars"]) or "—"
        if run:
            state = (CI_ICON.get(run["conclusion"], run["conclusion"] or "?")
                     if run["status"] == "completed" else f"🟡 {run['status']}")
            ci_cell = f"[{state}]({run['html_url']}) · {when(run['updated_at'], True)}"
        else:
            ci_cell = "no runs"
        pr_cell = f"[{r['prs']}]({base}/{repo}/pulls) ({r['dependabot']})"
        ahead = r["unreleased"]
        un_cell = ("—" if ahead is None else "0" if ahead == 0 else
                   f"[**{ahead}**]({base}/{repo}/compare/{rel['tag_name']}...main)")
        out.append(f"| [{repo}]({base}/{repo}) | {rel_cell} | {jar_cell} | {ci_cell} "
                   f"| {pr_cell} | {un_cell} |")
    out += [
        "",
        "## Alignment",
        "",
        "| Repo | core-api pin | Convention plugin | build-logic workflows | Drift |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        if r["repo"] == BUILD_LOGIC:
            continue
        core_api = "source" if r["repo"] == CORE else (r["core_api"] or "—")
        wfs = ", ".join(f"@{w}" for w in r["workflows"]) or "—"
        drift_cell = "<br>".join(f"⚠️ {d}" for d in r["drift"]) or "✅ aligned"
        out.append(f"| {r['repo']} | {core_api} | {r['convention'] or '—'} | {wfs} | {drift_cell} |")
    out += [
        "",
        "Drift checks: highest stable `vX.Y.Z` release is on 1.x and has a jar; plugins pin the "
        "latest core release as `me.remag501:core-api`; the convention plugin matches the latest "
        "build-logic release; workflow callers use the current build-logic major tag. "
        "\"Unreleased commits\" = commits on `main` since the latest release tag.",
        "",
    ]
    return "\n".join(out)


def strip_generated(text: str) -> str:
    return "\n".join(l for l in text.splitlines() if not l.startswith(GENERATED_PREFIX))


def main() -> int:
    global ORG
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--output", default="profile/FLEET.md")
    ap.add_argument("--org", default=ORG)
    args = ap.parse_args()
    ORG = args.org
    if not os.environ.get("GH_TOKEN") and not os.environ.get("GITHUB_TOKEN"):
        print("warning: GH_TOKEN not set, relying on gh's stored login", file=sys.stderr)
    now = dt.datetime.now(dt.timezone.utc)
    text = render(*collect(now), now)
    try:
        with open(args.output, encoding="utf-8") as fh:
            old = fh.read()
    except FileNotFoundError:
        old = None
    if old is not None and strip_generated(old) == strip_generated(text):
        print(f"{args.output}: unchanged")
        return 0
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(f"{args.output}: updated")
    return 0


if __name__ == "__main__":
    sys.exit(main())
