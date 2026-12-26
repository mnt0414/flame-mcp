"""Prelude source for the ops that take apart or fill the inside of an Action
(`ops/action_edit.py`): it runs inside Flame after `node_prelude`'s helpers.

What it encodes (measured on Flame 2025.2.4):
  - `disconnect_nodes(parent, child, link_type)` cuts one link of that type; it answers False when
    there is none.
  - a PyCoNode has no delete of its own; `flame.delete(node, confirm=False)` removes it. Its
    children stay, without a parent. For the cameras Default and Perspective it answers True and
    removes nothing.
  - `add_media()` makes an `Action Media` node in the Batch group, wired into the Action, and a
    Surface with a parent Axis inside. In a group that is not the current one it answers None and
    makes nothing. Media nodes are numbered in each Action, so two Actions of a group both have a
    `media1`, often at the same position.
  - `import_fbx(path)` answers the list of the inner nodes it made, and raises for a file it cannot
    read or a group that is not the current one.
"""

from __future__ import annotations

ACTION_EDIT_HELPER = """
def _ae_links(node):
    out = []
    for child in list(node.nodes):
        cname = _v(child.name)
        for kind in _ACTION_LINK_TYPES:
            for parent in list(child.parents(kind)):
                out.append({'parent': _v(parent.name), 'child': cname, 'linkType': kind})
    return out


def _ae_media_names(node):
    return [_v(m.name) for m in list(node.media_nodes)]


def _ae_describe(batch, node):
    out = _action_list(batch, node)
    for key, read in (('mediaNodes', _ae_media_names), ('links', _ae_links)):
        try:
            out[key] = read(node)
        except BaseException as exc:
            out[key] = None
            out['unreadable'].append(key + ': ' + (str(exc) or type(exc).__name__))
    return out


def _ae_disconnect(parent_batch, action, parent, child_batch, child_action, child, link_type):
    if _v(parent_batch.uid) != _v(child_batch.uid) or _v(action.name) != _v(child_action.name):
        raise _OpError(
            'PRECONDITION_UNMET',
            'parent and child are not inner nodes of the same Action node',
        )
    _action_family(action)
    pname = _v(parent.name)
    cname = _v(child.name)

    before = _ae_links(action)
    wanted = {'parent': pname, 'child': cname, 'linkType': link_type.lower()}
    if wanted not in before:
        raise _OpError(
            'PRECONDITION_UNMET',
            repr(pname) + ' has no ' + repr(link_type) + ' link to ' + repr(cname)
            + ': nothing was cut',
        )
    returned = action.disconnect_nodes(parent, child, link_type)
    after = _ae_links(action)
    also = [x for x in before if x not in after and x != wanted]
    error = None
    error_code = None
    if wanted in after:
        error = (
            'disconnect_nodes returned ' + repr(_ja(returned)) + ' but ' + repr(pname)
            + ' is still a parent of ' + repr(cname) + ' (' + repr(link_type) + ')'
        )
        error_code = 'FLAME_API_ERROR' if also else 'SILENT_NOOP'
    elif also:
        error = 'partial: the link is cut and other links are gone too: ' + repr(also)
        error_code = 'FLAME_API_ERROR'
    out = {
        'action': _v(action.name),
        'parent': pname,
        'child': cname,
        'linkType': link_type,
        'disconnected': wanted not in after,
        'linksOfChild': [x for x in after if x['child'] == cname],
        'alsoCut': also,
        'returned': _ja(returned),
        'error': error,
        'errorCode': error_code,
    }
    if error is None and returned is not True:
        out['degradedNotes'] = [
            'disconnect_nodes returned ' + repr(_ja(returned)) + ', though the link is gone'
        ]
    return out


def _ae_delete(action, inner):
    _action_family(action)
    name = _v(inner.name)
    links = _ae_links(action)
    before = _inner_rows(action)
    names = [r['name'] for r in before]
    moved = [x for x in links if x['linkType'] == 'default']
    held = [x['child'] for x in moved if x['parent'] != name]
    returned = flame.delete(inner, confirm=False)
    left = [r['name'] for r in _inner_rows(action)]
    gone = left.count(name) < names.count(name)
    also = _new_names(left, names)
    if gone and name in also:
        also.remove(name)
    error = None
    error_code = None
    if not gone:
        error = (
            'delete returned ' + repr(_ja(returned)) + ' but the inner node ' + repr(name)
            + ' is still there'
        )
        error_code = 'FLAME_API_ERROR' if also else 'SILENT_NOOP'
    elif also:
        error = 'partial: the inner node(s) ' + repr(also) + ' are gone too'
        error_code = 'FLAME_API_ERROR'
    return {
        'action': _v(action.name),
        'deleted': name if gone else None,
        'links': [x for x in links if name in (x['parent'], x['child'])],
        'orphaned': [
            x['child'] for x in moved
            if x['parent'] == name and x['child'] in left and x['child'] not in held
        ],
        'alsoRemoved': also,
        'nodesAfter': left,
        'returned': _ja(returned),
        'error': error,
        'errorCode': error_code,
    }


def _ae_added(node, before):
    rows = _inner_rows(node)
    added = _new_names([r['name'] for r in before], [r['name'] for r in rows])
    return [r for r in rows if r['name'] in added]


def _ae_add_media(batch, node, name):
    _action_family(node)
    taken = _node_names(batch)
    if name is not None and name in taken:
        raise _OpError(
            'INVALID_ARGS', 'a node named ' + repr(name) + ' already is in this Batch group'
        )
    before = _inner_rows(node)
    media_before = _ae_media_names(node)
    made = node.add_media()
    error = None
    error_code = None
    notes = []
    media_after = _ae_media_names(node)
    added = _ae_added(node, before)
    if len(media_after) == len(media_before) and not added:
        error = 'add_media returned ' + repr(_ja(made)) + ' and the Action has no new layer'
        error_code = 'SILENT_NOOP'
    elif made is None or len(media_after) == len(media_before) or not added:
        error = (
            'partial: add_media returned ' + repr(_ja(made)) + ', new media nodes: '
            + repr(_new_names(media_before, media_after)) + ', new inner nodes: '
            + repr([r['name'] for r in added])
        )
        error_code = 'FLAME_API_ERROR'
    elif name is not None:
        raised = ''
        try:
            made.name.set_value(name)
        except Exception as exc:
            raised = ' (' + (str(exc) or type(exc).__name__) + ')'
        if _v(made.name) != name:
            error = (
                'partial: the layer was made, but its media node is named '
                + repr(_v(made.name)) + ', not ' + repr(name) + raised
            )
            error_code = 'FLAME_API_ERROR'
    media = None if made is None else _v(made.name)
    if media is not None and _node_names(batch).count(media) > 1:
        notes.append(
            'another node of the group is named ' + repr(media) + ' too, so a node selector does '
            'not tell them apart: journal.revert, then add the layer with a name of its own'
        )
    out = {
        'action': _v(node.name),
        'media': media,
        'inputSockets': None if made is None else sorted(_sock_state(made)['input']),
        'added': added,
        'mediaBefore': media_before,
        'mediaAfter': _ae_media_names(node),
        'error': error,
        'errorCode': error_code,
    }
    if notes:
        out['degradedNotes'] = notes
    return out


def _ae_import_fbx(node, path, options):
    _action_family(node)
    before = _inner_rows(node)
    media_before = _ae_media_names(node)
    raised = None
    returned = None
    try:
        returned = node.import_fbx(path, **options)
    except Exception as exc:
        raised = str(exc) or type(exc).__name__
    added = _ae_added(node, before)
    error = None
    error_code = None
    if raised is not None:
        error = ('partial: ' if added else '') + 'import_fbx: ' + raised
        error_code = 'FLAME_API_ERROR'
    elif not added:
        error = 'import_fbx returned ' + repr(_ja(returned))[:200] + ' and added no inner node'
        error_code = 'SILENT_NOOP'
    names = [r['name'] for r in added]
    return {
        'action': _v(node.name),
        'path': path,
        'added': added,
        'links': [x for x in _ae_links(node) if x['child'] in names],
        'mediaAdded': _new_names(media_before, _ae_media_names(node)),
        'error': error,
        'errorCode': error_code,
    }
"""
