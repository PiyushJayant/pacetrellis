# PaceTrellis

PaceTrellis helps you organize tasks, notes and calendar events. Select tasks to build a goal, track your progress and review proposed study times before adding them to your calendar. Reports summarize your activity within the configured retention period.

**[Phase 11 is on hold](docs/RELEASE_READINESS.md).** Review the [single-maintainer staging controls](docs/MAINTAINER_APPROVAL.md) before qualifying a release. Keep GCP services suspended and billing disabled. The [implementation plan](docs/RELEASE_ACCEPTANCE.md#acceptance-by-capability) lists the checks for each phase.

## Application

The [PaceTrellis repository](https://github.com/PiyushJayant/pacetrellis) uses the Python package [`pacetrellis`](pacetrellis/__init__.py). ADK loads [`pacetrellis.agent.root_agent`](pacetrellis/agent.py). The console is served at `/console`.

Start with the [console journey](docs/CONSOLE.md) and [architecture](docs/ARCHITECTURE.md). The [FastAPI entry point](main.py) serves the console and assistant. Personal changes pass through identity, ownership and consent checks. A separate [private worker](pacetrellis/dispatch.py) handles optional dispatch. Keep dispatch, schedules, uptime checks and replication off.

| Area | Guide |
|---|---|
| Access and data protection | [Identity and roles](docs/IDENTITY.md), [security](SECURITY.md), [privacy maintenance](docs/PRIVACY_MAINTENANCE.md) |
| Goals, approvals and recovery | [Workflow templates](docs/PERSISTENT_TASKS.md), [sessions and calendar](docs/PERSISTENT_RUNTIME.md) |
| Model behavior and cost | [Evaluations](docs/EVALUATION.md), [quotas](docs/QUOTAS.md), [reporting](docs/REPORTING.md) |
| Operational evidence | [Telemetry](docs/TELEMETRY.md), [monitoring and performance](docs/MONITORING_AND_LOAD_VALIDATION.md) |

## Local validation

Use a clean checkout without deployment settings, credential mounts or provider access. Use synthetic identities and a disposable loopback database. No cloud project is required. Use stable CPython 3.15 for development, validation and release, and Node 22 for checking and building `frontend/`. On Windows select the interpreter explicitly, for example `py -3.15`, and use the resulting environment's `Scripts\python.exe` for every check.

For a dependency-free first check from the repository root, run the following with the selected release interpreter.

```bash
python -I -B -S setup/check_python.py
python -B -S -m setup.offline_release_checks
```

For the web console bundle in `frontend/`, run `npm ci && npm run lint && npm run typecheck && npm test && npm audit --omit=dev --audit-level=high && npm run build` (output commits deterministically into `pacetrellis/console/`).

Follow the [local acceptance sequence](docs/RELEASE_ACCEPTANCE.md#local-acceptance-sequence) for fresh offline installs, direct pin checks, test ownership, the complete regression suite, audit, image builds and cleanup. [CI](.github/workflows/ci.yml) runs the full set of checks in one required `test` job. The [suite guard](setup/ci_pytest.py) rejects missing test modules, skipped cases, deselection and incomplete reports. Never point these tests at a shared PostgreSQL instance.

### Offline image checks

Use a local Linux amd64 Docker Engine with BuildKit and the containerd image store. Preload the approved `python:3.15-slim` image and the Linux amd64 manifest from the pinned Toolbox index. Both must be addressable by their full SHA-256 digests. A configuration ID alone cannot establish that binding. The [image checker](setup/offline_images.py) requires the original index bytes, a directory of Linux wheels and a reviewed SHA256SUMS file with one lowercase SHA-256, two spaces and a wheel filename per line. Supply these outside the checkout.

Before loading an offline base with `docker image load --input`, verify the archive against an independently approved checksum. Confirm the loopback aliases are unused. Check the exact image IDs with local inspection. A missing or different digest blocks the check. Run the image builds and database suites separately on disk-constrained machines.

```bash
python -m setup.offline_images \
  --python-digest "${PYTHON_DIGEST:?}" --toolbox-index "${TOOLBOX_INDEX:?}" \
  --wheels "${LINUX_WHEELS:?}" --hashes "${WHEEL_HASHES:?}"
```

The checker stages reviewed files in a temporary directory. It maps the Dockerfile bases to unique loopback aliases and mounts verified wheels only during installation. It disables pulling and build networking, inspects all four payloads and runs isolated Python and migration checks. It removes its own image tags and test containers. If a digest or dependency is missing, stop. Keep registry access outside acceptance.

## Release operations

Use the [release and recovery guide](docs/RELEASE_AND_RECOVERY.md) for installation, upgrades and rollback rehearsals. The [configuration template](.env.example) defaults to demo. Keep deployment settings and [independent approvals](docs/CLOUD_AUTHORIZATION.md) out of tests, builds and version control.

The [operator checklist](docs/OPERATOR_CHECKLIST.md) covers separately authorized work. See [rollout](docs/ROLLOUT.md), [suspension](docs/SHUTDOWN.md) and [full teardown](docs/TEARDOWN_INVENTORY.md) for each operation's scope.
