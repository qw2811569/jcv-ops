#!/bin/bash
set +x
set -euo pipefail
unset HISTFILE
trap 'unset registration_token ACTIONS_RUNNER_INPUT_TOKEN' EXIT
IFS= read -r registration_token
[[ "$registration_token" =~ ^[[:alnum:]]{11,255}$ ]] || exit 2
cd /opt/jcv-p3-ci/runner
ACTIONS_RUNNER_INPUT_TOKEN="$registration_token" RUNNER_ALLOW_RUNASROOT=1 ./config.sh \
  --unattended --url https://github.com/qw2811569/jcv-podcast \
  --name jcv-ci-1-p3 --labels self-hosted,jcv-ci-1,jcv-podcast \
  --work /srv/jcv-p3-ci/job/work --ephemeral --disableupdate
