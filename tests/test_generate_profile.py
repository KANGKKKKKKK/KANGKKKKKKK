import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "generate_profile.py"
SPEC = importlib.util.spec_from_file_location("generate_profile", SCRIPT)
assert SPEC and SPEC.loader
profile = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = profile
SPEC.loader.exec_module(profile)


class ProfileValidationTests(unittest.TestCase):
    def test_invalid_json_is_actionable(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broken.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaisesRegex(profile.ProfileError, "Invalid JSON"):
                profile.load_json(path)

    def test_goal_status_must_be_supported(self):
        for status in ("done", [], None):
            with self.subTest(status=status):
                with self.assertRaises(profile.ProfileError):
                    profile.validate_goals([{"title": "Example", "status": status, "progress": 0}])

    def test_progress_must_be_integer_between_zero_and_one_hundred(self):
        for value in (-1, 101, 25.0, True, "20"):
            with self.subTest(progress=value):
                with self.assertRaises(profile.ProfileError):
                    profile.validate_goals([{"title": "Example", "status": "planned", "progress": value}])

    def test_optional_link_rejects_unsafe_schemes(self):
        with self.assertRaisesRegex(profile.ProfileError, "HTTP or HTTPS"):
            profile.validate_goals([{
                "title": "Example", "status": "planned", "progress": 0,
                "link": "javascript:alert(1)",
            }])


class ActivityTests(unittest.TestCase):
    def event(self, event_type, action, payload, *, number=12, repo="sample/project", date="2026-11-20T12:30:00Z"):
        if event_type == "PullRequestEvent":
            payload = {"action": action, "pull_request": {
                "number": number, "title": "Improve the example", **payload,
            }}
        elif event_type == "IssuesEvent":
            payload = {"action": action, "issue": {
                "number": number, "title": "Track an improvement", **payload,
            }}
        return {
            "type": event_type,
            "public": True,
            "created_at": date,
            "actor": {"login": "KANGKKKKKKK"},
            "repo": {"name": repo},
            "payload": payload,
        }

    def test_empty_activity_is_handled_gracefully(self):
        self.assertIn("No recent public activity", profile.render_activity(
            profile.collect_activity([], "KANGKKKKKKK")
        ))

    def test_pr_formatting_and_deduplication_prefers_merged(self):
        opened = self.event("PullRequestEvent", "opened", {}, number=12)
        merged = self.event("PullRequestEvent", "closed", {"merged": True}, number=12,
                            date="2026-11-22T12:30:00Z")
        items = profile.collect_activity([opened, merged], "KANGKKKKKKK")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].kind, "Merged PR")
        rendered = profile.render_activity(items)
        self.assertIn("[Improve the example](https://github.com/sample/project/pull/12)", rendered)
        self.assertIn("[sample/project](https://github.com/sample/project)", rendered)
        self.assertIn("2026-11-22", rendered)

    def test_issue_commit_formatting_and_untrusted_content_is_escaped(self):
        issue = self.event("IssuesEvent", "opened", {}, number=3)
        push = {
            "type": "PushEvent", "public": True, "created_at": "2026-11-23T12:30:00Z",
            "actor": {"login": "KANGKKKKKKK"}, "repo": {"name": "sample/project"},
            "payload": {"commits": [{"sha": "abcdef0123456789", "message": "Fix [unsafe](text)"}]},
        }
        items = profile.collect_activity([issue, push], "KANGKKKKKKK")
        rendered = profile.render_activity(items)
        self.assertIn("Opened issue", rendered)
        self.assertIn("Pushed commit", rendered)
        self.assertIn(r"Fix \[unsafe\]\(text\)", rendered)

    def test_non_public_or_other_actors_are_ignored(self):
        event = self.event("PullRequestEvent", "opened", {})
        private = {**event, "public": False}
        other = {**event, "actor": {"login": "someone-else"}}
        self.assertEqual(profile.collect_activity([private, other], "KANGKKKKKKK"), [])

    def test_public_pr_search_results_are_verified_and_prioritized(self):
        result = {
            "number": 7,
            "title": "A public contribution",
            "state": "open",
            "created_at": "2026-11-24T09:00:00Z",
            "user": {"login": "KANGKKKKKKK"},
            "repository_url": "https://api.github.com/repos/example/project",
            "pull_request": {"merged_at": None},
        }
        other_author = {**result, "user": {"login": "someone-else"}}
        items = profile.collect_public_pull_requests([result, other_author], "KANGKKKKKKK")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].kind, "Opened PR")
        selected = profile.select_activities(items + [profile.Activity(
            "Opened issue", "An issue", "example/project",
            "https://github.com/example/project/issues/2", "2026-11-25", 3,
            "2026-11-25T09:00:00+00:00",
        )])
        rendered = profile.render_activity(selected)
        self.assertIn("[A public contribution](https://github.com/example/project/pull/7)", rendered)
        self.assertLess(rendered.index("public contribution"), rendered.index("An issue"))


class ReadmeGenerationTests(unittest.TestCase):
    def setUp(self):
        self.focus = profile.validate_focus({
            "current_focus": "Learning safely",
            "technical_interests": ["Python"],
            "tagline": "Keep it simple",
        })
        self.goals = profile.validate_goals([{
            "title": "A goal", "status": "in_progress", "progress": 40,
            "target_date": "2027-01-15", "description": "A user-controlled suggestion.",
        }])
        self.generated = profile.build_generated_section(self.focus, self.goals, [])

    def test_generation_and_unrelated_readme_sections_are_preserved(self):
        original = "# Manually maintained intro\n\nBefore.\n\n" + profile.START_MARKER + "\nold\n" + profile.END_MARKER + "\n\n## Manual footer\nKeep this.\n"
        updated = profile.replace_generated_section(original, self.generated)
        self.assertTrue(updated.startswith("# Manually maintained intro\n\nBefore."))
        self.assertIn("## Manual footer\nKeep this.", updated)
        self.assertIn("`████░░░░░░`", updated)

    def test_repeated_generation_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "README.md"
            path.write_text("Intro\n\n" + profile.START_MARKER + "\nold\n" + profile.END_MARKER + "\n", encoding="utf-8")
            self.assertTrue(profile.update_readme(path, self.generated))
            first = path.read_text(encoding="utf-8")
            self.assertFalse(profile.update_readme(path, self.generated))
            self.assertEqual(first, path.read_text(encoding="utf-8"))

    def test_completed_goal_is_visually_distinguishable(self):
        goals = profile.validate_goals([{"title": "Done", "status": "completed", "progress": 100}])
        rendered = profile.render_goals(goals)
        self.assertIn("✓ Done", rendered)
        self.assertIn("`completed`", rendered)
        self.assertIn("100%", rendered)


if __name__ == "__main__":
    unittest.main()
