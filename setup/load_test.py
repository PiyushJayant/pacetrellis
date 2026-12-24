"""Bounded, billing-gated analytics load test with an enforceable SLO contract."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, TextIO
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from google.cloud import bigquery

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from productivity_intelligence.analytics_contract import (  # noqa: E402
    EVENT_COUNTS,
    parse_scan_bytes_per_day,
    require_query_budget,
    require_retained_start,
    validate_rows,
)
from setup.candidate_probe import evidence_file  # noqa: E402
from setup.cloud_guard import require_cloud_approval  # noqa: E402
from setup.load_inventory import seed_inventory  # noqa: E402

IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,1023}$")
PROJECT_ID = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
REGION = re.compile(r"^[a-z]+-[a-z]+[0-9]$")


@dataclass(frozen=True)
class LoadTestContract:
    concurrency: int = 5
    samples: int = 20
    range_days: int = 90
    query_timeout_seconds: int = 60
    p95_limit_seconds: float = 5.0
    p99_limit_seconds: float = 10.0
    max_error_rate_percent: float = 1.0
    fixture_events: int = 1_000_000
    maximum_bytes_billed: int = 1_073_741_824

    @classmethod
    def from_env(cls) -> LoadTestContract:
        """Use the same reviewed settings when measuring and verifying load."""
        contract = cls(
            concurrency=int(os.getenv("LOAD_TEST_CONCURRENCY", "5")),
            samples=int(os.getenv("LOAD_TEST_SAMPLES", "20")),
            range_days=int(os.getenv("LOAD_TEST_RANGE_DAYS", "90")),
            query_timeout_seconds=int(os.getenv("LOAD_TEST_QUERY_TIMEOUT_SECONDS", "60")),
            p95_limit_seconds=float(os.getenv("LOAD_TEST_P95_LIMIT_SECONDS", "5")),
            p99_limit_seconds=float(os.getenv("LOAD_TEST_P99_LIMIT_SECONDS", "10")),
            max_error_rate_percent=float(os.getenv("LOAD_TEST_MAX_ERROR_RATE_PERCENT", "1")),
            fixture_events=int(os.getenv("LOAD_TEST_FIXTURE_EVENTS", "1000000")),
            maximum_bytes_billed=int(
                os.getenv("LOAD_TEST_MAX_BYTES_BILLED", "1073741824")
            ),
        )
        contract.validate()
        return contract

    def validate(self) -> None:
        if not 1 <= self.concurrency <= 20:
            raise ValueError("concurrency must be between 1 and 20")
        if not 1 <= self.samples <= 200:
            raise ValueError("samples must be between 1 and 200")
        if not 1 <= self.range_days <= 730:
            raise ValueError("range_days must be between 1 and 730")
        if not 1 <= self.query_timeout_seconds <= 300:
            raise ValueError("query_timeout_seconds must be between 1 and 300")
        if not (
            0 < self.p95_limit_seconds <= self.p99_limit_seconds < math.inf
        ):
            raise ValueError("latency limits must be positive and p99 must be >= p95")
        if not 0 <= self.max_error_rate_percent <= 100:
            raise ValueError("max_error_rate_percent must be between 0 and 100")
        if self.fixture_events not in {1_000_000, 10_000_000}:
            raise ValueError("fixture_events must be the approved 1M or 10M baseline")
        if not 1 <= self.maximum_bytes_billed <= 10_737_418_240:
            raise ValueError("maximum_bytes_billed must be between 1 byte and 10 GiB")


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(len(ordered) * fraction))
    return ordered[rank - 1]


def evaluate(
    latencies: list[float], failures: int, contract: LoadTestContract
) -> dict[str, object]:
    contract.validate()
    if type(failures) is not int or failures < 0 or any(
        type(t) not in (float, int) or not math.isfinite(t) or t <= 0 for t in latencies
    ):
        raise ValueError("Invalid load measurements")
    total = len(latencies) + failures
    error_rate = (failures / total * 100) if total else 100.0
    p95 = percentile(latencies, 0.95)
    p99 = percentile(latencies, 0.99)
    violations: list[str] = []
    if not latencies or total != contract.samples:
        violations.append("sample_count")
    if p95 > contract.p95_limit_seconds:
        violations.append("p95_latency")
    if p99 > contract.p99_limit_seconds:
        violations.append("p99_latency")
    if error_rate > contract.max_error_rate_percent:
        violations.append("error_rate")
    return {
        "schema_version": 1,
        "evidence_type": "analytics_load_test",
        "generated_at": datetime.now(UTC).isoformat(),
        "status": "pass" if total and not violations else "fail",
        "samples_attempted": total,
        "samples_succeeded": len(latencies),
        "samples_failed": failures,
        "error_rate_percent": round(error_rate, 4),
        "mean_seconds": round(statistics.mean(latencies), 4) if latencies else None,
        "p95_seconds": round(p95, 4) if latencies else None,
        "p99_seconds": round(p99, 4) if latencies else None,
        "violations": violations,
        "contract": asdict(contract),
    }


def run_query(
    client: bigquery.Client,
    region: str,
    sql: str,
    config: bigquery.QueryJobConfig,
    timeout: int,
    start: date,
    end: date,
) -> tuple[float, tuple[int, ...]]:
    started = time.perf_counter()
    result = client.query(sql, job_config=config, location=region, job_retry=None).result(
        timeout=timeout, max_results=(end - start).days + 2
    )
    rows = validate_rows(
        result, start, end, "day", backend="federated", timezone=os.environ["DEFAULT_TIMEZONE"]
    )
    if not rows:
        raise ValueError("No personal activity observed for the load fixture")
    # A task cohort is another view of the same facts. Counting it again
    # would allow an undersized fixture to pass.
    observed = tuple(sum(int(row[field]) for row in rows) for field in EVENT_COUNTS)
    return time.perf_counter() - started, observed


def _identifier(value: str, label: str) -> str:
    if not IDENTIFIER.fullmatch(value):
        raise ValueError(f"{label} is not a valid BigQuery identifier")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--project", default=os.getenv("GOOGLE_CLOUD_PROJECT", ""))
    parser.add_argument("--region", default=os.getenv("REGION", "us-central1"))
    parser.add_argument("--dataset", default=os.getenv("BIGQUERY_DATASET", ""))
    parser.add_argument(
        "--procedure", default=os.getenv("BIGQUERY_ANALYTICS_PROCEDURE", "")
    )
    parser.add_argument("--tenant-id", default=os.getenv("LOAD_TEST_TENANT_ID", ""))
    parser.add_argument("--subject-id", default=os.getenv("LOAD_TEST_SUBJECT_ID", ""))
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--evidence", default=os.getenv("LOAD_TEST_EVIDENCE_PATH", ""))
    args = parser.parse_args()
    with ExitStack() as stack:
        result, stream = _run(args, stack)
        output = json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n"
        if stream is not None:
            stream.write(output)
    print(output, end="")
    if args.execute and result["status"] != "pass":
        raise SystemExit(1)


def _run(args: argparse.Namespace, stack: ExitStack) -> tuple[dict[str, object], TextIO | None]:
    def reserve() -> TextIO | None:
        if not args.evidence:
            return None
        try:
            return stack.enter_context(evidence_file(Path(args.evidence)))
        except (OSError, RuntimeError, ValueError):
            raise ValueError("Expected a fresh JSON evidence file outside the checkout") from None

    contract = LoadTestContract.from_env()
    if not PROJECT_ID.fullmatch(args.project) or not REGION.fullmatch(args.region):
        raise ValueError("project or region identifier is invalid")
    for value, label in ((args.dataset, "dataset"), (args.procedure, "procedure")):
        _identifier(value, label)
    plan: dict[str, object] = {
        "schema_version": 1,
        "evidence_type": "analytics_load_test_plan",
        "mode": "execute" if args.execute else "plan",
        "billable": True,
        "project": args.project,
        "region": args.region,
        "dataset": args.dataset,
        "procedure": args.procedure,
        "contract": asdict(contract),
    }
    if not args.execute:
        return plan, reserve()
    require_cloud_approval(args.project, "load")
    if (args.region != os.environ["REGION"] or args.dataset != os.environ["BIGQUERY_DATASET"]
            or args.procedure != os.environ["BIGQUERY_ANALYTICS_PROCEDURE"]
            or args.tenant_id != os.environ["LOAD_TEST_TENANT_ID"]
            or args.subject_id != os.environ["LOAD_TEST_SUBJECT_ID"]):
        raise ValueError("Load target differs from approved configuration")
    if not args.project or not args.tenant_id or not args.subject_id:
        raise ValueError("project and backend-injected test identities are required")

    timezone = os.environ["DEFAULT_TIMEZONE"]
    end = datetime.now(ZoneInfo(timezone)).date()
    start = end - timedelta(days=contract.range_days - 1)
    require_retained_start(start, timezone, int(os.environ["PRIVACY_RETENTION_DAYS"]))
    require_query_budget(
        contract.range_days, max_days=int(os.environ["ANALYTICS_MAX_RANGE_DAYS"]),
        timeout_seconds=contract.query_timeout_seconds, max_bytes=contract.maximum_bytes_billed,
        scan_bytes_per_day=parse_scan_bytes_per_day(os.getenv("ANALYTICS_SCAN_BYTES_PER_DAY")),
    )
    release = os.getenv("RELEASE_SHA") or os.getenv("GITHUB_SHA")
    if release is not None and (
        not re.fullmatch(r"[0-9a-f]{40}", release) or release == "0" * 40
        or os.getenv("GITHUB_SHA", release) != release
    ):
        raise ValueError("Invalid load release binding")
    digest, inventory, _ = seed_inventory(
        args.project, args.region, args.tenant_id, args.subject_id, release,
        start, end, timezone, contract.fixture_events,
    )
    stream = reserve()
    sql = (
        f"CALL `{args.project}.{args.dataset}.{args.procedure}`"
        "(@start,@end,'day',@tenant,@subject)"
    )
    # Plan rendering and offline release evidence need only the contract.
    from google.cloud import bigquery

    config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("start", "DATE", start),
            bigquery.ScalarQueryParameter("end", "DATE", end),
            bigquery.ScalarQueryParameter("tenant", "STRING", args.tenant_id),
            bigquery.ScalarQueryParameter("subject", "STRING", args.subject_id),
        ],
        use_query_cache=False,
        maximum_bytes_billed=contract.maximum_bytes_billed,
    )
    config.job_timeout_ms = contract.query_timeout_seconds * 1000
    client = bigquery.Client(project=args.project)
    latencies: list[float] = []
    sizes: set[tuple[int, ...]] = set()
    failures = active = peak = 0
    lock = threading.Lock()

    def sample() -> tuple[float, tuple[int, ...]]:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            return run_query(client, args.region, sql, config,
                             contract.query_timeout_seconds, start, end)
        finally:
            with lock:
                active -= 1

    began = time.perf_counter()
    try:
        with ThreadPoolExecutor(max_workers=contract.concurrency) as executor:
            futures = [executor.submit(sample) for _ in range(contract.samples)]
            for future in as_completed(futures):
                try:
                    elapsed, count = future.result()
                except Exception:  # Omit provider internals from evidence.
                    failures += 1
                else:
                    latencies.append(elapsed)
                    sizes.add(count)
        duration = time.perf_counter() - began
    finally:
        client.close()
    result = evaluate(latencies, failures, contract)
    verified = sizes == {tuple(inventory[key] for key in EVENT_COUNTS)}
    if not verified:
        result["status"] = "fail"
        violations = result["violations"]
        if not isinstance(violations, list):
            raise RuntimeError("Invalid load test violations structure")
        violations.append("fixture_size")
    result.update({
        "project": args.project, "region": args.region, "reporting_timezone": timezone,
        "start_date": start.isoformat(), "end_date": end.isoformat(),
        "release_sha": release, "dataset": args.dataset, "procedure": args.procedure,
        "inventory_sha256": digest, "observed_counts": inventory,
        "fixture_size_verified": verified, "fixture_events_observed": (
            sum(next(iter(sizes))) if len(sizes) == 1 else None
        ),
        "elapsed_seconds": duration, "peak_concurrency": peak,
    })
    return result, stream


if __name__ == "__main__":
    main()
