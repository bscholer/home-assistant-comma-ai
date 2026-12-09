# Contributing

Thanks for helping. Bug fixes, new sensors and device support are all welcome.

## Before you start

- Say why you want the change. A real use case ("I want an alert when my device is on cellular") helps more than a feature list.

## Pull requests

- **Keep them small.** One feature or fix per PR. If the description needs "and", split it.
- Two or three separate PRs for separate features are fine, and better than one large PR. Do not split a single change into many tiny PRs.
- **No drive-by changes.** Do not reformat, rename or refactor code you are not changing.
- **Do not add what nobody asked for.** No extra attributes, polling logic or settings "just in case".
- **Run the tests and lint before you push** (see below). Say so in the PR.
- AI-assisted PRs are fine. You are still responsible for every line, so read the diff first.

## Docs and changelog

- **README:** one line per new entity, saying what it shows. Leave out API calls, polling intervals and implementation details. Users do not need them.
- **CHANGELOG:** add one or two short lines under `## [Unreleased]` in `Added`, `Changed` or `Fixed`. Do not bump the version. The maintainer does that when releasing.

## Code

- Use `None` when a value is unknown. Home Assistant shows it as unknown.
- Add new entity names to `custom_components/comma_ai/strings.json` and copy the same change to `translations/en.json`. The two files must stay identical.
- Comments explain why, not what, and stay short.
- Write few tests. Each one should check useful behavior end to end, such as a sensor showing the right state for a realistic device response. Do not test things that obviously work, and do not write tests that only repeat the code.

## Development

Requires Python 3.13 and, on Linux, `libturbojpeg0` (`sudo apt-get install libturbojpeg0`).

```sh
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements_test.txt
```

Run the tests and lint, the same as CI:

```sh
pytest
ruff check custom_components tests
```

Tests mock the comma API with `aioclient_mock`. See `tests/common.py` for the shared fixtures and `register_api`.

The integration talks to two services: the comma API (stats, routes, location) and Athena, which reaches the live device. Athena only works while the device is online and uses the device's own connection.
