#!/usr/bin/env python3
"""Generate the GitHub profile dashboard from editable JSON and public events."""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
START_MARKER = "<!-- AUTO-GENERATED-START -->"
END_MARKER = "<!-- AUTO-GENERATED-END -->"
STATUSES = {"planned", "in_progress", "completed"}
MAX_ACTIVITY_ITEMS = 6
MAX_EVENT_PAGES = 3
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
USERNAME_RE = re.compile(r"^[A-Za-z0-9-]{1,39}$")
SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


class ProfileError(Exception):
    """An actionable configuration, GitHub API, or README error."""


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ProfileError(f"Invalid JSON in {path}: {exc}") from exc
    except OSError as exc:
        raise ProfileError(f"Cannot read {path}: {exc}") from exc


def _clean_text(value: str) -> str:
    return " ".join(value.split()).strip()


def _require_text(value: Any, field: str, *, max_length: int) -> str:
    if not isinstance(value, str):
        raise ProfileError(f"{field} must be a string")
    value = _clean_text(value)
    if not value:
        raise ProfileError(f"{field} must not be empty")
    if len(value) > max_length:
        raise ProfileError(f"{field} must be at most {max_length} characters")
    return value


def validate_focus(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ProfileError("focus.json must contain a JSON object")
    allowed = {"current_focus", "technical_interests", "tagline"}
    unknown = set(data) - allowed
    if unknown:
        raise ProfileError(f"Unknown focus.json field(s): {', '.join(sorted(unknown))}")
    current_focus = _require_text(data.get("current_focus"), "current_focus", max_length=300)
    interests = data.get("technical_interests")
    if not isinstance(interests, list) or len(interests) > 8:
        raise ProfileError("technical_interests must be a list of at most 8 strings")
    interests = [
        _require_text(item, f"technical_interests[{index}]", max_length=80)
        for index, item in enumerate(interests)
    ]
    tagline = data.get("tagline", "")
    if tagline is None:
        tagline = ""
    if not isinstance(tagline, str):
        raise ProfileError("tagline must be a string")
    tagline = _clean_text(tagline)
    if len(tagline) > 160:
        raise ProfileError("tagline must be at most 160 characters")
    return {
        "current_focus": current_focus,
        "technical_interests": interests,
        "tagline": tagline,
    }


def _validate_link(value: Any, field: str) -> str:
    value = _require_text(value, field, max_length=2048)
    if any(char.isspace() or ord(char) < 32 for char in value):
        raise ProfileError(f"{field} must not contain whitespace or control characters")
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ProfileError(f"{field} must be an absolute HTTP or HTTPS URL")
    if parsed.username is not None or parsed.password is not None:
        raise ProfileError(f"{field} must not contain embedded credentials")
    return value


def validate_goals(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list):
        raise ProfileError("goals.json must contain a JSON array")
    if len(data) > 30:
        raise ProfileError("goals.json may contain at most 30 goals")
    allowed = {"title", "description", "status", "progress", "priority", "target_date", "link"}
    goals: list[dict[str, Any]] = []
    for index, goal in enumerate(data):
        label = f"goals[{index}]"
        if not isinstance(goal, dict):
            raise ProfileError(f"{label} must be an object")
        unknown = set(goal) - allowed
        if unknown:
            raise ProfileError(f"{label} has unknown field(s): {', '.join(sorted(unknown))}")
        title = _require_text(goal.get("title"), f"{label}.title", max_length=120)
        status = goal.get("status")
        if not isinstance(status, str) or status not in STATUSES:
            raise ProfileError(f"{label}.status must be one of: {', '.join(sorted(STATUSES))}")
        progress = goal.get("progress")
        if isinstance(progress, bool) or not isinstance(progress, int) or not 0 <= progress <= 100:
            raise ProfileError(f"{label}.progress must be an integer between 0 and 100")
        description = goal.get("description", "")
        if description is None:
            description = ""
        if not isinstance(description, str):
            raise ProfileError(f"{label}.description must be a string")
        description = _clean_text(description)
        if len(description) > 500:
            raise ProfileError(f"{label}.description must be at most 500 characters")
        priority = goal.get("priority", "")
        if priority is None:
            priority = ""
        if not isinstance(priority, str):
            raise ProfileError(f"{label}.priority must be a string")
        priority = _clean_text(priority)
        if len(priority) > 40:
            raise ProfileError(f"{label}.priority must be at most 40 characters")
        target_date = goal.get("target_date", "")
        if target_date is None:
            target_date = ""
        if target_date:
            if not isinstance(target_date, str):
                raise ProfileError(f"{label}.target_date must be an ISO date (YYYY-MM-DD)")
            try:
                parsed_date = dt.date.fromisoformat(target_date)
            except ValueError as exc:
                raise ProfileError(f"{label}.target_date must be an ISO date (YYYY-MM-DD)") from exc
            if parsed_date.isoformat() != target_date:
                raise ProfileError(f"{label}.target_date must use YYYY-MM-DD format")
        link = goal.get("link", "")
        if link is None:
            link = ""
        if link:
            link = _validate_link(link, f"{label}.link")
        goals.append({
            "title": title,
            "description": description,
            "status": status,
            "progress": progress,
            "priority": priority,
            "target_date": target_date,
            "link": link,
        })
    return goals


def markdown_text(value: str) -> str:
    """Escape untrusted text for a plain Markdown text node."""
    value = html.escape(_clean_text(value), quote=False)
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|>])", r"\\\1", value)


def markdown_url(value: str) -> str:
    """Return a validated URL safe to place in a Markdown link destination."""
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ProfileError("Refusing to render a non-HTTP(S) link")
    return urllib.parse.quote(value, safe=":/?@&=+$,%#-._~")


def render_goals(goals: list[dict[str, Any]]) -> str:
    if not goals:
        return "_No goals yet. Add editable goals to `goals.json`._"
    lines: list[str] = []
    for goal in goals:
        title = markdown_text(goal["title"])
        if goal["link"]:
            title = f"[{title}]({markdown_url(goal['link'])})"
        status = "in progress" if goal["status"] == "in_progress" else goal["status"]
        marker = "✓ " if goal["status"] == "completed" else ""
        filled = goal["progress"] // 10
        bar = "█" * filled + "░" * (10 - filled)
        details = [f"{goal['progress']}%", f"`{bar}`"]
        if goal["target_date"]:
            details.append(f"target {markdown_text(goal['target_date'])}")
        if goal["priority"]:
            details.append(f"priority {markdown_text(goal['priority'])}")
        lines.append(f"- **{marker}{title}** — `{status}` · " + " · ".join(details))
        if goal["description"]:
            lines.append(f"  {markdown_text(goal['description'])}")
    return "\n".join(lines)


@dataclass(frozen=True)
class Activity:
    kind: str
    title: str
    repo: str
    url: str
    date: str
    rank: int
    timestamp: str


def _valid_repo_name(value: Any) -> str | None:
    if isinstance(value, str) and REPO_RE.fullmatch(value):
        return value
    return None


def _parse_timestamp(value: Any) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _is_better_activity(candidate: Activity, previous: Activity) -> bool:
    if candidate.rank != previous.rank:
        return candidate.rank < previous.rank
    return candidate.timestamp > previous.timestamp


def collect_activity(events: Any, username: str) -> list[Activity]:
    """Extract a small, de-duplicated list from GitHub's public event feed."""
    if not isinstance(events, list):
        raise ProfileError("GitHub public events response must be a JSON array")
    selected: dict[str, Activity] = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        actor = event.get("actor")
        if not isinstance(actor, dict) or str(actor.get("login", "")).casefold() != username.casefold():
            continue
        if event.get("public") is False:
            continue
        timestamp = _parse_timestamp(event.get("created_at"))
        if timestamp is None:
            continue
        repo_obj = event.get("repo")
        repo = _valid_repo_name(repo_obj.get("name") if isinstance(repo_obj, dict) else None)
        if not repo:
            continue
        repo_url = f"https://github.com/{repo}"
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        event_type = event.get("type")
        candidate: Activity | None = None

        if event_type == "PullRequestEvent":
            pull = payload.get("pull_request")
            if not isinstance(pull, dict):
                continue
            action = payload.get("action")
            merged = pull.get("merged") is True or bool(pull.get("merged_at"))
            if action in {"opened", "reopened"}:
                kind, rank = "Opened PR", 0
            elif action == "closed" and merged:
                kind, rank = "Merged PR", 0
            else:
                continue
            number = pull.get("number")
            if isinstance(number, bool) or not isinstance(number, int) or number < 1:
                continue
            title_value = pull.get("title")
            if not isinstance(title_value, str) or not _clean_text(title_value):
                continue
            candidate = Activity(kind, _clean_text(title_value), repo, f"{repo_url}/pull/{number}",
                                 timestamp.date().isoformat(), rank, timestamp.isoformat())

        elif event_type == "IssuesEvent":
            issue = payload.get("issue")
            if payload.get("action") not in {"opened", "reopened"} or not isinstance(issue, dict):
                continue
            if issue.get("pull_request"):
                continue
            number = issue.get("number")
            title_value = issue.get("title")
            if isinstance(number, bool) or not isinstance(number, int) or number < 1:
                continue
            if not isinstance(title_value, str) or not _clean_text(title_value):
                continue
            candidate = Activity("Opened issue", _clean_text(title_value), repo,
                                 f"{repo_url}/issues/{number}", timestamp.date().isoformat(),
                                 3, timestamp.isoformat())

        elif event_type == "PushEvent":
            commits = payload.get("commits")
            if not isinstance(commits, list):
                continue
            for commit in commits:
                if not isinstance(commit, dict):
                    continue
                sha = commit.get("sha")
                message = commit.get("message")
                if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
                    continue
                if not isinstance(message, str) or not _clean_text(message):
                    continue
                title_value = _clean_text(message).split("\n", 1)[0][:120]
                candidate = Activity("Pushed commit", title_value, repo,
                                     f"{repo_url}/commit/{sha}", timestamp.date().isoformat(),
                                     2, timestamp.isoformat())
                if "chore: refresh profile dashboard" in title_value.casefold():
                    candidate = None
                    continue
                previous = selected.get(candidate.url)
                if previous is None or _is_better_activity(candidate, previous):
                    selected[candidate.url] = candidate
                candidate = None

        if candidate is not None:
            previous = selected.get(candidate.url)
            if previous is None or _is_better_activity(candidate, previous):
                selected[candidate.url] = candidate

    return list(selected.values())


def collect_public_pull_requests(items: Any, username: str) -> list[Activity]:
    """Extract public PRs authored by the account from GitHub issue search."""
    if not isinstance(items, list):
        raise ProfileError("GitHub pull request search response must contain an items array")
    activities: list[Activity] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        author = item.get("user")
        if not isinstance(author, dict) or str(author.get("login", "")).casefold() != username.casefold():
            continue
        repo_url = item.get("repository_url")
        if not isinstance(repo_url, str):
            continue
        parsed_repo_url = urllib.parse.urlsplit(repo_url)
        if parsed_repo_url.scheme != "https" or parsed_repo_url.netloc != "api.github.com":
            continue
        repo_match = re.fullmatch(r"/repos/([^/]+/[^/]+)", parsed_repo_url.path)
        repo = _valid_repo_name(repo_match.group(1) if repo_match else None)
        if not repo:
            continue
        # `is:public` is part of the search query; never ingest private-visibility results.
        pull = item.get("pull_request")
        if not isinstance(pull, dict):
            continue
        state = item.get("state")
        merged_at = pull.get("merged_at")
        if state == "open":
            kind, rank, date_value = "Opened PR", 0, item.get("created_at")
        elif state == "closed" and isinstance(merged_at, str) and merged_at:
            kind, rank, date_value = "Merged PR", 0, merged_at
        else:
            continue
        timestamp = _parse_timestamp(date_value)
        if timestamp is None:
            continue
        number = item.get("number")
        title_value = item.get("title")
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            continue
        if not isinstance(title_value, str) or not _clean_text(title_value):
            continue
        activities.append(Activity(
            kind, _clean_text(title_value), repo,
            f"https://github.com/{repo}/pull/{number}", timestamp.date().isoformat(),
            rank, timestamp.isoformat(),
        ))
    return activities


def select_activities(activities: list[Activity]) -> list[Activity]:
    """De-duplicate and order PRs first, then commits, then issues; newest first per group."""
    selected: dict[str, Activity] = {}
    for candidate in activities:
        previous = selected.get(candidate.url)
        if previous is None or _is_better_activity(candidate, previous):
            selected[candidate.url] = candidate
    return sorted(
        selected.values(),
        key=lambda item: (item.rank, -dt.datetime.fromisoformat(item.timestamp).timestamp()),
    )[:MAX_ACTIVITY_ITEMS]


def render_activity(activities: list[Activity]) -> str:
    if not activities:
        return "_No recent public activity was found in the available GitHub public-event window._"
    lines = []
    for item in activities:
        title = markdown_text(item.title)
        repo = markdown_text(item.repo)
        lines.append(
            f"- **{item.kind}:** [{title}]({markdown_url(item.url)}) · "
            f"[{repo}]({markdown_url('https://github.com/' + item.repo)}) · {item.date}"
        )
    return "\n".join(lines)


def build_generated_section(focus: dict[str, Any], goals: list[dict[str, Any]],
                            activities: list[Activity]) -> str:
    lines = [
        "## Current focus",
        "_Starter suggestions — edit `focus.json` to match your actual focus, interests, and optional tagline._",
        "",
        markdown_text(focus["current_focus"]),
    ]
    if focus["tagline"]:
        lines.extend(["", f"> {markdown_text(focus['tagline'])}"])
    lines.extend([
        "",
        "## Goals & roadmap",
        "_Starter suggestions: edit `goals.json`; status and progress are never changed by automation._",
        "",
        render_goals(goals),
        "",
        "## Recent public activity",
        render_activity(activities),
        "",
        "## Technical interests",
        "_Starter examples — replace or remove these in `focus.json`._",
        "",
        " · ".join(markdown_text(item) for item in focus["technical_interests"])
        if focus["technical_interests"] else "_Add interests to `focus.json`._",
        "",
        "---",
        "<sub>Activity comes from GitHub's public events and public PR search APIs. Focus, goals, and progress remain user-editable.</sub>",
    ])
    return "\n".join(lines).strip()


def replace_generated_section(readme: str, generated: str) -> str:
    if readme.count(START_MARKER) != 1 or readme.count(END_MARKER) != 1:
        raise ProfileError("README.md must contain exactly one generated-section start and end marker")
    start = readme.index(START_MARKER)
    end = readme.index(END_MARKER)
    if end <= start:
        raise ProfileError("README generated-section markers are out of order")
    content_start = start + len(START_MARKER)
    return readme[:content_start] + "\n\n" + generated.strip() + "\n\n" + readme[end:]


def update_readme(readme_path: Path, generated: str) -> bool:
    try:
        original = readme_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProfileError(f"Cannot read {readme_path}: {exc}") from exc
    updated = replace_generated_section(original, generated)
    if updated == original:
        return False
    try:
        readme_path.write_text(updated, encoding="utf-8", newline="\n")
    except OSError as exc:
        raise ProfileError(f"Cannot write {readme_path}: {exc}") from exc
    return True


def _github_json(url: str, token: str | None) -> Any:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "profile-dashboard-generator",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = f"GitHub API returned HTTP {exc.code} for {urllib.parse.urlsplit(url).path}"
        if exc.code in {403, 429}:
            reset = exc.headers.get("X-RateLimit-Reset") if exc.headers else None
            if reset and reset.isdigit():
                reset_time = dt.datetime.fromtimestamp(int(reset), tz=dt.timezone.utc).isoformat()
                detail += f" (rate limit; reset at {reset_time})"
            else:
                detail += " (rate limit or access restriction)"
        raise ProfileError(detail) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ProfileError(f"Could not reach GitHub API: {reason}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProfileError("GitHub API returned invalid JSON") from exc


def fetch_public_events(username: str, token: str | None = None) -> list[dict[str, Any]]:
    if not USERNAME_RE.fullmatch(username):
        raise ProfileError("GitHub username has an invalid format")
    events: list[dict[str, Any]] = []
    escaped_user = urllib.parse.quote(username, safe="")
    for page in range(1, MAX_EVENT_PAGES + 1):
        url = f"https://api.github.com/users/{escaped_user}/events/public?per_page=100&page={page}"
        page_events = _github_json(url, token)
        if not isinstance(page_events, list):
            raise ProfileError("GitHub public events endpoint returned an unexpected response")
        events.extend(page_events)
        if len(page_events) < 100:
            break
    return events


def fetch_public_pull_requests(username: str, token: str | None = None) -> list[Activity]:
    if not USERNAME_RE.fullmatch(username):
        raise ProfileError("GitHub username has an invalid format")
    query = urllib.parse.quote(f"author:{username} is:pr is:public")
    url = f"https://api.github.com/search/issues?q={query}&sort=updated&order=desc&per_page=100"
    response = _github_json(url, token)
    if not isinstance(response, dict) or not isinstance(response.get("items"), list):
        raise ProfileError("GitHub pull request search returned an unexpected response")
    return collect_public_pull_requests(response["items"], username)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--readme", type=Path, default=ROOT / "README.md")
    parser.add_argument("--goals", type=Path, default=ROOT / "goals.json")
    parser.add_argument("--focus", type=Path, default=ROOT / "focus.json")
    parser.add_argument("--username", default=os.environ.get("GITHUB_REPOSITORY_OWNER", "KANGKKKKKKK"))
    parser.add_argument("--activity-json", type=Path,
                        help="Use a local event-list JSON file instead of calling GitHub (useful for tests).")
    args = parser.parse_args(argv)
    try:
        focus = validate_focus(load_json(args.focus))
        goals = validate_goals(load_json(args.goals))
        token = os.environ.get("GITHUB_TOKEN")
        if args.activity_json:
            events = load_json(args.activity_json)
            activities = collect_activity(events, args.username)
        else:
            events = fetch_public_events(args.username, token)
            activities = collect_activity(events, args.username)
            try:
                activities.extend(fetch_public_pull_requests(args.username, token))
            except ProfileError as exc:
                print(f"profile generator: warning: public PR search unavailable; using event feed only ({exc})", file=sys.stderr)
        activities = select_activities(activities)
        generated = build_generated_section(focus, goals, activities)
        changed = update_readme(args.readme, generated)
    except ProfileError as exc:
        print(f"profile generator: {exc}", file=sys.stderr)
        return 1
    print("README dashboard updated." if changed else "README dashboard is unchanged.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
