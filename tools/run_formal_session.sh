#!/usr/bin/env bash
set -euo pipefail

CONTROL_PROJECT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT="${SAA_FORMAL_PROJECT:?SAA_FORMAL_PROJECT must point to the frozen computation release}"
STATE_ROOT="${SAA_STATE_ROOT:?SAA_STATE_ROOT is required}"
DATA_ROOT="${SAA_DATA_ROOT:?SAA_DATA_ROOT is required}"
BOOK_ID="${SAA_PAPER_BOOK_ID:?SAA_PAPER_BOOK_ID is required}"
PYTHON="${SAA_FORMAL_PYTHON:?SAA_FORMAL_PYTHON must point to the frozen computation Python}"
RESOURCE_ROOT="$("$PYTHON" -c 'from short_alpha_admission.plugins.resources import extension_resources_root; print(extension_resources_root())')"
TRADE_DATE="${1:?trade date is required}"

"$PYTHON" -u "$CONTROL_PROJECT/ops/pending_namechange.py" \
    --books-root "$STATE_ROOT/short_alpha_review/paper" \
    --book-prefix "$BOOK_ID" --data-root "$DATA_ROOT" --trade-date "$TRADE_DATE"

"$PROJECT/ops/bin/daily_paper_pipeline.sh" "$TRADE_DATE"

# Reporting is controller-owned: the frozen computation runtime above remains
# untouched, while the current control release renders the stable daily views.
FORMAL_INDEX_ROOT="${SAA_FORMAL_INDEX_ROOT:-$STATE_ROOT/short_alpha_review/formal-index}"
DAILY_INDEX_ROOT="${SAA_DAILY_INDEX_ROOT:-$STATE_ROOT/short_alpha_review/daily-index}"
CANDIDATE_INDEX_ROOT="${SAA_CANDIDATE_INDEX_ROOT:-$HOME/.short-alpha-admission/candidate-state/candidate-index}"
PROFILE="${SAA_PAPER_PROFILE:-$RESOURCE_ROOT/profiles/forward_paper_daily_v7.yaml}"
"$PYTHON" -u "$CONTROL_PROJECT/ops/formal_index.py" \
    --output-root "$STATE_ROOT/short_alpha_review/paper" --book-id "$BOOK_ID" \
    --trade-date "$TRADE_DATE" --profile "$PROFILE" --index-root "$FORMAL_INDEX_ROOT"
"$PYTHON" -u "$CONTROL_PROJECT/ops/daily_index.py" \
    --output-root "$DAILY_INDEX_ROOT" --trade-date "$TRADE_DATE" \
    --formal-index "$FORMAL_INDEX_ROOT" --candidate-index "$CANDIDATE_INDEX_ROOT"
