"""The plan rows a campaign-plan action changed, for its log record's page
(swf-monitor docs/ACTION_STREAM.md, The record page).

``campaign_plan_convener_set`` and ``campaign_plan_set`` records carry the
campaign, the counts and, since 2026-12-18, ``saved_at`` and the row labels.
What each row was given is read from the campaign: the recommendation
history, which keeps every save, or the plan, which keeps each row's last.
A record without ``saved_at`` is matched to the save made just before it.
"""
from datetime import datetime, timedelta

from django.urls import reverse
from django.utils.http import urlencode

from . import plan_conveners as pcv

#: A record is written right after its save; a save further back is another's.
MATCH = timedelta(seconds=10)

#: The record fields the table stands for.
SHOWN = frozenset({'group', 'rows_set', 'rows_cleared', 'entries_set',
                   'entries_removed', 'pcs_set', 'pcs_cleared', 'pcs_removed',
                   'saved_at'})


def changed_rows(extra, at):
    """``{title, columns, rows, note, shown, summary}`` of one record's
    changed plan rows, each row a list of ``{text, href}`` cells; None for
    an action that changes no plan row. ``at``: the record's own time."""
    from .models import Campaign

    read = {'campaign_plan_convener_set': _recommendations,
            'campaign_plan_set': _entries}.get(extra.get('action'))
    if read is None:
        return None
    name = str(extra.get('subject_key') or '')
    data = Campaign.objects.filter(name=name).values_list('data', flat=True).first()
    if data is None:
        return None
    return read(name, data, extra, at)


def _save_time(times, extra, at):
    """The stored time of the save a record reports, among ``times``."""
    if extra.get('saved_at'):
        return extra['saved_at'] if extra['saved_at'] in times else None
    near = [t for t in times
            if timedelta(0) <= at - datetime.fromisoformat(t) <= MATCH]
    return max(near, key=datetime.fromisoformat) if near else None


def _recommendations(name, data, extra, at):
    group, convener = extra.get('group'), extra.get('username')
    history = [h for h in data.get('convener_recommendation_history') or []
               if h.get('group') == group and h.get('by') == convener and h.get('at')]
    saved = _save_time({h['at'] for h in history}, extra, at)
    changed = [h for h in history if h['at'] == saved]
    if not changed or len(changed) != (extra.get('rows_set') or 0) + (extra.get('rows_cleared') or 0):
        return _table(name, [], [], note='The rows of this save are not recorded.', shown=())
    rows = []
    for h in changed:
        new, old = h.get('record') or {}, h.get('previous') or {}
        rows.append((h['pc'], {
            'Recommendation': _choice(new) or 'cleared',
            'Before': _choice(old),
            'Events': _events(new),
            'Comment': new.get('comment') or ''}))
    return _table(name, rows, ['Recommendation', 'Before', 'Events', 'Comment'],
                  summary=pcv.save_message(
                      name, group, {h['pc']: h.get('record') for h in changed}))


def _entries(name, data, extra, at):
    plan = data.get('plan') or {}
    saved = _save_time({e['updated_at'] for e in plan.values() if e.get('updated_at')},
                       extra, at)
    found = {pc: e for pc, e in plan.items() if saved and e.get('updated_at') == saved}
    total = extra.get('entries_set') or 0
    changed = [pc for pc in extra.get('pcs_set') or [] if pc not in found]
    rows = [(pc, {'Disposition': e.get('disposition') or '', 'Events': _events(e),
                  'Priority': '' if e.get('priority') is None else str(e['priority']),
                  'Evidence': e.get('evidence') or ''}) for pc, e in found.items()]
    rows += [(pc, {'Disposition': 'changed since'}) for pc in changed]
    rows += [(pc, {'Disposition': 'removed'}) for pc in extra.get('pcs_removed') or []]
    missing = total - len(found) - len(changed)
    note = (f'{missing} of the {total} rows set were changed by a later save '
            'and are not listed.' if missing > 0 else '')
    return _table(name, rows, ['Disposition', 'Events', 'Priority', 'Evidence'], note=note)


def _choice(record):
    return pcv.CHOICE_WORDS.get(record.get('choice'), record.get('choice') or '')


def _events(record):
    n = record.get('target_events')
    return '' if n is None else f'{n:,}'


def _table(name, rows, columns, *, note='', summary='', shown=SHOWN):
    """The table as the page shows it: every row with its configuration and
    links, and the columns some row fills."""
    from .models import PhysicsConfig

    plan = f"{reverse('pcs:pcs_campaign_plan')}?{urlencode({'campaign': name})}"
    columns = [c for c in columns if any(values.get(c) for _, values in rows)]
    what = {pc.label: pc.summary for pc in
            PhysicsConfig.objects.filter(label__in=[pc for pc, _ in rows])
            .select_related('physics_tag', 'background_tag')}
    rows = sorted(rows, key=lambda r: (len(r[0]), r[0]))
    return {
        'title': f'{len(rows)} plan row{"" if len(rows) == 1 else "s"}' if rows else '',
        'columns': ['Configuration', 'What it is', *columns, ''] if rows else [],
        'rows': [[{'text': pc, 'href': reverse('pcs:pcs_config_detail', args=[pc])},
                  {'text': what.get(pc, '')},
                  *({'text': values.get(c, '')} for c in columns),
                  {'text': 'Plan row', 'href': f'{plan}#pc-{pc}'}]
                 for pc, values in rows],
        'note': note, 'summary': summary, 'shown': shown}
