#!/bin/sh
# Pass scheduled_checkout_runner.cli flags directly, e.g.:
#   run_personal.sh --venue 4 --party-size 2 --live --late-session

source /Users/kathyems/Dropbox/git/scheduled-checkout-runner/.venv/bin/activate
set -o allexport
source /Users/kathyems/Dropbox/git/scheduled-checkout-runner/.env
set +o allexport
cd /Users/kathyems/Dropbox/git/scheduled-checkout-runner
python3 -m scheduled_checkout_runner.cli "$@"