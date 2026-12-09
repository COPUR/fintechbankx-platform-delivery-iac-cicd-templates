HEAD = "a" * 40
OLD = "b" * 40
REPO = "COPUR/demo"


def line(role, verdict="APPROVE", sha=HEAD):
    return f"[{role}] VERDICT: {verdict} head={sha}"


def comment(body, at="2026-12-09T10:00:00Z", login="COPUR", assoc="OWNER"):
    return {"user": {"login": login}, "author_association": assoc, "body": body, "created_at": at, "updated_at": at}


def review(body, commit=HEAD, at="2026-12-09T10:00:00Z", login="COPUR", assoc="OWNER"):
    return {"user": {"login": login}, "author_association": assoc, "body": body, "commit_id": commit, "submitted_at": at}


def base_env(api="http://127.0.0.1:1", **extra):
    env = {"GITHUB_TOKEN": "ghs_test_token_never_printed", "GITHUB_API_URL": api, "GITHUB_REPOSITORY": REPO,
           "GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "42"}
    env.update(extra)
    return env


APPROVALS = [line("cicd-devsecops"), line("business-architect"), line("data-architect")]
