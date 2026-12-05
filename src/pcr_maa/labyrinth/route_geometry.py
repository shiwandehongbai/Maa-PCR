"""Protocol route geometry shared by the autoplay and fixed-slot read paths.

The protocol map fixes every node's area, column, row and forward links, so the
same three questions are answered here once: which node follows the current one,
whether that step is a declared forward edge, and which nodes share an
(area, column). Helpers return data or None and never raise for a route mismatch,
so each caller keeps its own error mapping (``BatchStopped``, ``ValueError`` or
None) and its own stop reason.
"""
from .routes import Node, Route


def next_node(route, current):
    """The node after ``current`` on the selected route, or None at the end.

    Uses the route slice, not the protocol map: nodes before the current one are
    already visited and a shorter visual path never rewrites the saved route.
    """
    if type(route) is not Route or type(current) is not Node:
        return None
    try:
        index = route.nodes.index(current)
    except ValueError:
        return None
    return route.nodes[index + 1] if index + 1 < len(route.nodes) else None


def edge_declared(current, target):
    """True when ``current`` declares ``target`` as a forward link."""
    return type(current) is Node and type(target) is Node and target.block_id in current.next_ids


def can_move(current, target):
    """Same-area, non-start forward step declared by the current node.

    A declared link is not enough to click: an area change needs its own
    transition readback, and the start block is never a clickable map node.
    """
    return (type(current) is Node and type(target) is Node
            and target.area == current.area and target.block_type != 1
            and target.block_id in current.next_ids)


def column_nodes(route, area, column):
    """Nodes of one (area, column) in ``route.full_map``, top to bottom.

    Protocol rows are numbered from the column bottom, so ``-row`` is the visual
    order ``route_viewport`` binds against. The start block (type 1) is not a map
    node and is left out.
    """
    if type(route) is not Route or type(area) is not int or type(column) is not int:
        return ()
    return tuple(sorted((node for node in route.full_map
            if node.area == area and node.column == column and node.block_type != 1),
        key=lambda node: -node.row))
