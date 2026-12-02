"""Offline strategy regressions: python3 -m unittest my_bot.test_first."""
import math
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

from my_bot.first import BattleStrategy, RouteMap, TankBot, rank_powerup, run_battle_loop


def make_grid(width=20, height=20):
    return {'width': width, 'height': height,
            'cells': [[0] * width for _ in range(height)],
            'elevation': [[1] * width for _ in range(height)]}


def status(**changes):
    return {'alive': True, 'hp': 100, 'effects': {}, 'chassisRotation': 0,
            'turretRotation': 0, 'fireCooldownRemaining': 0, **changes}


def entity(kind, x, y, **data):
    return {'type': kind, 'x': x, 'y': y, 'data': data}


class StrategyTests(unittest.TestCase):
    def setUp(self):
        self.bot = TankBot('Test')
        for name in ('move', 'rotate_chassis', 'aim_turret', 'fire'):
            setattr(self.bot, name, Mock(return_value=True))
        self.strategy = BattleStrategy()
        self.grid = make_grid()
        self.pos = {'x': 5.5, 'y': 5.5}

    def step(self, visible=(), own=None, now=1):
        self.strategy.step(self.bot, self.grid,
                           {'position': self.pos, 'visible': list(visible)}, own or status(), now)

    def test_collect_and_aim_independently_once(self):
        self.step([entity('tank', 12.5, 5.5), entity('powerup', 5, 2, type='shield')],
                  status(turretRotation=90))
        self.bot.aim_turret.assert_called_once_with(90)
        self.bot.fire.assert_called_once()
        self.bot.move.assert_called_once_with('forward')
        self.bot.rotate_chassis.assert_not_called()
        self.assertEqual(self.strategy.mode, 'collecting')

    def test_turn_to_pickup_without_overwriting_enemy_aim(self):
        self.step([entity('tank', 5.5, 12.5), entity('powerup', 8, 5, type='shield')])
        self.bot.aim_turret.assert_called_once_with(180)
        self.bot.rotate_chassis.assert_called_once_with('right')
        self.bot.fire.assert_not_called()

    def test_shots_require_range_alignment_and_cooldown(self):
        self.grid = make_grid(50, 30)
        cases = [(14, 90, 0, True), (16, 90, 0, False),
                 (10, 70, 0, False), (10, 90, 0.2, False)]
        for dist, angle, cooldown, expected in cases:
            with self.subTest(dist=dist, angle=angle, cooldown=cooldown):
                self.bot.fire.reset_mock()
                self.step([entity('tank', self.pos['x'] + dist, self.pos['y'])],
                          status(turretRotation=angle, fireCooldownRemaining=cooldown))
                self.assertEqual(self.bot.fire.called, expected)

    def test_relative_turret_angle_wrap(self):
        self.step([entity('tank', 5.5, 1.5)], status(chassisRotation=90, turretRotation=269))
        self.bot.fire.assert_called_once()
        self.bot.rotate_chassis.assert_not_called()

    def test_obstacle_or_higher_terrain_blocks_shots(self):
        for key, value in [('cells', 1), ('elevation', 2)]:
            with self.subTest(key=key):
                self.grid = make_grid()
                self.grid[key][3][5] = value
                self.bot.fire.reset_mock()
                self.step([entity('tank', 5.5, 1.5)])
                self.bot.fire.assert_not_called()

    def test_powerup_utility(self):
        health = entity('powerup', 0, 0, type='health')
        shield = entity('powerup', 0, 0, type='shield')
        self.assertEqual(rank_powerup(health, status(), None, 1), 0)
        self.assertGreater(rank_powerup(health, status(hp=20), None, 3),
                           rank_powerup(shield, status(hp=20), None, 1))
        self.assertEqual(rank_powerup(shield, status(effects={'shield': 8}), None, 1), 0)
        self.assertGreater(rank_powerup(shield, status(), None, 1),
                           rank_powerup(shield, status(), None, 8))

    def test_full_health_ignores_health_and_camps(self):
        self.grid['elevation'][5][5] = 2
        self.step([entity('powerup', 6, 5, type='health')])
        self.assertEqual(self.strategy.mode, 'camping')
        self.bot.move.assert_not_called()

    def test_distant_enemy_prioritizes_useful_nearby_pickup(self):
        self.grid = make_grid(50, 20)
        self.step([entity('tank', 25.5, 5.5), entity('powerup', 5, 2, type='rapidfire')])
        self.assertEqual(self.strategy.mode, 'collecting')
        self.bot.fire.assert_not_called()

    def test_distant_enemy_without_pickup_is_approached(self):
        self.grid = make_grid(50, 20)
        self.step([entity('tank', 25.5, 5.5)])
        self.assertEqual(self.strategy.mode, 'combat')
        self.assertGreater(self.strategy.route[-1]['x'], self.pos['x'])

    def test_retreat_moves_away_from_enemy(self):
        routes = RouteMap(self.grid, self.pos)
        enemy = {'x': 7.5, 'y': 5.5, 'distance': 2}
        destination = self.strategy.combat_destination(routes, enemy, status())
        self.assertLess(routes.point(destination)['x'], self.pos['x'])
        self.strategy.navigate(self.bot, routes, destination, status(chassisRotation=90), False)
        self.bot.move.assert_called_once_with('backward')

    def test_midrange_circles_enemy(self):
        routes = RouteMap(self.grid, self.pos)
        enemy = {'x': 13.5, 'y': 5.5, 'distance': 8}
        destination = routes.point(self.strategy.combat_destination(routes, enemy, status()))
        self.assertNotEqual(destination['y'], self.pos['y'])
        self.assertGreater(math.hypot(destination['x'] - enemy['x'], destination['y'] - enemy['y']), 6)

    def test_sweep_advances_after_alignment_and_survives_wrap(self):
        self.step(own=status(turretRotation=350))
        self.bot.aim_turret.assert_called_with(20)
        self.step(own=status(turretRotation=0), now=1.1)
        self.bot.aim_turret.assert_called_with(20)
        self.step(own=status(turretRotation=20), now=1.2)
        self.bot.aim_turret.assert_called_with(50)

    def test_enemy_memory_expires_and_never_fires_blind(self):
        self.step([entity('tank', 5.5, 1.5)])
        self.bot.fire.reset_mock()
        self.step(now=1.5)
        self.assertEqual(self.strategy.mode, 'combat')
        self.bot.fire.assert_not_called()
        self.step(now=3)
        self.assertNotEqual(self.strategy.mode, 'combat')

    def test_camping_stays_still_until_pickup_or_enemy(self):
        self.grid['elevation'][5][5] = 2
        for i in range(30):
            self.step(now=i)
        self.assertEqual(self.strategy.mode, 'camping')
        self.bot.move.assert_not_called()
        self.bot.rotate_chassis.assert_not_called()
        self.step([entity('powerup', 5, 2, type='shield')], now=31)
        self.assertEqual(self.strategy.mode, 'collecting')

    def test_remembers_pickup_while_sweeping_and_discards_collected(self):
        self.grid['powerUps'] = [{'x': 5, 'y': 2}]
        self.step([entity('powerup', 5, 2, type='shield', id='p1')])
        self.step(now=2)
        self.assertEqual(self.strategy.mode, 'collecting')
        self.grid['powerUps'] = []
        self.step(now=3)
        self.assertFalse(self.strategy.pickups)

    def test_no_hill_falls_back_to_reachable_patrol(self):
        self.step()
        self.assertEqual(self.strategy.mode, 'patrol')
        self.assertTrue(self.strategy.route)


class RouteTests(unittest.TestCase):
    def test_detours_through_gap_without_corner_cutting(self):
        grid = make_grid(12, 8)
        for y in range(6):
            grid['cells'][y][5] = 1
        routes = RouteMap(grid, {'x': 2.5, 'y': 2.5})
        path = routes.route((9, 2))
        self.assertTrue(path)
        self.assertTrue(any(point['y'] >= 6.5 for point in path))
        for a, b in zip([routes.position] + path, path):
            self.assertTrue(routes.clear_segment(a, b))

    def test_unreachable_hill_is_ignored_and_y_x_indexing(self):
        grid = make_grid(12, 8)
        for y in range(8):
            grid['cells'][y][5] = 1
        grid['elevation'][2][7] = 2
        grid['elevation'][6][2] = 2
        routes = RouteMap(grid, {'x': 2.5, 'y': 2.5})
        self.assertFalse(routes.route((7, 2)))
        strategy = BattleStrategy()
        self.assertEqual(strategy.idle_destination(routes), (2, 6))

    def test_follow_route_simulation_reaches_camp_on_all_map_sizes(self):
        for size, boosted in [(20, False), (30, True), (50, False)]:
            with self.subTest(size=size, boosted=boosted):
                grid = make_grid(size, size)
                for y in range(7):
                    grid['cells'][y][6] = 1
                grid['elevation'][3][9] = 2
                pos = {'x': 3.0, 'y': 3.0}
                own = status(effects={'speedBoost': 8} if boosted else {})
                bot, strategy = TankBot('Sim'), BattleStrategy()
                bot.aim_turret = Mock()
                bot.move = Mock()
                bot.rotate_chassis = Mock()
                for tick in range(600):
                    bot.move.reset_mock()
                    bot.rotate_chassis.reset_mock()
                    strategy.step(bot, grid, {'position': pos, 'visible': []}, own, tick / 10)
                    if strategy.mode == 'camping':
                        break
                    if bot.rotate_chassis.called:
                        sign = 1 if bot.rotate_chassis.call_args.args[0] == 'right' else -1
                        own['chassisRotation'] = (own['chassisRotation'] + sign * 12) % 360
                    if bot.move.called:
                        sign = 1 if bot.move.call_args.args[0] == 'forward' else -1
                        step = 0.45 if boosted else 0.3
                        angle = math.radians(own['chassisRotation'] - 90)
                        end = {'x': pos['x'] + math.cos(angle) * step * sign,
                               'y': pos['y'] + math.sin(angle) * step * sign}
                        self.assertTrue(RouteMap(grid, pos).clear_segment(pos, end))
                        pos = end
                self.assertEqual(strategy.mode, 'camping', (pos, own, strategy.route))
                self.assertEqual((math.floor(pos['x']), math.floor(pos['y'])), (9, 3))


class LifecycleTests(unittest.TestCase):
    def test_non_running_states_send_no_commands(self):
        for state in ('waiting', 'stopped', 'finished'):
            bot = TankBot('Test')
            bot.scan = Mock()
            bot.game_state = Mock(return_value={'status': state, 'grid': make_grid(20, 50)})
            with patch('my_bot.first.time.sleep', side_effect=KeyboardInterrupt), redirect_stdout(StringIO()):
                run_battle_loop(bot)
            bot.scan.assert_not_called()
            self.assertEqual((bot.grid_width, bot.grid_height), (20, 50))

    def test_round_change_resets_strategy(self):
        bot = TankBot('Test')
        bot.game_state = Mock(side_effect=[
            {'status': 'running', 'round': 1, 'grid': make_grid()},
            {'status': 'running', 'round': 2, 'grid': make_grid()}, KeyboardInterrupt])
        bot.scan = Mock(return_value={'position': {'x': 2, 'y': 2}, 'visible': []})
        bot.get_status = Mock(return_value=status())
        with patch('my_bot.first.BattleStrategy') as cls, patch('my_bot.first.time.sleep'), redirect_stdout(StringIO()):
            run_battle_loop(bot)
        self.assertEqual(cls.return_value.reset.call_count, 2)
        self.assertEqual(cls.return_value.step.call_count, 2)


if __name__ == '__main__':
    unittest.main()
