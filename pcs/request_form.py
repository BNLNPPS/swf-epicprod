"""What the production request form reads and requires (``/pcs/request/``,
docs/PCS_DATASET_REQUEST_WORKFLOW.md, Request Composer). One place for both,
used by the service that records a request and by the request list that shows
what one still lacks. No database: every function takes plain values.

The form's page reads the same text the same way as it is typed
(``request_composer.html``, the functions of the same names), to show the
requester how it was understood; what is recorded is what is read here.
"""

import re

GENERATOR = 'generator'
SINGLE = 'single'
SIMULATIONS = (GENERATOR, SINGLE)

#: The process a single-particle request asks for, as PCS tags it.
SINGLE_PROCESS = 'SINGLE'

#: What a request must give, by the kind of simulation it asks for, whoever
#: asks: a physics working group and a detector subsystem collaboration
#: alike. Input files, repository and tag are asked of every
#: generator-based request, one based on an existing sample included.
REQUIRED = {
    GENERATOR: (
        ('process', 'the physics process'),
        ('generator', 'the generator'),
        ('generator_version', 'the generator version'),
        ('simu_path', 'the input files'),
        ('repository', 'the configuration repository'),
        ('repository_ref', 'the tag or commit of the configuration repository'),
    ),
    SINGLE: (
        ('particle', 'the particle'),
        ('gun_energy', 'the energy'),
        ('sample', 'the angle range or eta'),
    ),
}
GROUP_REQUIRED = 'a PWG or DSC'

#: What the column of a request's input files holds.
MAX_INPUT_FILES = 500

MAX_EVENTS = 10 ** 12

_EVENTS_RE = re.compile(
    r'(\d{1,3}(?:[, ]\d{3})+|\d+)(\.\d+)?(?:e\+?(\d{1,2}))?\s*'
    r'(k|thousand|m|million|b|billion)?')
_EVENTS_UNIT = {'k': 3, 'thousand': 3, 'm': 6, 'million': 6, 'b': 9, 'billion': 9}


def _text(value):
    """The text a reader reads, its spaces single: the patterns below meet
    no long run of them."""
    return ' '.join(str(value if value is not None else '').split())


_RELEASE_RE = re.compile(
    r'(https?://(?:www\.)?git(?:hub|lab)\.com/[^\s?#]+?)/(?:-/)?'
    r'(?:releases/tag|releases|tree|tags|commit)/([^\s/?#]+)/?')


def read_release(text):
    """``(repository, tag)`` of a link to a release, which the campaign sheet
    gives for a generator (``https://github.com/eic/x/releases/tag/v1``), or
    two empty texts."""
    m = _RELEASE_RE.fullmatch(_text(text))
    return m.groups() if m else ('', '')


def missing(simulation, given, groups):
    """What a request lacks, in words, in the form's order. ``given`` maps
    a field to its value; ``groups`` are the PWGs and DSCs it names."""
    out = [] if groups else [GROUP_REQUIRED]
    return out + [label for key, label in REQUIRED[simulation] if not given.get(key)]


def read_events(value):
    """A number of events as people write it (``10M``, ``1e6``, ``1.5
    million``, ``500,000``): an integer, or None when nothing is given.
    ValueError when it is not a whole, positive number of events."""
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        raise ValueError(value)
    if isinstance(value, int):
        if 0 < value <= MAX_EVENTS:
            return value
        raise ValueError(value)
    text = re.sub(r' ?events?$', '', _text(value).lower())
    if not text:
        return None
    m = _EVENTS_RE.fullmatch(text)
    if not m:
        raise ValueError(value)
    # Exact arithmetic on the digits: 1.1e6 is 1100000, not a float near it.
    whole, fraction = re.sub(r'[, ]', '', m.group(1)), (m.group(2) or '.')[1:]
    power = int(m.group(3) or 0) + _EVENTS_UNIT.get(m.group(4), 0) - len(fraction)
    digits = int(whole + fraction)
    if power >= 0:
        events, rest = digits * 10 ** power, 0
    else:
        events, rest = divmod(digits, 10 ** -power)
    if rest or not 0 < events <= MAX_EVENTS:
        raise ValueError(value)
    return events


def _items(text):
    """The items of a list: separated by commas, or by "and" or "or"."""
    parts = re.split(r'[,;&]|\b(?:and|or)\b', _text(text), flags=re.I)
    return [s for s in (part.strip() for part in parts) if s]


def _unique(items):
    return list(dict.fromkeys(items))


def _number(text):
    """``05.50`` as production writes it: ``5.5``."""
    whole, _, fraction = text.partition('.')
    fraction = fraction.rstrip('0')
    return (whole.lstrip('0') or '0') + (f'.{fraction}' if fraction else '')


def read_particles(text):
    """Particle names, separated by commas: a letter first, no spaces
    (``commands.GUN_PARTICLE_RE``)."""
    out = _items(text)
    if any(not re.fullmatch(r'[A-Za-z][A-Za-z0-9_+-]*', p) for p in out):
        raise ValueError(text)
    return _unique(out)


def read_energies(text):
    """Fixed energies, separated by commas: ``500MeV`` and ``1GeV`` as the
    physics tags write them. A number without a unit takes the next one
    given (``1, 5, 10 GeV``), or the last. Ranges are refused: a gun runs
    at one energy (``commands.GUN_ENERGY_RE``)."""
    out, matches = [], []
    for item in _items(text):
        m = re.fullmatch(r'(\d+(?:\.\d+)?) ?([mg]ev)?', item, re.I)
        if not m or float(m.group(1)) <= 0:
            raise ValueError(text)
        matches.append(m)
    given = [m.group(2) for m in matches if m.group(2)]
    if matches and not given:
        raise ValueError(text)
    unit = given[-1] if given else ''
    for m in reversed(matches):
        unit = m.group(2) or unit
        out.append(_number(m.group(1)) + ('MeV' if unit[0].lower() == 'm' else 'GeV'))
    return _unique(reversed(out))


def read_angles(text):
    """Polar angle ranges and eta values, separated by commas, as sample
    names write them: ``3 to 50 deg`` is ``3to50deg`` and ``eta -1.7`` is
    ``eta-1.7`` (``commands.GUN_ANGLE_RE``, ``GUN_ETA_RE``). A bare number
    after an eta is an eta (``eta -1.0, 0.0, 1.0``)."""
    out, eta = [], False
    for item in _items(text):
        s = re.sub('[\u2212\u2013]', '-', item.lower()).replace('\u03b7', 'eta')
        m = re.fullmatch(('(?:eta ?[=:]? ?)?' if eta else 'eta ?[=:]? ?')
                         + r'([+-]?) ?(\d+(?:\.\d)?)', s)
        eta = bool(m)
        if m:
            value = float(m.group(2)) * (-1 if m.group(1) == '-' else 1)
            out.append(f'eta{value + 0.0:.1f}')
            continue
        m = re.fullmatch(r'(\d+(?:\.\d+)?) ?(?:deg|\u00b0)? ?(?:to|-) ?'
                         r'(\d+(?:\.\d+)?) ?(?:deg(?:rees)?|\u00b0)?', s)
        if not m or not float(m.group(1)) < float(m.group(2)) <= 180:
            raise ValueError(text)
        out.append(f'{_number(m.group(1))}to{_number(m.group(2))}deg')
    return _unique(out)


def same_samples(filters):
    """What a single-particle request asks for, as the key its duplicates
    share: its particles, energies and angles whatever their order and
    unit. A list that cannot be read is compared as text."""
    def read(reader, key):
        text = _text(filters.get(key))
        try:
            return reader(text)
        except ValueError:
            return [text.lower()]

    def mev(energy):
        m = re.fullmatch(r'([\d.]+)([MG])eV', energy)
        return f'{float(m.group(1)) * (1000 if m.group(2) == "G" else 1):g}' if m else energy

    return '|'.join(','.join(sorted(items)) for items in (
        read(read_particles, 'particle'),
        [mev(e) for e in read(read_energies, 'gun_energy')],
        read(read_angles, 'sample')))
