#!/usr/bin/env python3
"""
Simple Tank Battle Bot - Auto-Registration

This bot demonstrates how to control a tank via the REST API.
Features:
- AUTO-REGISTRATION: No API key needed, bot registers itself!
- Stuck detection (turns around if not moving)
- Wall avoidance (stays away from grid edges)
- Smooth chassis rotation towards targets

Usage:
    python simple_bot.py --name "MyBot" --api-key MATCH_KEY [--server http://localhost:3001]

The bot will:
1. Register itself with the server
2. Appear in the lobby for slot assignment
3. Wait for game to start
4. Fight automatically!
"""

import requests
import time
import math
import sys
import random
import argparse
import threading
from typing import Optional, Dict, Any, List
from collections import deque

GRID_SIZE = 30  # 30x30 grid


class TankBot:
    """Tank bot with auto-registration and stuck detection."""

    def __init__(self, name: str, server_url: str = "http://localhost:3001", match_key: Optional[str] = None):
        self.name = name
        self.server_url = server_url.rstrip('/')
        self.match_key = match_key
        self.api_key = match_key
        self.bot_id = None
        self.headers = {"X-API-Key": match_key} if match_key else {}

        # Position history for stuck detection
        self.position_history: deque = deque(maxlen=10)
        self.stuck_counter = 0

        # Current target for patrol
        self.patrol_target: Optional[Dict] = None

        # Heartbeat thread
        self._heartbeat_running = False
        self._heartbeat_thread = None

    def register(self) -> bool:
        """Register bot with server and get API key."""
        try:
            resp = requests.post(
                f"{self.server_url}/game/register" if self.match_key else f"{self.server_url}/bot/register",
                json={"name": self.name},
                headers=self.headers,
                timeout=5
            )
            data = resp.json()
            if data.get("success"):
                if self.match_key:
                    self.bot_id = data["tankId"]
                else:
                    self.api_key = data["apiKey"]
                    self.bot_id = data["botId"]
                    self.headers = {"X-API-Key": self.api_key}
                print(f"✓ Registered as '{self.name}' (ID: {self.bot_id[:8]}...)")
                if data.get("reconnected"):
                    print("  (Reconnected to existing session)")
                return True
            else:
                print(f"✗ Registration failed: {data.get('error')}")
                return False
        except Exception as e:
            print(f"✗ Registration error: {e}")
            return False

    def start_heartbeat(self):
        """Start background heartbeat to stay online."""
        self._heartbeat_running = True
        self._heartbeat_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self._heartbeat_thread.start()

    def stop_heartbeat(self):
        """Stop heartbeat thread."""
        self._heartbeat_running = False

    def _heartbeat_loop(self):
        """Send heartbeat every 3 seconds."""
        while self._heartbeat_running:
            try:
                resp = requests.post(
                    f"{self.server_url}/bot/heartbeat",
                    headers=self.headers,
                    timeout=2
                )
                data = resp.json()
                # Could check data["gameStatus"] here
            except:
                pass
            time.sleep(3)

    def wait_for_game(self) -> bool:
        """Wait until assigned to a slot and game starts."""
        print("\nWaiting for the match to start." if self.match_key else "\nWaiting for a lobby slot and match start.")

        while True:
            try:
                if self.match_key:
                    resp = requests.get(f"{self.server_url}/status", timeout=2)
                    data = {"gameStatus": resp.json()["game"]["status"]}
                else:
                    resp = requests.post(f"{self.server_url}/bot/heartbeat", headers=self.headers, timeout=2)
                    data = resp.json()

                if data.get("assignedSlot") is not None:
                    print(f"✓ Assigned to Slot {data['assignedSlot'] + 1}")

                if data.get("gameStatus") == "running":
                    print("✓ Game started! Entering battle mode...")
                    return True

            except Exception as e:
                print(f"Connection error: {e}")

            time.sleep(1)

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

    def game_state(self):
        return requests.get(f"{self.server_url}/game/state").json()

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

    def calculate_angle(self, my_x: float, my_y: float, target_x: float, target_y: float) -> float:
        """Calculate angle from my position to target (0=North, clockwise)."""
        dx = target_x - my_x
        dy = target_y - my_y
        angle_rad = math.atan2(dx, -dy)
        return (math.degrees(angle_rad) + 360) % 360

    def angle_difference(self, angle1: float, angle2: float) -> float:
        """Calculate shortest difference between two angles (-180 to 180)."""
        diff = (angle2 - angle1 + 180) % 360 - 180
        return diff

    def is_stuck(self, current_pos: Dict) -> bool:
        """Check if tank is stuck by looking at position history."""
        self.position_history.append((current_pos["x"], current_pos["y"]))

        if len(self.position_history) < 5:
            return False

        # Check if we've moved significantly in last 5 positions
        positions = list(self.position_history)
        first = positions[0]
        last = positions[-1]
        distance = math.sqrt((last[0] - first[0])**2 + (last[1] - first[1])**2)

        # If moved less than 0.5 cells in 5 ticks, we're stuck
        return distance < 0.5

    def is_near_wall(self, x: float, y: float, margin: float = 2.0) -> Dict[str, bool]:
        """Check which walls are near."""
        return {
            "north": y < margin,
            "south": y > GRID_SIZE - margin,
            "west": x < margin,
            "east": x > GRID_SIZE - margin,
        }

    def get_safe_direction(self, x: float, y: float, chassis_angle: float) -> Optional[str]:
        """Get a safe direction to turn if near walls."""
        walls = self.is_near_wall(x, y)

        # Calculate which direction we're facing
        # 0 = North, 90 = East, 180 = South, 270 = West
        facing_north = 315 <= chassis_angle or chassis_angle < 45
        facing_east = 45 <= chassis_angle < 135
        facing_south = 135 <= chassis_angle < 225
        facing_west = 225 <= chassis_angle < 315

        # If facing a wall, turn away
        if facing_north and walls["north"]:
            return "right" if x < GRID_SIZE / 2 else "left"
        if facing_south and walls["south"]:
            return "right" if x > GRID_SIZE / 2 else "left"
        if facing_east and walls["east"]:
            return "right" if y > GRID_SIZE / 2 else "left"
        if facing_west and walls["west"]:
            return "right" if y < GRID_SIZE / 2 else "left"

        return None

    def pick_patrol_target(self, my_x: float, my_y: float) -> Dict[str, float]:
        """Pick a random target point away from current position and walls."""
        margin = 5
        for _ in range(10):
            tx = random.uniform(margin, GRID_SIZE - margin)
            ty = random.uniform(margin, GRID_SIZE - margin)
            dist = math.sqrt((tx - my_x)**2 + (ty - my_y)**2)
            if dist > 8:  # At least 8 cells away
                return {"x": tx, "y": ty}

        # Fallback: center area
        return {"x": GRID_SIZE / 2, "y": GRID_SIZE / 2}

    def rotate_towards(self, chassis_angle: float, target_angle: float) -> bool:
        """Rotate chassis towards target angle. Returns True if roughly aligned."""
        diff = self.angle_difference(chassis_angle, target_angle)

        if abs(diff) < 15:  # Close enough
            return True

        if diff > 0:
            self.rotate_chassis("right")
        else:
            self.rotate_chassis("left")
        return False


def find_closest_entity(position: Dict, entities: List[Dict], entity_type: str) -> Optional[Dict]:
    my_x, my_y = position["x"], position["y"]
    closest = None
    min_dist = float("inf")

    for entity in entities:
        if entity["type"] != entity_type:
            continue
        dx = entity["x"] - my_x
        dy = entity["y"] - my_y
        dist = math.sqrt(dx*dx + dy*dy)
        if dist < min_dist:
            min_dist = dist
            closest = entity.copy()
            closest["distance"] = dist

    return closest

def pick_high_ground(position: Dict, elevation: list) -> tuple[int, int]:
    my_x, my_y = position["x"], position["y"]
    # closest = None
    # min_dist = float("inf")
    high = 2
    for xi, x in enumerate(elevation):
        for yi, y in enumerate(elevation[xi]):
            if y == 2:
                return (xi, yi)


def run_battle_loop(bot):
    """Main battle loop - runs when game is active."""
    last_fire_time = 0
    fire_cooldown = 0.4


    while True:
        try:
            # 1. SCAN
            scan_result = bot.scan()
            if not scan_result:
                print("Tank dead - waiting for respawn...")
                time.sleep(1)
                continue

            my_pos = scan_result["position"]
            visible = scan_result.get("visible", [])

            # Get chassis angle from status
            status = bot.get_status()
            if not status:
                time.sleep(0.5)
                continue

            chassis_angle = status.get("chassisRotation", 0)

            # Check if game ended
            # (heartbeat will show gameStatus != "running")
            state = bot.game_state()

            # 2. CHECK IF STUCK
            if bot.is_stuck(my_pos):
                bot.stuck_counter += 1
                if bot.stuck_counter > 3:
                    print("STUCK! Reversing and turning...")
                    bot.move("backward")
                    time.sleep(0.1)
                    bot.rotate_chassis(random.choice(["left", "right"]))
                    time.sleep(0.1)
                    bot.patrol_target = None
                    bot.stuck_counter = 0
                    continue
            else:
                bot.stuck_counter = 0

            # 3. FIND TARGETS
            enemy = find_closest_entity(my_pos, visible, "tank")
            powerup = find_closest_entity(my_pos, visible, "powerup")

            current_time = time.time()

            if enemy:
                # COMBAT MODE
                target_angle = bot.calculate_angle(my_pos["x"], my_pos["y"], enemy["x"], enemy["y"])
                bot.aim_turret(target_angle)

                if current_time - last_fire_time > fire_cooldown:
                    if bot.fire():
                        print(f"FIRE! Enemy at ({enemy['x']:.0f}, {enemy['y']:.0f}) dist={enemy['distance']:.1f}")
                        last_fire_time = current_time

                # Move towards/away based on distance
                # UNLESS there is a powerup
                if not powerup:
                    # Move toward distant enemy
                    if enemy["distance"] > 6:
                        if bot.rotate_towards(chassis_angle, target_angle):
                            bot.move("forward")
                    elif enemy["distance"] < 3:
                        bot.move("backward")
                    else:
                        bot.rotate_chassis(random.choice(["left", "right"]))
                        # bot.rotate_chassis("left")
                        bot.move("forward")

            if powerup:
                target_angle = bot.calculate_angle(my_pos["x"], my_pos["y"], powerup["x"], powerup["y"])
                if enemy:
                    target_angle = bot.calculate_angle(my_pos["x"], my_pos["y"], enemy["x"], enemy["y"])
                    bot.aim_turret(target_angle)
                    if current_time - last_fire_time > fire_cooldown:
                        if bot.fire():
                            print(f"FIRE! Enemy at ({enemy['x']:.0f}, {enemy['y']:.0f}) dist={enemy['distance']:.1f}")
                            last_fire_time = current_time

                if bot.rotate_towards(chassis_angle, target_angle):
                    bot.move("forward")
                    ptype = powerup.get("data", {}).get("type", "?")
                    print(f"Collecting {ptype}...")
            if powerup:
                target_angle = bot.calculate_angle(my_pos["x"], my_pos["y"], powerup["x"], powerup["y"])
                if enemy:
                    target_angle = bot.calculate_angle(my_pos["x"], my_pos["y"], enemy["x"], enemy["y"])
                    bot.aim_turret(target_angle)
                    if current_time - last_fire_time > fire_cooldown:
                        if bot.fire():
                            print(f"FIRE! Enemy at ({enemy['x']:.0f}, {enemy['y']:.0f}) dist={enemy['distance']:.1f}")
                            last_fire_time = current_time

                if bot.rotate_towards(chassis_angle, target_angle):
                    bot.move("forward")
                    ptype = powerup.get("data", {}).get("type", "?")
                    print(f"Collecting {ptype}...")


            else:
                # PATROL MODE
                safe_turn = bot.get_safe_direction(my_pos["x"], my_pos["y"], chassis_angle)
                if safe_turn:
                    print(f"Wall ahead! Turning {safe_turn}")
                    bot.rotate_chassis(safe_turn)
                    bot.move("forward")
                else:
                    if not bot.patrol_target:
                        # ele = state['grid']['elevation']
                        # print(ele)
                        # x, y = pick_high_ground(my_pos, ele)
                        # bot.patrol_target = {'x': x, 'y': y} 
                        bot.patrol_target = bot.pick_patrol_target(my_pos["x"], my_pos["y"])
                        print(f"New patrol target: ({bot.patrol_target['x']:.0f}, {bot.patrol_target['y']:.0f})")

                    dist_to_target = math.sqrt(
                        (bot.patrol_target["x"] - my_pos["x"])**2 +
                        (bot.patrol_target["y"] - my_pos["y"])**2
                    )

                    if dist_to_target < 3:
                        bot.patrol_target = None
                    else:
                        target_angle = bot.calculate_angle(
                            my_pos["x"], my_pos["y"],
                            bot.patrol_target["x"], bot.patrol_target["y"]
                        )
                        bot.aim_turret(target_angle)

                        if bot.rotate_towards(chassis_angle, target_angle):
                            bot.move("forward")

            time.sleep(0.1)

        except KeyboardInterrupt:
            print("\n\nBot shutting down. GG!")
            break
        except Exception as e:
            print(f"Error: {e}")
            time.sleep(1)
            raise


def main():
    parser = argparse.ArgumentParser(description="Tank Battle Bot with Auto-Registration")
    parser.add_argument("--name", "-n", required=True, help="Bot name shown in the arena")
    parser.add_argument("--api-key", help="Match key provided by the organizer")
    parser.add_argument("--server", "-s", default="http://localhost:3001", help="Server URL")
    args = parser.parse_args()

    print(f"""
╔════════════════════════════════════════════╗
║         TANK BATTLE BOT                    ║
╠════════════════════════════════════════════╣
║  Name:   {args.name:<30} ║
║  Server: {args.server:<30} ║
╚════════════════════════════════════════════╝
    """)

    bot = TankBot(args.name, args.server, args.api_key)

    # Step 1: Register with server
    if not bot.register():
        print("Failed to register. Exiting.")
        sys.exit(1)

    # Step 2: Start heartbeat
    if not args.api_key:
        bot.start_heartbeat()

    # Step 3: Wait for game assignment and start
    try:
        bot.wait_for_game()

        # Step 4: Run battle loop
        print("\n🎮 BATTLE MODE! Press Ctrl+C to stop.\n")
        run_battle_loop(bot)

    except KeyboardInterrupt:
        print("\n\nBot shutting down. GG!")
    finally:
        bot.stop_heartbeat()


if __name__ == "__main__":
    main()
