#!/bin/bash
# Wait for the four rerun checks to finish, then print each job's runner and result.
runs="jcv-courses:44962602515 jcv-podcast:44982000931 jcv-self-media:44896561789 portfolio-dashboard:45001403502"
for i in $(seq 1 80); do
  pending=0
  for x in $runs; do s=$(gh run view ${x#*:} -R qw2811569/${x%%:*} --json status --jq .status); [[ $s == completed ]] || pending=1; done
  [[ $pending == 0 ]] && break
  sleep 30
done
for x in $runs; do echo "== ${x%%:*}"; gh api repos/qw2811569/${x%%:*}/actions/runs/${x#*:}/jobs --jq '.jobs[]|"\(.name) | \(.conclusion) | \(.runner_name)"'; done
