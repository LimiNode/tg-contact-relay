# FastAPI / OpenTelemetry regression, 5 December 2026

This is the historical pre-release qualification record. The fix and README PRs
have since been accepted; current installation and deployment guidance is in
[the v0.1.2 release notes](../releases/v0.1.2.md). HOLD/candidate statements below
describe the investigation snapshot, not the current release status.

## Controlled experiment

The immutable relay base is `3d40043b96b627a7870532d81c7f836b75611812`.
Application files, configuration defaults and the 488 tests were unchanged.
Each arm used a separate clean Windows x86_64 venv. Within each Python version,
the complete installed-distribution maps differ **only** in `opentelemetry-api`.
FastAPI 0.165.1, Starlette 1.10.0, aiogram 3.34.0, Pydantic 2.14.4 and HTTPX 0.29.0
are identical. Test providers use synthetic data; no real messages were sent.

| Interpreter | OTel API | Full test result |
| --- | --- | --- |
| Python 3.12 | 1.45.3 | 488 passed, 1 warning in 117.44s (0:01:57) |
| Python 3.12 | 1.46.0 | 64 failed, 424 passed, 2 warnings in 123.30s (0:02:03) |
| Python 3.13 | 1.45.3 | 488 passed, 1 warning in 103.45s (0:01:43) |
| Python 3.13 | 1.46.0 | 64 failed, 424 passed, 2 warnings in 118.34s (0:01:58) |

[Exact signatures, provider classes and telemetry probe](otel-20261205/ab-results.json).
[Frozen common test environment](otel-20261205/ab-frozen-windows.txt).
The latter is an experiment input for Windows, not the Linux deployment constraint.

## Reproduce

Check out the immutable baseline above in a separate directory. For each of
Python 3.12 and 3.13, create two fresh venvs and run from that baseline source:

```sh
python -m pip install -r /path/to/ab-frozen-windows.txt
# A only; B keeps the supplied 1.46.0 pin:
python -m pip install --no-deps opentelemetry-api==1.45.3
python -m pip install --no-deps -e .
python -m pip check
python -m pytest -q
```

Use the matching interpreter in each arm. Do not apply this negative-control
procedure to the corrected package or a production venv. Compare full `pip list`
maps before testing; only the OTel API version may differ within a pair.

## Two upstream incompatibilities

FastAPI 0.165.1 `fastapi/telemetry/_asgi.py:332` passes name, version and provider
positionally. API 1.46.0 accepts only `name` positionally; the remaining arguments
are keyword-only. The older `_logs` facade is also deprecated.

Separately, its default provider moves from
`opentelemetry._logs._internal.ProxyLoggerProvider` to
`opentelemetry.logs._internal.ProxyLoggerProvider`. FastAPI's literal deferred-
provider table misses it. `FastAPI()._native_telemetry.enabled()` changes from
false to true without any SDK/exporter configuration, then the request fails at
the incompatible call. Merely rewriting the call would not fix false activation.

Upstream sources checked on 5 December 2026:

- [FastAPI #16871](https://github.com/fastapi/fastapi/issues/16871), closed in favor
  of [discussion #16870](https://github.com/fastapi/fastapi/discussions/16870), not
  confirmation of a released fix.
- [FastAPI 0.165.1 on PyPI](https://pypi.org/project/fastapi/0.165.1/), still the
  latest release at inspection; the inspected master retained the positional call.
- [OTel 1.46.0 changelog](https://github.com/open-telemetry/opentelemetry-python/blob/v1.46.0/CHANGELOG.md)
  describes the logs API changes and ongoing breaking changes for that signal.

The minimal downstream candidate bounds API below 1.46 and leaves application
logic and tests unchanged. Exact Linux constraints are separate from package
ranges. [Dependency/deployment policy](../dependencies.md) explains refresh and CI.

## Privacy and security observations

The experiment has no `opentelemetry-sdk` or exporter distributions. With API
1.45.3 FastAPI's native telemetry is inactive by default. False activation with
1.46.0 is a functional regression, not evidence that inquiry contents were sent
to an external collector. Upstream telemetry can log validation failures and
exception data when a provider is configured; automatic exporter setup is opt-in.
This candidate adds no telemetry configuration or exporter.

PyPI metadata reported no advisories for FastAPI 0.165.1 and OTel API 1.45.3/1.46.0;
an OSV batch query returned no matches for the 34 pinned Linux runtime packages.
These are dated advisory checks, not a general security guarantee.

The working instance was inspected read-only: it retains API 1.45.3, the same
service PID, active/running state and zero restarts before/after the version read.
No secret/configuration files were read, and no dependency, service, database or
server change was made. Release v0.1.2 and any production update remain separate
acceptance decisions. README PR #10 stays HOLD until the fix is accepted.

## Candidate qualification

Implementation commit `15ad6a229be3f8528ca77936eca20bb34fb2e402` passed both
[PR CI](https://github.com/LimiNode/tg-contact-relay/actions/runs/47429651443) and
[push CI](https://github.com/LimiNode/tg-contact-relay/actions/runs/47429640108).
Each run tested Python 3.12/3.13 × qualified/latest-compatible dependencies:
four sets of 488 passing tests and eight independent runtime-only wheel/sdist
install checks, including a real in-process HTTP request. Local wheel/sdist builds
and archive-inventory checks also pass. Check the PR for CI on subsequent commits.
