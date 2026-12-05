# Dependency qualification

The compatibility correction is included in v0.1.2. The v0.1.1 tag and published
archives stay unchanged. Existing v0.1.1 instances using API 1.45.3 can remain in
service until a separately planned upgrade; publishing this package does not
update a deployment or restart a service.

## Package ranges and deployment constraints

`pyproject.toml` describes compatible package ranges. It temporarily adds
`opentelemetry-api>=1.44,<1.46`: FastAPI 0.165.1 resolves 1.46.0 but calls its logs
API with an incompatible signature. It also misidentifies the moved deferred
logger provider as configured. See [FastAPI #16871](https://github.com/fastapi/fastapi/issues/16871)
and the linked discussion. Closing that issue did not publish a fixed release;
the inspected FastAPI master still contains the positional call.

`requirements/runtime-linux-py3.12.txt` and `runtime-linux-py3.13.txt` pin the full
runtime dependency graph for Linux x86_64. They are separate from package ranges,
test/build tools and the application version. Do not use the Linux files on
Windows or another architecture. The package still supports ordinary resolution
on supported platforms; the exact deployment sets are qualified only on Linux.

From the reviewed source archive/checkout containing the matching constraints:

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -c requirements/runtime-linux-py3.12.txt .
python -m pip check
```

For Python 3.13, use that interpreter and `runtime-linux-py3.13.txt`. A wheel can
replace `.` when paired with these same constraints. Confirm its checksum against
the qualified release artifacts. Constraints pin dependencies, not the application
artifact or interpreter/OS image. Preserve the package checksum, constraints file,
Python patch version and platform in the deployment record. These constraints do
not silently change an already installed environment; use a clean venv for a
reviewed upgrade. They are version pins, not a hash-locked offline wheelhouse.

## Refresh and CI

The qualified CI lane uses the committed runtime constraints for tests and clean
wheel/sdist installs. The latest-compatible lane resolves the package ranges
without those constraints, on Python 3.12 and 3.13. Both run all existing tests,
archive checks and independent runtime-only installations. Weekly runs and manual
workflow dispatch detect changes in admissible upstream dependencies.

To prepare a new candidate set, use uv 0.13.13 outside the deployment venv:

```sh
uv pip compile pyproject.toml --python-version 3.12 \
  --python-platform x86_64-unknown-linux-gnu --no-annotate --no-header \
  --output-file requirements/runtime-linux-py3.12.txt
```

Repeat for 3.13, review the actual diff, then qualify both lanes and clean package
installs. Do not promote a refreshed set merely because resolution succeeds.
Reconsider the temporary OTel cap once a released FastAPI fix is tested with the
new logs API and its unconfigured-provider detection. The floating lane respects
the compatibility cap; it is not a test of intentionally excluded versions.

## Telemetry and privacy

The relay does not configure OpenTelemetry. The qualified API-only stack installs
neither an OTel SDK nor an exporter. In the 1.45.3 experiment, the default deferred
provider is recognized and FastAPI native telemetry remains inactive. In 1.46.0,
the false activation and signature error occur even without an SDK or exporter;
this by itself is not evidence that inquiry contents were sent elsewhere.

FastAPI can use externally configured providers, and its logs feature can capture
validation failures and exception messages. Its automatic exporter configuration
is opt-in through `FASTAPI_OTEL_AUTO_CONFIGURE=true` and requires suitable SDK/
exporter packages. No such configuration is added here. The investigation read
only installed distribution versions and service state on the existing VPS;
secret files and telemetry environment settings were not read or changed.
