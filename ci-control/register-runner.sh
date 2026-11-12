#!/bin/bash
set +x
set -euo pipefail
unset HISTFILE
trap 'unset registration_token ACTIONS_RUNNER_INPUT_TOKEN' EXIT
IFS= read -r registration_token
[[ "$registration_token" =~ ^[[:alnum:]]{11,255}$ ]] || exit 2
cd /opt/jcv-ci/runner
ACTIONS_RUNNER_INPUT_TOKEN="$registration_token" RUNNER_ALLOW_RUNASROOT=1 ./config.sh \
  --unattended --url https://github.com/qw2811569/portfolio-dashboard \
  --runnergroup Default --name jcv-ci-1 \
  --labels self-hosted,jcv-dev,jcv-ci-1,linux-x64 \
  --work /srv/jcv-ci/job/work --ephemeral --disableupdate
unset registration_token ACTIONS_RUNNER_INPUT_TOKEN
