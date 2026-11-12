#!/bin/bash
set +x
set -euo pipefail
unset HISTFILE
trap 'unset registration_token ACTIONS_RUNNER_INPUT_TOKEN' EXIT
IFS= read -r registration_token
[[ "$registration_token" =~ ^[[:alnum:]]{11,255}$ ]] || exit 2
cd /opt/jcv-p4-ci/runner
ACTIONS_RUNNER_INPUT_TOKEN="$registration_token" RUNNER_ALLOW_RUNASROOT=1 ./config.sh \
  --unattended --url https://github.com/qw2811569/jcv-courses \
  --name jcv-ci-1-p4 --labels self-hosted,jcv-ci-1,p4 \
  --work /srv/jcv-p4-ci/job/work --ephemeral --disableupdate
