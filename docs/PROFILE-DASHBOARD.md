# Profile dashboard maintenance

The README section between `<!-- AUTO-GENERATED-START -->` and `<!-- AUTO-GENERATED-END -->` is generated. Keep any hand-written content outside those markers. The generator replaces only the text between the markers and does not rewrite files when the result is unchanged.

## Edit your profile data

- `focus.json`: change `current_focus`, `technical_interests` (up to 8 short strings), and the optional `tagline`.
- `goals.json`: add, edit, or remove goals. Every goal needs `title`, `status` (`planned`, `in_progress`, or `completed`), and integer `progress` from 0 to 100. Optional fields are `description`, `priority`, `target_date` (`YYYY-MM-DD`), and an HTTP(S) `link`.
- Starter wording and goals are suggestions, not claims. Replace or remove them. Automation never changes a goal's status or progress.

JSON is validated before rendering. Invalid fields or dates stop generation with an actionable error. Goal and focus text is rendered as escaped Markdown; no goal values are executed as code.

## Activity and privacy

The script reads up to three pages of the account's public GitHub Events API feed (up to 300 recent public events) and searches GitHub's public PR index for up to 100 authored public pull requests, using Python's standard library. It displays up to six unique merged/opened pull requests, commits, and opened issues associated with the account. Private activity is not requested or rendered: the PR search explicitly uses GitHub's `is:public` qualifier. Event feeds are finite and may omit older items; an empty event window is handled without inventing activity, while API failures produce a diagnostic instead of being presented as no activity. A pull request such as the HyperPGuard contribution appears only when it naturally matches the public API query; its URL is not pinned into the activity list.

GitHub-hosted pages use the viewer's selected GitHub theme; this README does not embed third-party widgets or external images.

## Run locally

From the repository root, with Python 3 installed:

```sh
python3 -m unittest discover -s tests -v
python3 scripts/generate_profile.py
```

The generator uses the unauthenticated public API by default. To use a GitHub token for a higher API rate limit, pass it through `GITHUB_TOKEN`; do not put tokens in JSON or commit them. To test activity rendering without network access:

```sh
python3 scripts/generate_profile.py --activity-json /path/to/events.json
```

The fixture must be a JSON array in the shape returned by GitHub's public events endpoint.

## Automatic refresh

`.github/workflows/update-profile.yml` runs daily at 06:17 UTC and can also be started with **Actions → Update profile dashboard → Run workflow**. The generation/test job has read-only repository permissions; a separate commit job receives `contents: write` only to push a changed README. It uses the built-in workflow token and bot identity, and does not commit when the README is unchanged. Its own refresh commit is excluded from the activity list.

For scheduled runs to push, check the repository's **Settings → Actions → General → Workflow permissions** and allow GitHub Actions to read and write repository contents. This setting is controlled by the repository owner; manual workflow runs also require Actions to be enabled. No PAT or other secret is required.
