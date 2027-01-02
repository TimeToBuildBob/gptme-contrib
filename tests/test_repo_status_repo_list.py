"""repo-status.sh without arguments: which repos it checks, and with which quota."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "github" / "repo-status.sh"

FAKE_GH = """#!/usr/bin/env bash
case "$1 $2" in
    "repo list")
        if [ -n "$GRAPHQL_SPENT" ]; then
            echo "GraphQL: API rate limit already exceeded" >&2
            exit 1
        fi
        echo '[{"nameWithOwner": "bob/from-graphql", "pushedAt": "2026-01-01T00:00:00Z"}]'
        exit ;;
    "run list") echo '[]'; exit ;;
    "workflow list") echo '[]'; exit ;;
esac
filter=.
for ((i = 1; i <= $#; i++)); do
    [ "${!i}" = "--jq" ] && { next=$((i + 1)); filter="${!next}"; }
done
case "$*" in
    "api user -q .login")
        if [ -n "$AUTH_LOOKUP_FAIL" ]; then
            echo "HTTP 503" >&2
            exit 1
        fi
        echo "${AUTH_USER:-bob}" ;;
    *orgs/gptme/repos*) jq -r "$filter" "$FIXTURES/org.json" ;;
    *"user/repos?affiliation=owner&"*)
        jq -r "$filter" "$FIXTURES/user.json"
        if [[ "$*" == *--paginate* ]] && [ -f "$FIXTURES/next_page.json" ]; then
            cat "$FIXTURES/next_page.json"
        fi ;;
    "api --paginate user/repos?affiliation=owner,collaborator&sort=pushed&per_page=100")
        if [ "$REST_FAIL" = "authenticated" ]; then
            echo "HTTP 503" >&2
            exit 1
        fi
        jq -r "$filter" "$FIXTURES/user.json"
        if [ -f "$FIXTURES/next_page.json" ]; then
            cat "$FIXTURES/next_page.json"
        fi ;;
    *users/*/repos*)
        if [ "$REST_FAIL" = "public" ]; then
            echo "HTTP 503" >&2
            exit 1
        fi
        jq -r "$filter" "$FIXTURES/other_user.json"
        if [[ "$*" == *--paginate* ]] && [ -f "$FIXTURES/other_next_page.json" ]; then
            cat "$FIXTURES/other_next_page.json"
        fi ;;
    *) echo master ;;
esac
"""


def _repo(name: str, **extra: object) -> dict[str, object]:
    return {
        "full_name": name,
        "owner": {"login": name.split("/")[0]},
        "archived": False,
        "fork": False,
        "pushed_at": "2026-01-01T00:00:00Z",
        **extra,
    }


ORG = [
    _repo("gptme/gptme"),
    _repo("gptme/old", archived=True),
    _repo("gptme/gptme-ghsa-24qw-3m8f-c6w6"),
]
USER = [
    _repo("Bob/private-one", private=True),
    _repo("Bob/a-fork", fork=True),
    _repo("Bob/archived", archived=True),
    _repo("someone/shared-with-bob"),
]


@pytest.mark.parametrize(
    ("spent", "personal"), [("", "bob/from-graphql"), ("1", "Bob/private-one")]
)
@pytest.mark.parametrize("auth_lookup_fail", ["", "1"])
def test_lists_repos_whether_or_not_graphql_has_quota(
    tmp_path: Path, spent: str, personal: str, auth_lookup_fail: str
) -> None:
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    (tmp_path / "org.json").write_text(json.dumps(ORG))
    (tmp_path / "user.json").write_text(json.dumps(USER))
    (tmp_path / "other_user.json").write_text(json.dumps([]))
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": f"{gh.parent}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "GH_USER": "bob",
            "FIXTURES": str(tmp_path),
            "GRAPHQL_SPENT": spent,
            "AUTH_LOOKUP_FAIL": auth_lookup_fail,
        },
    )
    assert result.returncode == 0, result.stderr
    checked = {line.split()[1].rstrip(":") for line in result.stdout.splitlines()[2:]}
    assert checked == {"gptme/gptme", personal}


@pytest.mark.parametrize("auth_lookup_fail", ["", "1"])
def test_rest_fallback_queries_target_user_endpoint_when_gh_user_differs(
    tmp_path: Path, auth_lookup_fail: str
) -> None:
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    (tmp_path / "org.json").write_text(json.dumps(ORG))
    (tmp_path / "user.json").write_text(json.dumps(USER))
    (tmp_path / "other_user.json").write_text(json.dumps([_repo("alice/own-repo")]))
    # Private collaborator repos can be beyond the first authenticated page.
    # Include a duplicate public repo to verify the two sources are deduplicated.
    (tmp_path / "next_page.json").write_text(
        json.dumps(
            [
                _repo("alice/private-shared", private=True),
                _repo("alice/own-repo"),
                _repo("someone/unrelated"),
            ]
        )
    )
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": f"{gh.parent}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "GH_USER": "alice",
            "AUTH_USER": "bob",
            "FIXTURES": str(tmp_path),
            "GRAPHQL_SPENT": "1",
            "AUTH_LOOKUP_FAIL": auth_lookup_fail,
        },
    )
    assert result.returncode == 0, result.stderr
    checked = {line.split()[1].rstrip(":") for line in result.stdout.splitlines()[2:]}
    assert checked == {"gptme/gptme", "alice/own-repo", "alice/private-shared"}
    assert result.stdout.count("alice/own-repo:") == 1


@pytest.mark.parametrize("target_user", ["bob", "alice"])
@pytest.mark.parametrize("auth_lookup_fail", ["", "1"])
@pytest.mark.parametrize("payload", ["normal", "large-response", "null-date"])
def test_rest_fallback_finds_source_repo_after_full_page_of_ineligible_repos(
    tmp_path: Path, target_user: str, auth_lookup_fail: str, payload: str
) -> None:
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    (tmp_path / "org.json").write_text(json.dumps(ORG))
    ineligible = [_repo(f"{target_user}/fork-{i}", fork=True) for i in range(50)] + [
        _repo(f"{target_user}/archived-{i}", archived=True) for i in range(50)
    ]
    eligible = [_repo(f"{target_user}/source-on-page-two")]
    if payload == "null-date":
        never_pushed = _repo(f"{target_user}/never-pushed")
        never_pushed["pushed_at"] = None
        eligible.append(never_pushed)
    authenticated = (
        ineligible if target_user == "bob" else [dict(repo) for repo in USER]
    )
    if payload == "large-response":
        # REST metadata must travel through stdin, not a Linux-limited argv item.
        authenticated[0]["description"] = "x" * (200 * 1024)
    # Another user's public source is not in the authenticated collaborations.
    # For our own account, the private source is only on authenticated page two.
    (tmp_path / "user.json").write_text(json.dumps(authenticated))
    (tmp_path / "other_user.json").write_text(
        json.dumps(ineligible if target_user == "alice" else [])
    )
    next_page = "next_page.json" if target_user == "bob" else "other_next_page.json"
    if target_user == "bob":
        eligible[0]["private"] = True
    (tmp_path / next_page).write_text(json.dumps(eligible))
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": f"{gh.parent}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "GH_USER": target_user,
            "AUTH_USER": "bob",
            "FIXTURES": str(tmp_path),
            "GRAPHQL_SPENT": "1",
            "AUTH_LOOKUP_FAIL": auth_lookup_fail,
        },
    )
    assert result.returncode == 0, result.stderr
    checked = {line.split()[1].rstrip(":") for line in result.stdout.splitlines()[2:]}
    expected = {"gptme/gptme", f"{target_user}/source-on-page-two"}
    if payload == "null-date":
        expected.add(f"{target_user}/never-pushed")
    assert checked == expected


@pytest.mark.parametrize("auth_lookup_fail", ["", "1"])
@pytest.mark.parametrize("failed_endpoint", ["public", "authenticated"])
def test_rest_fallback_preserves_successful_listing_when_other_endpoint_fails(
    tmp_path: Path, auth_lookup_fail: str, failed_endpoint: str
) -> None:
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    (tmp_path / "org.json").write_text(json.dumps(ORG))
    (tmp_path / "user.json").write_text(json.dumps(USER))
    (tmp_path / "next_page.json").write_text(
        json.dumps([_repo("alice/private-shared", private=True)])
    )
    (tmp_path / "other_user.json").write_text(json.dumps([_repo("alice/public")]))
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": f"{gh.parent}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "GH_USER": "alice",
            "AUTH_USER": "bob",
            "FIXTURES": str(tmp_path),
            "GRAPHQL_SPENT": "1",
            "AUTH_LOOKUP_FAIL": auth_lookup_fail,
            "REST_FAIL": failed_endpoint,
        },
    )
    assert result.returncode == 0, result.stderr
    checked = {line.split()[1].rstrip(":") for line in result.stdout.splitlines()[2:]}
    personal = "alice/private-shared" if failed_endpoint == "public" else "alice/public"
    assert checked == {"gptme/gptme", personal}
    assert "personal repository list may be incomplete" in result.stderr


FAKE_GH_CACHE = r"""#!/usr/bin/env python3
import datetime
import json
import os
import sys

argv = sys.argv[1:]
log_path = os.environ.get("FAKE_GH_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(" ".join(argv) + "\n")

if argv[:2] == ["auth", "token"]:
    token = os.environ.get("FAKE_GH_TOKEN", "token-a")
    if not token:
        raise SystemExit(1)
    print(token)
    raise SystemExit(0)

if argv[:2] == ["api", "user"]:
    print(os.environ.get("GH_USER", "ErikBjare"))
    raise SystemExit(0)

if argv[:2] == ["api", "--paginate"] and len(argv) >= 3 and argv[2].startswith("orgs/gptme/repos"):
    if os.environ.get("FAKE_GH_FAIL_DISCOVERY") == "1" or os.environ.get("FAKE_GH_FAIL_ORG") == "1":
        raise SystemExit(1)
    print("gptme/gptme")
    raise SystemExit(0)

if argv[:2] == ["repo", "list"]:
    if os.environ.get("FAKE_GH_FAIL_DISCOVERY") == "1":
        raise SystemExit(1)
    user = argv[2]
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    repos = [{"nameWithOwner": f"{user}/personal-repo", "pushedAt": now_iso}]
    if os.environ.get("FAKE_GH_NULL_PUSHED_AT") == "1":
        repos.append({"nameWithOwner": f"{user}/never-pushed", "pushedAt": None})
    print(json.dumps(repos))
    raise SystemExit(0)

if len(argv) >= 2 and argv[0] == "api" and argv[1].startswith("repos/"):
    if argv[1].endswith("/commits"):
        print("abc1234")
    else:
        print("master")
    raise SystemExit(0)

if argv[:2] == ["run", "list"]:
    print(
        json.dumps(
            [
                {
                    "conclusion": "success",
                    "status": "completed",
                    "url": "https://example.test/run/1",
                    "name": "Tests",
                    "headSha": "abc1234",
                }
            ]
        )
    )
    raise SystemExit(0)

if argv[:2] == ["workflow", "list"]:
    print("[]")
    raise SystemExit(0)

raise SystemExit(f"unexpected gh invocation: {argv}")
"""


def _run_cache_discovery(
    tmp: Path,
    *,
    gh_user: str = "ErikBjare",
    extra_env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    bin_dir = tmp / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    if not gh.exists():
        gh.write_text(FAKE_GH_CACHE)
        gh.chmod(0o755)

    log_file = tmp / "gh.log"
    log_file.write_text("")

    env = os.environ.copy()
    env.pop("GH_FORCE_TTY", None)
    env.pop("NO_COLOR", None)
    # Cache behaviour must not depend on the caller's environment.
    for var in (
        "BOB_REPO_LIST_CACHE_TTL",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "XDG_CACHE_HOME",
    ):
        env.pop(var, None)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["GH_USER"] = gh_user
    env["FAKE_GH_LOG"] = str(log_file)
    env["BOB_REPO_LIST_CACHE_DIR"] = str(tmp / "repo-list-cache")
    env["BOB_DEFAULT_BRANCH_CACHE_DIR"] = str(tmp / "db-cache")
    env["BOB_DISABLED_WORKFLOW_CACHE_DIR"] = str(tmp / "wf-cache")
    env["BOB_HEAD_SHA_CACHE_DIR"] = str(tmp / "sha-cache")
    if extra_env:
        env.update(extra_env)

    result = subprocess.run(
        ["bash", str(SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    calls = [line for line in log_file.read_text().splitlines() if line]
    return result, calls


def _cache_files(tmp: Path, user: str) -> list[Path]:
    return sorted((tmp / "repo-list-cache").glob(f"{user}.*"))


def test_repo_list_cache_hit_skips_discovery_calls(tmp_path: Path) -> None:
    res1, calls1 = _run_cache_discovery(tmp_path, gh_user="ErikBjare")
    assert res1.returncode == 0, res1.stderr
    assert "gptme/gptme: Passing" in res1.stdout
    assert "ErikBjare/personal-repo: Passing" in res1.stdout
    assert any("orgs/gptme/repos" in c for c in calls1)
    assert any(c.startswith("repo list ErikBjare") for c in calls1)

    res2, calls2 = _run_cache_discovery(tmp_path, gh_user="ErikBjare")
    assert res2.returncode == 0, res2.stderr
    assert res2.stdout == res1.stdout
    assert not any("orgs/gptme/repos" in c for c in calls2)
    assert not any(c.startswith("repo list ") for c in calls2)


def test_repo_list_cache_ttl_expiry_refetches(tmp_path: Path) -> None:
    res1, _ = _run_cache_discovery(tmp_path, gh_user="ErikBjare")
    assert res1.returncode == 0, res1.stderr

    cache_file = _cache_files(tmp_path, "ErikBjare")[0]
    assert cache_file.is_file()
    old_mtime = cache_file.stat().st_mtime - 1000
    os.utime(cache_file, (old_mtime, old_mtime))

    res2, calls2 = _run_cache_discovery(tmp_path, gh_user="ErikBjare")
    assert res2.returncode == 0, res2.stderr
    assert any("orgs/gptme/repos" in c for c in calls2)
    assert any(c.startswith("repo list ErikBjare") for c in calls2)


def test_repo_list_cache_does_not_cache_empty_result(tmp_path: Path) -> None:
    res, _ = _run_cache_discovery(
        tmp_path,
        gh_user="ErikBjare",
        extra_env={"FAKE_GH_FAIL_DISCOVERY": "1"},
    )
    assert res.returncode == 1
    assert "Unable to fetch repo list" in res.stdout
    assert _cache_files(tmp_path, "ErikBjare") == []


def test_repo_list_cache_isolates_distinct_gh_users(tmp_path: Path) -> None:
    res1, calls1 = _run_cache_discovery(tmp_path, gh_user="Alice")
    assert res1.returncode == 0, res1.stderr
    assert "Alice/personal-repo: Passing" in res1.stdout
    assert any(c.startswith("repo list Alice") for c in calls1)

    res2, calls2 = _run_cache_discovery(tmp_path, gh_user="Bob")
    assert res2.returncode == 0, res2.stderr
    assert "Bob/personal-repo: Passing" in res2.stdout
    assert "Alice/personal-repo" not in res2.stdout
    assert any(c.startswith("repo list Bob") for c in calls2)
    assert len(_cache_files(tmp_path, "Alice")) == 1
    assert len(_cache_files(tmp_path, "Bob")) == 1


def test_repo_list_cache_skips_partial_discovery(tmp_path: Path) -> None:
    """One failed source must not pin an incomplete list for the whole TTL."""
    res1, _ = _run_cache_discovery(tmp_path, extra_env={"FAKE_GH_FAIL_ORG": "1"})
    assert res1.returncode == 0, res1.stderr
    assert "ErikBjare/personal-repo: Passing" in res1.stdout
    assert "gptme/gptme" not in res1.stdout
    assert _cache_files(tmp_path, "ErikBjare") == []

    res2, _ = _run_cache_discovery(tmp_path)
    assert "gptme/gptme: Passing" in res2.stdout


def test_repo_list_cache_is_per_credential(tmp_path: Path) -> None:
    """A list built under one token (it can include private repos) is not served to another."""
    _, calls1 = _run_cache_discovery(tmp_path, extra_env={"FAKE_GH_TOKEN": "token-a"})
    assert any("orgs/gptme/repos" in c for c in calls1)
    _, calls2 = _run_cache_discovery(tmp_path, extra_env={"FAKE_GH_TOKEN": "token-b"})
    assert any("orgs/gptme/repos" in c for c in calls2)
    assert len(_cache_files(tmp_path, "ErikBjare")) == 2
    _, calls3 = _run_cache_discovery(tmp_path, extra_env={"FAKE_GH_TOKEN": "token-a"})
    assert not any("orgs/gptme/repos" in c for c in calls3)


def test_repo_list_cache_bypassed_without_credential(tmp_path: Path) -> None:
    res, _ = _run_cache_discovery(tmp_path, extra_env={"FAKE_GH_TOKEN": ""})
    assert res.returncode == 0, res.stderr
    assert _cache_files(tmp_path, "ErikBjare") == []


def test_repo_list_tolerates_null_pushed_at(tmp_path: Path) -> None:
    """A never-pushed repo (null pushedAt) must not blank the whole personal list."""
    res, _ = _run_cache_discovery(tmp_path, extra_env={"FAKE_GH_NULL_PUSHED_AT": "1"})
    assert res.returncode == 0, res.stderr
    assert "ErikBjare/personal-repo: Passing" in res.stdout
    assert "ErikBjare/never-pushed" in res.stdout
