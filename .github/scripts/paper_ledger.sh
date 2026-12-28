#!/usr/bin/env bash
# Shared by scheduled rehearsal books. Never initialize either on a miss.
set -euo pipefail
[[ "$BOOK" =~ ^[a-zA-Z0-9_-]+$ ]] || exit 1
book="var/short_alpha_review/paper/$BOOK"

validate_ledger() {
  local root="$1" last session
  last=$(jq -er '.last_trade_date' "$root/state.json") || return 1
  [[ "$last" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || return 1
  session="$root/sessions/trade_date=$last"
  [[ -s "$session/portfolio_daily_pnl.parquet" ]] || return 1
  jq -e --arg book "$BOOK" --arg day "$last" --arg profile "$PROFILE" \
    '.run_id == $book and .trade_date == $day and .status == "COMPLETE"
      and .runtime_config_id == $profile and .book_kind == "REHEARSAL"' \
    "$session/manifest.json" >/dev/null
}

case "$1" in
  restore)
    if [[ "$BOOK" != "$DEFAULT_BOOK" ]]; then
      echo "Custom rehearsal book, skipping scheduled release restore."
      exit 0
    fi
    # A cache save is best-effort. If it was evicted or failed, an older
    # cache can still match the prefix even though the Release advanced.
    if validate_ledger "$book" 2>/dev/null; then
      cached=$(jq -r .last_trade_date "$book/state.json")
      remote=$(gh release view "$LEDGER_TAG" -R "$GITHUB_REPOSITORY" --json assets \
        --jq ".assets[] | select(.name == \"$LEDGER_ASSET\") | .label" 2>/dev/null || true)
      if [[ ! "$remote" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ || "$cached" > "$remote" || "$cached" == "$remote" ]]; then
        echo "Resuming $BOOK from cache through $cached"
        exit 0
      fi
      echo "Release through $remote is newer than cache through $cached"
    fi
    # Extract separately so a partial cache cannot be merged into the snapshot.
    work=$(mktemp -d)
    trap 'rm -rf "${work:-}"' EXIT
    if ! gh release download "$LEDGER_TAG" -R "$GITHUB_REPOSITORY" -p "$LEDGER_ASSET" -D "$work"; then
      echo "::error::Cannot recover $BOOK from cache or $LEDGER_TAG. Refusing to start an empty book."
      exit 1
    fi
    tar -xzf "$work/$LEDGER_ASSET" -C "$work"
    validate_ledger "$work/$book" || exit 1
    mkdir -p var/short_alpha_review/paper
    if [[ -d "$book" ]]; then mv "$book" "$work/old-book"; fi
    mv "$work/$book" "$book"
    if [[ -d var/etf_defense ]]; then mv var/etf_defense "$work/old-etf"; fi
    if [[ -d "$work/var/etf_defense" ]]; then mv "$work/var/etf_defense" var/; fi
    echo "Restored $BOOK from $LEDGER_TAG"
    ;;
  check)
    # An HTML file alone can precede a failed CSV export or upload.
    day="$2"
    [[ "$day" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || exit 1
    if [[ -s "$book/holidays/$day.done" ]] &&
       grep -qE '^(周末休市|A 股法定节假日休市)' "$book/holidays/$day.done"; then
      echo "已确认 $day 休市。" >> "$GITHUB_STEP_SUMMARY"
    elif [[ -s "$book/published/$day.sha256" ]] &&
         (cd "$book" && sha256sum --status -c "published/$day.sha256"); then
      echo "$BOOK 已完成 $day 结算和日报发布。" >> "$GITHUB_STEP_SUMMARY"
    else
      echo "skip=false" >> "$GITHUB_OUTPUT"
      exit 0
    fi
    echo "skip=true" >> "$GITHUB_OUTPUT"
    ;;
  backup)
    [[ "$BOOK" == "$DEFAULT_BOOK" ]] || exit 1
    day="$2"
    [[ "$day" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || exit 1
    validate_ledger "$book" || exit 1
    [[ -s "var/daily_reports/daily_report_$day.md" ]] || exit 1
    (
      cd "$book"
      session="sessions/trade_date=$day"
      [[ -s "$session/paper_report.html" ]] || exit 1
      jq -e --arg day "$day" '.trade_date == $day and .status == "COMPLETE"' "$session/manifest.json" >/dev/null
      mkdir -p published
      tmp_sha="published/.$day.sha256.$$.tmp"
      sha256sum "$session/manifest.json" "$session/paper_report.html" "$session/portfolio_daily_pnl.parquet" > "$tmp_sha"
      mv -f "$tmp_sha" "published/$day.sha256"
    )
    paths=("$book")
    if [[ -d var/etf_defense ]]; then paths+=(var/etf_defense); fi
    archive="$RUNNER_TEMP/$LEDGER_ASSET"
    tar -czf "$archive" "${paths[@]}"
    if ! gh release view "$LEDGER_TAG" -R "$GITHUB_REPOSITORY" >/dev/null; then
      gh release create "$LEDGER_TAG" -R "$GITHUB_REPOSITORY" --target main --prerelease \
        --title "$LEDGER_TAG Paper Ledger Backup" --notes "Rolling rehearsal ledger backup for $BOOK."
    fi
    last=$(jq -er .last_trade_date "$book/state.json")
    gh release upload "$LEDGER_TAG" "$archive#$last" -R "$GITHUB_REPOSITORY" --clobber
    ;;
  *) exit 2 ;;
esac
