#!/bin/bash
# Memory leaked by EICrecon on ePIC events, as a reproducer to hand to its
# developers: npsim and one plain eicrecon under LeakSanitizer, nothing of the
# production system. Run it in an empty directory, in the container of the
# release to test:
#
#   apptainer exec --cleanenv /cvmfs/singularity.opensciencegrid.org/eicweb/eic_xl:26.12.1-stable \
#     bash eicrecon-leak-check.sh 26.12.1 [EVENTS]
#
# For eic_xl:nightly the release is "main". EVENTS DDVCS events at 18x275
# (default 100) are simulated and reconstructed, about 5 minutes. No build is
# needed: the container's leak sanitizer is preloaded into its own eicrecon.
# The report, leaks.txt, ranks the leaks by size.
#
#   SIM=<file>          use this simulated file, no npsim step
#   SUPPRESSIONS=<file> apply a suppression list, such as EICrecon's
#                       .github/lsan.supp, and count what it hides
#
# Result of 2026-12-30, 500 events: 26.12.1 (EICrecon 1.44.0) leaks 90 MB in
# 187,000 IRT2::OpticalPhoton objects, those of the hits IrtInterface.cc
# rejects, and 136 MB that does not grow with events, mostly the tracking
# geometry. EICrecon pull requests 3486 and 3544 free the photons on main,
# where the total is 13 MB for 100 events and for 500. "leak:libCore.so" in
# lsan.supp hides the photons, since libCore allocates every TObject.
set -u
release=${1:?release, for example 26.12.1, or main in the nightly container}
events=${2:-100}
input=root://dtn2304.jlab.org:8443//jlab-osdf-ro/eic/EPIC/cache/EVGEN/EXCLUSIVE/DDVCS_ABCONV/EpIC1.1.6-1.0/18x275/q2_0_10/edecay/hminus/EpIC1.1.6-1.0_DDVCS_18x275_q2_0_10_edecay_hminus_abconv_run0.hepmc3.tree.root

source "/opt/detector/epic-$release/bin/thisepic.sh" || exit 1
compact=$DETECTOR_PATH/epic_craterlake_18x275.xml
sim=${SIM:-$PWD/sim.edm4hep.root}
if [ ! -s "$sim" ]; then
  npsim --runType batch --random.seed 1 --random.enableEventSeed --printLevel WARNING \
    --filter.tracker edep0 --hepmc3.useHepMC3 true \
    --physics.alternativeStableStatuses 1 --physics.alternativeDecayStatuses 2 \
    --compactFile "$compact" --inputFiles "$input" --numberOfEvents "$events" \
    --outputFile "$sim" > sim.log 2>&1 || { echo "npsim failed, see sim.log"; exit 1; }
fi

options=max_leaks=40:exitcode=0:malloc_context_size=30:print_suppressions=1
[ -n "${SUPPRESSIONS:-}" ] && options+=:suppressions=$(readlink -f "$SUPPRESSIONS")
LSAN_OPTIONS=$options LD_PRELOAD=$(gcc -print-file-name=liblsan.so) \
  eicrecon -Pdd4hep:xml_files="$compact" -Ppodio:output_file=reco.edm4eic.root -Pjana:nevents="$events" \
  -Pjana:warmup_timeout=0 -Pjana:timeout=0 "$sim" > reco.log 2>&1
echo "eicrecon exit code $?"
sed -n '/ERROR: LeakSanitizer/,$p;/^Suppressions used/,$p' reco.log > leaks.txt
grep -aoE '[0-9]+ events processed' reco.log | tail -1
grep -E '^(Direct|Indirect) leak' leaks.txt | head -5
grep -E '^SUMMARY' leaks.txt || echo "no leaks reported"
[ -n "${SUPPRESSIONS:-}" ] && sed -n '/^Suppressions used/,/^---/p' leaks.txt
exit 0
