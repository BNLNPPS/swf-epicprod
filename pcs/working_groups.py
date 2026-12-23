"""The ePIC physics working groups, one list for every surface that names
them: the request form's PWG choice and the convener role granted on the
User admin page (swf-monitor docs/AUTHORITY.md, The roles). And the detector
subsystem collaborations the request form offers beside them."""

# The official ePIC physics working groups
# (https://www.epic-eic.org/physics/pwgs.html): the name, with the common
# acronym in parentheses where one exists. The option string is also the
# stored requestor value.
PWG_OPTIONS = (
    'Inclusive',
    'Semi-Inclusive',
    'Exclusive, Diffraction and Tagging (EDT)',
    'Jets and Heavy Flavour',
    'Beyond Standard Model and Electroweak (BSM & EW)',
)

# The ePIC detector subsystem collaborations
# (https://www.epic-eic.org/detector/dsc.html) by broad category, the
# request form's choices. The option string is also the stored value.
DSC_OPTIONS = (
    'Particle Identification',
    'Calorimetry',
    'Tracking',
    'Far-Forward',
    'Far-Backward',
)

# Where to ask for a category that is not listed: the Production WG.
PRODUCTION_WG_EMAIL = 'epic-prod-ops@lists.bnl.gov'

# The names the request form shows where they differ from the stored value:
# each with the short form the campaign plan uses. The stored value stays,
# as requests and convener roles hold it.
PWG_FORM_NAMES = {
    'Jets and Heavy Flavour': 'Jets and Heavy Flavour (JETS_HF)',
    'Beyond Standard Model and Electroweak (BSM & EW)':
        'Beyond Standard Model and Electroweak (EW_BSM)',
}

# The codes the campaign request sheet wrote for the working groups in its
# "DSC or PWG" column (the requestor of every request the 26.07 sheet
# import made), read as the working group they name. The sheet's other
# codes (TRACKING) are detector groups, not PWGs.
PWG_SHEET_CODES = {
    'INCLUSIVE': 'Inclusive',
    'SEMI_INCLUSIVE': 'Semi-Inclusive',
    'EDT': 'Exclusive, Diffraction and Tagging (EDT)',
    'JETS_HF': 'Jets and Heavy Flavour',
}

# The sheet's detector group codes, read as the detector subsystem
# collaboration they name.
DSC_SHEET_CODES = {'TRACKING': 'Tracking'}


def pwg_short(name):
    """A working group's short name for lists: the acronym in parentheses
    where its name carries one (EDT), as the request form and the campaign
    plan write it (JETS_HF, EW_BSM), otherwise the name."""
    name = PWG_FORM_NAMES.get(name, name)
    if name.endswith(')') and ' (' in name:
        return name[name.rindex(' (') + 2:-1]
    return name


def requestor_pwg(requestor):
    """The working group a request's requestor value names, or ''."""
    if requestor in PWG_OPTIONS:
        return requestor
    return PWG_SHEET_CODES.get(requestor or '', '')


def requestor_dsc(requestor):
    """The detector subsystem collaboration a campaign-sheet code names, or ''."""
    return DSC_SHEET_CODES.get(requestor or '', '')


def short_requestor(name):
    """Display an email requestor as 'login@'. Keep group and personal names intact."""
    if not name or '@' not in name:
        return name
    return name[:name.index('@') + 1]
