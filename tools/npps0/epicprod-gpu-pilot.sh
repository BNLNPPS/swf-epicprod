#!/bin/bash
# One pilot pass on the BNL_NPPS_GPU queue (npps0 GPU server).
#
# Runs the standard BNL pilot wrapper from CVMFS in pull mode: the pilot
# asks the PanDA server for a job, runs it if one is assigned, and exits.
# The launcher loop (epicprod-gpu-pilot-launcher.sh, run by the systemd
# service) invokes this script fresh each cycle under a per-GPU flock,
# which is the whole provisioning layer for a single always-on host —
# no Harvester, no CE (docs/NPPS0_WORKER.md).
#
# Credentials: the PanDA OIDC token under $PANDA_CONFIG_ROOT and the
# Rucio x509 proxy, copies of the pandaserver02 production credentials
# (sources listed in docs/NPPS0_WORKER.md).

set -u

QUEUE=BNL_NPPS_GPU
WRAPPER=/cvmfs/eic.opensciencegrid.org/panda/bnlpanda.runpilot2-wrapper.sh
WORKBASE="$HOME/pilot-work"
KEEP_RUNS=5

# Pilot selection (docs/NPPS0_TEST_QUEUE.md, Choosing the pilot). The
# wrapper fetches this URL with curl; empty runs its production default
# (pilot3.tar.gz in the production pilot directory); 'local' runs a
# pilot3.tar.gz taken from $CONFDIR into the run directory, for a pilot
# built by hand and never published.
PILOTURL=local

export PANDA_CONFIG_ROOT="$HOME/.pathena"
export X509_USER_PROXY="$HOME/creds/longproxy-for-rucio"

# BNL EIC Rucio for stage-out: same environ the production queues carry
# in queuedata. RUCIO_CONFIG supplies auth_host/vo/x509 settings; the
# explicit --rucio-host below overrides the pilot's ATLAS default host
# (pilot.py falls back to config.Rucio.host when the flag is absent).
export RUCIO_CONFIG=/cvmfs/eic.opensciencegrid.org/rucio-clients/rucio.cfg
export RUCIO_ACCOUNT=panda

# S3 log stage-out (devcloud bucket): boto3 profile for the pilot's s3
# copytool (tools/npps0/config/, docs/DEVCLOUD_STAGEOUT.md).
export PANDA_PILOT_AWS_PROFILE=epic-stageout

# One GPU per pilot slot; instance 2 gets device 1 when we scale.
export CUDA_VISIBLE_DEVICES="${CUDA_VISIBLE_DEVICES:-0}"

# Event Service (docs/NPPS0_TEST_QUEUE.md, step 2). The executor is the
# pilot environment's choice; the generic executor hands ranges to the
# payload over a yampl socket and imports the python-yampl module,
# built on this host by tools/npps0/build-yampl.sh into ~/yampl-1.0.
export PILOT_ES_EXECUTOR_TYPE=generic
export PYTHONPATH="$HOME/yampl-1.0/python${PYTHONPATH:+:$PYTHONPATH}"

# The Event Service batch channel, as Perlmutter's launcher sets it
# (docs/NERSC_PERLMUTTER.md, The batch pilot): the pilot in $CONFDIR carries
# it (scripts/build-native-es-batch.py). An ordinary job reads none of these.
export EPICPROD_SWITCH_ES_BATCH_CHANNEL=1
export EPICPROD_ES_REPORT_AT_ONCE=1
export EPICPROD_ES_STAGEOUT_GAP=300
export EPICPROD_ES_PREFETCH_EVENTS=200000
# An input placed here under its catalog name and at its catalog size is
# linked into the job; this host cannot read the lab's storage.
export EPICPROD_SITE_INPUT_DIRS="$HOME/esinput"
# The credential the node harness takes on the worker (ES_WORKER_PROXY=1,
# which every production Event Service command sets).
export PILOT_X509_USER_PROXY="$X509_USER_PROXY"

mkdir -p "$WORKBASE"
# Retention: the last KEEP_RUNS pilot workdirs stay whole; older ones are
# trimmed to their logs (the pilot log and each job's stdout, stderr,
# report and stage log, a few MB), which stay TRIM_KEEP_DAYS. A job's log
# is staged nowhere else from this queue (docs/NPPS0_TEST_QUEUE.md: no
# log dataset), and a pass every few minutes had been rotating a job's
# log away within the hour.
TRIM_KEEP_DAYS=${TRIM_KEEP_DAYS:-14}
for d in $(ls -dt "$WORKBASE"/run-* 2>/dev/null | tail -n +$((KEEP_RUNS + 1))); do
  if [[ -d "$d" && ! -f "$d/.trimmed" ]]; then
    find "$d" -type f ! \( -name pilotlog.txt -o -name payload.stdout -o -name payload.stderr \
      -o -name payload-report.json -o -name payload-stages.log -o -name jobReport.json \
      -o -name queuedata.json -o -name pilot_heartbeat.json \) -delete 2>/dev/null
    find "$d" -depth -mindepth 1 -type d -empty -delete 2>/dev/null
    [[ -d "$d" ]] && touch "$d/.trimmed"
  fi
done
find "$WORKBASE" -maxdepth 1 -name 'run-*' -type d -mtime +"$TRIM_KEEP_DAYS" -exec rm -rf {} + 2>/dev/null

# The node guard's exclusion (site-canary docs/NODE_GUARD.md, Actuation):
# the document the guard publishes beside the pilot, fetched once per
# pass. A live document in force that lists this host on this queue
# ends the pass before a pilot starts, after a pause so the launcher
# loop does not spin; anything else proceeds.
NODE_EXCLUSION_URL=${NODE_EXCLUSION_URL:-https://epic-devcloud-stageout.s3.us-east-1.amazonaws.com/pilot/node-exclusion.json}
EXCLUSION_DOC=$(curl -sfL -m 10 "$NODE_EXCLUSION_URL" 2>/dev/null)
EXCLUDED=$(python3 - "$QUEUE" "$EXCLUSION_DOC" <<'PY' 2>/dev/null
import json, socket, sys
from datetime import datetime, timezone
queue = sys.argv[1]
try:
    d = json.loads(sys.argv[2])
    until = datetime.fromisoformat(str(d.get("valid_until", "")).replace("Z", "+00:00"))
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    if d.get("mode") == "live" and datetime.now(timezone.utc) <= until:
        names = set()
        for n in (socket.gethostname(), socket.getfqdn()):
            n = (n or "").strip().lower()
            names.update({n, n.split(".", 1)[0]})
        bare = {x.split(".", 1)[0] for x in names}
        for e in d.get("nodes") or []:
            h = str(e.get("host") or "").strip().lower()
            if h and (not e.get("queue") or e["queue"] == queue) and (h in names or ("." not in h and h in bare)):
                print(f'{h} on {e.get("queue")} since {e.get("since")} ({e.get("reason")})')
                break
except Exception:
    pass
PY
)
if [[ -n "$EXCLUDED" ]]; then
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) node guard excludes this node: $EXCLUDED; no pilot this pass"
    sleep 300
    exit 0
fi

RUNDIR="$WORKBASE/run-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$RUNDIR"
cd "$RUNDIR"

# Git-sourced pilot configuration (tools/npps0/config/, deployed to
# ~/npps0-config): queuedata.json in the run directory makes the wrapper
# use file://$PWD/queuedata.json instead of the CRIC-derived cache; the
# storage catalog copies pre-seed the pilot info-system source files
# (LOCAL name and USER-cache names), with PILOT_HOME anchoring the
# pilot's cache directory here.
CONFDIR="$HOME/npps0-config"
export PILOT_HOME="$RUNDIR"
if [[ -f "$CONFDIR/queuedata.json" ]]; then
    cp "$CONFDIR/queuedata.json" "$RUNDIR/queuedata.json"
fi
if [[ -f "$CONFDIR/agis_ddmendpoints.json" ]]; then
    for f in agis_ddmendpoints.json \
             agis_ddmendpoints.agis.ALL.json \
             agis_ddmendpoints.agis.DEV_CLOUD_S3.json; do
        cp "$CONFDIR/agis_ddmendpoints.json" "$RUNDIR/$f"
    done
fi
if [[ "$PILOTURL" == local ]]; then
    if [[ -f "$CONFDIR/pilot3.tar.gz" ]]; then
        cp "$CONFDIR/pilot3.tar.gz" "$RUNDIR/pilot3.tar.gz"
    else
        echo "ERROR: PILOTURL=local but $CONFDIR/pilot3.tar.gz is missing" >&2
        exit 1
    fi
fi

# The wrapper force-appends its own --storagedata-url after all
# passthrough arguments, so the storage catalog cannot be overridden
# by flags (v08, pilot error 1133: DEV_CLOUD_S3 unresolvable from the
# datalake catalog). Run a per-pass copy of the wrapper with that one
# URL rewritten to the git-sourced catalog; the copy always tracks
# the current CVMFS wrapper.
cp "$WRAPPER" "$RUNDIR/wrapper.sh"
if [[ -f "$CONFDIR/agis_ddmendpoints.json" ]]; then
    sed -i "s|https://datalake-cric.cern.ch/cache/ddmendpoints.json|file://$CONFDIR/agis_ddmendpoints.json|" "$RUNDIR/wrapper.sh"
    if ! grep -q "file://$CONFDIR/agis_ddmendpoints.json" "$RUNDIR/wrapper.sh"; then
        echo "WARNING: storagedata rewrite found nothing to replace — wrapper changed upstream?" >&2
    fi
fi

exec bash "$RUNDIR/wrapper.sh" \
    -q "$QUEUE" -r "$QUEUE" -s "$QUEUE" \
    -e eic \
    -i PR -j managed \
    --pythonversion 3 --localpy \
    --pilot-user epic \
    --url https://pandaserver01.sdcc.bnl.gov -p 25443 \
    --rucio-host https://nprucio01.sdcc.bnl.gov:443 \
    --getjobrequests 30 \
    ${PILOTURL:+--piloturl "$PILOTURL"}
