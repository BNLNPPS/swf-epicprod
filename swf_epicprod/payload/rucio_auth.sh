# Sourced by run.sh and es/es_close.sh after RUCIO_CONFIG is set: Rucio with a
# token from PanDA when the job can sign in to the PanDA server (tokens.py
# panda_login). There is no X.509 fallback: without a token the Rucio step
# that follows is refused (tokens.rucio_client) and fails.
RUCIO_AUTH_PAYLOAD=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
RUCIO_BASE_CONFIG=${RUCIO_BASE_CONFIG:-${RUCIO_CONFIG}}
RUCIO_AUTH_DIR=${RUCIO_AUTH_DIR:-${TMPDIR:-${PWD}}}
RUCIO_PATCHED_LIB=
# The payload's patched Rucio client (tokens.py patched-client) leads
# PYTHONPATH only where the image's own client lacks the token upload patch.
rucio_patched_client_off() {
  [ -n "${RUCIO_PATCHED_LIB}" ] || return 0
  local p=":${PYTHONPATH:-}:"
  p=${p//":${RUCIO_PATCHED_LIB}:"/:}
  p=${p#:}; p=${p%:}
  if [ -n "${p}" ]; then export PYTHONPATH="${p}"; else unset PYTHONPATH; fi
  RUCIO_PATCHED_LIB=
}
rucio_auth() {
  # run.sh's ERR trap ends the job on a failing command outside a test, so
  # every command here that may fail is one.
  local dir=${TMPDIR:-${RUCIO_AUTH_DIR}} lib rc client="the image's Rucio client"
  rucio_patched_client_off
  if python "${RUCIO_AUTH_PAYLOAD}/tokens.py" rucio \
      --out "${dir}/rucio_token" --cfg "${dir}/rucio-token.cfg" --base-cfg "${RUCIO_BASE_CONFIG}"; then
    # The token upload needs a client with the token upload patch: the
    # image's own, or the payload's where the image has 40.2.0 without it.
    if lib=$(python "${RUCIO_AUTH_PAYLOAD}/tokens.py" patched-client --dir "${dir}/rucio-clients"); then
      rc=0
    else
      rc=$?
    fi
    if [ ${rc} -ne 0 ] && [ ${rc} -ne 4 ]; then
      export RUCIO_CONFIG="${RUCIO_BASE_CONFIG}"
      echo "rucio auth: none (no Rucio client here uploads with a token); the Rucio step will fail"
      return 0
    fi
    if [ ${rc} -eq 0 ]; then
      RUCIO_PATCHED_LIB=${lib}
      export PYTHONPATH="${lib}${PYTHONPATH:+:${PYTHONPATH}}"
      client="the payload's patched Rucio client"
    fi
    export RUCIO_CONFIG="${dir}/rucio-token.cfg"
    unset BEARER_TOKEN BEARER_TOKEN_FILE
    echo "rucio auth: token from PanDA, ${client}"
  else
    export RUCIO_CONFIG="${RUCIO_BASE_CONFIG}"
    echo "rucio auth: none (no token from PanDA); the Rucio step will fail"
  fi
}
stash_token_auth() {
  # $1 door, $2 path at the door; sets XRD_AUTH (env prefix). Returns 1 with
  # no storage token: there is no other credential to write with.
  # create and modify, so the stash overwrites, as xrdcp -f asks.
  # STASH_TOKEN_REFUSED=1 when the PanDA server answered and gave no token
  # (tokens.py exit 5): CILogon's refusal, which run.sh reports as exit 91.
  local tok rc
  XRD_AUTH=()
  if tok=$(python "${RUCIO_AUTH_PAYLOAD}/tokens.py" storage \
      --door "$1" --path "$2" --base-path "${STASH_TOKEN_BASE:-}" \
      --verb storage.create --verb storage.modify); then
    XRD_AUTH=(env XrdSecPROTOCOL=ztn "BEARER_TOKEN=${tok}")
    return 0
  else
    rc=$?
    if [ ${rc} -eq 5 ]; then STASH_TOKEN_REFUSED=1; fi
  fi
  return 1
}
