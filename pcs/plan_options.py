"""One spelling for one thing in the plan's filter checklists.

The records name the same generator, Q² range or sample in several ways
(``minQ2=10`` and ``q2_10toINF``; a sample name that repeats its beam). A
checklist built from the raw values offers them as separate choices. These
functions give the value a checklist shows; the row keeps its recorded
name and the page's search still finds it. Each function returns its own
output unchanged, so a link may carry either spelling.

A spelling is merged only where the record settles its meaning: ``q2_100``
does not say whether 100 is a lower edge, so it stays as it is.
"""
import re

_PYTHIA6 = re.compile(r'^pythia6 6-(eic|lhapdf)(?:\.(.+))?$', re.I)
_Q2_ABOVE = re.compile(r'^(?:minQ2=([\d.]+)|q2_([\d.]+)(?:to|_)INF)$')
_Q2_RANGE = re.compile(r'^q2_([\d.]+)(?:to|_)([\d.e+]+)$')
# One decimal at most, and only where no run setting follows (``18x275.10000Ahr``).
_BEAMS = re.compile(r'\d+x\d+(?:\.\d(?!\d))?')
_NUMBERED = re.compile(r'^(\d+to\d+deg)\.[gpc][A-Z]{2}\d+$')
_GOLD = re.compile(r'^GoldC\w*?\.(\d+um)')
_BEAM_GAS = re.compile(r'^(electron|proton)(\.(?:brems|coulomb|touschek))?(?=\..*(?:Ahr|Runtime))')
_RUNTIME = re.compile(r'Runtime(\w+)$')


def generator(value):
    value = value or ''
    if value.startswith('unrecorded'):
        return 'unrecorded'
    m = _PYTHIA6.match(value)
    if m:
        return f"pythia6-{m[1].lower()} {m[2] or '(version not recorded)'}"
    name, _, version = value.partition(' ')
    return f'{name} {re.sub(r"^v(?=[0-9])", "", version)}'.strip()


def q2(value):
    value = value or ''
    if value == 'q2_nocut':
        return 'no cut'
    m = _Q2_ABOVE.match(value)
    if m:
        return f'above {m[1] or m[2]}'
    m = _Q2_RANGE.match(value)
    return f'{m[1]} to {m[2]}' if m else value


def beam(value, sample=''):
    """The beam, read from the sample's name where the tag records none."""
    if value:
        return value
    m = _BEAMS.search(sample or '')
    return m[0] if m else ''


def sample(value):
    """The sample without the beam it repeats, the run settings of the
    background generators, or the serial number of a numbered gun sample."""
    value = value or ''
    m = _GOLD.match(value)
    if m:
        return f'Gold coating {m[1]}'
    m = _NUMBERED.match(value)
    if m:
        return f'{m[1]}, numbered samples'
    m = _BEAM_GAS.match(value)
    if m:
        runtime = _RUNTIME.search(value)
        return m[0] + (f' {runtime[1]}' if runtime else '')
    return re.sub(r'[._]?' + _BEAMS.pattern, '', value).strip('._') or value


#: Facet key -> the function its values pass through.
MERGED = {'generator': generator, 'q2': q2, 'sample': sample}
