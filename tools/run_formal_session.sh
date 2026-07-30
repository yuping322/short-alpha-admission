#!/usr/bin/env bash
set -euo pipefail

CONTROL_PROJECT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT="${SAA_FORMAL_PROJECT:?SAA_FORMAL_PROJECT must point to the frozen computation release}"
STATE_ROOT="${SAA_STATE_ROOT:?SAA_STATE_ROOT is required}"
DATA_ROOT="${SAA_DATA_ROOT:?SAA_DATA_ROOT is required}"
BOOK_ID="${SAA_PAPER_BOOK_ID:?SAA_PAPER_BOOK_ID is required}"
PYTHON="${SAA_FORMAL_PYTHON:?SAA_FORMAL_PYTHON must point to the frozen computation Python}"
TRADE_DATE="${1:?trade date is required}"

"$PYTHON" -u "$CONTROL_PROJECT/ops/pending_namechange.py" \
    --books-root "$STATE_ROOT/short_alpha_review/paper" \
    --book-prefix "$BOOK_ID" --data-root "$DATA_ROOT" --trade-date "$TRADE_DATE"

exec "$PROJECT/daily_paper_pipeline.sh" "$TRADE_DATE"
