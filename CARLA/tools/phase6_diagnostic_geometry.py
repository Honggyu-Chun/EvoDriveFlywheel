"""Planar geometry for explicitly frame-bound Phase 6 CPU fixtures."""

from dataclasses import dataclass
import math
import sys


def number(value):
    return type(value) in (float, int) and abs(value) <= sys.float_info.max


def xy(value):
    return isinstance(value, list) and len(value) == 2 and all(number(x) for x in value)


def rotate(point, angle):
    x, y = point
    c, s = math.cos(angle), math.sin(angle)
    return (c * x - s * y, s * x + c * y)


@dataclass(frozen=True)
class Box:
    center: tuple
    extent: tuple
    yaw: float

    @classmethod
    def read(cls, data):
        if not isinstance(data, dict):
            return None
        center, extent, yaw = (
            data.get(k) for k in ("center", "half_extent", "yaw_deg")
        )
        if xy(center) and xy(extent) and min(extent) > 0 and number(yaw):
            return cls(tuple(center), tuple(extent), math.radians(yaw))
        return None

    @property
    def axes(self):
        return rotate((1, 0), self.yaw), rotate((0, 1), self.yaw)

    def overlaps(self, other):
        separation = tuple(b - a for a, b in zip(self.center, other.center))
        for axis in (*self.axes, *other.axes):
            radius = sum(
                extent * abs(math.fsum(a * b for a, b in zip(base, axis)))
                for box in (self, other)
                for base, extent in zip(box.axes, box.extent)
            )
            if abs(math.fsum(a * b for a, b in zip(separation, axis))) > radius:
                return False
        return True


@dataclass(frozen=True)
class PlanPose:
    origin: tuple
    yaw: float
    extent: tuple
    offset: tuple

    @classmethod
    def read(cls, fact):
        if (
            fact.get("from_frame") != "tfv6_plan_ego"
            or fact.get("to_frame") != "carla_world"
        ):
            return None
        origin, yaw, extent, offset = (
            fact.get(k)
            for k in (
                "origin_world_xy_m",
                "yaw_deg",
                "ego_half_extent_m",
                "ego_bbox_offset_m",
            )
        )
        if xy(origin) and number(yaw) and xy(extent) and min(extent) > 0 and xy(offset):
            return cls(tuple(origin), math.radians(yaw), tuple(extent), tuple(offset))
        return None

    def world(self, point):
        return tuple(a + b for a, b in zip(self.origin, rotate(point, self.yaw)))

    def footprints(self, points):
        heading = self.yaw
        previous = self.origin
        for point in points:
            world = self.world(point)
            dx, dy = (b - a for a, b in zip(previous, world))
            if dx or dy:
                heading = math.atan2(dy, dx)
            center = tuple(a + b for a, b in zip(world, rotate(self.offset, heading)))
            yield Box(center, self.extent, heading)
            previous = world

    def tracking_error(self, points, ego_xy, ego_yaw):
        world = [self.world(point) for point in points]
        projections = []
        for first, second in zip(world, world[1:]):
            dx, dy = (b - a for a, b in zip(first, second))
            length = math.hypot(dx, dy)
            if not length:
                continue
            dx, dy = dx / length, dy / length
            offset_x, offset_y = (b - a for a, b in zip(first, ego_xy))
            along = dx * offset_x + dy * offset_y
            if 0 <= along <= length:
                lateral = dx * offset_y - dy * offset_x
                heading = (ego_yaw - math.degrees(math.atan2(dy, dx)) + 180) % 360 - 180
                projections.append((abs(lateral), lateral, heading))
        if not projections:
            return None
        nearest = min(item[0] for item in projections)
        closest = {item[1:] for item in projections if item[0] == nearest}
        return closest.pop() if len(closest) == 1 else None
