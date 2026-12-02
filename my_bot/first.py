#!/usr/bin/env python3
"""
Tank battle bot: route planning, ranked pickups and high-ground camping.

Register with a match key (or the registry lobby), wait for a running round,
then use terrain for navigation and observed entities for combat decisions.
Idle tanks seek reachable high ground and sweep the turret from there.

Usage:
    python first.py --name "MyBot" --api-key MATCH_KEY [--server http://localhost:3001]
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

DEFAULT_GRID_SIZE = 30
FIRE_ALIGNMENT_TOLERANCE = 2.0  # Degrees


class TankBot:
    """REST client with registration and tank-control helpers."""

    def __init__(self, name: str, server_url: str = "http://localhost:3001", match_key: Optional[str] = None):
        self.name = name
        self.http = requests.Session()
        self.server_url = server_url.rstrip('/')
        self.match_key = match_key
        self.api_key = match_key
        self.bot_id = None
        self.grid_width = DEFAULT_GRID_SIZE
        self.grid_height = DEFAULT_GRID_SIZE
        self.headers = {"X-API-Key": match_key} if match_key else {}

        # Heartbeat thread
        self._heartbeat_running = False
        self._heartbeat_thread = None

    def register(self) -> bool:
        """Register bot with server and get API key."""
        try:
            resp = self.http.post(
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
                    resp = self.http.get(f"{self.server_url}/status", timeout=2)
                    data = {"gameStatus": resp.json()["game"]["status"]}
                else:
                    resp = self.http.post(f"{self.server_url}/bot/heartbeat", headers=self.headers, timeout=2)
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
            resp = self.http.post(
                f"{self.server_url}/tank/{endpoint}",
                json=data or {},
                headers=self.headers,
                timeout=0.5
            )
            return resp.json()
        except Exception as e:
            return {"success": False, "error": str(e)}

    def game_state(self):
        resp = self.http.get(f"{self.server_url}/game/state", timeout=0.5)
        resp.raise_for_status()
        return resp.json()

    def _get(self, endpoint: str) -> Dict[str, Any]:
        try:
            resp = self.http.get(
                f"{self.server_url}/tank/{endpoint}",
                headers=self.headers,
                timeout=0.5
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

# Strategy distances are in grid units; terrain arrays are indexed [y][x].
SHOT_RANGE = 15.0
POWERUP_ROUTE_LIMIT = 10.0
COMBAT_DISTANCE = 8.0
ENEMY_MEMORY_SECONDS = 1.5


def distance(a, b):
    return math.hypot(a['x'] - b['x'], a['y'] - b['y'])


class RouteMap:
    """Shortest cardinal routes through cell centres, with tank clearance.

    A breadth-first search supplies routes to every reachable destination in one
    pass, so ranking pickups and hills uses route length rather than air distance.
    """
    def __init__(self, grid, position):
        self.grid = grid
        self.position = position
        self._parents = None
        self._costs = None

    @property
    def parents(self):
        self._build()
        return self._parents

    @property
    def costs(self):
        self._build()
        return self._costs

    def _build(self):
        if self._parents is not None:
            return
        self._parents, self._costs = {}, {}
        position = self.position
        start = (math.floor(position['x']), math.floor(position['y']))
        queue = deque()
        if self.clear_segment(position, self.point(start)):
            self._parents[start] = None
            self._costs[start] = distance(position, self.point(start))
            queue.append(start)
        cells = self.grid['cells']
        width, height = self.grid['width'], self.grid['height']
        while queue:
            x, y = queue.popleft()
            for cell in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                cx, cy = cell
                # A .4-radius tank fits completely inside a free cell at its centre.
                if cell in self._parents or not (0 <= cx < width and 0 <= cy < height) or cells[cy][cx]:
                    continue
                self._parents[cell] = (x, y)
                self._costs[cell] = self._costs[(x, y)] + 1
                queue.append(cell)

    @staticmethod
    def point(cell):
        return {'x': cell[0] + 0.5, 'y': cell[1] + 0.5}

    def walkable(self, point):
        x, y = point['x'], point['y']
        if x - 0.4 < 0 or y - 0.4 < 0 or x + 0.4 >= self.grid['width'] or y + 0.4 >= self.grid['height']:
            return False
        return all(self.grid['cells'][cy][cx] == 0
                   for cy in range(math.floor(y - 0.4), math.floor(y + 0.4) + 1)
                   for cx in range(math.floor(x - 0.4), math.floor(x + 0.4) + 1))

    def clear_segment(self, a, b):
        steps = max(1, math.ceil(distance(a, b) / 0.1))
        return all(self.walkable({'x': a['x'] + (b['x'] - a['x']) * i / steps,
                                  'y': a['y'] + (b['y'] - a['y']) * i / steps})
                   for i in range(steps + 1))

    def route(self, cell):
        if cell not in self.parents:
            return []
        result = []
        while cell is not None:
            result.append(self.point(cell))
            cell = self.parents[cell]
        result.reverse()
        # Skip centres only when the whole shortcut has sufficient clearance.
        while len(result) > 1 and self.clear_segment(self.position, result[1]):
            result.pop(0)
        return result

    def clear_shot(self, target, origin=None):
        # Match traceProjectile: hills above the shooter's elevation block shots.
        a = self.position if origin is None else origin
        elevation = self.grid['elevation']
        height = elevation[math.floor(a['y'])][math.floor(a['x'])]
        steps = max(1, math.ceil(distance(a, target) / 0.1))
        for i in range(steps + 1):
            x = math.floor(a['x'] + (target['x'] - a['x']) * i / steps)
            y = math.floor(a['y'] + (target['y'] - a['y']) * i / steps)
            if not (0 <= x < self.grid['width'] and 0 <= y < self.grid['height']):
                return False
            if self.grid['cells'][y][x] or elevation[y][x] > height:
                return False
        return True


def rank_powerup(item, status, enemy, route_length):
    """Utility per travel cost; skip wasted healing and existing timed buffs."""
    kind = item.get('data', {}).get('type')
    effects = status.get('effects', {})
    if kind == 'health':
        missing = 100 - status['hp']
        if missing <= 0:
            return 0
        value = min(30, missing) * (5 if status['hp'] <= 40 else 2)
    else:
        effect = {'shield': 'shield', 'speed': 'speedBoost', 'rapidfire': 'rapidFire'}.get(kind)
        if effect and effects.get(effect, 0) > 2:
            return 0
        value = {'shield': 55, 'speed': 30, 'rapidfire': 65 if enemy else 35,
                 'emp': 60 if enemy and enemy['distance'] <= SHOT_RANGE else 5}.get(kind, 0)
    if enemy and enemy['distance'] < 5 and kind != 'health':
        value *= 0.5
    return value / (2 + route_length)


class BattleStrategy:
    def __init__(self):
        self.reset()

    def reset(self):
        self.camp_cell = None
        self.patrol_cell = None
        self.pickups = {}
        self.last_enemy = None
        self.enemy_seen_at = 0
        self.sweep_angle = None
        self.route = []
        self.mode = 'waiting'
        self.retreat_cell = None
        self.retreat_until = 0
        self.last_hp = 100
        self.incoming_threat = None
        self.incoming_until = 0
        self.move_recovery = None
        self.known_threats = {}

    def sweep(self, bot, status):
        absolute = (status['chassisRotation'] + status['turretRotation']) % 360
        if self.sweep_angle is None:
            self.sweep_angle = absolute
        if abs(bot.angle_difference(absolute, self.sweep_angle)) <= 3:
            self.sweep_angle = (self.sweep_angle + 30) % 360
        bot.aim_turret(self.sweep_angle)

    def choose_pickup(self, routes, status, enemy, now):
        best, best_score = None, 0
        for key, (item, seen_at) in list(self.pickups.items()):
            if now - seen_at > 15:
                del self.pickups[key]
                continue
            cell = (math.floor(item['x']), math.floor(item['y']))
            cost = routes.costs.get(cell, float('inf'))
            if cost > POWERUP_ROUTE_LIMIT:
                continue
            score = rank_powerup(item, status, enemy, cost)
            if score > best_score:
                best, best_score = cell, score
        return best

    def idle_destination(self, routes):
        # Keep the chosen hill until unreachable; don't oscillate between hills.
        if self.camp_cell not in routes.costs:
            hills = [cell for cell in routes.costs
                     if routes.grid['elevation'][cell[1]][cell[0]] == 2]
            self.camp_cell = min(hills, key=routes.costs.get) if hills else None
        if self.camp_cell is not None:
            self.mode = 'high ground'
            return self.camp_cell
        # Maps without reachable hills retain a reachable exploration route.
        if self.patrol_cell not in routes.costs or distance(routes.position, routes.point(self.patrol_cell)) < 0.3:
            candidates = [cell for cell, cost in routes.costs.items() if cost >= 5]
            self.patrol_cell = random.choice(candidates) if candidates else None
        self.mode = 'patrol'
        return self.patrol_cell

    def retreat_destination(self, routes, enemy, now):
        pos = routes.position
        threats = [enemy]
        for threat, seen in self.known_threats.values():
            if now - seen <= 2 and distance(pos, threat) <= 20 and all(distance(threat, old) > 0.5 for old in threats):
                threats.append(threat)
        elevation = routes.grid['elevation']
        highest_enemy = max(elevation[math.floor(t['y'])][math.floor(t['x'])] for t in threats)
        scores = {}
        for cell, cost in routes.costs.items():
            if cost > 6:
                continue
            point = routes.point(cell)
            separations = [distance(point, threat) for threat in threats]
            protected = sum(separation > SHOT_RANGE or not routes.clear_shot(point, origin=threat)
                            for threat, separation in zip(threats, separations))
            height_advantage = max(0, elevation[cell[1]][cell[0]] - highest_enemy)
            counterfire = distance(point, enemy) <= SHOT_RANGE and routes.clear_shot(enemy, origin=point)
            path = [pos] + routes.route(cell)
            approach = 0
            for threat in threats:
                closest = distance(pos, threat)
                for a, b in zip(path, path[1:]):
                    dx, dy = b['x'] - a['x'], b['y'] - a['y']
                    length_squared = dx * dx + dy * dy
                    t = max(0, min(1, ((threat['x'] - a['x']) * dx +
                                      (threat['y'] - a['y']) * dy) / length_squared)) if length_squared else 0
                    closest = min(closest, distance(threat, {'x': a['x'] + t * dx, 'y': a['y'] + t * dy}))
                approach = max(approach, max(0, distance(pos, threat) - closest - 0.25))
            scores[cell] = (12 * protected + 4 * height_advantage + 1.5 * counterfire
                            + 0.6 * min(min(separations), 12) - 0.7 * cost - 8 * approach
                            - 3 * sum(max(0, 4 - separation) for separation in separations))
        if not scores:
            return None
        best = max(scores, key=scores.get)
        if (now < self.retreat_until and self.retreat_cell in scores
                and scores[self.retreat_cell] >= scores[best] - 2):
            return self.retreat_cell
        self.retreat_cell, self.retreat_until = best, now + 1.2
        return best

    def combat_destination(self, routes, enemy, status, now=0):
        # Retreat away from the enemy at low HP/close range; otherwise circle
        # at useful firing distance. Search reachable endpoints, including walls.
        pos = routes.position
        dx, dy = pos['x'] - enemy['x'], pos['y'] - enemy['y']
        length = max(math.hypot(dx, dy), 0.01)
        ux, uy = dx / length, dy / length
        retreat = enemy['distance'] < 4 or status['hp'] <= 30
        if retreat:
            return self.retreat_destination(routes, enemy, now)
        self.retreat_cell = None
        if enemy.get('hp', 100) <= 25 and enemy.get('shield', 0) <= 0 and enemy['distance'] > 6:
            desired = {'x': enemy['x'] + ux * 5.5, 'y': enemy['y'] + uy * 5.5}
        elif enemy['distance'] > 12 or not routes.clear_shot(enemy):
            desired = {'x': enemy['x'] + ux * COMBAT_DISTANCE,
                       'y': enemy['y'] + uy * COMBAT_DISTANCE}
        else:
            desired = {'x': enemy['x'] + ux * COMBAT_DISTANCE - uy * 3,
                       'y': enemy['y'] + uy * COMBAT_DISTANCE + ux * 3}
        candidates = [cell for cell, cost in routes.costs.items() if cost <= 8]
        if not candidates:
            return None
        blocked = not routes.clear_shot(enemy)
        return min(candidates, key=lambda cell: distance(routes.point(cell), desired)
                   + routes.costs[cell] * 0.15
                   - (8 if blocked and distance(routes.point(cell), enemy) <= SHOT_RANGE
                      and routes.clear_shot(enemy, origin=routes.point(cell)) else 0))

    def navigate(self, bot, routes, destination, status, fired):
        self.route = routes.route(destination) if destination is not None else []
        if not self.route:
            self.move_recovery = None
            return
        waypoint = self.route[0]
        step = 0.45 if status.get('effects', {}).get('speedBoost', 0) > 0 else 0.3
        if distance(routes.position, waypoint) < step / 2 + 0.03:
            if len(self.route) == 1:
                self.move_recovery = None
                if self.mode == 'high ground':
                    self.mode = 'camping'
                return
            if routes.clear_segment(routes.position, self.route[1]):
                waypoint = self.route[1]
        angle = bot.calculate_angle(routes.position['x'], routes.position['y'], waypoint['x'], waypoint['y'])
        chassis = status['chassisRotation']
        if self.move_recovery is not None:
            heading, recovery_direction = self.move_recovery
            recovery_diff = bot.angle_difference(chassis, heading)
            if abs(recovery_diff) > 1:
                if not fired:
                    bot.rotate_chassis('right' if recovery_diff > 0 else 'left')
                return
            radians = math.radians(chassis - 90)
            sign = 1 if recovery_direction == 'forward' else -1
            end = {'x': routes.position['x'] + math.cos(radians) * step * sign,
                   'y': routes.position['y'] + math.sin(radians) * step * sign}
            self.move_recovery = None
            if routes.clear_segment(routes.position, end):
                bot.move(recovery_direction)
                return
        diff = bot.angle_difference(chassis, angle)
        direction = 'forward'
        if abs(diff) > 90:
            direction = 'backward'
            angle = (angle + 180) % 360
            diff = bot.angle_difference(chassis, angle)
        if abs(diff) > 6:
            if not fired:
                bot.rotate_chassis('right' if diff > 0 else 'left')
            return
        radians = math.radians(chassis - 90)
        sign = 1 if direction == 'forward' else -1
        end = {'x': routes.position['x'] + math.cos(radians) * step * sign,
               'y': routes.position['y'] + math.sin(radians) * step * sign}
        if routes.clear_segment(routes.position, end):
            bot.move(direction)
        elif not fired:
            # A heading inside the usual 6-degree tolerance can still clip a
            # corner. Commit to one safe turn+move instead of turning back.
            choices = []
            for turn in (-12, 12):
                heading = (chassis + turn) % 360
                radians = math.radians(heading - 90)
                candidate = {'x': routes.position['x'] + math.cos(radians) * step * sign,
                             'y': routes.position['y'] + math.sin(radians) * step * sign}
                if (routes.clear_segment(routes.position, candidate)
                        and distance(candidate, waypoint) < distance(routes.position, waypoint) - 0.01):
                    choices.append((distance(candidate, waypoint), turn, heading))
            if choices:
                _, turn, heading = min(choices)
                self.move_recovery = (heading, direction)
                bot.rotate_chassis('right' if turn > 0 else 'left')

    def step(self, bot, grid, scan, status, now, game_state=None):
        pos = {'x': status.get('x', scan['position']['x']),
               'y': status.get('y', scan['position']['y'])}
        routes = RouteMap(grid, pos)
        visible = scan.get('visible', [])
        visible_enemies = [dict(item, distance=distance(pos, item))
                           for item in visible if item['type'] == 'tank']
        shootable = [item for item in visible_enemies
                     if item['distance'] <= SHOT_RANGE and routes.clear_shot(item)]
        health = {tank['id']: tank for tank in (game_state or {}).get('tanks', [])}
        for item in visible_enemies:
            observed = health.get(item.get('data', {}).get('id'), {})
            item['hp'] = observed.get('hp', 100)
            item['shield'] = observed.get('effects', {}).get('shield', 0)
        absolute = (status['chassisRotation'] + status['turretRotation']) % 360
        finishers = [item for item in shootable if item['hp'] <= 25 and item['shield'] <= 0]
        aligned = [item for item in shootable if abs(bot.angle_difference(absolute,
                   bot.calculate_angle(pos['x'], pos['y'], item['x'], item['y']))) <=
                   max(FIRE_ALIGNMENT_TOLERANCE, min(6.0, math.degrees(math.atan2(0.4, item['distance']))))]
        # Finish a vulnerable target first; otherwise take an available aligned shot.
        pool = finishers or (aligned if status['fireCooldownRemaining'] <= 0 else []) or shootable or visible_enemies
        enemy = min(pool, key=lambda item: item['distance'], default=None)
        for item in visible_enemies:
            key = item.get('data', {}).get('id', (item['x'], item['y']))
            self.known_threats[key] = (item.copy(), now)
        self.known_threats = {key: value for key, value in self.known_threats.items()
                              if now - value[1] <= 2.0 and health.get(key, {}).get('alive', True)}
        for item in visible:
            if item['type'] == 'powerup':
                data = item.get('data', {})
                key = data.get('id', (item['x'], item['y'], data.get('type')))
                self.pickups[key] = (item, now)
        # Only remember observed pickups, and remove ones collected since then.
        if 'powerUps' in grid:
            remaining = {(math.floor(p['x']), math.floor(p['y'])) for p in grid['powerUps']}
            self.pickups = {key: value for key, value in self.pickups.items()
                            if (math.floor(value[0]['x']), math.floor(value[0]['y'])) in remaining}
        if status['hp'] < self.last_hp and game_state:
            # Use the observable shot trail that hit us, not hidden tank locations.
            shooters = {event['data'].get('shooter') for event in game_state.get('events', [])
                        if event['type'] == 'hit' and event['data'].get('target') == bot.bot_id}
            for shot in game_state.get('projectiles', []):
                if (shot.get('hitType') == 'tank' and shot.get('path')
                        and shot.get('tankId') != bot.bot_id
                        and (shot.get('tankId') in shooters
                             or distance(pos, shot['hitPosition']) < 0.75)):
                    origin = shot['path'][0]
                    self.incoming_threat = {**origin, 'distance': distance(pos, origin)}
                    self.known_threats[shot.get('tankId')] = (self.incoming_threat.copy(), now)
                    self.incoming_until = now + 1.0
        self.last_hp = status['hp']
        if enemy:
            self.last_enemy, self.enemy_seen_at = enemy.copy(), now
        remembered = None
        if not enemy and self.last_enemy and now - self.enemy_seen_at < ENEMY_MEMORY_SECONDS:
            remembered = {**self.last_enemy, 'distance': distance(pos, self.last_enemy)}
        incoming = None
        if self.incoming_threat and now < self.incoming_until:
            incoming = {**self.incoming_threat, 'distance': distance(pos, self.incoming_threat)}
        target = enemy if enemy and enemy['distance'] <= SHOT_RANGE else incoming or enemy or remembered
        fired = False
        if target and target['distance'] <= SHOT_RANGE:
            self.sweep_angle = None
            angle = bot.calculate_angle(pos['x'], pos['y'], target['x'], target['y'])
            bot.aim_turret(angle)
            absolute = (status['chassisRotation'] + status['turretRotation']) % 360
            # A close tank occupies more degrees of the turret's view. Keep the
            # firing cone within its hit radius instead of demanding 2 degrees.
            tolerance = max(FIRE_ALIGNMENT_TOLERANCE, min(6.0, math.degrees(math.atan2(0.4, target['distance']))))
            if (enemy and enemy['distance'] <= SHOT_RANGE and routes.clear_shot(enemy)
                    and abs(bot.angle_difference(absolute, angle)) <= tolerance
                    and status['fireCooldownRemaining'] <= 0):
                fired = bot.fire()
        else:
            self.sweep(bot, status)
        pickup = self.choose_pickup(routes, status, target, now)
        # Don't detour for buffs while critically wounded or at point-blank range.
        finishing = target and target.get('hp', 100) <= 25 and target.get('shield', 0) <= 0
        urgent_combat = target and (target['distance'] < 4 or status['hp'] <= 30 or finishing)
        healing = pickup is not None and any(
            (math.floor(item['x']), math.floor(item['y'])) == pickup
            and item.get('data', {}).get('type') == 'health'
            for item, _ in self.pickups.values())
        if pickup is not None and (not urgent_combat or (healing and status["hp"] <= 30)):
            self.mode, destination = 'collecting', pickup
        elif target:
            self.mode = 'combat'
            destination = self.combat_destination(routes, target, status, now)
        else:
            destination = self.idle_destination(routes)
        self.navigate(bot, routes, destination, status, fired)


def snapshot_observation(state, tank_id):
    own = next((tank for tank in state.get('tanks', []) if tank['id'] == tank_id), None)
    view = state.get('visibility', {}).get(tank_id)
    if own is None or view is None:
        return None
    cells = set(view['visibleCells'])
    def visible(item):
        return f"{math.floor(item['x'])},{math.floor(item['y'])}" in cells
    entities = [{'type': 'tank', 'x': tank['x'], 'y': tank['y'], 'data': {'id': tank['id']}}
                for tank in state['tanks'] if tank['id'] != tank_id and tank['alive'] and visible(tank)]
    entities.extend({'type': 'powerup', 'x': item['x'], 'y': item['y'], 'data': item}
                    for item in state['grid'].get('powerUps', []) if visible(item))
    scan = {'tankId': tank_id, 'position': {'x': own['x'], 'y': own['y']}, 'visible': entities}
    status = {'tankId': tank_id, **own, 'score': state.get('score', {}).get(tank_id, 0)}
    return scan, status


def run_battle_loop(bot):
    """Use map terrain for navigation, and tank scans for enemy information."""
    strategy = BattleStrategy()
    last_round = None
    last_tick = None
    while True:
        try:
            loop_started = time.monotonic()
            state = bot.game_state()
            grid = state['grid']
            round_id = (state.get('gameId'), state.get('round'), grid['width'], grid['height'])
            if round_id != last_round:
                strategy.reset()
                last_tick = None
                last_round = round_id
            bot.grid_width, bot.grid_height = grid['width'], grid['height']
            if state.get('status') != 'running':
                strategy.reset()
                time.sleep(0.5)
                continue
            tick = state.get('tick')
            if tick is not None and tick == last_tick:
                time.sleep(0.01)
                continue
            last_tick = tick
            observation = snapshot_observation(state, bot.bot_id)
            scan, status = observation if observation is not None else (bot.scan(), bot.get_status())
            if not scan or not status or not status.get('alive', False):
                strategy.reset()
                time.sleep(0.5)
                continue
            strategy.step(bot, grid, scan, status, time.monotonic(), state)
            # Include planning/HTTP time in the 100 ms budget on large maps.
            time.sleep(max(0.01, 0.1 - (time.monotonic() - loop_started)))
        except KeyboardInterrupt:
            print('\nBot shutting down. GG!')
            break
        except Exception as exc:
            print(f'Error: {exc}')
            time.sleep(1)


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
