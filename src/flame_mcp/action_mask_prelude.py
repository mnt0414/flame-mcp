"""Prelude source for `action.create_mask` (`ops/action_create_mask.py`): its first call to Flame.

It makes the GMask, cuts the links that Flame gave the new Axis to nodes that were there, names the
mask and saves the setup for the server to edit, all in one call. Once the GMask is made, a failure
is told in the result (`partial:`) with the names of what was made: nothing is taken back here,
`journal.revert` does that."""

from __future__ import annotations

ACTION_MASK_HELPER = """
def _cm_names(rows, kind):
    return [r['name'] for r in rows if str(r['type']).lower() == kind]


def _cm_inner(action, name):
    found = [c for c in list(action.nodes) if _v(c.name) == name]
    if len(found) != 1:
        raise RuntimeError(str(len(found)) + ' inner nodes are named ' + repr(name))
    return found[0]


def _cm_link_type(kind):
    # the spelling disconnect_nodes has taken on a real Flame; _ae_links answers in lower case
    return {'default': 'Default', 'gmask': 'GMask'}.get(kind, kind)


def _cm_cut_parents(action, mask, axis, out):
    for link in _ae_links(action):
        if link['child'] != axis or link['parent'] == mask:
            continue
        action.disconnect_nodes(
            _cm_inner(action, link['parent']), _cm_inner(action, axis),
            _cm_link_type(link['linkType']),
        )
        out['unlinked'].append(link)
    return [x for x in _ae_links(action) if x['child'] == axis]


def _cm_finish(batch, action, made, name, directory, base, out):
    masks = _cm_names(made['added'], 'gmask')
    axes = _cm_names(made['added'], 'axis')
    mask = masks[0] if len(masks) == 1 else None
    axis = axes[0] if len(axes) == 1 else None
    out['created'] = {'mask': mask, 'axis': axis}
    if made['error'] is not None:
        return _te_fail(out, 'FLAME_API_ERROR', made['error'])
    if mask is None or axis is None:
        return _te_fail(
            out, 'FLAME_API_ERROR',
            'partial: a new GMask comes with one Axis, but Flame added '
            + repr([r['name'] for r in made['added']]),
        )
    left = _cm_cut_parents(action, mask, axis, out)
    if left:
        return _te_fail(
            out, 'FLAME_API_ERROR',
            'partial: the new Axis ' + repr(axis) + ' still has a parent: ' + repr(left),
        )
    if name is not None and name != mask:
        node = _cm_inner(action, mask)
        raised = ''
        try:
            node.name.set_value(name)
        except Exception as exc:
            raised = ' (' + (str(exc) or type(exc).__name__) + ')'
        out['created']['mask'] = _v(node.name)
        if _v(node.name) != name:
            return _te_fail(
                out, 'FLAME_API_ERROR',
                'partial: the GMask was made, but it is named ' + repr(_v(node.name))
                + ', not ' + repr(name) + raised,
            )
    saved = _node_save_for_read(batch, action, directory, base)
    out['node'] = saved['node']
    out['stable'] = saved['stable']
    if saved['error'] is not None:
        return _te_fail(
            out, 'FLAME_API_ERROR',
            'partial: the GMask was made, but the setup could not be saved: ' + saved['error'],
        )
    return out


def _cm_create(batch, action, name, directory, base):
    _action_family(action)
    if name is not None and name in [r['name'] for r in _inner_rows(action)]:
        return {
            'ran': False,
            'error': 'nothing was made: an inner node already is named ' + repr(name),
            'errorCode': 'PRECONDITION_UNMET',
        }
    out = {
        'created': {'mask': None, 'axis': None},
        'unlinked': [],
        'error': None,
        'errorCode': None,
    }
    made = None
    try:
        made = _action_create_node(action, 'GMask')
        if made['errorCode'] == 'SILENT_NOOP':
            return _te_fail(out, 'SILENT_NOOP', made['error'])
        return _cm_finish(batch, action, made, name, directory, base, out)
    except BaseException as exc:
        if made is None and isinstance(exc, _OpError):
            raise
        return _te_fail(
            out, 'FLAME_API_ERROR',
            'partial: the call stopped while the GMask was being made: '
            + type(exc).__name__ + ': ' + str(exc),
        )
"""
