"""The Overview's Tubes view: a population as an area, its samples as overlapping circles.

The reader looks down a tube of common descent. A circle's area is its sample's mutations and
two circles' overlap is the mutations both carry, as in a Venn diagram; past three circles no
arrangement can honor every overlap, so this finds a near one. Only pairs within one population
are compared, so the work grows with the largest population and not with the experiment.

`arrange` places circles in units where a mutation is one unit of area, and `tube` puts them in
the pixels of a square, filling it or at a scale shared with the other populations. Nothing here is random or reads the database: the same mutations always
draw the same picture.
"""

import math

#: The side of a population's square in pixels, by how many share the page.
LARGEST_SIDE, SMALLEST_SIDE = 240, 75

#: The least radius in pixels, and how far apart two circles of one place and size are drawn.
LEAST_RADIUS, NUDGE = 3.5, 3.5

#: Room around the circles, and the strip along the bottom for samples with no mutations.
MARGIN, EMPTY_STRIP = 5, 11

#: Position updates spent on one starting arrangement of a population, whatever its size.
WORK = 15000

GOLDEN_ANGLE = math.pi * (3 - math.sqrt(5))

#: The fill of the earliest and the latest time point, as one grey level.
LIGHTEST, DARKEST = 255, 25


def side_for(populations):
    """The square's side: about 150 px for a dozen populations, and less as they multiply."""
    return round(min(LARGEST_SIDE, max(SMALLEST_SIDE, 150 * math.sqrt(12 / max(1, populations)))))


def shade(rank, ranks):
    """The grey of the `rank`-th of `ranks` time points, light to dark; white for a lone one."""
    return LIGHTEST if ranks < 2 else round(LIGHTEST - (LIGHTEST - DARKEST) * rank / (ranks - 1))


def overlap_area(a, b, distance):
    """The area shared by circles of radius `a` and `b` whose centers are `distance` apart."""
    if distance >= a + b:
        return 0.0
    if distance <= abs(a - b):
        return math.pi * min(a, b) ** 2
    along = (distance ** 2 + a * a - b * b) / (2 * distance)
    corner = ((a + b - distance) * (distance + a - b) * (distance - a + b) * (distance + a + b))
    return (a * a * math.acos(max(-1.0, min(1.0, along / a)))
            + b * b * math.acos(max(-1.0, min(1.0, (distance - along) / b)))
            - math.sqrt(max(0.0, corner)) / 2)


def distance_for(a, b, shared):
    """How far apart the centers go for the circles to share `shared` of area."""
    near, far = abs(a - b), a + b
    if shared <= 0:
        return far
    if shared >= math.pi * min(a, b) ** 2 * (1 - 1e-9):
        return near
    for _ in range(18):
        middle = (near + far) / 2
        if overlap_area(a, b, middle) > shared:
            near = middle
        else:
            far = middle
    return (near + far) / 2


def _starts(radii):
    """Where to begin: a spiral, and a line and a half-turn in the order given, which is time's."""
    count, step = len(radii), sum(radii) / len(radii)
    yield [(step * .6 * math.sqrt(i) * math.cos(i * GOLDEN_ANGLE),
            step * .6 * math.sqrt(i) * math.sin(i * GOLDEN_ANGLE)) for i in range(count)]
    # Off the straight by a little, or nothing could ever leave the line.
    yield [(step * i * 2 / count, step * .1 * (-1) ** i) for i in range(count)]
    yield [(step * math.cos(math.pi * i / count), step * math.sin(math.pi * i / count))
           for i in range(count)]


def _settle(points, radii, target, apart, inside):
    """Move each circle to where its pairs' distances want it, on average, until they agree."""
    count = len(points)
    for _ in range(max(12, min(120, WORK // (count * count)))):
        moved = 0.0
        for i in range(count):
            xi, yi = points[i]
            x = y = total = 0.0
            for j in range(count):
                if i == j:
                    continue
                xj, yj = points[j]
                dx, dy = xi - xj, yi - yj
                distance = math.hypot(dx, dy)
                if distance < 1e-9:
                    dx, dy, distance = math.cos(i - j), math.sin(i - j), 1.0
                    want = target[i][j]
                else:
                    want = target[i][j]
                    if inside[i][j] and distance < want:
                        want = distance
                # A small circle's distances are what decide its overlap, so they count for more.
                weight = 1 / min(radii[i], radii[j])
                if apart[i][j] and distance > want:
                    weight *= .1        # apart already: only drawn gently closer
                x += weight * (xj + dx / distance * want)
                y += weight * (yj + dy / distance * want)
                total += weight
            new = (x / total, y / total)
            moved = max(moved, math.hypot(new[0] - xi, new[1] - yi))
            points[i] = new
        if moved < radii[0] * 1e-3:
            break
    return points


def misfit(points, radii, shared):
    """How far the drawn overlaps are from the shared mutations: for each pair, the difference
    as a share of the smaller circle."""
    return [abs(overlap_area(radii[i], radii[j], math.dist(points[i], points[j])) - shared[i][j])
            / (math.pi * min(radii[i], radii[j]) ** 2)
            for i in range(len(points)) for j in range(i)]


def arrange(mutations):
    """`[(x, y, radius)]` for sets of mutation ids, none of them empty, in time order."""
    if not mutations:
        return []
    radii = [math.sqrt(len(ids) / math.pi) for ids in mutations]
    if len(mutations) == 1:
        return [(0.0, 0.0, radii[0])]
    span = range(len(mutations))
    shared = [[0] * len(mutations) for _ in span]
    target = [[0.0] * len(mutations) for _ in span]
    for i in span:
        for j in range(i):
            shared[i][j] = shared[j][i] = len(mutations[i] & mutations[j])
            target[i][j] = target[j][i] = distance_for(radii[i], radii[j], shared[i][j])
    apart = [[value == 0 for value in row] for row in shared]
    inside = [[shared[i][j] >= min(len(mutations[i]), len(mutations[j])) for j in span] for i in span]
    best = min((_settle(start, radii, target, apart, inside) for start in _starts(radii)),
               key=lambda points: sum(misfit(points, radii, shared)))
    return [(x, y, radius) for (x, y), radius in zip(best, radii)]


def _bounds(circles):
    return (min(x - r for x, _, r in circles), max(x + r for x, _, r in circles),
            min(y - r for _, y, r in circles), max(y + r for _, y, r in circles))


def _scale(circles, width, height):
    left, right, top, bottom = _bounds(circles)
    return min(width / (right - left), height / (bottom - top))


def _fit(circles, width, height, scale=None):
    """The circles centered in `width` by `height`, filling it or at `scale` if that fits."""
    left, right, top, bottom = _bounds(circles)
    scale = min(scale or math.inf, _scale(circles, width, height))
    return [((x - (left + right) / 2) * scale + width / 2,
             (y - (top + bottom) / 2) * scale + height / 2, r * scale) for x, y, r in circles]


def _turned(circles):
    """The circles turned to the angle at which they fill a square best."""
    def turn(angle):
        cos, sin = math.cos(angle), math.sin(angle)
        return [(x * cos - y * sin, x * sin + y * cos, r) for x, y, r in circles]

    def extent(turned):
        return max(max(c[axis] + c[2] for c in turned) - min(c[axis] - c[2] for c in turned)
                   for axis in (0, 1))
    return min((turn(math.pi / 2 * i / 9) for i in range(9)), key=extent)


def _nudged(circles):
    """The same circles with none so exactly over another that only one can be seen."""
    placed = []
    for x, y, r in circles:
        for attempt in range(200):
            reach = NUDGE * math.sqrt(attempt)
            spot = (x + reach * math.cos(attempt * GOLDEN_ANGLE), y + reach * math.sin(attempt * GOLDEN_ANGLE))
            if all(abs(r - other) >= NUDGE / 2 or math.dist(spot, (ox, oy)) >= NUDGE * .9
                   for ox, oy, other in placed):
                break
        placed.append((*spot, r))
    return placed


def lay_out(mutations):
    """One population's circles before any scale: `arrange`, turned to fill a square best."""
    circles = arrange([ids for ids in mutations if ids])
    return _turned(circles) if circles else []


def _room(mutations, side):
    """How many samples have no mutations, and the width and height left for those that do."""
    empty = sum(not ids for ids in mutations)
    width = side - 2 * MARGIN
    return empty, width, width - (EMPTY_STRIP if empty else 0)


def largest_scale(mutations, laid_out, side):
    """The scale at which these circles fill the square. The least of an experiment's is the one
    at which a mutation can take the same area in every square."""
    _, width, height = _room(mutations, side)
    return _scale(laid_out, width, height) if laid_out else math.inf


def tube(mutations, laid_out, side, scale=None):
    """`[(x, y, radius)]` in pixels for one population's samples, in the order given, within a
    square of `side`: at `scale`, or filling the square without one. A sample with no mutations
    is a dot along the bottom."""
    empty, width, height = _room(mutations, side)
    circles = []
    if laid_out:
        circles = _fit(laid_out, width, height, scale)
        circles = _nudged([(x, y, max(LEAST_RADIUS, r)) for x, y, r in circles])
        circles = _fit(circles, width, height, None if scale is None else 1)
    step = min(EMPTY_STRIP, width / max(1, empty))
    drawn, dots = iter(circles), iter(range(empty))
    placed = []
    for ids in mutations:
        if ids:
            x, y, radius = next(drawn)
            placed.append((x + MARGIN, y + MARGIN, radius))
        else:
            placed.append((MARGIN + step * (next(dots) + .5), side - MARGIN - LEAST_RADIUS, LEAST_RADIUS))
    return [tuple(round(value, 1) for value in circle) for circle in placed]
