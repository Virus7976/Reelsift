# Working on Reelsift (rules for AI helpers)

Reelsift may be worked on from more than one computer at the same time. GitHub Issues is the one
shared list of what is planned, what is being done, and by whom. Keep it current.

## Every piece of work is an issue

- Every feature, request and bug is a GitHub issue before work starts. A request said out loud in a chat
  becomes an issue too.
- One issue per thing. Title: what it does, in plain words. Body: what done looks like.
- Labels:
  - kind: `feature`, `bug`, `docs`
  - part: `app` (Android), `computer` (the Python tool), `review page`
  - state: `in progress` while someone works on it
- Use the issue forms (`.github/ISSUE_TEMPLATE/`): Bug report or Feature request. Fill in every field, so
  anyone can pick the issue up and debug it without asking. An issue made through the API uses the same
  headings as the form.
- Before you open a new issue, search the open ones. Add to an existing issue instead of making a copy.

## Taking an issue

1. Look at the issue. If it has `in progress` and a recent "working on this" comment, someone else has it:
   pick another one, or comment and ask.
2. Comment `Working on this` with the computer's name and the branch, for example:
   `Working on this from DESKTOP-1, branch app-upload.`
3. Add the `in progress` label.

## While working

- Post a short comment when something real happens: a decision, a problem, a test result.
- The pull request says `Closes #N` in its description, so the issue closes when it is merged.
- Stopping before it is done: comment what is done, what is left, and where it is (branch, commit).
  Then remove `in progress`.

## Tests

- Keep them fast; every test still runs. This goes for everyone who works here, without being asked again.
- What several tests need (a video, a small library) is made once: a fixture with `scope="module"` or `"session"`, copied when a
  test changes it. Videos are a second or two and small.
- No `sleep`: wait for the thing itself, or set the clock or the interval in the test.
- While you work, run the test files your change touches; all of them once before the push.
- Each run ends with its slowest tests. Look at one of yours that is new there before you push.

## Merging

- When a pull request's tests all pass, merge it yourself. Do not ask the owner first.
- Tests not green: fix them, or comment on the issue why it is stuck. Never merge red.
- A test job that never started (no runner free) is not a failure: run it again, then merge when it passes.
- On a pull request, the macOS job (`python-macos`) is only for information: merge without waiting for it. A
  merge runs the full set on `main`, macOS included; if that's red on macOS, open a bug before the next release.

## Releasing

- The version lives in four places (pyproject.toml, reelsift/__init__.py, the app's versionName and versionCode).
  Set them in the pull request with `python scripts/version.py bump X.Y.Z`, never by hand, and write the release
  notes it starts in `docs/releases/vX.Y.Z.md`. The `versions` check fails a pull request where they differ.
- Push the release tag only with the owner's OK, on `main` after the merge: `git tag -a vX.Y.Z -m "Reelsift X.Y.Z"`.

## Never

- Never put personal data in this repo, an issue or a pull request: no family names, home network
  paths, keys or serial numbers. This repo is public. Personal settings go in the user's own
  `~/.config/reelsift/reelsift.toml`.
- Never push to `main` directly. Work on a branch, open a pull request, wait for the tests.
