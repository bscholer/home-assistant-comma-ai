# Agent instructions

Read [CONTRIBUTING.md](CONTRIBUTING.md) first. It covers setup, tests, lint, and PR, README and changelog rules.

Rules that matter most for AI-written changes:

- Make the smallest change that solves the stated problem. Do not add features, options or attributes that were not requested.
- One feature or fix per PR. Do not touch unrelated code.
- README: one short line per entity. No API call names, polling intervals or implementation notes.
- CHANGELOG: one or two short lines under `Unreleased`. Do not bump the version.
- Run `pytest` and `ruff check custom_components tests` before you finish. Report the real result.
- Write tests only for real logic. Do not write tests that restate the code.
- Do not add comments that describe a change or the old code.
