"""Prelude source for the ops that write an edited setup back (`ops/_saved_write.py`): the
second of their two calls to Flame.

The first call saves the node's setup into a work directory (`node_prelude._node_save_for_read`);
the server writes an edited copy of the files to `edited/`. This one saves the setup again to
`now/`, compares it with the first save, and only then loads the edited copy and saves the result to
`after/` for the server to read. The comparison and the load are in one call, so an artist's change
made while the server was editing is refused (`CONFLICT`) and not overwritten.

The `.mx` of a Matchbox is left out of the comparison: two saves of one node never had the same
bytes. Another shader shows in `PackageMD5` of the node's own file. Flame also names a Matchbox node
after its shader when it loads a setup, so the name is put back before the save that is read.
"""

from __future__ import annotations

from typing import Final

SHADER_SUFFIX: Final[str] = ".mx"

SETUP_SWAP_HELPER = """
def _sw_files(directory, noise):
    # {file name: bytes without the parts that differ between two saves of the same node}
    import os
    import re
    out = {}
    for entry in os.scandir(directory):
        if entry.is_file() and not entry.name.endswith('.mx'):
            with open(entry.path, 'rb') as fh:
                out[entry.name] = re.sub(noise.encode('ascii'), b'', fh.read())
    return out


def _sw_name_again(node, name, out):
    # the load can rename the node; a name that does not come back is told and is not a failure
    if _try(lambda: _v(node.name)) == name:
        return
    try:
        node.name.set_value(name)
    except Exception:
        pass
    now = _try(lambda: _v(node.name))
    if now == name:
        out['changedKeys'] = [key for key in out['changedKeys'] or [] if key != 'name']
    else:
        out['renamed'] = {'from': name, 'to': now}
        out['degradedNotes'] = list(out.get('degradedNotes') or []) + [
            'Flame renamed the node from ' + repr(name) + ' to ' + repr(now)
            + ' when it loaded the setup, and the name could not be put back: use the new one'
        ]


def _sw_after_load(batch, node, directory, base, loader, out):
    import os
    nodes_before = list(batch.nodes)
    index, name = _node_index(nodes_before, node), _v(node.name)
    loaded = _node_load_setup(batch, node, os.path.join(directory, 'edited', base + '.' + loader))
    for key in ('loadReturned', 'changedKeys', 'connectionsLost', 'connectionsGained'):
        out[key] = loaded[key]
    if 'degradedNotes' in loaded:
        out['degradedNotes'] = loaded['degradedNotes']
    if loaded['error'] is not None:
        return _te_fail(out, loaded['errorCode'] or 'FLAME_API_ERROR', loaded['error'])
    fresh = _se_node_again(batch, node, index, len(nodes_before))
    if fresh is None:
        return _te_fail(
            out, 'FLAME_API_ERROR',
            'the setup was loaded, but the node cannot be found again to read it back',
        )
    _sw_name_again(fresh, name, out)
    after = os.path.join(directory, 'after')
    returned = fresh.save_node_setup(os.path.join(after, base))
    _make_private_tree(after)
    if returned is not True:
        return _te_fail(
            out, 'FLAME_API_ERROR',
            'the setup was loaded, but it could not be saved again to read it back: '
            'save_node_setup returned ' + repr(_ja(returned)),
        )
    out['node'] = _node_row(fresh, _name_counts(_node_names(batch)))
    out['stable'] = _stable_node(fresh, batch)
    return out


def _sw_load_edited(batch, node, directory, base, loader, noise):
    out = {'ran': False, 'error': None, 'errorCode': None}
    try:
        _sw_compare_again(node, directory, base, noise, out)
    except Exception as exc:
        return _te_fail(
            out, 'FLAME_API_ERROR',
            'nothing was written: the setup could not be compared with a new save ('
            + (str(exc) or type(exc).__name__) + ')',
        )
    if out['error'] is not None:
        return out
    out['ran'] = True
    try:
        return _sw_after_load(batch, node, directory, base, loader, out)
    except BaseException as exc:
        return _se_stopped(out, exc)


def _sw_compare_again(node, directory, base, noise, out):
    # the error is put into out when the node is not as it was at the first save
    import os
    now = os.path.join(directory, 'now')
    returned = node.save_node_setup(os.path.join(now, base))
    _make_private_tree(now)
    if returned is not True:
        return _te_fail(
            out, 'FLAME_API_ERROR',
            'nothing was written: save_node_setup returned ' + repr(_ja(returned)),
        )
    first = _sw_files(directory, noise)
    second = _sw_files(now, noise)
    changed = sorted(n for n in set(first) | set(second) if first.get(n) != second.get(n))
    if changed:
        out['changedFiles'] = changed
        return _te_fail(
            out, 'CONFLICT',
            'nothing was written: the node changed in Flame while its setup was being edited',
        )
    return out
"""
