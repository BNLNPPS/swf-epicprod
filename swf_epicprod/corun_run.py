"""Why a corun run failed, as the text of its epicprod action.

The production watch, the campaign assessments and the crash diagnoses run
in corun with the Claude login of its host, ec2dev. For a failed run corun
records the CLI's exit code and error stream; the CLI writes its own error
message to the run's output, which the run's log carries. ``failure`` reads
it there. An expired login is stated by its effect on production and the
command that renews it, in the same words every time, so that a repeat is
recognised as one (swf-monitor ``live_notices.select_notice``).
"""

import json
import logging
import re

log = logging.getLogger(__name__)

LOGIN_TITLE = 'Production AI checks down: Claude login on ec2dev expired'
LOGIN_REASON = ('The production watch, the daily campaign reports and the crash diagnoses '
                'run on this login and fail until it is renewed. '
                'On ec2dev as admin, run: claude auth login')
_LOGIN = re.compile(r'claude auth login|failed to authenticate', re.IGNORECASE)


def _cli_message(run_log):
    """The Claude CLI's error message for the run, or ''. Only a result the
    CLI marks as an error is read: a model's own text is never the cause."""
    try:
        output = json.loads(run_log.get('stdout') or '')
    except (TypeError, ValueError):
        return ''
    if not isinstance(output, dict) or not output.get('is_error'):
        return ''
    return ' '.join(str(output.get('result') or '').split())[:300]


def failure(run_log, status):
    """The action fields for a failed run: ``reason``, and ``title`` when the
    cause is an expired login."""
    said = _cli_message(run_log)
    error = ' '.join(str(run_log.get('error') or '').split())
    if _LOGIN.search(said) or _LOGIN.search(error):
        return {'title': LOGIN_TITLE, 'reason': LOGIN_REASON}
    why = said or error
    return {'reason': f'run {status}: {why}' if why else f'run {status}'}


def failure_of(job_id, status):
    """``failure`` for a run named by its job id, its log read from corun."""
    from .assessment.bundle import _get
    from .assessment.trigger import CORUN_API_TOKEN, CORUN_API_URL
    try:
        run_log = _get(f'{CORUN_API_URL}/jobs/{job_id}/log/', token=CORUN_API_TOKEN)
    except Exception as e:  # noqa: BLE001
        log.warning('log of corun run %s not read: %s', job_id, e)
        return {'reason': f'run {status}; its log was not read: {e}'}
    return failure(run_log, status)
