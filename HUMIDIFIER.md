# Humidifier control on weekends

The goal is to keep the room humidity at 40 % RH or more at all times. The room has two humidifiers:

- The SwitchBot Evaporative Humidifier. The app can read its status and turn it on and off through the SwitchBot API.
- The backup humidifier. It has only a physical button, so the app cannot control it or read its status. A person turns it on for the weekend, and it runs until its tank is empty.

## Equipment

| Device | Model | Facts |
|---|---|---|
| Main humidifier | SwitchBot Evaporative Humidifier (API `deviceType` `Humidifier2`), [product page](https://us.switch-bot.com/products/switchbot-evaporative-humidifier?variant=47626371105001) | 4.5 L tank. Output by level: level 4 700 ml/h, level 3 500 ml/h, level 2 350 ml/h, level 1 200 ml/h. Rated area 20 to 30 m². Modes: Auto, Humidity (target), Sleep. The API does not report the water level. Filter life 240 hours. |
| Backup humidifier | Honeywell HWM445B Top Fill Warm Mist Humidifier (HWM440 series), [owner's manual](https://www.honeywellpluggedin.com/wp-content/uploads/hwm445_series_om_a004078r0_r7_14feb20-1.pdf) | 1.5 gallon (5.7 L) tank, up to 24 hours. Boils water, so it makes warm steam. Physical buttons only. Power on always starts at high output and the highest of 5 humidistat levels. The center cloud button switches between high and low output. The "−" and "+" drop buttons set the humidistat level. The manual gives no % value for the 5 levels. Shuts off when empty (reset light). |
| Sensor | SwitchBot Hub 2 | Humidity, temperature, and light level. Read every 5 minutes. |

The SwitchBot tank lasts about 4.5 L / 700 ml/h = 6.4 hours at level 4 and up to 22.5 hours at level 1. In December 2026, the tank lasted about 12 to 15 hours in Target humidity mode, so the average output was about 300 to 375 ml/h.

The SwitchBot Evaporative Humidifier is sold only with the 4.5 L tank. The Auto-refill version also has a 4.5 L tank. A SwitchBot S10 floor-cleaning robot refills it, and the S10 water station connects to the plumbing. There is no larger tank.

The SwitchBot Hub 2 measures the room humidity. The app records one reading every 5 minutes in the `climate_readings` table.

## Why the change was necessary

The readings from November 24 to December 23, 2026 show that almost all of the time below 40 % occurred on weekends and on Monday mornings:

| Weekend | Lowest reading | Time below 40 % |
|---|---|---|
| Nov 28 to Nov 30 | 33 % | about 58 hours |
| Dec 5 to Dec 6 | 49 % | 0 hours |
| Dec 13 to Dec 14 | 28 % | about 26 hours |
| Dec 19 to Dec 21 | 27 % | about 43 hours (Saturday 14:46 to Monday 10:00) |

Each Monday, the humidity went back above 40 % about one hour after people arrived. The probable cause is that the water ran out during the weekend. The SwitchBot API does not report the water level, so the app cannot see an empty tank. On weekdays, the short drops stayed at 37 % or more and lasted 35 to 75 minutes.

On weekends before this change, the SwitchBot ran all the time and used its water early. The new behavior keeps the SwitchBot off while the backup humidifier is enough. The SwitchBot then keeps its water for the time when the room needs it.

## How the app controls the SwitchBot

The app does a check after each Hub 2 reading, so every 5 minutes. The day of the week comes from the clock of the server (currently CST).

| Day and room humidity | What the app does with the SwitchBot |
|---|---|
| Monday to Friday | If the SwitchBot is off, the app turns it on in Target humidity mode at `HUMIDIFIER_TARGET` (45 %). This is the same as before. |
| Saturday or Sunday, at 42 % or more | If the SwitchBot is on and the room is at 45 % or more, the app turns it off. The backup humidifier keeps the room humid. |
| Saturday or Sunday, below 42 % | If the SwitchBot is off, the app turns it on in Target humidity mode at 45 %. |
| Saturday or Sunday, at 45 % or more again | The app turns the SwitchBot off again. |

Between 42 % and 45 %, the app does not change the SwitchBot. This gap stops the app from turning the SwitchBot on and off at every reading.

At the first check after midnight on Saturday, the app turns the SwitchBot off, unless the room is below 45 %. At the first check after midnight on Monday, the normal weekday rule turns it on again.

The app writes a line in the log each time that it turns the SwitchBot on or off. For example:

```
Backup day: room at 41 % (below 42 %) (last mode: Target humidity); turned it ON in Target humidity mode at 45 %
Backup day: room at 45 % (45 % or more); turned the humidifier OFF, the backup humidifier carries the room
```

## Safety rules

- If the app gets no Hub 2 reading on a weekend, it does not change the SwitchBot. It does not guess the humidity.
- If the database is not available, the app still uses the new reading for the check. Before this change, a database failure also stopped the humidity check, so the SwitchBot could stay off all weekend.
- If the SwitchBot is drying its filter, the app does not change it, on any day.

## Controls on the home page

The Warehouse humidity panel on the home page has three controls. Each control asks for the password in `HUMIDIFIER_CONTROL_PASSWORD`. If that value is blank, the panel shows the status only and has no buttons.

| Control | What it does |
|---|---|
| Humidifier: Turn on / Turn off | Sends the command to the SwitchBot at once. Turn on also sets Target humidity mode at `HUMIDIFIER_TARGET`. After a manual on or off, the automatic rules pause for `HUMIDIFIER_MANUAL_HOLD_MINUTES` (60 minutes), so that the 5-minute check does not undo the command. |
| Weekend mode: Turn on / Turn off | On: the weekend rules above apply on `HUMIDIFIER_BACKUP_DAYS`. Off: the SwitchBot stays on every day, as on a weekday. The app applies the change at the next 5-minute check. |
| Control: Resume automatic | Ends a manual pause at once. |

A manual OFF ends early if the room goes below 42 %. The automatic rules then turn the SwitchBot on again. A manual ON stays on for the full pause, also on a weekend.

The app saves weekend mode and the manual pause in `instance/humidifier_control.json`, so a restart keeps them. After 5 wrong passwords in 15 minutes from one computer, the app refuses all control requests from that computer for 15 minutes. The log records every command, every change, and every wrong password, with the IP address of the computer.

## Configuration

All values are optional. Without them, the app uses the defaults below. Put the values in `.env`.

```
HUMIDIFIER_TARGET=45                # % RH, Target humidity mode of the SwitchBot
HUMIDIFIER_BACKUP_DAYS=sat,sun      # days when the backup humidifier runs, for example fri,sat,sun
HUMIDIFIER_BACKUP_ON_BELOW=42       # % RH, on those days the SwitchBot turns on below this value
HUMIDIFIER_BACKUP_OFF_AT=           # % RH, on those days the SwitchBot turns off at this value or more
                                    # blank = HUMIDIFIER_TARGET
HUMIDIFIER_KEEP_ON=1                # 0 stops all automatic on and off commands
HUMIDIFIER_CONTROL_PASSWORD=        # password for the home page controls, blank = no controls
HUMIDIFIER_MANUAL_HOLD_MINUTES=60   # pause of the automatic rules after a manual on or off (5 to 1440)
```

`HUMIDIFIER_BACKUP_DAYS` sets the start value of weekend mode. After the first change on the home page, the saved value in `instance/humidifier_control.json` applies.

`HUMIDIFIER_BACKUP_DAYS=none` makes every day a weekday, so the SwitchBot always stays on. The off value is always at least 1 % above the on value.

`HUMIDIFIER_KEEP_ON=0` was in the code comments before this change, but the app did not read it. It works now.

## Limits

The app reacts only when a reading is below 42 %. The room can then be at 41 %, and the next check comes up to 5 minutes later. If you want more margin above 40 %, set `HUMIDIFIER_BACKUP_ON_BELOW=44`.

The app cannot add water. If both tanks become empty during the weekend, the humidity will go below 40 %, and the app cannot prevent it. The data from the last weekends shows that one tank probably does not last a full weekend.

## Weekly procedure

Do these steps on Friday afternoon before you leave:

1. Fill the tank of the SwitchBot humidifier.
2. Fill the tank of the backup humidifier.
3. Push the button on the backup humidifier to turn it on.
4. Close the doors and windows of the room.

Do these steps on Monday morning:

1. Turn off the backup humidifier.
2. Fill both tanks.
3. Look at the humidity chart on the home page and make sure that the room stayed at 40 % or more.

## Apply the change

The app reads `.env` only when it starts, so a change takes effect only after a restart. On this Linux server, process-compose runs the app. Restart it with this command:

```
/home/neousys/.local/bin/process-compose process restart receiving -p 8090
```

Then show the log with `process-compose process logs receiving -p 8090` and look for this line:

```
Humidifier keep-on is enabled (target 45). Weekend mode on, days (5, 6): ON below 42 %, OFF at 45 %.
```

The numbers 5 and 6 are Saturday and Sunday (Monday is 0).

## Changed files

| File | Change |
|---|---|
| `functions/switchbot.py` | `KeepOn` has the weekend rules and the new `parse_days` function. `Recorder.tick` reads the Hub 2 before it saves the reading. |
| `app.py` | Gives the new configuration values to `KeepOn` and writes them in the startup log. |
| `config.py` | Adds `HUMIDIFIER_KEEP_ON`, `HUMIDIFIER_BACKUP_DAYS`, `HUMIDIFIER_BACKUP_ON_BELOW`, and `HUMIDIFIER_BACKUP_OFF_AT`. |
| `tests/test_humidifier.py` | Adds 8 tests for the weekend rules, the day parsing, and a database failure. |
| `tests/test_climate.py` | The Refresh test now also replaces `read_hub2` with a fake. |

To run the tests:

```
.venv-linux/bin/python -m unittest tests.test_humidifier tests.test_climate tests.test_app_runtime
```

All 39 tests pass.
