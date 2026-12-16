#!/usr/bin/env bash
# Waits until every earlier run of the workflows that share the SQLite DB has finished, so runs touch the
# DB strictly one after another in the order they were started.
#
# This replaces GitHub's `concurrency:` lock, which keeps only ONE pending run per group and cancels the
# others: a second Telegram tap, or a tap during a long render, used to cancel the run waiting before it.
#
# Needs: GH_TOKEN (the job's GITHUB_TOKEN with actions: read), GITHUB_REPOSITORY, GITHUB_RUN_ID.
set -euo pipefail

DB_WORKFLOWS='["approve.yml","schedule.yml","generate.yml","learn.yml","rerender-pending.yml"]'
MAX_WAIT=${MAX_WAIT:-2400}   # seconds

me_created=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID" --jq .created_at)
echo "This run started at $me_created; waiting for earlier DB runs to finish."

waited=0
while true; do
  ahead=0
  for status in queued in_progress waiting requested pending; do
    n=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs?status=$status&per_page=100" --jq \
      "[.workflow_runs[] | select(.id != $GITHUB_RUN_ID)
        | select((.path | split(\"/\") | last) as \$f | $DB_WORKFLOWS | index(\$f))
        | select(.created_at < \"$me_created\" or (.created_at == \"$me_created\" and .id < $GITHUB_RUN_ID))
       ] | length")
    ahead=$((ahead + n))
  done
  if [ "$ahead" -eq 0 ]; then
    echo "My turn."
    exit 0
  fi
  if [ "$waited" -ge "$MAX_WAIT" ]; then
    echo "Still $ahead earlier run(s) after ${MAX_WAIT}s; going ahead anyway."
    exit 0
  fi
  echo "$ahead earlier run(s) still going; checking again in 15 s."
  sleep 15
  waited=$((waited + 15))
done
