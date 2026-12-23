# Full platform teardown inventory

Keep cloud services suspended during offline validation. The `cleanup` operation is destructive and has a separate approval and project confirmation. For a test, restore drill, failed bootstrap or partial run, delete only the temporary resources recorded for that specific run through its own approved cleanup path. Never use `cleanup_all.sh` for that work.

## Independent review

Use the deployment record and independently verified ownership inventory. Check every resource and everything covered by a recursive delete, including dataset contents, cluster instances, repository images, key versions and network attachments. Stop if any target is shared, unknown or outside the approved project. Resolve the exact billing account, project number and provider-assigned IDs before approval.

Supply `CLEANUP_INVENTORY_PATH` and the lowercase SHA-256 of the reviewed file bytes as `CLEANUP_INVENTORY_SHA256` through the protected operation environment. Both belong in the independent Phase 5 `cleanup` approval. Keep the private inventory outside the repository and exclude credentials, secret values and user data. A digest made from the current file by the teardown command cannot establish independent review.

## Inventory format

Use a regular JSON file of at most 64 KiB, with unique keys. The following table lists all top-level fields. See the executable synthetic example in [test_cleanup_all.py](../tests/test_cleanup_all.py) and the exact checks in [teardown_inventory.py](../setup/teardown_inventory.py).

| Field | Required value |
| --- | --- |
| `schema_version`, `operation`, `run_id` | Integer `1`, literal `full-platform-teardown`, and the reviewed teardown run identifier. |
| `project`, `project_number`, `region`, `billing_account` | Exact strings. Use the billing account ID without the `billingAccounts/` prefix. |
| `resources` | Every key in `TARGETS` mapped to its reviewed string value. Use full service account emails, secret names only, and empty strings for unused optional dispatch fields. Include lifecycle and Toolbox base names. Their derived resume, suspend, retention and dispatch names are covered by the same approval. |
| `budget` | Full ID such as `billingAccounts/AAAAAA-BBBBBB-CCCCCC/budgets/example`, or JSON `null` for no managed budget. |
| `policies`, `uptime`, `dashboards` | Three separate objects mapping exact managed display names to full `projects/PROJECT/COLLECTION/ID` names, using `alertPolicies`, `uptimeCheckConfigs` and `dashboards` respectively. Use an empty object if none were provisioned. |
| `log_metrics` | Sorted list of reviewed metric IDs. `monitoring_targets` covers the base set and any configured dispatch and assistant metrics, including historical targets when alerts have been disabled. |
| `kms_versions` | Empty object when CMEK is disabled. Otherwise map each of the three approved key names to a list of authorized numeric version strings, including an empty list for a key with no active versions. |

## Failure and readback

Before the first deletion the script checks the live project number, billing account, managed IDs, IAM bindings, log exclusion and any KMS versions against the approved scope. Provisioning and cleanup both require an exact budget display name and a singleton project filter matching this project's ID or number. Budgets belonging only to other projects remain untouched. Duplicate matches, shared scope, missing billing identity, malformed listings and unapproved managed IDs stop the operation.

Readback checks all targeted resource classes. A permission error, conflicting diagnostics, unrecognized absence message, malformed readback, remaining IAM grant or surviving resource prevents success. Treat the result as incomplete, retain the bounded failure labels and reconcile the affected IDs before any approved retry. The operation retains shared infrastructure outside its scope, including the billing account, notification channels and default build identity. KMS metadata remains, and scheduled version destruction needs later independent confirmation.

The regression suite uses local command doubles. It cannot attest to live IAM, deletion, alert delivery, billing cessation or irreversible erasure.
