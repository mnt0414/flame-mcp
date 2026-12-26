"""Prelude source for the Timeline construction ops (`ops/timeline_build.py`):
`timeline.overwrite`, `timeline.insert`, `timeline.cut`, `timeline.create_version`,
`timeline.create_track`.

Like `timeline_edit_prelude`: real Python source that `execution.build_exec_code` places ahead of an
op's own code. It runs inside Flame (3.11) with `flame`, `_v`, `_j`, `_ja`, `_try`, `_OpError`,
`_segment_list`, `_wiretap_selector`, `_te_fail` and the `_tl_*` helpers of `timeline_prelude` /
`timeline_trim_prelude` already defined.

What it encodes (measured on Flame 2025.2.4):
  - a time is the absolute record frame, `flame.PyTime(frame, seq.frame_rate)` (`seq.frame_rate` is
    a str such as '23.976 fps'): overwrite / insert / cut all act at that frame whatever the
    sequence's start timecode is.
  - `seq.overwrite(clip, time, track)` / `seq.insert(clip, time, track)` put the clip's used range
    (the whole clip, or the range between its in / out marks, the out mark not included) at `time`
    in `track`; a clip of another frame rate keeps its time, so its length changes (59.94 fps in
    23.976 fps: 195 frames became 78), but 23.976 fps in 25 fps keeps its
    frames (72 stayed 72; 2025.2.4 and 2026.2.3); a time after
    the end of the track leaves a Gap in between; insert moves only the
    track it is given. Putting a clip into an empty sequence can change the sequence's start_frame.
  - `PyTrack.cut(time)` / `PySequence.cut(time)`: `time` becomes the first frame of the right
    part; a cut at the first frame of a segment, or outside the track's segments, changes nothing
    and raises nothing; a Gap is cut like a segment.
  - `seq.create_version()` adds a version at the end holding one track that is one Gap as long as
    the sequence; `version.create_track()` adds a track at the end, one Gap as long as the version.
  - the segments are judged by reading them back (`_tl_fingerprint` before and after): the
    fingerprint sees versions, tracks, segments and their effects, so an empty track counts. It is
    blind to audio, so the audio tracks are read on their own (`_tb_audio_read`:
    `seq.audio_tracks[].channels[].segments`, the only way to list an audio segment) before and
    after and a difference counts as a change too. `_tl_fingerprint` itself is not touched: the
    hash the checkpoints and the journal compare stays what it was. Measured on 2025.2.4: an
    overwrite of a clip with audio onto a video track whose segment already held the same source
    replaced the audio of the sequence while the video tracks stayed identical.

Every function answers a dict with `error` / `errorCode` (None when fine); the op's own code turns
an error into `_OpError` so the partial result stays in the envelope.
"""

from __future__ import annotations

BUILD_HELPER = """
_TB_ROWS = 24
_TB_ROWS_MANY = 10
_TB_LEAD = 3
_TB_LISTED = 20
_TB_AUDIO_ROWS = 24


def _tb_new(extra):
    out = {'ran': False, 'before': None, 'error': None, 'errorCode': None}
    out.update(extra)
    return out


def _tb_audio_try(fn, errors, where):
    try:
        return fn()
    except BaseException as exc:
        errors.append(where + ': ' + type(exc).__name__)
        return None


def _tb_audio_row(ai, ci, si, seg, errors):
    where = 'audio track ' + str(ai) + ' channel ' + str(ci) + ' segment ' + str(si) + ' '

    def cell(name, fn):
        return _tb_audio_try(fn, errors, where + name)

    return [
        ai,
        ci,
        cell('type', lambda: _j(seg.type)),
        cell('source_name', lambda: _v(seg.source_name)),
        cell('record_in', lambda: seg.record_in.frame),
        cell('record_out', lambda: seg.record_out.frame),
        cell('source_in', lambda: seg.source_in.frame),
        cell('source_out', lambda: seg.source_out.frame),
    ]


def _tb_audio_read(seq):
    # {tracks (None when the sequence has no audio_tracks), channels, rows, errors}; a row is
    # [track, channel, type, source_name, record_in, record_out, source_in, source_out]. A member
    # that cannot be read leaves None in its cell and a marker in `errors` (the exception type
    # only, so two reads of the same state give the same markers); nothing raises. Measured on
    # Flame 2025.2.4: type, source_name, record_in, record_out, source_in and source_out are all
    # readable on the Audio Segment objects of an audio channel.
    rows = []
    errors = []
    channels_seen = 0
    try:
        tracks = list(seq.audio_tracks)
    except AttributeError:
        return {'tracks': None, 'channels': 0, 'rows': rows, 'errors': errors}
    except BaseException as exc:
        errors.append('audio_tracks: ' + type(exc).__name__)
        return {'tracks': None, 'channels': 0, 'rows': rows, 'errors': errors}
    for ai, atrk in enumerate(tracks):
        where = 'audio track ' + str(ai)
        channels = _tb_audio_try(lambda atrk=atrk: list(atrk.channels), errors, where)
        for ci, chan in enumerate(channels or []):
            channels_seen += 1
            where = 'audio track ' + str(ai) + ' channel ' + str(ci)
            segs = _tb_audio_try(lambda chan=chan: list(chan.segments), errors, where)
            for si, seg in enumerate(segs or []):
                rows.append(_tb_audio_row(ai, ci, si, seg, errors))
    return {'tracks': len(tracks), 'channels': channels_seen, 'rows': rows, 'errors': errors}


def _tb_audio_view(snap):
    rows = snap['rows']
    return {
        'trackCount': snap['tracks'],
        'channelCount': snap['channels'],
        'segmentCount': len(rows),
        'rows': rows[:_TB_AUDIO_ROWS],
        'rowsTruncated': len(rows) > _TB_AUDIO_ROWS,
        'errors': snap['errors'][:_TB_LISTED],
    }


def _tb_audio_judge(out, before, seq):
    # reads the audio again, puts result.audio = {before, after, changed, complete} into `out` and
    # answers whether the audio rows differ; an unreadable member is a warning, never a failure
    after = _tb_audio_read(seq)
    changed = before['rows'] != after['rows']
    out['audio'] = {
        'before': _tb_audio_view(before),
        'after': _tb_audio_view(after),
        'changed': changed,
        'complete': not before['errors'] and not after['errors'],
    }
    if before['errors'] or after['errors']:
        out['warnings'].append(
            'part of the audio could not be read (result.audio.before / after .errors): the '
            'audio is judged on the members that could be read'
        )
    return changed


def _tb_audio_only(out, video_changed, audio_changed):
    # the sequence changed but the video tracks did not: say so, it is easy to miss
    if audio_changed and not video_changed:
        out['warnings'].append(
            'only the audio changed: the video tracks (versions, tracks, segments) are as they '
            'were and the audio tracks are not (result.audio). The fingerprint the journal '
            'compares does not see audio, so journal.changed is false for this call, and the '
            'revert check compares the video fingerprint only'
        )


def _tb_sequence(parent, what):
    # (None, None) when `parent` is a sequence on the Desktop, else (code, message). A clip has no
    # overwrite / insert / cut / create_version of its own, a library or Batch one is not edited.
    kind = type(parent).__name__
    if kind != 'PySequence':
        return 'SELECTOR_TYPE', 'the target is a ' + kind + ', not a PySequence: ' + what
    refusal = _tl_refuse_location(parent, 'the sequence')
    if refusal is not None:
        return 'PRECONDITION_UNMET', refusal
    return None, None


def _tb_start(out, parent, what):
    code, message = _tb_sequence(parent, what)
    if code is not None:
        return _te_fail(out, code, message)
    return out


def _tb_row(seg):
    return [_j(seg.type), seg.record_in.frame, seg.record_out.frame, _v(seg.source_name)]


def _tb_window(rows, at, size):
    if len(rows) <= size:
        return rows, False
    first = len(rows)
    if at is not None:
        for i, row in enumerate(rows):
            if row[2] >= at:
                first = i
                break
    else:
        first = 0
    start = max(0, min(first - _TB_LEAD, len(rows) - size))
    return rows[start:start + size], True


def _tb_track(seq, vi, ti, at, size, layout):
    rows = [_tb_row(s) for s in _segment_list(seq, vi, ti)]
    out = {'version': vi, 'track': ti, 'segmentCount': len(rows)}
    if rows:
        end = max(r[2] for r in rows)
        out['startFrame'] = rows[0][1]
        out['endFrame'] = end
        out['duration'] = end - rows[0][1] + 1
        last = rows[-1]
        out['trailingGap'] = (
            {'recordIn': last[1], 'recordOut': last[2]} if last[0] == 'Gap' else None
        )
    else:
        out['startFrame'] = None
        out['endFrame'] = None
        out['duration'] = 0
        out['trailingGap'] = None
    if layout:
        out['layout'], out['layoutWindowed'] = _tb_window(rows, at, size)
    return out


def _tb_state(seq, versions, layout_of, at):
    # what the sequence holds now: start_frame, duration, and for every track of `versions` (None
    # = all) its segment count, start, end (the last frame, inclusive), trailing Gap and, where
    # `layout_of(version, track)` says so, its segments around `at` as [type, record_in,
    # record_out, source_name]
    tracks = []
    for vi, ver in enumerate(list(seq.versions)):
        if versions is not None and vi not in versions:
            continue
        for ti in range(len(list(ver.tracks))):
            mode = layout_of(vi, ti) if layout_of is not None else 0
            size = _TB_ROWS if mode == 1 else _TB_ROWS_MANY
            tracks.append(_tb_track(seq, vi, ti, at, size, mode > 0))
    return {
        'startFrame': _try(lambda: _ja(seq.start_frame)),
        'duration': _try(lambda: _j(seq.duration)),
        'versionCount': len(list(seq.versions)),
        'tracks': tracks,
    }


def _tb_only(version, track):
    def layout_of(vi, ti):
        return 1 if (vi, ti) == (version, track) else 0

    return layout_of


def _tb_all(vi, ti):
    return 2


def _tb_time(seq, frame):
    return flame.PyTime(frame, seq.frame_rate)


def _tb_clip(clip):
    kind = type(clip).__name__
    if kind != 'PyClip':
        raise _OpError(
            'SELECTOR_TYPE',
            'source is a ' + kind + ', not a PyClip (a sequence or a reel is not put in)',
        )
    return _dc_with_selector(clip)


def _tb_put_check(parent, version, track, clip, at, mode):
    out = _tb_new({'mode': mode, 'at': at, 'source': None})
    if _tb_start(out, parent, mode + ' needs a sequence')['error'] is not None:
        return out
    _segment_list(parent, version, track)
    out['source'] = _tb_clip(clip)
    out['before'] = _tb_state(parent, [version], _tb_only(version, track), at)
    return out


def _tb_mark(clip, key):
    # (frame or None, readable): a clip's in / out mark as a frame number
    try:
        value = _v(getattr(clip, key))
    except BaseException:
        return None, False
    if value is None:
        return None, True
    if type(value).__name__ == 'PyTime':
        return value.frame, True
    if isinstance(value, int) and not isinstance(value, bool):
        return value, True
    return None, False


def _tb_expected_length(clip):
    # the frames a put brings in: the marked range (out mark not included), else the whole clip;
    # None when that cannot be told (a mark that cannot be read, or only one of the two set)
    in_mark, in_ok = _tb_mark(clip, 'in_mark')
    out_mark, out_ok = _tb_mark(clip, 'out_mark')
    if not in_ok or not out_ok:
        return None
    if in_mark is not None and out_mark is not None:
        return out_mark - in_mark
    if in_mark is None and out_mark is None:
        return _try(lambda: clip.duration.frame)
    return None


def _tb_clip_source_names(clip):
    # the source_name of the clip's own media segments: a renamed clip keeps them, so they, not
    # its name, are what the put segment shows; None when they cannot be read
    names = []
    try:
        for ver in list(clip.versions):
            for trk in list(ver.tracks):
                for seg in list(trk.segments):
                    found = _v(seg.source_name)
                    if found and found not in names:
                        names.append(found)
    except BaseException:
        return None
    return names


def _tb_rate(obj):
    # (the frame rate as Flame writes it, its number): '59.94 fps NDF' gives 59.94, None when it
    # cannot be read as a number above 0
    text = _try(lambda: str(_v(obj.frame_rate)))
    try:
        rate = float(text.split()[0])
    except (AttributeError, IndexError, ValueError):
        return text, None
    return text, rate if rate > 0 else None


def _tb_length_fits(clip, parent, length, found, row, warnings):
    # is a put segment of `found` frames the clip's `length` frames? Flame keeps the time of a
    # clip of another rate, so the length is compared in the sequence's frames; one frame next to
    # it is a warning, not a failure (in / out marks round at both ends). 23.976 fps in 25 fps
    # keeps its frames; the other pairs of 23.976, 24 and 25 are taken to do the same (not told
    # apart yet), and for 29.97 / 30 and 59.94 / 60 it is not known: a length that is not the
    # expected one but is the clip's own or the converted one is a warning
    clip_text, clip_rate = _tb_rate(clip)
    seq_text, seq_rate = _tb_rate(parent)
    if clip_rate is None or seq_rate is None:
        warnings.append(
            'a frame rate could not be read (clip ' + repr(clip_text) + ', sequence '
            + repr(seq_text) + '), so the length was compared without converting it'
        )
        return found == length
    if clip_rate == seq_rate:
        return found == length
    converted = length * seq_rate / clip_rate
    nearest = max(1, int(converted + 0.5))
    keeps = all(23.9 < rate < 25.1 for rate in (clip_rate, seq_rate))
    expected = length if keeps else nearest
    row.update(expectedLength=expected, clipLength=length,
               frameRates={'clip': clip_text, 'sequence': seq_text})
    if found == expected:
        return True
    own = abs(seq_rate / clip_rate - 1) < 0.01 and found == length
    if not own and abs(found - converted) > 1.000001:
        return False
    warnings.append(
        'the put segment is ' + str(found) + ' frame(s) long; ' + str(length) + ' at '
        + clip_text + ' convert to ' + str(nearest) + ' at ' + seq_text
    )
    return True


def _tb_placement_problem(parent, version, track, at, clip, name, sources, length,
                          warnings):
    # why the clip is not in the track as asked (None when it is): a media segment must start at
    # `at`, carry the clip's name or the source_name of the clip's own media as source_name (an
    # empty source_name skips that comparison) and be as long as the clip's used range, in the
    # sequence's frames when the two frame rates differ
    index, found = _tl_find_at(parent, version, track, at)
    if found is None or _j(found.type) == 'Gap':
        return None, 'no media segment starts at ' + str(at) + ' in track ' + str(track)
    found_name = _v(found.source_name)
    found_length = found.record_out.frame - found.record_in.frame + 1
    name_checked = name is not None and found_name != ''
    row = {'expectedName': name, 'foundName': found_name, 'nameChecked': name_checked,
           'clipSourceNames': sources, 'expectedLength': length, 'foundLength': found_length}
    if name_checked and found_name != name and found_name not in (sources or []):
        return row, (
            'the segment at ' + str(at) + ' has source_name ' + repr(found_name) + ', not '
            + repr(name) + ' (the clip)'
            + (' or one of ' + repr(sources) + ' (its media)' if sources else '')
        )
    if length is not None and not _tb_length_fits(
        clip, parent, length, found_length, row, warnings
    ):
        rates = row.get('frameRates')
        return row, (
            'the segment at ' + str(at) + ' is ' + str(found_length) + ' frame(s) long, the '
            'clip brings ' + str(row['expectedLength'])
            + ('' if rates is None else ' (' + str(length) + ' at ' + rates['clip'] + ', the '
               'sequence is ' + rates['sequence'] + ')')
        )
    return row, None


def _tb_placed(parent, version, track, at):
    # the media segment that starts at `at` in the track, as the position the next edit can use
    index, found = _tl_find_at(parent, version, track, at)
    if found is None or _j(found.type) == 'Gap':
        return None
    return _tl_position(parent, version, track, index, found)


def _tb_put(parent, version, track, clip, at, mode):
    out = _tb_put_check(parent, version, track, clip, at, mode)
    if out['error'] is not None:
        return out
    fp_before = _tl_fingerprint(parent)['fingerprint']
    audio_before = _tb_audio_read(parent)
    start_before = out['before']['startFrame']
    sources = _tb_clip_source_names(clip)
    out.update(after=None, returned=None, changed=None, placed=None, placement=None,
               startFrame=None, audio=None, warnings=[], ran=True)
    trk = list(list(parent.versions)[version].tracks)[track]
    stamp = _tb_time(parent, at)
    marks = []
    if mode == 'overwrite':
        out.update(colour=None, clearedComment=None, markedBefore=None)
        marks = _kc_marks(parent, version, track, at)
        returned = parent.overwrite(clip, stamp, trk)
    else:
        returned = parent.insert(clip, stamp, trk)
    out['returned'] = {'type': type(returned).__name__}
    out['after'] = _tb_state(parent, [version], _tb_only(version, track), at)
    fp_after = _tl_fingerprint(parent)['fingerprint']
    start_after = out['after']['startFrame']
    out['startFrame'] = {'before': start_before, 'after': start_after,
                         'changed': start_before != start_after}
    audio_changed = _tb_audio_judge(out, audio_before, parent)
    video_changed = fp_after != fp_before
    relaid = False
    if mode == 'overwrite' and not video_changed:
        relaid = _kc_relaid(marks, _kc_marks(parent, version, track, at))
    out['changed'] = video_changed or audio_changed or relaid is True
    if not out['changed'] and start_before == start_after:
        if relaid is None:
            out['markedBefore'] = _kc_listed([r for r in marks if r['recordIn'] == at])
        return _te_fail(
            out,
            'SILENT_NOOP',
            mode + '(' + repr(out['source']['name']) + ', at ' + str(at) + ') returned '
            + type(returned).__name__ + ' and nothing in the sequence changed'
            + ('' if relaid is not None else ' that could be read; a colour or a comment could '
               'not be read, so whether Flame cleared it is not known (result.markedBefore)'),
        )
    _tb_audio_only(
        out, video_changed or start_before != start_after or relaid is True, audio_changed
    )
    if relaid:
        out['warnings'].append(
            'the layout is as it was, but the overwrite took effect: a colour or a comment in the '
            'range changed. The fingerprint does not see that, so journal.changed is false'
        )
    out['placed'] = _tb_placed(parent, version, track, at)
    length = _tb_expected_length(clip)
    out['placement'], problem = _tb_placement_problem(
        parent, version, track, at, clip, out['source']['name'], sources, length,
        out['warnings']
    )
    if problem is not None:
        return _te_fail(
            out,
            'FLAME_API_ERROR',
            'partial: ' + mode + ' changed the sequence but the clip is not in track ' + str(track)
            + ' as asked: ' + problem + ' (read result.after.tracks to see what changed; '
            'journal.revert puts the sequence back)',
        )
    if not out['placement']['nameChecked']:
        out.setdefault('degradedNotes', []).append(
            "the segment's source_name is empty (or the clip's name could not be read), so the "
            'placement was judged by its start and length only'
        )
    if length is None:
        out['warnings'].append(
            'the length of the put segment was not checked: the in / out marks or the duration '
            'of the clip could not be read'
        )
    if mode == 'overwrite':
        _kc_judge_overwrite(out, parent, version, track, at, marks)
    return out


def _tb_cuttable(parent, versions, tracks, at, media_only):
    # [{version, track, type, recordIn, recordOut}] of the segments `at` falls inside
    # (record_in < at <= record_out): the only place a cut changes something. For one track
    # (PyTrack.cut, measured to split a Gap too) a Gap counts; for the whole sequence
    # (PySequence.cut, not measured on a Gap) only a segment that has media does.
    hits = []
    for vi, ver in enumerate(list(parent.versions)):
        if versions is not None and vi not in versions:
            continue
        for ti in range(len(list(ver.tracks))):
            if tracks is not None and ti not in tracks:
                continue
            for seg in _segment_list(parent, vi, ti):
                if media_only and _j(seg.type) == 'Gap':
                    continue
                if seg.record_in.frame < at <= seg.record_out.frame:
                    hits.append({'version': vi, 'track': ti, 'type': _j(seg.type),
                                 'recordIn': seg.record_in.frame,
                                 'recordOut': seg.record_out.frame})
    return hits


def _tb_cut_check(parent, version, track, at, scope):
    out = _tb_new({'scope': scope, 'at': at, 'willCut': None})
    if _tb_start(out, parent, 'cut needs a sequence')['error'] is not None:
        return out
    if scope == 'track':
        _segment_list(parent, version, track)
        hits = _tb_cuttable(parent, [version], [track], at, False)
        where = 'version ' + str(version) + ' track ' + str(track)
        out['before'] = _tb_state(parent, [version], _tb_only(version, track), at)
    else:
        hits = _tb_cuttable(parent, None, None, at, True)
        where = 'any track'
        out['before'] = _tb_state(parent, None, _tb_all, at)
    out['willCut'] = hits[:_TB_LISTED]
    if not hits:
        out['segments'] = _tb_segment_ranges(parent, version, track, scope)
        if scope == 'track':
            what = (
                'is not inside a segment of ' + where + ' (a cut needs record_in < at <= '
                'record_out of a segment, media or Gap: at the first frame of a segment or '
                'outside the segments nothing happens)'
            )
        else:
            what = (
                'is not inside a media segment of ' + where + ' (scope all needs record_in < at '
                '<= record_out of a segment that has media; a cut of the whole sequence inside '
                'a Gap only is not done: use scope track)'
            )
        return _te_fail(out, 'PRECONDITION_UNMET', 'at ' + str(at) + ' ' + what)
    return out


def _tb_segment_ranges(parent, version, track, scope):
    rows = []
    for vi, ver in enumerate(list(parent.versions)):
        if scope == 'track' and vi != version:
            continue
        for ti in range(len(list(ver.tracks))):
            if scope == 'track' and ti != track:
                continue
            for seg in _segment_list(parent, vi, ti):
                if scope != 'track' and _j(seg.type) == 'Gap':
                    continue
                if len(rows) < _TB_LISTED:
                    rows.append({'version': vi, 'track': ti, 'type': _j(seg.type),
                                 'recordIn': seg.record_in.frame,
                                 'recordOut': seg.record_out.frame})
    return rows


def _tb_split_at(state, at, version, track):
    # did the track now have a segment ending at at - 1 and one starting at `at`
    for t in state['tracks']:
        if t['version'] != version or t['track'] != track:
            continue
        rows = t.get('layout') or []
        ends = [r for r in rows if r[2] == at - 1]
        starts = [r for r in rows if r[1] == at]
        return bool(ends) and bool(starts)
    return False


def _tb_cut(parent, version, track, at, scope):
    out = _tb_cut_check(parent, version, track, at, scope)
    if out['error'] is not None:
        return out
    fp_before = _tl_fingerprint(parent)['fingerprint']
    audio_before = _tb_audio_read(parent)
    out.update(after=None, returned=None, changed=None, split=None, notSplit=None, audio=None,
               warnings=[], ran=True)
    stamp = _tb_time(parent, at)
    if scope == 'track':
        trk = list(list(parent.versions)[version].tracks)[track]
        returned = trk.cut(stamp)
    else:
        returned = parent.cut(stamp)
    out['returned'] = {'type': type(returned).__name__}
    if scope == 'track':
        out['after'] = _tb_state(parent, [version], _tb_only(version, track), at)
    else:
        out['after'] = _tb_state(parent, None, _tb_all, at)
    fp_after = _tl_fingerprint(parent)['fingerprint']
    audio_changed = _tb_audio_judge(out, audio_before, parent)
    video_changed = fp_after != fp_before
    out['changed'] = video_changed or audio_changed
    if not out['changed']:
        return _te_fail(
            out,
            'SILENT_NOOP',
            'cut at ' + str(at) + ' (' + scope + ') returned ' + type(returned).__name__
            + ' and nothing in the sequence changed',
        )
    _tb_audio_only(out, video_changed, audio_changed)
    if scope == 'track':
        out['split'] = _tb_split_at(out['after'], at, version, track)
        if not out['split'] and video_changed:
            out['warnings'].append(
                'the track changed but no segment ends at ' + str(at - 1) + ' beside one that '
                'starts at ' + str(at) + ': read result.after.tracks'
            )
    else:
        cut = []
        for hit in out['willCut']:
            for t in out['after']['tracks']:
                same = (t['version'], t['track']) == (hit['version'], hit['track'])
                if same and t.get('layout') is not None:
                    rows = t['layout']
                    if [r for r in rows if r[2] == at - 1] and [r for r in rows if r[1] == at]:
                        cut.append({'version': t['version'], 'track': t['track']})
        out['split'] = cut
        done = [(c['version'], c['track']) for c in cut]
        out['notSplit'] = [
            {'version': hit['version'], 'track': hit['track']}
            for hit in out['willCut'] if (hit['version'], hit['track']) not in done
        ]
        if video_changed and out['notSplit']:
            return _te_fail(
                out,
                'FLAME_API_ERROR',
                'partial: cut at ' + str(at) + ' (all) split ' + str(len(cut)) + ' of '
                + str(len(out['willCut'])) + ' track(s) it should have cut; not split: '
                + repr(out['notSplit']) + ' (read result.after.tracks; journal.revert puts the '
                'sequence back)',
            )
    return out


def _tb_version_counts(seq):
    return [len(list(ver.tracks)) for ver in list(seq.versions)]


def _tb_create_version_check(parent):
    out = _tb_new({'versionsBefore': None})
    if _tb_start(out, parent, 'create_version needs a sequence')['error'] is not None:
        return out
    out['before'] = _tb_state(parent, None, None, None)
    out['versionsBefore'] = _tb_version_counts(parent)
    return out


def _tb_create_version(parent):
    out = _tb_create_version_check(parent)
    if out['error'] is not None:
        return out
    fp_before = _tl_fingerprint(parent)['fingerprint']
    out.update(after=None, returned=None, changed=None, version=None, versionsAfter=None,
               warnings=[], ran=True)
    returned = parent.create_version()
    out['returned'] = {'type': type(returned).__name__}
    out['after'] = _tb_state(parent, None, None, None)
    out['versionsAfter'] = _tb_version_counts(parent)
    fp_after = _tl_fingerprint(parent)['fingerprint']
    out['changed'] = fp_after != fp_before
    if not out['changed'] or len(out['versionsAfter']) == len(out['versionsBefore']):
        return _te_fail(
            out,
            'SILENT_NOOP',
            'create_version() returned ' + type(returned).__name__ + ' and the sequence has '
            + str(len(out['versionsAfter'])) + ' version(s), as before',
        )
    index = len(out['versionsAfter']) - 1
    out['version'] = {
        'index': index,
        'tracks': [t for t in out['after']['tracks'] if t['version'] == index],
    }
    if len(out['versionsAfter']) != len(out['versionsBefore']) + 1:
        out['warnings'].append(
            'the sequence had ' + str(len(out['versionsBefore'])) + ' version(s) and now has '
            + str(len(out['versionsAfter']))
        )
    return out


def _tb_create_track_check(parent, version):
    out = _tb_new({'tracksBefore': None})
    if _tb_start(out, parent, 'create_track needs a sequence')['error'] is not None:
        return out
    versions = list(parent.versions)
    if version >= len(versions):
        raise _OpError(
            'SELECTOR_EMPTY', 'version index ' + str(version) + ' out of range (have '
            + str(len(versions)) + ')'
        )
    out['before'] = _tb_state(parent, [version], None, None)
    out['tracksBefore'] = len(list(versions[version].tracks))
    return out


def _tb_create_track(parent, version):
    out = _tb_create_track_check(parent, version)
    if out['error'] is not None:
        return out
    fp_before = _tl_fingerprint(parent)['fingerprint']
    out.update(after=None, returned=None, changed=None, track=None, tracksAfter=None,
               warnings=[], ran=True)
    ver = list(parent.versions)[version]
    returned = ver.create_track()
    out['returned'] = {'type': type(returned).__name__}
    out['after'] = _tb_state(parent, [version], None, None)
    out['tracksAfter'] = len(list(list(parent.versions)[version].tracks))
    fp_after = _tl_fingerprint(parent)['fingerprint']
    out['changed'] = fp_after != fp_before
    if not out['changed'] or out['tracksAfter'] == out['tracksBefore']:
        return _te_fail(
            out,
            'SILENT_NOOP',
            'create_track() returned ' + type(returned).__name__ + ' and version '
            + str(version) + ' has ' + str(out['tracksAfter']) + ' track(s), as before',
        )
    index = out['tracksAfter'] - 1
    out['track'] = {'index': index, 'summary': [t for t in out['after']['tracks']
                                                  if t['track'] == index][0]}
    if out['tracksAfter'] != out['tracksBefore'] + 1:
        out['warnings'].append(
            'version ' + str(version) + ' had ' + str(out['tracksBefore']) + ' track(s) and now '
            'has ' + str(out['tracksAfter'])
        )
    return out
"""
