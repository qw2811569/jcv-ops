#!/bin/bash
# Usage: wait-run.sh <repo> <run-id> — wait until the run completes, then print each job's result and runner.
until [[ $(gh run view "$2" -R "qw2811569/$1" --json status --jq .status 2>/dev/null) == completed ]]; do sleep 30; done
gh api "repos/qw2811569/$1/actions/runs/$2/jobs" --jq '.jobs[]|"\(.name) | \(.conclusion) | \(.runner_name)"'
