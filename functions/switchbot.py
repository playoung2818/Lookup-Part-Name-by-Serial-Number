"""SwitchBot Hub 2 readings: signed API v1.1 client, background recorder and chart data.

API: https://github.com/OpenWonderLabs/SwitchBotAPI. Every request is signed with
HMAC-SHA256(token + t + nonce, secret). The Hub 2 status has humidity (%), temperature (C)
and lightLevel (1-20). There is no history endpoint, so the app records a reading every
SWITCHBOT_POLL_SECONDS (default 300 = 288 of the 10,000 calls allowed per day) into the
climate_readings table. Credentials come from .env (SWITCHBOT_TOKEN, SWITCHBOT_SECRET).
"""
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import logging
import os
import threading
import time
import uuid

import requests
from sqlalchemy import MetaData, Table, insert, select

log = logging.getLogger(__name__)
API = 'https://api.switch-bot.com/v1.1'
RANGES = {'24h': (timedelta(hours=24), None), '7d': (timedelta(days=7), 1800), '30d': (timedelta(days=30), 3 * 3600)}


class SwitchBotError(RuntimeError):
    pass


def signed_headers(token, secret, now_ms=None, nonce=None):
    t = str(now_ms if now_ms is not None else int(time.time() * 1000))
    nonce = nonce or str(uuid.uuid4())
    digest = hmac.new(secret.encode(), f'{token}{t}{nonce}'.encode(), hashlib.sha256).digest()
    return {'Authorization': token, 'sign': base64.b64encode(digest).decode(), 't': t, 'nonce': nonce,
            'Content-Type': 'application/json; charset=utf8'}


def api_get(path, token, secret, session=requests):
    response = session.get(API + path, headers=signed_headers(token, secret), timeout=15)
    if response.status_code != 200:
        raise SwitchBotError(f'SwitchBot HTTP {response.status_code}')
    data = response.json()
    if data.get('statusCode') != 100:
        raise SwitchBotError(f"SwitchBot status {data.get('statusCode')}: {data.get('message')}")
    return data.get('body') or {}


def api_post(path, body, token, secret, session=requests):
    response = session.post(API + path, headers=signed_headers(token, secret), json=body, timeout=15)
    if response.status_code != 200:
        raise SwitchBotError(f'SwitchBot HTTP {response.status_code}')
    data = response.json()
    if data.get('statusCode') != 100:
        raise SwitchBotError(f"SwitchBot status {data.get('statusCode')}: {data.get('message')}")
    return data.get('body') or {}


def find_device(token, secret, device_type, device_id='', session=requests):
    """The configured device, or the first device of `device_type` on the account."""
    devices = api_get('/devices', token, secret, session).get('deviceList', [])
    found = [d for d in devices if d.get('deviceType') == device_type and (not device_id or d.get('deviceId') == device_id)]
    if not found:
        raise SwitchBotError(f'No {device_type} found on this SwitchBot account.')
    return {'id': found[0]['deviceId'], 'name': found[0].get('deviceName') or device_type}


def find_hub2(token, secret, device_id='', session=requests):
    return find_device(token, secret, 'Hub 2', device_id, session)


def read_hub2(device_id, token, secret, session=requests):
    body = api_get(f'/devices/{device_id}/status', token, secret, session)
    humidity = body.get('humidity')
    if not isinstance(humidity, (int, float)) or not 0 <= humidity <= 100:
        raise SwitchBotError('Hub 2 returned no valid humidity.')
    temperature = body.get('temperature')
    light = body.get('lightLevel')
    return {'humidity': int(round(humidity)),
            'temperature': float(temperature) if isinstance(temperature, (int, float)) else None,
            'light_level': int(light) if isinstance(light, (int, float)) else None}


def readings_table(engine):
    # Reflection only: the table is created by scripts/climate_readings.sql (approved DDL).
    return Table('climate_readings', MetaData(), autoload_with=engine)


def record_once(engine, token, secret, device, session=requests, now=None, reading=None):
    reading = reading or read_hub2(device['id'], token, secret, session)
    row = dict(reading, device_id=device['id'], device_name=device['name'],
               recorded_at=now or datetime.now(timezone.utc).replace(microsecond=0))
    with engine.begin() as connection:
        connection.execute(insert(readings_table(engine)).values(**row))
    return row


def as_utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


MIN_ZOOM = timedelta(minutes=30)


def bucket_for(span):
    """Averaging bucket (seconds) for a window: raw up to 36 h, 30 min up to 10 days, else 3 h."""
    return None if span <= timedelta(hours=36) else 1800 if span <= timedelta(days=10) else 3 * 3600


def zoom_window(start, end, now):
    """Clamp a zoom window to the last 30 days and at least MIN_ZOOM long."""
    start, end = as_utc(start), min(as_utc(end), now)
    start = max(start, now - RANGES['30d'][0])
    if end - start < MIN_ZOOM:
        start = end - MIN_ZOOM
    return start, end


def chart_data(engine, range_key='24h', now=None, ok_range=(40, 80), start=None, end=None):
    """Latest reading plus points for the chart; 7d/30d are averaged into buckets.

    With start and end (a zoomed-in window) the points cover that window, at a
    resolution chosen from its length."""
    now = now or datetime.now(timezone.utc)
    if start is not None and end is not None:
        start, end = zoom_window(start, end, now)
        bucket = bucket_for(end - start)
    else:
        span, bucket = RANGES.get(range_key, RANGES['24h'])
        start, end = now - span, now
    table = readings_table(engine)
    with engine.connect() as connection:
        latest = connection.execute(select(table).order_by(table.c.recorded_at.desc()).limit(1)).mappings().first()
        rows = connection.execute(select(table.c.recorded_at, table.c.humidity, table.c.temperature)
                                  .where(table.c.recorded_at > start, table.c.recorded_at <= end)
                                  .order_by(table.c.recorded_at)).all()
    points = [(as_utc(at), humidity, temperature) for at, humidity, temperature in rows]
    if bucket:
        groups = {}
        for at, humidity, temperature in points:
            key = int(at.timestamp()) // bucket * bucket
            groups.setdefault(key, []).append((humidity, temperature))
        points = [(datetime.fromtimestamp(key + bucket / 2, timezone.utc),
                   round(sum(h for h, _ in values) / len(values), 1),
                   round(sum(t for _, t in values if t is not None) / max(1, sum(t is not None for _, t in values)), 1)
                   if any(t is not None for _, t in values) else None)
                  for key, values in sorted(groups.items())]
    low, high = ok_range
    result = {'range': range_key if range_key in RANGES else '24h', 'ok_range': [low, high],
              'start': start.isoformat(), 'end': end.isoformat(), 'bucket_seconds': bucket,
              'points': [{'t': at.isoformat(), 'humidity': h, 'temperature': t} for at, h, t in points],
              'latest': None}
    if latest:
        at = as_utc(latest['recorded_at'])
        result['latest'] = {'humidity': latest['humidity'], 'temperature': latest['temperature'],
                            'light_level': latest['light_level'], 'device': latest['device_name'],
                            't': at.isoformat(), 'age_seconds': int((now - at).total_seconds()),
                            'in_range': low <= latest['humidity'] <= high}
    return result


# Evaporative Humidifier (deviceType Humidifier2). The public API has no water level.
HUMIDIFIER_MODES = {1: 'Level 4', 2: 'Level 3', 3: 'Level 2', 4: 'Level 1', 5: 'Target humidity',
                    6: 'Sleep', 7: 'Auto', 8: 'Drying'}


def parse_humidifier(body, name):
    filter_info = body.get('filterElement') or {}
    mode = body.get('mode')
    power = str(body.get('power') or '').lower()
    return {'device': name, 'power': power if power in ('on', 'off') else 'unknown',
            'mode': mode, 'mode_name': HUMIDIFIER_MODES.get(mode, 'Unknown'),
            'humidity': body.get('humidity'), 'drying': bool(body.get('drying')),
            'child_lock': bool(body.get('childLock')),
            'filter_used_hours': filter_info.get('usedHours'), 'filter_life_hours': filter_info.get('effectiveUsageHours'),
            'version': body.get('version')}


def humidifier_command(action, mode=None, target=None):
    """Validated SwitchBot command body for on / off / mode. Raises ValueError."""
    if action == 'on':
        return {'command': 'turnOn', 'parameter': 'default', 'commandType': 'command'}
    if action == 'off':
        return {'command': 'turnOff', 'parameter': 'default', 'commandType': 'command'}
    if action != 'mode':
        raise ValueError('Unknown humidifier action.')
    if type(mode) is not int or mode not in HUMIDIFIER_MODES:
        raise ValueError('Choose a valid humidifier mode.')
    parameter = {'mode': mode}
    if mode == 5 or target is not None:
        if type(target) is not int or not 0 <= target <= 100:
            raise ValueError('Target humidity must be a whole number from 0 to 100.')
        parameter['targetHumidify'] = target
    return {'command': 'setMode', 'parameter': parameter, 'commandType': 'command'}


class Humidifier:
    """Cached status (one SwitchBot call per `ttl` seconds, however many pages are open)
    and rate-limited commands."""

    def __init__(self, token, secret, device_id='', ttl=60, min_command_gap=3, session=requests):
        self.token, self.secret, self.device_id, self.session = token, secret, device_id, session
        self.ttl, self.min_command_gap = ttl, min_command_gap
        self.device, self._cached, self._cached_at, self._last_command = None, None, 0.0, 0.0
        self._lock = threading.Lock()

    def _device(self):
        if self.device is None:
            self.device = find_device(self.token, self.secret, 'Humidifier2', self.device_id, self.session)
        return self.device

    def status(self, force=False):
        with self._lock:
            if not force and self._cached and time.monotonic() - self._cached_at < self.ttl:
                return self._cached
            device = self._device()
            body = api_get(f"/devices/{device['id']}/status", self.token, self.secret, self.session)
            self._cached = dict(parse_humidifier(body, device['name']),
                                fetched_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat())
            self._cached_at = time.monotonic()
            return self._cached

    def command(self, action, mode=None, target=None):
        body = humidifier_command(action, mode, target)
        with self._lock:
            wait = self.min_command_gap - (time.monotonic() - self._last_command)
            if wait > 0:
                raise ValueError(f'Please wait {wait:.0f} s before sending another command.')
            device = self._device()
            api_post(f"/devices/{device['id']}/commands", body, self.token, self.secret, self.session)
            self._last_command = time.monotonic()
            self._cached = None  # next status call reads the device again
        return body


WEEKDAY_NAMES = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')


def parse_days(value, default=(5, 6)):
    """'sat,sun' -> (5, 6) (Monday = 0). Blank or invalid -> default; 'none' -> ()."""
    text = str(value or '').strip().lower()
    if not text:
        return default
    if text == 'none':
        return ()
    names = [part.strip()[:3] for part in text.split(',') if part.strip()]
    if not names or any(name not in WEEKDAY_NAMES for name in names):
        return default
    return tuple(sorted({WEEKDAY_NAMES.index(name) for name in names}))


def turn_on(humidifier, target=None):
    """Power on, then Target-humidity mode at `target` (the last mode may be Drying)."""
    humidifier.command('on')
    if target is not None:
        time.sleep(humidifier.min_command_gap + 0.5)  # one command per few seconds
        humidifier.command('mode', 5, target)


def keep_on_options(config):
    """Humidifier rules from the app configuration (.env). Shared by KeepOn and the homepage."""
    days = parse_days(config.get('HUMIDIFIER_BACKUP_DAYS', 'sat,sun'))
    target = parse_target(config.get('HUMIDIFIER_TARGET'))
    on_below = parse_target(config.get('HUMIDIFIER_BACKUP_ON_BELOW', 42)) or 42
    off_at = parse_target(config.get('HUMIDIFIER_BACKUP_OFF_AT'))
    off_at = max(off_at if off_at is not None else target if target is not None else 45, on_below + 1)
    try:
        hold_minutes = max(5, min(24 * 60, int(config.get('HUMIDIFIER_MANUAL_HOLD_MINUTES', 60))))
    except (TypeError, ValueError):
        hold_minutes = 60
    # 'none' turns weekend mode off by default; the homepage switch then uses Saturday and Sunday.
    return {'backup_days': days or (5, 6), 'weekend_mode_default': bool(days), 'target': target,
            'on_below': on_below, 'off_at': off_at, 'hold_minutes': hold_minutes}


class ControlState:
    """Choices made on the homepage: weekend mode on/off and a manual on/off that pauses
    automatic control until `hold_until`. Saved in a small JSON file so a restart keeps them."""

    def __init__(self, path=None, weekend_mode=True, clock=None):
        self.path, self.clock = path, clock or (lambda: datetime.now(timezone.utc))
        self.weekend_mode, self.hold_action, self.hold_until = weekend_mode, None, None
        self._lock = threading.Lock()
        self._load()

    def _load(self):
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding='utf-8') as handle:
                saved = json.load(handle)
            if isinstance(saved.get('weekend_mode'), bool):
                self.weekend_mode = saved['weekend_mode']
            if saved.get('hold_action') in ('on', 'off') and saved.get('hold_until'):
                self.hold_action = saved['hold_action']
                self.hold_until = as_utc(datetime.fromisoformat(saved['hold_until']))
        except (OSError, ValueError, TypeError, AttributeError) as error:
            log.warning('Humidifier control file not read (%s); using defaults.', error)

    def _save(self):
        if not self.path:
            return
        data = {'weekend_mode': self.weekend_mode, 'hold_action': self.hold_action,
                'hold_until': self.hold_until.isoformat() if self.hold_until else None}
        os.makedirs(os.path.dirname(self.path) or '.', exist_ok=True)
        temporary = self.path + '.tmp'
        with open(temporary, 'w', encoding='utf-8') as handle:
            json.dump(data, handle)
        os.replace(temporary, self.path)

    def set_weekend_mode(self, enabled):
        with self._lock:
            self.weekend_mode = bool(enabled)
            self._save()

    def hold(self, action, minutes):
        with self._lock:
            self.hold_action = action
            self.hold_until = self.clock().replace(microsecond=0) + timedelta(minutes=minutes)
            self._save()

    def clear_hold(self):
        with self._lock:
            self.hold_action = self.hold_until = None
            self._save()

    def held(self):
        """'on' or 'off' while a manual choice pauses automatic control, else None."""
        if self.hold_until is not None and self.clock() >= self.hold_until:
            self.clear_hold()
        return self.hold_action

    def snapshot(self):
        action = self.held()
        return {'weekend_mode': self.weekend_mode,
                'hold': {'action': action, 'until': self.hold_until.isoformat()} if action else None}


class KeepOn:
    """Run the humidifier from every Hub 2 reading (every 5 minutes).

    Weekdays: if it is OFF, turn it back on in Target-humidity mode.
    Backup days (default Saturday and Sunday): the always-on backup humidifier does the work.
    The SwitchBot stays OFF and only runs as a top-up: ON when the room is below `on_below`
    (42 %), OFF again at `off_at` (default: the target) or above. With no Hub 2 reading it
    changes nothing on backup days.

    `state` (a ControlState from the homepage) can turn weekend mode off, and a manual on/off
    there pauses these rules until its hold ends. A manual OFF ends early if the room drops
    below `on_below`.

    Leaves it alone while it is drying its filter. Every change is logged.
    Pause with HUMIDIFIER_KEEP_ON=0 in .env.
    """

    def __init__(self, humidifier, target=None, backup_days=(5, 6), on_below=42, off_at=None, clock=datetime.now,
                 state=None):
        self.humidifier, self.target, self.backup_days, self.clock = humidifier, target, tuple(backup_days), clock
        self.on_below, self.state = on_below, state
        self.off_at = max(off_at if off_at is not None else target if target is not None else 45, on_below + 1)

    def is_backup_day(self):
        if self.state is not None and not self.state.weekend_mode:
            return False
        return self.clock().weekday() in self.backup_days  # local time of the server

    def _turn_on(self, status, reason):
        turn_on(self.humidifier, self.target)
        action = 'turned it ON'
        if self.target is not None:
            action += f' in Target humidity mode at {self.target} %'
        log.warning('%s (last mode: %s); %s', reason, status['mode_name'], action)
        return action

    def check(self, humidity=None):
        """`humidity` is the Hub 2 reading just taken (None if the reading failed)."""
        held = self.state.held() if self.state is not None else None
        if held == 'off' and humidity is not None and humidity < self.on_below:
            self.state.clear_hold()
            log.warning('Manual OFF ended early: room at %s %% (below %s %%); automatic control is back',
                        humidity, self.on_below)
        elif held:
            return None
        status = self.humidifier.status(force=True)
        if status['drying']:
            return None
        if not self.is_backup_day():
            if status['power'] != 'off':
                return None
            return self._turn_on(status, 'Keep-on: humidifier was OFF')
        if humidity is None:
            return None
        if status['power'] == 'off' and humidity < self.on_below:
            return self._turn_on(status, f'Backup day: room at {humidity} % (below {self.on_below} %)')
        if status['power'] == 'on' and humidity >= self.off_at:
            self.humidifier.command('off')
            log.warning('Backup day: room at %s %% (%s %% or more); turned the humidifier OFF, '
                        'the backup humidifier carries the room', humidity, self.off_at)
            return 'turned it OFF'
        return None


def parse_target(value):
    """HUMIDIFIER_TARGET from .env as an int 0-100, or None."""
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if 0 <= number <= 100 else None


class Recorder:
    """Background thread in the serving process. Never raises; logs and retries."""

    def __init__(self, engine, token, secret, interval=300, device_id='', keeper=None):
        self.engine, self.token, self.secret = engine, token, secret
        self.interval, self.device_id = max(60, int(interval)), device_id
        self.keeper = keeper  # optional KeepOn, checked with every reading
        self.device = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._last_reading = float('-inf')  # monotonic time of the last successful reading

    def tick(self):
        with self._lock:  # the timer and the Refresh button never read at the same time
            humidity = None
            try:
                if self.device is None:
                    self.device = find_hub2(self.token, self.secret, self.device_id)
                reading = read_hub2(self.device['id'], self.token, self.secret)
                humidity = reading['humidity']  # the humidifier check uses it even if saving fails
                record_once(self.engine, self.token, self.secret, self.device, reading=reading)
                self._last_reading = time.monotonic()
                recorded = True
            except Exception as error:  # network, SwitchBot or database problem: try again next interval
                log.warning('Hub 2 reading not recorded: %s', error)
                recorded = False
            if self.keeper is not None:
                try:
                    self.keeper.check(humidity)
                except Exception as error:
                    log.warning('Keep-on check failed: %s', error)
            return recorded

    def refresh(self, min_gap=60):
        """Refresh button: take a reading now, at most once per `min_gap` seconds."""
        if time.monotonic() - self._last_reading < min_gap:
            return False
        return self.tick()

    def run(self):
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(self.interval)

    def start(self):
        threading.Thread(target=self.run, name='hub2-recorder', daemon=True).start()
        return self
