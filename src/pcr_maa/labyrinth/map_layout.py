"""CN labyrinth map geometry shared by the screen and protocol access modes.

``ROW_Y`` is the visible-column node layout from the CN master table
``labyrinth_block_position`` (block_num -> row platform y, relative to the UI
platform line at y=410). It lists, per visible node count, the platform-line y of
each row from top to bottom. The camera pans horizontally only, so the table is
screen-space geometry for every area.

A regular node body box starts ``PLATFORM_OFFSET`` px above its platform line. A
boss platform box starts ``BOSS_PLATFORM_OFFSETS['active']`` px above it when the
boss is active and ``BOSS_PLATFORM_OFFSETS['inactive']`` px when inactive; use
``boss_platform_offset`` to pick the measured value. ``BOSS_PLATFORM_SIZE`` and
``BOSS_PLATFORM_SIZE_INACTIVE`` are the measured box sizes of an active and an
inactive boss body.

Horizontal anchors: ``COLUMN_PITCH`` separates adjacent protocol columns and
``NEXT_COLUMN_LEFT`` is the next column's box left. ``BOSS_PLATFORM_BOX`` is the
active boss platform box on the map page and ``BOSS_NAMEPLATE_OFFSET`` is the
首领 nameplate glyph offset from it. ``BOSS_ANCHOR_SPECS`` is the single table of
boss nameplate anchors: template name, minimum colour score, purple fallback and
the expansion from the nameplate match back to the measured platform box.

Protocol columns carry at most three nodes, so the four-row entry only serves
the screen-mode survey's generic table.
"""
LAYOUT_VERSION = '202611131613'
ROW_Y = ((395,), (295, 495), (220, 395, 570), (185, 335, 485, 635))
REGION_COLUMNS = (6, 7, 7, 8, 8)
PLATFORM_OFFSET = 134
# A boss body box sits closer to its platform line than a regular node box. The
# offset differs between the active and the inactive (locked) body artwork.
BOSS_PLATFORM_OFFSETS = {'active': 29, 'inactive': 25}
BOSS_PLATFORM_OFFSET = BOSS_PLATFORM_OFFSETS['active']
# Measured boss body-box sizes, active and inactive.
BOSS_PLATFORM_SIZE = (203, 141)
BOSS_PLATFORM_SIZE_INACTIVE = (204, 119)
# Horizontal anchors on the protocol map page. The camera pins the current
# column at box left ~215 (centre ~290); the next column sits one 350 px pitch
# right at box left ~565 (centre ~640). Measured across areas 1-5, area starts,
# camera pans, area switches and the area-end right edge.
COLUMN_PITCH = 350
NEXT_COLUMN_LEFT = 565
BOSS_PLATFORM_BOX = (539, 366, 203, 141)
# 首领 nameplate glyph top-left = boss platform box + this offset (the anchors
# store their expansion back to the platform box, see NodePixels.final_boss).
BOSS_NAMEPLATE_OFFSET = (72, 31)
# Single table of 首领 nameplate anchors: template name, minimum colour score,
# purple fallback and the expansion from the nameplate match back to the
# measured platform box. The protocol final-boss locator will read this table.
BOSS_ANCHOR_SPECS = (
    dict(state='active', template='boss_nameplate.png', minimum_colour=.75,
         purple_fallback=False, expansion=(-72, -31, 203, 141)),
    dict(state='inactive', template='boss_nameplate_inactive.png', minimum_colour=.75,
         purple_fallback=False, expansion=(-73, -28, 204, 119)),
)


def boss_platform_offset(active):
    """Platform-line offset of a boss body box, active or inactive."""
    return BOSS_PLATFORM_OFFSETS['active' if active else 'inactive']


def row_platforms(count):
    """Platform-line y for every visual row of a ``count``-node column."""
    if type(count) is not int or not 1 <= count <= len(ROW_Y):
        return None
    return ROW_Y[count-1]


def visual_index(count, row):
    """Top-to-bottom visual index for a protocol row.

    Protocol ``row`` is the column-local number counted from the bottom
    (``route_viewport`` sorts columns by ``-row``), so row == count is the top.
    """
    if type(count) is not int or type(row) is not int or not 1 <= row <= count:
        return None
    return count-row


def slot_box_top(count, row):
    """Expected node-body box top of a protocol row, or None if unwired."""
    platforms = row_platforms(count)
    index = visual_index(count, row)
    if platforms is None or index is None:
        return None
    return platforms[index]-PLATFORM_OFFSET
