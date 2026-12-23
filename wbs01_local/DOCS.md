# WBS01 Local

## Setup

1. Give Home Assistant a fixed IP address that the scale can reach on TCP port 80.
2. Start the add-on in `relay` mode. The log should show `Listening on port 80, mode=relay`
   and `MQTT: Success`.
3. On your router or DNS server, point `scalews.withings.net` to Home Assistant's IP.
   Do **not** redirect `ws.withings.net`: the relay uses it to reach Withings.
4. Weigh yourself. The log should show `Saved N profiles from Withings` and
   `Weigh-in recorded`, and the device **Withings WBS01** appears under MQTT.
5. Set `mode` to `local` and restart. Nothing is sent to Withings any more.

To undo it, delete the DNS record, then stop the add-on.

## Options

| Option | Meaning |
|---|---|
| `mode` | `relay`: forward to Withings, learn the profiles, record weigh-ins. `local`: answer the scale without Withings. |
| `scale_mac` | Only accept this scale, e.g. `00:24:e4:xx:xx:xx`. Empty accepts any. |
| `upstream` | Withings server used in relay mode. |
| `mqtt_host`, `mqtt_port`, `mqtt_username`, `mqtt_password` | Only needed if Home Assistant does not provide the broker details. |
| `profiles` | Add or correct people. `id` is the Withings user ID; `sn` the 3-letter name on the scale, `fn` the first name, `wt` the starting weight (kg, new people only), `ht` the height (m), `birth` the birth date (`YYYY-MM-DD`), `agt` a fixed age if you prefer, `sx` 0 male / 1 female. `remove: true` takes the person off the scale in `local` mode and deletes their sensors. |
| `calibration` | Reference readings for body fat, see below. |

## Body fat

The scale sends only weight and impedance; Withings calculates body fat on its servers with a
formula that is not public. This add-on estimates it with a published equation
(Sun et al. 2003) shifted to match your own reference readings. Without a reference, no fat
sensors are created, because the raw equation can be several points off on this scale.

In `relay` mode, weigh in barefoot, then note the weight and impedance from Home Assistant and
the fat percentage from the Withings app for that same weigh-in. Five to ten per person is better than one:

```yaml
calibration:
  - id: 12345
    weight: 80.0
    impedance: 500
    fat: 20.5
```

This is an estimate for following a trend, not a medical measurement.

## Importing history

Request your data export from your Withings account, then on a computer:

```sh
python3 tools/withings_export.py weight.csv --prefix sensor.withings_wbs01_anna --before 2026-12-17
```

It prints one `recorder.import_statistics` action per sensor. That action is provided by the
[Spook](https://spook.boo) integration. Back up Home Assistant first.

## Data and privacy

Weigh-ins (`wbs01.db`) and raw messages (`raw.jsonl`, rotated at 5 MB) are stored
unencrypted in the add-on's config folder and may be included in backups. They contain
names and body data: remove those before sharing a log in an issue.

The scale's connection is not encrypted, and anyone on the same network can reach port 80.
Keep it on a network you trust.

## Known limits

- Body fat is an estimate and needs reference readings.
- A weigh-in for an unknown user ID is stored but gets no sensor.
