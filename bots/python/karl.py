#!/usr/bin/env python3
"""
Smart Tank Bot - Advanced AI with Strategic Navigation

Features:
- Waypoint-based navigation (covers the whole map systematically)
- Stuck detection with smart recovery
- Tactical combat (kiting, flanking)
- Closest visible-enemy targeting with target retention
- Power-up hunting when safe

Usage:
    python smart_bot.py <api_key> [server_url] [name]
"""

import requests
import time
import math
import sys
from typing import Optional, Dict, Any, List, Tuple
from collections import deque


class SmartTankBot:
    """Advanced tank bot with strategic navigation and combat."""

    def __init__(self, api_key: str, server_url: str = "http://localhost:3001"):
        self.api_key = api_key
        self.server_url = server_url.rstrip('/')
        self.headers = {"X-API-Key": api_key}

        # Navigation
        self.grid_width = 30
        self.grid_height = 30
        self.waypoints = self._generate_patrol_waypoints(self.grid_width, self.grid_height)
        self.current_waypoint_index = 0
        self.position_history: deque = deque(maxlen=15)
        self.stuck_counter = 0
        self.recovery_ticks = 0

        # Combat state
        self.current_target_id: Optional[str] = None
        self.kite_direction = 1  # 1 = strafe right, -1 = strafe left
        self.flank_ticks = 0

    def _generate_patrol_waypoints(self, width: float, height: float) -> List[Dict[str, float]]:
        """Generate waypoints that cover the map in a zigzag pattern."""
        waypoints = []
        margin_x = min(5.0, max(1.0, width * 0.15))
        margin_y = min(5.0, max(1.0, height * 0.15))

        # Zigzag pattern covering the map
        rows = [margin_y, height / 3, height * 2 / 3, height - margin_y]
        direction = 1

        for row in rows:
            if direction == 1:
                waypoints.append({"x": margin_x, "y": row})
                waypoints.append({"x": width - margin_x, "y": row})
            else:
                waypoints.append({"x": width - margin_x, "y": row})
                waypoints.append({"x": margin_x, "y": row})
            direction *= -1

        # Add center point
        waypoints.append({"x": width / 2, "y": height / 2})

        return waypoints

    def configure_map(self, width: float, height: float):
        """Update patrol bounds from the current match grid."""
        if width <= 0 or height <= 0:
            return
        if width == self.grid_width and height == self.grid_height:
            return
        self.grid_width = width
        self.grid_height = height
        self.waypoints = self._generate_patrol_waypoints(width, height)
        self.current_waypoint_index = 0

    def reset_transient_state(self, width: Optional[float] = None, height: Optional[float] = None):
        """Clear state that must not survive a pause, death, or round transition."""
        if width is not None and height is not None:
            self.configure_map(width, height)
        self.current_waypoint_index = 0
        self.position_history.clear()
        self.stuck_counter = 0
        self.recovery_ticks = 0
        self.current_target_id = None
        self.kite_direction = 1
        self.flank_ticks = 0

    def _post(self, endpoint: str, data: Dict = None) -> Dict[str, Any]:
        try:
            resp = requests.post(
                f"{self.server_url}/tank/{endpoint}",
                json=data or {},
                headers=self.headers,
                timeout=2
            )
            return resp.json()
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _get(self, endpoint: str) -> Dict[str, Any]:
        try:
            resp = requests.get(
                f"{self.server_url}/tank/{endpoint}",
                headers=self.headers,
                timeout=2
            )
            return resp.json()
        except Exception as e:
            return {"success": False, "error": str(e)}

    def scan(self) -> Optional[Dict]:
        result = self._get("scan")
        if "position" in result:
            return {"success": True, **result}
        return None

    def get_status(self) -> Optional[Dict]:
        result = self._get("status")
        if "tankId" in result:
            return result
        return None

    def move(self, direction: str) -> bool:
        return self._post("move", {"direction": direction}).get("success", False)

    def rotate_chassis(self, direction: str) -> bool:
        return self._post("rotate", {"direction": direction}).get("success", False)

    def aim_turret(self, angle: float) -> bool:
        return self._post("turret", {"angle": angle}).get("success", False)

    def fire(self) -> bool:
        return self._post("fire").get("success", False)

    def calculate_angle(self, x1: float, y1: float, x2: float, y2: float) -> float:
        """Calculate angle from (x1,y1) to (x2,y2). 0=North, clockwise."""
        dx = x2 - x1
        dy = y2 - y1
        angle_rad = math.atan2(dx, -dy)
        return (math.degrees(angle_rad) + 360) % 360

    def angle_diff(self, a1: float, a2: float) -> float:
        """Shortest angle difference (-180 to 180)."""
        return (a2 - a1 + 180) % 360 - 180

    def distance(self, x1: float, y1: float, x2: float, y2: float) -> float:
        return math.sqrt((x2-x1)**2 + (y2-y1)**2)

    def is_stuck(self, pos: Dict, moving: bool = True) -> bool:
        """Detect failed movement attempts without counting deliberate turns."""
        if not moving:
            self.position_history.clear()
            self.stuck_counter = 0
            return False

        self.position_history.append((pos["x"], pos["y"]))

        if len(self.position_history) < 8:
            return False

        positions = list(self.position_history)[-8:]
        total_movement = sum(
            self.distance(positions[i][0], positions[i][1],
                         positions[i+1][0], positions[i+1][1])
            for i in range(len(positions)-1)
        )

        # A normal move changes position every tick; tiny collision jitter is still stuck.
        if total_movement < 0.25:
            self.stuck_counter += 1
            return True
        self.stuck_counter = 0
        return False

    def is_near_edge(self, x: float, y: float, margin: Optional[float] = None) -> Tuple[bool, str]:
        """Check if near grid edge and which one."""
        if margin is None:
            margin = min(2.5, max(0.5, min(self.grid_width, self.grid_height) * 0.1))
        if y < margin:
            return True, "north"
        if y > self.grid_height - margin:
            return True, "south"
        if x < margin:
            return True, "west"
        if x > self.grid_width - margin:
            return True, "east"
        return False, ""

    def get_current_waypoint(self) -> Dict[str, float]:
        """Get current patrol waypoint."""
        return self.waypoints[self.current_waypoint_index % len(self.waypoints)]

    def advance_waypoint(self):
        """Move to next waypoint."""
        self.current_waypoint_index = (self.current_waypoint_index + 1) % len(self.waypoints)

    def navigate(self, position: Dict, chassis_angle: float, target_angle: float,
                 direction: str = "forward"):
        """Move toward a heading, keeping away from map edges and recovering from blocks."""
        near_edge, _ = self.is_near_edge(position["x"], position["y"])
        if near_edge:
            target_angle = self.calculate_angle(
                position["x"], position["y"], self.grid_width / 2, self.grid_height / 2
            )
            direction = "forward"

        if self.recovery_ticks:
            if near_edge:
                diff = self.angle_diff(chassis_angle, target_angle)
                if abs(diff) >= 15:
                    self.rotate_chassis("right" if diff > 0 else "left")
                else:
                    self.move("forward")
                self.recovery_ticks -= 1
            else:
                self._recover_from_stuck()
            return

        diff = self.angle_diff(chassis_angle, target_angle)
        if abs(diff) >= 15:
            self.is_stuck(position, moving=False)
            self.rotate_chassis("right" if diff > 0 else "left")
            return

        if self.is_stuck(position):
            self.advance_waypoint()
            self.position_history.clear()
            self.stuck_counter = 0
            self.recovery_ticks = 5
            self._recover_from_stuck()
            return
        self.move(direction)

    def _recover_from_stuck(self):
        """Use a short deterministic reverse-and-turn sequence to escape obstacles."""
        if self.recovery_ticks > 2:
            self.move("backward")
        else:
            self.rotate_chassis("right")
        self.recovery_ticks -= 1

    def act(self, status: Dict, scan: Dict, now: Optional[float] = None):
        """Choose and issue at most one tick's worth of combat and movement actions."""
        position = scan["position"]
        visible = scan.get("visible", [])
        chassis_angle = status.get("chassisRotation", 0)
        current_time = time.monotonic() if now is None else now
        enemy = find_best_target(position, visible, self.current_target_id)

        if enemy:
            self.current_target_id = (enemy.get("data") or {}).get("id")
            target_angle = self.calculate_angle(position["x"], position["y"], enemy["x"], enemy["y"])
            self.aim_turret(target_angle)
            if should_fire(enemy, status, target_angle) and self.fire():
                return

            heading, direction = combat_movement(enemy["distance"], target_angle, self.kite_direction)
            if 4 <= enemy["distance"] < 10:
                self.flank_ticks += 1
                if self.flank_ticks >= 15:
                    self.kite_direction *= -1
                    self.flank_ticks = 0
            self.navigate(position, chassis_angle, heading, direction)
            return

        self.current_target_id = None
        powerup = find_closest_powerup(position, visible)
        if powerup and powerup["distance"] < 10:
            target_angle = self.calculate_angle(position["x"], position["y"], powerup["x"], powerup["y"])
            self.aim_turret(target_angle)
            self.navigate(position, chassis_angle, target_angle)
            return

        waypoint = self.get_current_waypoint()
        if self.distance(position["x"], position["y"], waypoint["x"], waypoint["y"]) < 3:
            self.advance_waypoint()
            waypoint = self.get_current_waypoint()
        target_angle = self.calculate_angle(position["x"], position["y"], waypoint["x"], waypoint["y"])
        self.aim_turret((current_time * 90) % 360)
        self.navigate(position, chassis_angle, target_angle)


def find_best_target(position: Dict, entities: List[Dict],
                     current_target_id: Optional[str] = None) -> Optional[Dict]:
    """Choose the closest visible enemy, retaining the current target when comparable."""
    my_x, my_y = position["x"], position["y"]
    tanks = []

    for entity in entities:
        if entity.get("type") != "tank" or "x" not in entity or "y" not in entity:
            continue
        tank = entity.copy()
        tank["distance"] = math.hypot(entity["x"] - my_x, entity["y"] - my_y)
        tanks.append(tank)

    if not tanks:
        return None

    closest = min(tanks, key=lambda tank: tank["distance"])
    current = next((tank for tank in tanks
                    if (tank.get("data") or {}).get("id") == current_target_id), None)
    if current and current["distance"] <= closest["distance"] + 2.0:
        return current
    return closest


def should_fire(enemy: Dict, status: Dict, target_angle: float, tolerance: float = 6.0) -> bool:
    """Fire only at a close, aligned visible target when server cooldown permits it."""
    if enemy.get("distance", math.inf) > 15:
        return False
    if status.get("fireCooldownRemaining", math.inf) > 0:
        return False
    current_angle = (status.get("chassisRotation", 0) + status.get("turretRotation", 0)) % 360
    difference = (target_angle - current_angle + 180) % 360 - 180
    return abs(difference) <= tolerance


def combat_movement(distance: float, target_angle: float,
                    kite_direction: int = 1) -> Tuple[float, str]:
    """Back away from close threats, flank medium threats, and approach distant ones."""
    if distance < 4:
        return target_angle, "backward"
    if distance < 10:
        return (target_angle + 60 * kite_direction) % 360, "forward"
    return target_angle, "forward"


def find_closest_powerup(position: Dict, entities: List[Dict]) -> Optional[Dict]:
    my_x, my_y = position["x"], position["y"]
    closest = None
    min_dist = float("inf")

    for entity in entities:
        if entity.get("type") != "powerup" or "x" not in entity or "y" not in entity:
            continue
        dist = math.hypot(entity["x"] - my_x, entity["y"] - my_y)
        if dist < min_dist:
            min_dist = dist
            closest = entity.copy()
            closest["distance"] = dist

    return closest


def get_game_state(bot: SmartTankBot) -> Dict[str, Any]:
    response = requests.get(f"{bot.server_url}/game/state", timeout=5)
    response.raise_for_status()
    return response.json()


def run_match(bot: SmartTankBot, name: str, state_getter=None, sleeper=None):
    """Register for the current match and act once per running game tick."""
    state_getter = state_getter or (lambda: get_game_state(bot))
    sleeper = sleeper or time.sleep
    initial_state = state_getter()
    match_id = initial_state.get("gameId")
    if not match_id:
        raise RuntimeError("Create a multiplayer match before launching the bot.")

    registration = requests.post(
        f"{bot.server_url}/game/register",
        headers=bot.headers,
        json={"name": name},
        timeout=5,
    )
    if not registration.ok:
        try:
            message = registration.json().get("error", "registration rejected")
        except ValueError:
            message = "registration rejected"
        raise RuntimeError(f"Registration failed: {message}")

    print(f"Registered {name}. Waiting for the match to start.")
    current_round = None
    last_tick = None
    while True:
        try:
            state = state_getter()
        except requests.RequestException:
            sleeper(0.25)
            continue

        if state.get("gameId") != match_id:
            print("The match was replaced. Relaunch with a key from the new match.")
            bot.reset_transient_state()
            return

        grid = state.get("grid") or {}
        width, height = grid.get("width"), grid.get("height")
        if state.get("status") != "running":
            bot.reset_transient_state(width, height)
            if state.get("round") != current_round:
                current_round = state.get("round")
                last_tick = None
            sleeper(0.25)
            continue

        if state.get("round") != current_round:
            bot.reset_transient_state(width, height)
            current_round = state.get("round")
            last_tick = None

        tick = state.get("tick")
        if tick is not None and tick != last_tick:
            last_tick = tick
            status = bot.get_status()
            if not status or status.get("alive") is not True:
                bot.reset_transient_state(width, height)
            else:
                scan = bot.scan()
                if scan:
                    bot.act(status, scan)
                else:
                    bot.reset_transient_state(width, height)
        sleeper(0.08)


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    api_key = sys.argv[1]
    server_url = sys.argv[2] if len(sys.argv) > 2 else "http://localhost:3001"

    print(f"Smart Tank Bot starting...")
    print(f"Server: {server_url}")

    bot = SmartTankBot(api_key, server_url)
    name = sys.argv[3] if len(sys.argv) > 3 else "Smart Bot"
    try:
        run_match(bot, name)
    except KeyboardInterrupt:
        print("\nSmart Tank Bot stopped.")
    except (requests.RequestException, RuntimeError) as error:
        print(f"Registration failed: {error}")
        sys.exit(1)


if __name__ == "__main__":
    main()
