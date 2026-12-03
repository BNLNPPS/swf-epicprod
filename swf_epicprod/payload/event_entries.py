"""The entry count of a named object in an open ROOT file, a TTree or an
RNTuple alike, read from its header and never from event data. The one
reading for count_events.py and validate_rootfile.py (docs/EPICPROD_PAYLOAD.md,
RNTuple output)."""


def entries(ROOT, tfile, name):
    """The entry count of ``name`` in the open ``tfile``, or None when the
    file holds no such object. A TTree answers GetEntries(); an RNTuple is
    stored as an anchor without one, and its count comes from ROOT's RNTuple
    reader opened on that anchor. ROOT keeps the reader in ``ROOT`` from
    6.36 and in ``ROOT.Experimental`` before."""
    obj = tfile.Get(name)
    if not obj:
        return None
    if hasattr(obj, "GetEntries"):
        return int(obj.GetEntries())
    reader_class = getattr(ROOT, "RNTupleReader", None)
    if reader_class is None:
        reader_class = ROOT.Experimental.RNTupleReader
    return int(reader_class.Open(obj).GetNEntries())
