# Productivity Intelligence Platform

Use the assistant to organize personal tasks, notes and calendar events. The authenticated console turns owned tasks into a goal, checks progress and proposes study slots for approval. Reports summarize personal activity within the retained history.

**Live release on hold.** Keep GCP services suspended and billing disabled. Phase 11 is locked. See [release readiness](docs/RELEASE_READINESS.md) for the current candidate and [the implementation plan](docs/IMPLEMENTATION_PHASES.md) for acceptance criteria.

## Application

Start with the [console journey](docs/CONSOLE.md) and [architecture](docs/ARCHITECTURE.md). The [FastAPI entry point](main.py) serves the console and assistant. Personal changes pass through identity, ownership and consent checks. A separate [private worker](productivity_intelligence/dispatch.py) handles optional dispatch. Keep dispatch, schedules, uptime checks and replication off.

| Area | Guide |
|---|---|
| Access and data protection | [Identity and roles](docs/IDENTITY.md), [security](SECURITY.md), [privacy maintenance](docs/PRIVACY_MAINTENANCE.md) |
| Goals, approvals and recovery | [Workflow templates](docs/PERSISTENT_TASKS.md), [sessions and calendar](docs/PERSISTENT_RUNTIME.md) |
| Model behavior and cost | [Evaluations](docs/EVALUATION.md), [quotas](docs/QUOTAS.md), [reporting](docs/REPORTING.md) |
| Operational evidence | [Telemetry](docs/TELEMETRY.md), [monitoring and performance](docs/PHASE_9_MONITORING_EVIDENCE.md) |

## Local validation

Use a clean checkout without deployment settings, credential mounts or provider access. Use synthetic identities and a disposable loopback database. No cloud project is required. CPython 3.15 is the release baseline. Independently test 3.14, 3.13, 3.12 and 3.11 for compatibility. On Windows select the interpreter explicitly, for example `py -3.15`, and use the resulting environment's `Scripts\python.exe` for every check.

For a dependency-free first check from the repository root, run the following with the selected release interpreter.

```bash
python -I -B -S setup/check_python.py
python -B -S -m setup.phase3_validate
```

Follow the [local acceptance sequence](docs/IMPLEMENTATION_PHASES.md#local-acceptance-sequence) for fresh offline installs, direct pin checks, test ownership, the complete regression suite, audit, image builds and cleanup. [CI](.github/workflows/ci.yml) requires all five versions. The [suite guard](setup/ci_pytest.py) rejects missing test modules, skipped cases, deselection and incomplete reports. Never point these tests at a shared PostgreSQL instance.

### Offline image checks

Use a local Linux amd64 Docker Engine with BuildKit and the containerd image store. Preload the approved `python:3.15-slim` image and the Linux amd64 manifest from the pinned Toolbox index. Both must be addressable by their full SHA-256 digests. A configuration ID alone cannot establish that binding. The [image checker](setup/offline_images.py) requires the original index bytes, a directory of Linux wheels and a reviewed SHA256SUMS file with one lowercase SHA-256, two spaces and a wheel filename per line. Supply these outside the checkout.

When the local image list is empty, verify the [offline archive digests](docs/RELEASE_READINESS.md) before loading the saved Python base and the Linux bundle's `pinned.tar` with `docker image load --input`. Check that their loopback aliases are unused first. Confirm the exact image IDs with local inspection. A missing or different digest blocks the check. Run the image builds and database suites separately on disk-constrained machines.

```bash
python -m setup.offline_images \
  --python-digest "${PYTHON_DIGEST:?}" --toolbox-index "${TOOLBOX_INDEX:?}" \
  --wheels "${LINUX_WHEELS:?}" --hashes "${WHEEL_HASHES:?}"
```

The checker stages reviewed files in a temporary directory. It maps the Dockerfile bases to unique loopback aliases and mounts verified wheels only during installation. It disables pulling and build networking, inspects all four payloads and runs isolated Python and migration checks. It removes its own image tags and test containers. If a digest or dependency is missing, stop. Keep registry access outside acceptance.

## Release operations

[Phase 10](docs/PHASE_10_RELEASE_SHUTDOWN.md) covers offline release and rollback rehearsals. The [single-maintainer review](docs/IMPLEMENTATION_PHASES.md#single-maintainer-review-for-pr-15) covers offline acceptance and merge of PR #15. Live work still requires independent approval. [Phase 5 controls](docs/PHASE_5_AUTH_CONTROLS.md) guard separately authorized Phase 11 operations. Keep the protected environment file out of tests, builds and version control. The [configuration template](.env.example) documents available settings. The default demo profile is unsuitable for production.

The [operator checklist](docs/OPERATOR_CHECKLIST.md), [release sequence](docs/RUNTIME_PHASES_6_12.md#operator-release-sequence), [rollout](docs/ROLLOUT.md), [suspension](docs/SHUTDOWN.md) and [teardown inventory](docs/TEARDOWN_INVENTORY.md) describe the controls for an approved window. No live action is authorized.
