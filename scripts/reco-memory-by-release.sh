#!/bin/bash
# EICrecon's memory against events reconstructed, release against release.
# The same EVGEN events are simulated and reconstructed in each release's
# image, by a plain npsim and one plain eicrecon process, without the
# production payload or its resident processes.
#
#   reco-memory-by-release.sh WORKDIR INPUT_URL COMPACT FILES EVENTS_PER_FILE RELEASE...
#
# Writes WORKDIR/<release>/memory.tsv: seconds, events finished, PSS and
# private memory in MB, sampled every 5 s.
set -u
work=$1 input=$2 compact=$3 files=$4 events=$5; shift 5
images=/cvmfs/singularity.opensciencegrid.org/eicweb
mkdir -p "$work"

one_release() {
  local rel=$1 dir="$work/$1" image="$images/eic_xl:$1-stable" i
  mkdir -p "$dir"
  # Each process has a directory of its own: the geometry links its
  # calibration files into the current one.
  cat > "$dir/sim.sh" <<S
mkdir -p $dir/cwd\$1 && cd $dir/cwd\$1 || exit 1
source /opt/detector/epic-$rel/bin/thisepic.sh
exec npsim --runType batch --random.seed \$((1 + \$1)) --random.enableEventSeed --printLevel WARNING \
  --filter.tracker edep0 --hepmc3.useHepMC3 true --physics.alternativeStableStatuses "1" --physics.alternativeDecayStatuses "2" \
  --compactFile \$DETECTOR_PATH/$compact --inputFiles $input \
  --skipNEvents \$((\$1 * $events)) --numberOfEvents $events --outputFile $dir/sim\$1.edm4hep.root
S
  cat > "$dir/reco.sh" <<S
mkdir -p $dir/cwd-reco && cd $dir/cwd-reco || exit 1
source /opt/detector/epic-$rel/bin/thisepic.sh
eicrecon --version 2>/dev/null | head -3
exec eicrecon -Pdd4hep:xml_files=\$DETECTOR_PATH/$compact -Ppodio:output_file=$dir/reco.edm4eic.root \
  -Pjana:warmup_timeout=0 -Pjana:timeout=0 $(for ((i = 0; i < files; i++)); do printf '%s ' "$dir/sim$i.edm4hep.root"; done)
S
  for ((i = 0; i < files; i++)); do
    apptainer exec --cleanenv -B "$work" "$image" bash "$dir/sim.sh" "$i" > "$dir/sim$i.log" 2>&1 &
  done
  wait
  echo "$(date +%T) $rel simulated: $(ls "$dir"/sim*.edm4hep.root 2>/dev/null | wc -l) of $files files"
  apptainer exec --cleanenv -B "$work" "$image" bash "$dir/reco.sh" > "$dir/reco.log" 2>&1 &
  local launched=$! began=$SECONDS pid
  while kill -0 $launched 2>/dev/null; do
    pid=$(pgrep -u "$USER" -f "^eicrecon .*output_file=$dir/" | head -1)
    if [ -n "$pid" ] && [ -r "/proc/$pid/smaps_rollup" ]; then
      printf '%s\t%s\t%s\n' $((SECONDS - began)) \
        "$(tr '\r' '\n' < "$dir/reco.log" | grep -oE '[0-9]+ events processed' | tail -1 | cut -d' ' -f1)" \
        "$(awk '/^Pss:/{p=$2} /^Private/{v+=$2} END{printf "%d\t%d", p/1000, v/1000}' "/proc/$pid/smaps_rollup")" >> "$dir/memory.tsv"
    fi
    sleep 5
  done
  wait $launched; echo "$(date +%T) $rel reconstructed: rc $?"
}

for rel in "$@"; do one_release "$rel" & done
wait
echo "$(date +%T) done"
