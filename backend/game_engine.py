import math
import random
import time
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class GeoPoint:
    lat: float
    lon: float
    timestamp: float
    accuracy: float = 5.0


class MotionValidator:
    EARTH_RADIUS_M = 6371000.0
    MAX_HUMAN_SPEED_MPS = 12.0

    def __init__(
        self,
        speed_threshold_mps: float = 0.25,
        min_distance_m: float = 0.6,
        max_accuracy_m: float = 35.0,
    ):
        self.speed_threshold_mps = speed_threshold_mps
        self.min_distance_m = min_distance_m
        self.max_accuracy_m = max_accuracy_m

    @classmethod
    def haversine_distance(cls, p1: GeoPoint, p2: GeoPoint) -> float:
        phi1, phi2 = math.radians(p1.lat), math.radians(p2.lat)
        d_phi = math.radians(p2.lat - p1.lat)
        d_lambda = math.radians(p2.lon - p1.lon)

        a = (
            math.sin(d_phi / 2.0) ** 2
            + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
        )
        c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
        return cls.EARTH_RADIUS_M * c

    @staticmethod
    def bearing_and_direction(p1: GeoPoint, p2: GeoPoint) -> tuple[float, str]:
        phi1, phi2 = math.radians(p1.lat), math.radians(p2.lat)
        d_lambda = math.radians(p2.lon - p1.lon)
        y = math.sin(d_lambda) * math.cos(phi2)
        x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(d_lambda)
        bearing = (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
        dirs = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
        return bearing, dirs[round(bearing / 45.0) % 8]

    def evaluate_movement(
        self, p1: GeoPoint, p2: GeoPoint, light_state: str
    ) -> tuple[bool, float, str]:
        if p2.accuracy is not None and p2.accuracy > self.max_accuracy_m:
            return False, 0.0, "GPS_LOW_ACCURACY"

        dt = p2.timestamp - p1.timestamp
        if dt <= 0:
            return False, 0.0, "OK"

        dist = self.haversine_distance(p1, p2)
        if dist < self.min_distance_m:
            return False, 0.0, "GPS_JITTER_FILTERED"

        speed = dist / dt
        if speed > self.MAX_HUMAN_SPEED_MPS:
            return False, 0.0, "GPS_SPIKE_FILTERED"

        if light_state == "RED" and speed > self.speed_threshold_mps:
            return True, speed, "RED_LIGHT_MOVEMENT_VIOLATION"

        return False, speed, "OK"


@dataclass
class GeofenceBoundary:
    vertices: list[tuple[float, float]] = field(default_factory=list)

    def is_inside(self, lat: float, lon: float) -> bool:
        n = len(self.vertices)
        if n < 3:
            return True
        inside = False
        j = n - 1
        for i in range(n):
            xi, yi = self.vertices[i]
            xj, yj = self.vertices[j]
            intersect = ((yi > lon) != (yj > lon)) and (
                lat < (xj - xi) * (lon - yi) / ((yj - yi) or 1e-12) + xi
            )
            if intersect:
                inside = not inside
            j = i
        return inside

    def contains(self, point: GeoPoint) -> bool:
        return self.is_inside(point.lat, point.lon)


@dataclass
class PlayerState:
    player_id: str
    name: str
    avatar: str = "kyute:player-01:#00e676"
    contestant_no: str = "001"
    status: str = "ACTIVE"
    last_point: Optional[GeoPoint] = None
    speed_mps: float = 0.0
    elimination_reason: Optional[str] = None
    ping_count: int = 0
    connected: bool = True

    def to_dict(self) -> dict:
        return {
            "player_id": self.player_id,
            "name": self.name,
            "avatar": self.avatar,
            "contestant_no": self.contestant_no,
            "status": self.status,
            "lat": self.last_point.lat if self.last_point else None,
            "lon": self.last_point.lon if self.last_point else None,
            "accuracy": self.last_point.accuracy if self.last_point else None,
            "speed_mps": round(self.speed_mps, 2),
            "elimination_reason": self.elimination_reason,
            "connected": self.connected,
        }


class GameSession:
    FINISH_RADIUS_M = 5.0

    def __init__(self, room_code: str, duration_minutes: int = 5):
        self.room_code = room_code
        self.light_state = "LOBBY"
        self.finish_line: Optional[GeoPoint] = None
        self.geofence = GeofenceBoundary()
        self.validator = MotionValidator()
        self.players: dict[str, PlayerState] = {}
        self.logs: list[str] = []
        self._next_number = 1
        self.duration_seconds: int = duration_minutes * 60
        self.remaining_seconds: int = duration_minutes * 60
        self._match_started_at: Optional[float] = None

    @staticmethod
    def generate_room_code() -> str:
        return f"SQ-{random.randint(1000, 9999)}"

    def log(self, message: str):
        ts = time.strftime("%H:%M:%S")
        self.logs.insert(0, f"[{ts}] {message}")
        self.logs = self.logs[:40]

    def set_duration(self, minutes: int):
        minutes = 10 if int(minutes) == 10 else 5
        self.duration_seconds = minutes * 60
        self.remaining_seconds = self.duration_seconds
        self._match_started_at = None
        self.log(f"Match timer set to {minutes} minutes.")

    def sync_timer(self):
        if self.light_state in ("GREEN", "RED"):
            if self._match_started_at is None:
                self._match_started_at = time.time()
            elapsed = time.time() - self._match_started_at
            self.remaining_seconds = max(0, int(self.duration_seconds - elapsed))
            if self.remaining_seconds == 0:
                self.light_state = "ENDED"
                self.log("Match timer expired — round ENDED.")

    def get_late_hint(self) -> Optional[str]:
        self.sync_timer()
        if self.light_state not in ("GREEN", "RED"):
            return None
        if self.remaining_seconds > 90:
            return None
        if not self.finish_line:
            return "HINT: Finish line is not calibrated yet — ask Host to set FIN on the map."

        active_points = [
            p.last_point for p in self.players.values() if p.status == "ACTIVE" and p.last_point
        ]
        if not active_points:
            return f"HINT: Finish coordinates are ({self.finish_line.lat:.5f}, {self.finish_line.lon:.5f})."

        avg_pt = active_points[0]
        dist = MotionValidator.haversine_distance(avg_pt, self.finish_line)
        _, direction = MotionValidator.bearing_and_direction(avg_pt, self.finish_line)
        if self.remaining_seconds <= 30:
            return (
                f"FINAL HINT ({self.remaining_seconds}s left): Head {direction} (~{dist:.0f}m) "
                f"to ({self.finish_line.lat:.5f}, {self.finish_line.lon:.5f})."
            )
        return f"HINT ({self.remaining_seconds}s left): Finish line is ~{dist:.0f}m {direction} of the arena."

    def add_or_reconnect_player(
        self, player_key: str, name: str, avatar: str = "kyute:player-01:#00e676"
    ) -> PlayerState:
        existing = self.players.get(player_key)
        if not existing:
            norm_name = name.strip().lower()
            for p in self.players.values():
                if p.name.strip().lower() == norm_name:
                    existing = p
                    break

        if existing:
            existing.name = name or existing.name
            existing.avatar = avatar or existing.avatar
            existing.connected = True
            self.log(f"#{existing.contestant_no} {existing.name} reconnected.")
            return existing

        contestant_no = f"{self._next_number:03d}"
        self._next_number += 1
        player = PlayerState(
            player_id=player_key,
            name=name or f"Player {contestant_no}",
            avatar=avatar or "kyute:player-01:#00e676",
            contestant_no=contestant_no,
        )
        self.players[player_key] = player
        self.log(f"#{contestant_no} {player.name} entered the arena.")
        return player

    def add_player(
        self, player_id: str, name: str, avatar: str = "kyute:player-01:#00e676"
    ) -> PlayerState:
        return self.add_or_reconnect_player(player_id, name, avatar)

    def mark_disconnected(self, player_key: str):
        player = self.players.get(player_key)
        if player:
            player.connected = False
            self.log(f"#{player.contestant_no} {player.name} signal interrupted (holding slot).")

    def remove_player(self, player_id: str):
        player = self.players.pop(player_id, None)
        if player:
            self.log(f"#{player.contestant_no} {player.name} removed (RAM cleared).")

    def set_light_state(self, new_state: str):
        self.sync_timer()
        if new_state in ("GREEN", "RED") and self._match_started_at is None:
            self._match_started_at = time.time()
        self.light_state = new_state
        if new_state == "RED":
            for p in self.players.values():
                p.speed_mps = 0.0
        elif new_state == "LOBBY":
            self._match_started_at = None
            self.remaining_seconds = self.duration_seconds
        self.log(f"Signal switched to {new_state}.")

    def process_gps_ping(self, player_id: str, point: GeoPoint) -> Optional[dict]:
        self.sync_timer()
        player = self.players.get(player_id)
        if not player or player.status != "ACTIVE":
            return None

        if point.accuracy is not None and point.accuracy > self.validator.max_accuracy_m:
            return None

        player.ping_count += 1

        if player.last_point is not None:
            violated, speed, reason = self.validator.evaluate_movement(
                player.last_point, point, self.light_state
            )
        else:
            violated, speed, reason = False, 0.0, "OK"

        # Always keep latest valid coordinate so movement is visible on Host map
        prev_point = player.last_point
        player.last_point = point
        if prev_point is not None and (point.timestamp - prev_point.timestamp) > 0:
            raw_dist = MotionValidator.haversine_distance(prev_point, point)
            raw_speed = raw_dist / (point.timestamp - prev_point.timestamp)
            player.speed_mps = raw_speed if raw_speed <= self.validator.MAX_HUMAN_SPEED_MPS else 0.0
        else:
            player.speed_mps = 0.0

        if self.light_state in ("GREEN", "RED"):
            if len(self.geofence.vertices) >= 3 and not self.geofence.is_inside(
                point.lat, point.lon
            ):
                player.status = "ELIMINATED"
                player.elimination_reason = "OUT_OF_BOUNDS"
                self.log(f"ELIMINATED: #{player.contestant_no} {player.name} left geofence.")
                return {"event": "eliminated", "reason": "OUT_OF_BOUNDS"}

            if self.finish_line is not None:
                dist_to_finish = MotionValidator.haversine_distance(point, self.finish_line)
                if dist_to_finish <= self.FINISH_RADIUS_M:
                    player.status = "WINNER"
                    self.light_state = "ENDED"
                    self.log(
                        f"WINNER: #{player.contestant_no} {player.name} crossed finish line!"
                    )
                    return {"event": "winner"}

            if violated:
                player.status = "ELIMINATED"
                player.elimination_reason = reason
                self.log(
                    f"ELIMINATED: #{player.contestant_no} {player.name} moved ({speed:.2f} m/s) on RED."
                )
                return {"event": "eliminated", "reason": reason}

        return None

    def purge_sensitive_data(self):
        for p in self.players.values():
            p.last_point = None
            p.speed_mps = 0.0
        self.log("All player GPS coordinates purged from volatile RAM.")

    def snapshot(self) -> dict:
        hint = self.get_late_hint()
        return {
            "room_code": self.room_code,
            "light_state": self.light_state,
            "finish_line": (
                {"lat": self.finish_line.lat, "lon": self.finish_line.lon}
                if self.finish_line
                else None
            ),
            "geofence": self.geofence.vertices,
            "players": [p.to_dict() for p in self.players.values()],
            "logs": self.logs,
            "duration_seconds": self.duration_seconds,
            "remaining_seconds": self.remaining_seconds,
            "hint_text": hint,
        }