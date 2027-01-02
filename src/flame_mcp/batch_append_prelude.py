"""Flame-side code of `batch.append_setup` (`ops/batch_append.py`)."""

from __future__ import annotations

BATCH_APPEND_HELPER = """
def _ba_reels(batch):
    return [{'name': _try(lambda r=r: _v(r.name)), 'clips': _clip_names(r)}
            for r in list(batch.reels)]


def _ba_keys(nodes):
    # what tells one node from another of the same name
    return [
        (_try(lambda: _v(n.name)), _try(lambda: _ja(n.type)), _node_pos(n))
        for n in nodes
    ]


def _ba_row(node, was):
    return {
        'name': _try(lambda: _v(node.name)),
        'was': was,
        'type': _try(lambda: _ja(node.type)),
        'pos': _node_pos(node),
    }


def _ba_rename(added, was, prefix):
    raised = {}
    for index, node in enumerate(added):
        try:
            node.name = prefix + was[index]
        except BaseException as exc:
            raised[index] = type(exc).__name__ + ': ' + str(exc)
    return raised


def _ba_call(batch, path):
    try:
        return batch.append_setup(path, confirm=False), None
    except BaseException as exc:
        return None, type(exc).__name__ + ': ' + str(exc)


def _ba_refuse_rename(returned, raised, front_kept, added, count):
    # (message, code) when what the call left is not to be renamed, else None
    answer = 'append_setup raised ' + raised if raised else (
        'append_setup returned ' + repr(_ja(returned))
    )
    if not front_kept:
        return (
            'partial: ' + answer + ' and the first ' + str(count) + ' nodes of the group are no '
            'longer the ones that were there, so the added nodes cannot be told apart; '
            'nothing was renamed'
        ), 'FLAME_API_ERROR'
    if not added:
        if raised:
            return answer + ' and no node was added', 'FLAME_API_ERROR'
        return answer + ' but no node was added', 'SILENT_NOOP'
    if returned is not True:
        return (
            'partial: ' + answer + ' and nodes were added; nothing was renamed'
        ), 'FLAME_API_ERROR'
    return None


def _ba_read_back(final, count, wanted, was, failed):
    renamed = []
    not_renamed = []
    for index, name in enumerate(wanted):
        now = final[count + index] if count + index < len(final) else None
        if now == name:
            renamed.append(name)
        else:
            not_renamed.append(
                {'was': was[index], 'wanted': name, 'now': now, 'error': failed.get(index)}
            )
    return renamed, not_renamed


def _ba_rename_error(front_same, count_before, appended_count, final_count, renamed, not_renamed):
    count_same = final_count == appended_count
    if front_same and count_same and not not_renamed:
        return None
    return (
        'partial: ' + str(appended_count - count_before) + ' node(s) were added and '
        + str(len(renamed)) + ' of them read back under the new name'
        + ('' if front_same else '; the nodes that were there before changed')
        + ('' if count_same else '; the node count changed while renaming')
    )


def _ba_guard(batch, names, prefix):
    # the server's check again, in the call that appends
    current = _try(_current_batch_uid)
    if current is None or current != _try(lambda: _v(batch.uid)):
        raise _OpError(
            'PRECONDITION_UNMET',
            'the Batch group is not the current one: append_setup was NOT called',
        )
    taken = [n for n in names if n.startswith(prefix)]
    if taken:
        raise _OpError(
            'PRECONDITION_UNMET',
            'the group has node(s) whose name starts with ' + repr(prefix) + ' ('
            + ', '.join(taken[:5]) + '): append_setup was NOT called',
        )


def _ba_after_append(batch, path, prefix, before, reels_before, returned, raised):
    count = len(before)
    nodes = list(batch.nodes)
    names = [_v(n.name) for n in nodes]
    front_kept = _ba_keys(nodes[:count]) == before
    added = nodes[count:] if front_kept else []
    was = names[count:] if front_kept else []
    refused = _ba_refuse_rename(returned, raised, front_kept, added, count)
    failed = {} if refused else _ba_rename(added, was, prefix)
    final_nodes = list(batch.nodes)
    final = [_v(n.name) for n in final_nodes]
    renamed, not_renamed = _ba_read_back(final, count, [prefix + n for n in was], was, failed)
    if refused:
        error, error_code = refused
    else:
        error = _ba_rename_error(
            _ba_keys(final_nodes[:count]) == before, count, len(nodes), len(final),
            renamed, not_renamed,
        )
        error_code = 'FLAME_API_ERROR'
    counts = _name_counts(final)
    out = {
        'path': path,
        'prefix': prefix,
        'returned': _ja(returned),
        'added': [_ba_row(n, w) for n, w in zip(final_nodes[count:], was)],
        'addedCount': max(len(final) - count, 0),
        'sameName': sorted({n for n in final[count:] if counts[n] > 1}) if front_kept else [],
        'reelsBefore': reels_before,
        'reelsAfter': _ba_reels(batch),
        'error': error,
        'errorCode': None if error is None else error_code,
    }
    if error is not None:
        out['renamed'] = renamed
        out['notRenamed'] = not_renamed
    elif out['sameName']:
        out['degradedNotes'] = [
            'more than one node has the name ' + ', '.join(out['sameName'])
            + ': point at such a node with a node selector that has pos (result.added[].pos)'
        ]
    return out


def _batch_append_setup(batch, path, prefix):
    import os
    if not os.path.isfile(path):
        raise _OpError(
            'PRECONDITION_UNMET',
            'no setup file at ' + repr(path) + ': append_setup was NOT called',
        )
    names = _node_names(batch)
    _ba_guard(batch, names, prefix)
    before = _ba_keys(list(batch.nodes))
    reels_before = _ba_reels(batch)
    returned, raised = _ba_call(batch, path)
    try:
        return _ba_after_append(batch, path, prefix, before, reels_before, returned, raised)
    except BaseException as exc:
        count_now = _try(lambda: len(list(batch.nodes)))
        return {
            'path': path,
            'prefix': prefix,
            'returned': _ja(returned),
            'addedCount': None if count_now is None else max(count_now - len(before), 0),
            'error': (
                'partial: append_setup was called and then ' + type(exc).__name__ + ': '
                + str(exc) + (' (the call had raised ' + raised + ')' if raised else '')
                + '; added nodes may be in the group, renamed or not, and journal.revert '
                'takes them away'
            ),
            'errorCode': 'FLAME_API_ERROR',
        }
"""
