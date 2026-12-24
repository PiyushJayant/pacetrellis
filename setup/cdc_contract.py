"""Render the narrowly scoped Datastream contract without cloud access."""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def build_contract(environment: dict[str, str]) -> dict[str, Any]:
    schema = environment["DATASTREAM_SOURCE_SCHEMA"]
    table = environment["DATASTREAM_SOURCE_TABLE"]
    if (schema, table) != ("public", "analytics_export_events"):
        raise ValueError("CDC is restricted to public.analytics_export_events")
    cidr = ipaddress.ip_network(environment["DATASTREAM_PEERING_CIDR"], strict=True)
    if cidr.version != 4 or cidr.prefixlen != 29:
        raise ValueError("DATASTREAM_PEERING_CIDR must be a canonical private IPv4 /29")
    if not cidr.is_private:
        raise ValueError("DATASTREAM_PEERING_CIDR must be private")
    freshness = int(environment["DATASTREAM_DATA_FRESHNESS_SECONDS"])
    if not 60 <= freshness <= 86400:
        raise ValueError("DATASTREAM_DATA_FRESHNESS_SECONDS must be 60..86400")
    return {
        "source": {
            "includeObjects": {
                "postgresqlSchemas": [
                    {"schema": schema, "postgresqlTables": [{"table": table}]}
                ]
            },
            "publication": environment["DATASTREAM_PUBLICATION"],
            "replicationSlot": environment["DATASTREAM_REPLICATION_SLOT"],
        },
        "destination": {
            "singleTargetDataset": {
                "datasetId": (
                    f"{environment['GOOGLE_CLOUD_PROJECT']}:"
                    f"{environment['BIGQUERY_DATASET']}"
                )
            },
            "dataFreshness": f"{freshness}s",
            "merge": {},
        },
        "rules": [
            {
                "objectFilter": {
                    "sourceObjectIdentifier": {
                        "postgresqlIdentifier": {"schema": schema, "table": table}
                    }
                },
                "customizationRules": [
                    {
                        "bigqueryPartitioning": {
                            "timeUnitPartition": {
                                "column": "occurred_at",
                                "partitioningTimeGranularity": (
                                    "PARTITIONING_TIME_GRANULARITY_DAY"
                                ),
                            }
                        }
                    },
                    {
                        "bigqueryClustering": {
                            "columns": [
                                "tenant_token",
                                "subject_token",
                                "event_type",
                            ]
                        }
                    },
                ],
            }
        ],
    }


def database_scope(env: Mapping[str, str], instance: str | None = None) -> str:
    """Bind job execution to the reviewed database and exported table."""
    if instance is None:
        instance = (
            f"projects/{env['GOOGLE_CLOUD_PROJECT']}/locations/{env['REGION']}/"
            f"clusters/{env['ALLOYDB_CLUSTER']}/instances/{env['ALLOYDB_INSTANCE']}"
        )
    fields = (
        "ALLOYDB_DATABASE", "CDC_DB_USER", "DATASTREAM_PUBLICATION",
        "DATASTREAM_REPLICATION_SLOT", "DATASTREAM_SOURCE_SCHEMA", "DATASTREAM_SOURCE_TABLE",
    )
    scope = [instance, *(env[key] for key in fields)]
    if not all(scope):
        raise ValueError("incomplete CDC database scope")
    return hashlib.sha256(json.dumps(scope, separators=(",", ":")).encode()).hexdigest()


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    data = dict(items)
    if len(data) != len(items):
        raise ValueError("duplicate resource field")
    return data


def verify_resource(
    environment: dict[str, str], resource: dict[str, Any], kind: str, owner: str,
) -> None:
    """Check provider readback against the approved profile IDs and rendered scope."""
    env = environment
    parent = f"projects/{env['GOOGLE_CLOUD_PROJECT']}/locations/{env['DATASTREAM_LOCATION']}"
    source = f"{parent}/connectionProfiles/{env['DATASTREAM_SOURCE_PROFILE']}"
    destination = f"{parent}/connectionProfiles/{env['DATASTREAM_DESTINATION_PROFILE']}"
    if kind == "source":
        profile = resource["postgresqlProfile"]
        if (
            resource["name"] != source
            or resource["privateConnectivity"]["privateConnection"]
            != f"{parent}/privateConnections/{env['DATASTREAM_PRIVATE_CONNECTION']}"
            or profile["hostname"] != env["DATASTREAM_DB_HOST"]
            or profile["port"] != int(env["DATASTREAM_DB_PORT"])
            or profile["database"] != env["ALLOYDB_DATABASE"]
            or profile["username"] != env["CDC_DB_USER"]
        ):
            raise ValueError("unexpected CDC source")
        return
    if kind == "destination":
        if resource["name"] != destination or resource["bigqueryProfile"] != {}:
            raise ValueError("unexpected CDC destination")
        return

    expected = build_contract(env)
    if (
        kind not in {"CREATED", "PAUSED", "RUNNING"}
        or resource["state"] != kind
        or not re.fullmatch(r"[0-9a-f]{32}", owner)
        or resource["labels"]["cdc_run"] != owner
        or resource["name"] != f"{parent}/streams/{env['DATASTREAM_STREAM']}"
        or resource["sourceConfig"] != {
            "sourceConnectionProfile": source, "postgresqlSourceConfig": expected["source"],
        }
        or resource["destinationConfig"] != {
            "destinationConnectionProfile": destination,
            "bigqueryDestinationConfig": expected["destination"],
        }
        or resource["ruleSets"] != expected["rules"]
        or resource["backfillAll"] != {}
        or "backfillNone" in resource
    ):
        raise ValueError("unexpected CDC stream")


def write_contract(contract: dict[str, Any], output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    for name in ("source", "destination", "rules"):
        path = output / f"{name}.json"
        path.write_text(json.dumps(contract[name], indent=2) + "\n", encoding="utf-8")
        path.chmod(0o600)


def main() -> None:
    parser = argparse.ArgumentParser()
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--output-dir", type=Path)
    action.add_argument("--database-scope", action="store_true")
    action.add_argument(
        "--verify", choices=["source", "destination", "CREATED", "PAUSED", "RUNNING"],
    )
    parser.add_argument("--owner", default="")
    args = parser.parse_args()
    if args.database_scope:
        print(database_scope(os.environ))
        return
    if args.verify:
        try:
            raw = sys.stdin.buffer.read(65537)
            if len(raw) > 65536:
                raise ValueError()
            resource = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
            verify_resource(dict(os.environ), resource, args.verify, args.owner)
        except (KeyError, TypeError, ValueError, RecursionError):
            parser.error("CDC resource readback is incomplete or differs from approval")
        return
    contract = build_contract(dict(os.environ))
    if args.output_dir:
        write_contract(contract, args.output_dir)
    else:
        print(json.dumps(contract, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
