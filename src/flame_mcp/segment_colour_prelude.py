"""Prelude source for the colour a replacement clears (`ops/segment_edit.py` `segment.replace`,
`ops/timeline_build.py` `timeline.overwrite`; the write is `segment_colour.put_back`).

Like `timeline_edit_prelude`: real Python source that `execution.build_exec_code` places ahead of an
op's own code. It runs inside Flame with `_v`, `_j`, `_ja`, `_try`, `_segment_list` and
`_tl_find_at` already defined.

Measured on Flame 2025.2.4 and 2026.2.3: `PySegment.smart_replace` clears the colour and leaves the
comment, `smart_replace_media` leaves both, `PySequence.overwrite` clears both, also when it lays
the media that is there already at the same frames."""

from __future__ import annotations

SEGMENT_COLOUR_HELPER = """
_KC_LISTED = 20


def _kc_colour(seg):
    # None = could not be read
    return {
        'label': _try(lambda: _v(seg.colour_label)),
        'rgb': _try(lambda: _ja(seg.colour)),
    }


def _kc_coloured(colour):
    # None = not known: nothing shows a colour, and one of the two could not be read
    if colour['label'] or any(colour['rgb'] or []):
        return True
    return None if colour['label'] is None or colour['rgb'] is None else False


def _kc_report(before, after):
    # `cleared`: there was a colour and now there is none; None = not known
    had, has = _kc_coloured(before), _kc_coloured(after)
    cleared = None if had is None or has is None else had and not has
    return {'before': before, 'after': after, 'cleared': cleared, 'restored': None}


def _kc_marks(parent, version, track, at):
    # the colour and the comment of every media segment that ends at `at` or later
    return [
        {'recordIn': seg.record_in.frame, 'recordOut': seg.record_out.frame,
         'colour': _kc_colour(seg), 'comment': _try(lambda seg=seg: _v(seg.comment))}
        for seg in _segment_list(parent, version, track)
        if _j(seg.type) != 'Gap' and seg.record_out.frame >= at
    ]


def _kc_relaid(before, after):
    # whether a segment that starts where one did has another colour or comment: all that shows
    # an overwrite with the same media at the same frames; None = no difference was read, but a
    # value could not be read
    def values(row):
        return row['colour']['label'], row['colour']['rgb'], row['comment']

    now = {row['recordIn']: values(row) for row in after}
    pairs = [
        pair for row in before if row['recordIn'] in now
        for pair in zip(values(row), now[row['recordIn']])
    ]
    if any(None not in pair and pair[0] != pair[1] for pair in pairs):
        return True
    return None if any(None in pair for pair in pairs) else False


def _kc_listed(rows):
    return [
        {'recordIn': r['recordIn'], 'recordOut': r['recordOut'], 'label': r['colour']['label'],
         'rgb': r['colour']['rgb'], 'comment': r['comment']}
        for r in rows[:_KC_LISTED]
    ]


def _kc_judge_overwrite(out, parent, version, track, at, rows):
    # Whose colour the new segment should have is clear only when it covers exactly one segment
    # that was there: the marks of any other segments in its range are listed, not carried over.
    # What is lost goes to degradedNotes, which every answer of a plan keeps.
    notes = out.setdefault('degradedNotes', [])
    _index, found = _tl_find_at(parent, version, track, at)
    last = found.record_out.frame
    covered = [r for r in rows if r['recordIn'] <= last]
    if any(r['comment'] is None for r in covered):
        notes.append('a comment in the range could not be read before the overwrite clears it')
    if [(r['recordIn'], r['recordOut']) for r in covered] == [(at, last)]:
        out['colour'] = _kc_report(covered[0]['colour'], _kc_colour(found))
        if covered[0]['comment'] and not _try(lambda: _v(found.comment)):
            out['clearedComment'] = covered[0]['comment']
            notes.append(
                'the comment of the segment that was there is gone (result.clearedComment)'
            )
        return
    marked = [r for r in covered if r['comment'] or _kc_coloured(r['colour']) is not False]
    if not marked:
        return
    out['markedBefore'] = _kc_listed(marked)
    notes.append(
        str(len(marked)) + ' segment(s) with a colour or a comment lay in the range, which is not '
        'exactly that of one segment: nothing was carried over (result.markedBefore)'
    )
"""
