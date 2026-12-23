"""Evaporative Humidifier: status parsing, command validation, caching, rate limit and routes.
SwitchBot is faked; no real device is contacted."""
from datetime import datetime, timedelta, timezone
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from app import create_app
from functions import switchbot

STATUS = {'version': 'V2.0', 'power': 'on', 'mode': 5, 'drying': False, 'childLock': False,
          'filterElement': {'effectiveUsageHours': 240, 'usedHours': 1}, 'humidity': 54, 'deviceType': 'Humidifier2'}


class Response:
    def __init__(self, data, status=200):
        self.data, self.status_code = data, status

    def json(self):
        return self.data


class FakeSession:
    def __init__(self):
        self.gets, self.posts = [], []

    def get(self, url, headers, timeout):
        self.gets.append(url)
        if url.endswith('/devices'):
            return Response({'statusCode': 100, 'body': {'deviceList': [
                {'deviceId': 'HUB2AE', 'deviceName': 'Hub 2 AE', 'deviceType': 'Hub 2'},
                {'deviceId': 'HUM640A', 'deviceName': 'Evaporative Humidifier 0A', 'deviceType': 'Humidifier2'}]}})
        return Response({'statusCode': 100, 'body': STATUS})

    def post(self, url, headers, json, timeout):
        self.posts.append((url, json))
        return Response({'statusCode': 100, 'body': {}, 'message': 'success'})


class HumidifierTests(unittest.TestCase):
    def test_parse_status(self):
        parsed = switchbot.parse_humidifier(STATUS, 'Evaporative Humidifier 0A')
        self.assertEqual((parsed['power'], parsed['mode_name'], parsed['humidity'], parsed['filter_used_hours'],
                          parsed['filter_life_hours']), ('on', 'Target humidity', 54, 1, 240))

    def test_command_validation(self):
        self.assertEqual(switchbot.humidifier_command('on')['command'], 'turnOn')
        self.assertEqual(switchbot.humidifier_command('off')['command'], 'turnOff')
        self.assertEqual(switchbot.humidifier_command('mode', 5, 60)['parameter'], {'mode': 5, 'targetHumidify': 60})
        self.assertEqual(switchbot.humidifier_command('mode', 7)['parameter'], {'mode': 7})
        for bad in (('mode', 9, None), ('mode', 5, None), ('mode', 5, 101), ('mode', '5', 60), ('explode', None, None)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                switchbot.humidifier_command(*bad)

    def test_status_is_cached_and_commands_are_rate_limited(self):
        session = FakeSession()
        humidifier = switchbot.Humidifier('t', 's', ttl=60, min_command_gap=3, session=session)
        humidifier.status(); humidifier.status()
        self.assertEqual(sum(url.endswith('/status') for url in session.gets), 1)       # cached
        humidifier.command('mode', 5, 55)
        self.assertEqual(session.posts[0], ('https://api.switch-bot.com/v1.1/devices/HUM640A/commands',
                                            {'command': 'setMode', 'parameter': {'mode': 5, 'targetHumidify': 55}, 'commandType': 'command'}))
        with self.assertRaisesRegex(ValueError, 'wait'):
            humidifier.command('off')
        self.assertEqual(len(session.posts), 1)
        humidifier.status()
        self.assertEqual(sum(url.endswith('/status') for url in session.gets), 2)       # re-read after a command


class FakeHumidifier:
    def __init__(self, power='off', mode=5, drying=False):
        self.state = {'power': power, 'mode': mode, 'mode_name': switchbot.HUMIDIFIER_MODES.get(mode), 'drying': drying}
        self.commands, self.min_command_gap = [], 0

    def status(self, force=False):
        return dict(self.state)

    def command(self, action, mode=None, target=None):
        self.commands.append((action, mode, target))


WEDNESDAY, SATURDAY, SUNDAY = datetime(2026, 12, 23, 10), datetime(2026, 12, 26, 10), datetime(2026, 12, 27, 3)


def keeper(humidifier, target=50, now=WEDNESDAY, **options):
    return switchbot.KeepOn(humidifier, target, clock=lambda: now, **options)


class KeepOnTests(unittest.TestCase):
    def test_off_is_turned_back_on_in_target_mode(self):
        humidifier = FakeHumidifier(power='off', mode=8)   # yesterday: off after drying
        with self.assertLogs('functions.switchbot', 'WARNING') as logs:
            keeper(humidifier).check(55)
        self.assertEqual(humidifier.commands, [('on', None, None), ('mode', 5, 50)])
        self.assertIn('Keep-on: humidifier was OFF (last mode: Drying)', logs.output[0])

    def test_on_or_drying_is_left_alone(self):
        for humidifier in (FakeHumidifier(power='on'), FakeHumidifier(power='off', drying=True)):
            self.assertIsNone(keeper(humidifier).check())
            self.assertEqual(humidifier.commands, [])

    def test_without_target_only_switches_on(self):
        humidifier = FakeHumidifier(power='off')
        with self.assertLogs('functions.switchbot', 'WARNING'):
            keeper(humidifier, None).check()
        self.assertEqual(humidifier.commands, [('on', None, None)])

    def test_backup_day_turns_it_off_while_the_room_is_fine(self):
        for day in (SATURDAY, SUNDAY):
            humidifier = FakeHumidifier(power='on')
            with self.assertLogs('functions.switchbot', 'WARNING') as logs:
                self.assertEqual(keeper(humidifier, 45, day).check(45), 'turned it OFF')
            self.assertEqual(humidifier.commands, [('off', None, None)])
            self.assertIn('backup humidifier carries the room', logs.output[0])

    def test_backup_day_turns_it_on_below_42_and_off_again_at_target(self):
        humidifier = FakeHumidifier(power='off')
        weekend = keeper(humidifier, 45, SATURDAY)
        for humidity in (50, 44, 42):                      # backup alone is enough: stay off
            self.assertIsNone(weekend.check(humidity))
        with self.assertLogs('functions.switchbot', 'WARNING') as logs:
            weekend.check(41)
        self.assertEqual(humidifier.commands, [('on', None, None), ('mode', 5, 45)])
        self.assertIn('Backup day: room at 41 % (below 42 %)', logs.output[0])
        humidifier.state['power'] = 'on'
        for humidity in (41, 43, 44):                      # between 42 and 45: keep topping up
            self.assertIsNone(weekend.check(humidity))
        with self.assertLogs('functions.switchbot', 'WARNING'):
            weekend.check(45)
        self.assertEqual(humidifier.commands[-1], ('off', None, None))

    def test_backup_day_without_a_reading_or_while_drying_changes_nothing(self):
        for humidifier, humidity in ((FakeHumidifier(power='on'), None), (FakeHumidifier(power='off'), None),
                                     (FakeHumidifier(power='on', drying=True), 60),
                                     (FakeHumidifier(power='off', drying=True), 30)):
            self.assertIsNone(keeper(humidifier, 45, SATURDAY).check(humidity))
            self.assertEqual(humidifier.commands, [])

    def test_monday_is_a_keep_on_day_again(self):
        humidifier = FakeHumidifier(power='off')
        with self.assertLogs('functions.switchbot', 'WARNING'):
            keeper(humidifier, 45, datetime(2026, 12, 28, 0, 1)).check(60)
        self.assertEqual(humidifier.commands[0], ('on', None, None))

    def test_off_threshold_defaults_and_options(self):
        self.assertEqual(keeper(FakeHumidifier(), 45).off_at, 45)
        self.assertEqual(keeper(FakeHumidifier(), None).off_at, 45)
        self.assertEqual(keeper(FakeHumidifier(), 45, off_at=48).off_at, 48)
        self.assertEqual(keeper(FakeHumidifier(), 40).off_at, 43)          # never at or below the ON point
        humidifier = FakeHumidifier(power='on')
        self.assertIsNone(keeper(humidifier, 45, SATURDAY, backup_days=()).check(60))  # backup days switched off
        self.assertEqual(humidifier.commands, [])

    def test_day_parsing(self):
        self.assertEqual([switchbot.parse_days(v) for v in ('sat,sun', ' Fri, Saturday ,sun', '', 'none', 'xyz', None)],
                         [(5, 6), (4, 5, 6), (5, 6), (), (5, 6), (5, 6)])

    def test_reading_reaches_the_check_even_if_saving_fails(self):
        humidifier = FakeHumidifier(power='on')
        recorder = switchbot.Recorder(None, 't', 's', keeper=keeper(humidifier, 45, SATURDAY))
        recorder.device = {'id': 'HUB2AE', 'name': 'Hub 2 AE'}
        with patch.object(switchbot, 'read_hub2', return_value={'humidity': 50, 'temperature': 22.0, 'light_level': 5}), \
             patch.object(switchbot, 'record_once', side_effect=RuntimeError('database down')), \
             self.assertLogs('functions.switchbot', 'WARNING'):
            self.assertFalse(recorder.tick())
        self.assertEqual(humidifier.commands, [('off', None, None)])

    def test_weekend_mode_off_keeps_it_on_at_weekends(self):
        humidifier = FakeHumidifier(power='off')
        state = switchbot.ControlState(weekend_mode=False)
        with self.assertLogs('functions.switchbot', 'WARNING') as logs:
            keeper(humidifier, 45, SATURDAY, state=state).check(60)
        self.assertEqual(humidifier.commands[0], ('on', None, None))
        self.assertIn('Keep-on', logs.output[0])

    def test_manual_hold_pauses_automatic_control(self):
        now = [datetime(2026, 12, 23, 20, tzinfo=timezone.utc)]
        state = switchbot.ControlState(clock=lambda: now[0])
        state.hold('off', 60)
        humidifier = FakeHumidifier(power='off')
        self.assertIsNone(keeper(humidifier, 45, WEDNESDAY, state=state).check(50))   # weekday, but held OFF
        self.assertEqual(humidifier.commands, [])
        now[0] += timedelta(minutes=61)                                                # hold over
        with self.assertLogs('functions.switchbot', 'WARNING'):
            keeper(humidifier, 45, WEDNESDAY, state=state).check(50)
        self.assertEqual(humidifier.commands[0], ('on', None, None))
        self.assertIsNone(state.held())

    def test_manual_off_ends_early_when_the_room_gets_dry(self):
        state = switchbot.ControlState()
        state.hold('off', 60)
        humidifier = FakeHumidifier(power='off')
        with self.assertLogs('functions.switchbot', 'WARNING') as logs:
            keeper(humidifier, 45, SATURDAY, state=state).check(41)
        self.assertIn('Manual OFF ended early', logs.output[0])
        self.assertEqual(humidifier.commands[0], ('on', None, None))
        state.hold('on', 60)                                                           # manual ON: kept at 60 %
        humidifier = FakeHumidifier(power='on')
        self.assertIsNone(keeper(humidifier, 45, SATURDAY, state=state).check(60))
        self.assertEqual(humidifier.commands, [])

    def test_control_state_is_saved_and_read_back(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'humidifier_control.json')
            state = switchbot.ControlState(path)
            state.set_weekend_mode(False)
            state.hold('on', 30)
            again = switchbot.ControlState(path, weekend_mode=True)
            self.assertEqual((again.weekend_mode, again.held()), (False, 'on'))
            with open(path, 'w') as handle:
                handle.write('not json')
            with self.assertLogs('functions.switchbot', 'WARNING'):
                self.assertTrue(switchbot.ControlState(path).weekend_mode)             # bad file: defaults

    def test_keep_on_options(self):
        options = switchbot.keep_on_options({'HUMIDIFIER_TARGET': '45'})
        self.assertEqual((options['backup_days'], options['weekend_mode_default'], options['on_below'], options['off_at'],
                          options['hold_minutes']), ((5, 6), True, 42, 45, 60))
        options = switchbot.keep_on_options({'HUMIDIFIER_BACKUP_DAYS': 'none', 'HUMIDIFIER_MANUAL_HOLD_MINUTES': 'x'})
        self.assertEqual((options['backup_days'], options['weekend_mode_default'], options['hold_minutes']), ((5, 6), False, 60))

    def test_target_parsing(self):
        self.assertEqual([switchbot.parse_target(v) for v in ('50', ' 60 ', '', 'abc', '120', None)], [50, 60, None, None, None, None])

    def test_every_reading_runs_the_check_even_if_the_reading_fails(self):
        humidifier = FakeHumidifier(power='off')
        recorder = switchbot.Recorder(None, 't', 's', keeper=keeper(humidifier))
        with patch.object(switchbot, 'find_hub2', side_effect=switchbot.SwitchBotError('offline')), \
             self.assertLogs('functions.switchbot', 'WARNING'):
            recorder.tick()
        self.assertEqual(humidifier.commands[0], ('on', None, None))


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app({'TESTING': True, 'SECRET_KEY': 'x', 'SQLALCHEMY_DATABASE_URI': 'sqlite://',
                               'SWITCHBOT_TOKEN': 't', 'SWITCHBOT_SECRET': 's', 'HUMIDIFIER_STATE_FILE': '',
                               'HUMIDIFIER_CONTROL_PASSWORD': '', 'HUMIDIFIER_TARGET': '45'})
        self.session = FakeSession()
        self.app.extensions['humidifier'] = switchbot.Humidifier('t', 's', min_command_gap=0, session=self.session)
        self.client = self.app.test_client()

    def test_status(self):
        body = self.client.get('/api/humidifier').json
        self.assertEqual((body['power'], body['mode'], body['device']), ('on', 5, 'Evaporative Humidifier 0A'))

    def test_status_includes_control_but_never_the_password(self):
        self.app.config['HUMIDIFIER_CONTROL_PASSWORD'] = 'secret-pw'
        response = self.client.get('/api/humidifier')
        control = response.json['control']
        self.assertEqual((control['enabled'], control['weekend_mode'], control['backup_days'], control['on_below'],
                          control['off_at'], control['hold']), (True, True, ['Sat', 'Sun'], 42, 45, None))
        self.assertNotIn('secret-pw', response.get_data(as_text=True))

    def test_old_post_route_is_still_closed(self):
        response = self.client.post('/api/humidifier', json={'action': 'off'})
        self.assertEqual(response.status_code, 405)
        self.assertEqual(self.session.posts, [])

    def test_controls_are_off_without_a_password(self):
        for url, body in (('/api/humidifier/power', {'action': 'off', 'password': ''}),
                          ('/api/humidifier/weekend-mode', {'enabled': False, 'password': ''})):
            self.assertEqual(self.client.post(url, json=body).status_code, 403)
        self.assertEqual(self.session.posts, [])

    def test_wrong_password_and_lockout(self):
        self.app.config['HUMIDIFIER_CONTROL_PASSWORD'] = 'pw'
        for _ in range(5):
            with self.assertLogs(self.app.logger, 'WARNING'):
                response = self.client.post('/api/humidifier/power', json={'action': 'off', 'password': 'nope'})
            self.assertEqual(response.status_code, 401)
        response = self.client.post('/api/humidifier/power', json={'action': 'off', 'password': 'pw'})
        self.assertEqual(response.status_code, 429)                                    # locked even with the right one
        self.assertEqual(self.client.post('/api/humidifier/power', data='action=off&password=pw').status_code, 415)
        self.assertEqual(self.session.posts, [])

    def test_turn_off_pauses_automatic_control_and_resume_ends_it(self):
        self.app.config['HUMIDIFIER_CONTROL_PASSWORD'] = 'pw'
        with self.assertLogs(self.app.logger, 'WARNING') as logs:
            response = self.client.post('/api/humidifier/power', json={'action': 'off', 'password': 'pw'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.session.posts[-1][1]['command'], 'turnOff')
        self.assertEqual(response.json['control']['hold']['action'], 'off')
        self.assertIn('automatic control paused until', logs.output[0])
        with self.assertLogs(self.app.logger, 'WARNING'):
            response = self.client.post('/api/humidifier/power', json={'action': 'auto', 'password': 'pw'})
        self.assertIsNone(response.json['control']['hold'])
        self.assertEqual(len(self.session.posts), 1)                                   # resume sends no command

    def test_turn_on_uses_target_mode(self):
        self.app.config['HUMIDIFIER_CONTROL_PASSWORD'] = 'pw'
        with patch.object(switchbot.time, 'sleep'), self.assertLogs(self.app.logger, 'WARNING'):
            response = self.client.post('/api/humidifier/power', json={'action': 'on', 'password': 'pw'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([body['command'] for _, body in self.session.posts], ['turnOn', 'setMode'])
        self.assertEqual(self.session.posts[1][1]['parameter'], {'mode': 5, 'targetHumidify': 45})
        self.assertEqual(self.client.post('/api/humidifier/power', json={'action': 'boom', 'password': 'pw'}).status_code, 400)

    def test_weekend_mode_switch(self):
        self.app.config['HUMIDIFIER_CONTROL_PASSWORD'] = 'pw'
        with self.assertLogs(self.app.logger, 'WARNING'):
            response = self.client.post('/api/humidifier/weekend-mode', json={'enabled': False, 'password': 'pw'})
        self.assertFalse(response.json['control']['weekend_mode'])
        self.assertFalse(self.app.extensions['humidifier_state'].weekend_mode)
        self.assertEqual(self.client.post('/api/humidifier/weekend-mode', json={'enabled': 'yes', 'password': 'pw'}).status_code, 400)
        self.assertEqual(self.session.posts, [])                                       # no SwitchBot command

    def test_not_configured_is_503(self):
        app = create_app({'TESTING': True, 'SQLALCHEMY_DATABASE_URI': 'sqlite://', 'SWITCHBOT_TOKEN': '', 'SWITCHBOT_SECRET': ''})
        self.assertEqual(app.test_client().get('/api/humidifier').status_code, 503)

    def test_homepage_shows_target_and_power_but_no_controls(self):
        self.app.config['HUMIDIFIER_TARGET'] = '60'
        html = self.client.get('/').get_data(as_text=True)
        self.assertNotIn('id="humidifier-panel"', html)
        self.assertNotIn('data-hum-action', html)                                     # no password: no buttons
        self.assertIn('<dt>Target</dt><dd>60 % RH</dd>', html)
        self.assertIn('id="climate-hum-power"', html)
        self.assertIn('id="climate-weekend"', html)
        self.app.config['HUMIDIFIER_CONTROL_PASSWORD'] = 'pw'
        html = self.client.get('/').get_data(as_text=True)
        self.assertIn('data-hum-action="power"', html)
        self.assertIn('id="hum-password"', html)
        self.assertNotIn('pw"', html.replace('autocomplete="current-password"', ''))
        self.app.config['HUMIDIFIER_TARGET'] = ''
        self.assertIn('Not set', self.client.get('/').get_data(as_text=True))

if __name__ == '__main__':
    unittest.main()
