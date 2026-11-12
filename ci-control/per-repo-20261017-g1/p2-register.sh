#!/bin/bash
set +x
set -euo pipefail
unset HISTFILE
trap 'unset registration_token ACTIONS_RUNNER_INPUT_TOKEN' EXIT
IFS= read -r registration_token
[[ "$registration_token" =~ ^[[:alnum:]]{11,255}$ ]] || exit 2
cd /opt/jcv-p2-ci/runner
ACTIONS_RUNNER_INPUT_TOKEN="$registration_token" RUNNER_ALLOW_RUNASROOT=1 ./config.sh \
  --unattended --url https://github.com/qw2811569/jcv-agent-bridge \
  --name jcv-ci-1-p2 --labels self-hosted,jcv-ci-1,p2 \
  --work /srv/jcv-p2-ci/job/work --ephemeral --disableupdate
