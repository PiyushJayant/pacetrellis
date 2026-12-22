#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=setup/common.sh
source "${SCRIPT_DIR}/common.sh"

[[ $# -le 1 ]] || { echo "Expected one monitoring action." >&2; exit 2; }
if [[ "${1:-plan}" == "plan" ]]; then
  cd "${REPO_ROOT}"
  "${PYTHON_BIN}" -m setup.observability_contract
  exit 0
fi

[[ "$1" == "apply" ]] || { echo "Expected monitoring plan or apply." >&2; exit 2; }
require_phase5 monitoring-apply full resume
preflight
cd "${REPO_ROOT}"
"${PYTHON_BIN}" -m setup.monitoring_apply
