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
| `profiles` | Add or correct people. `id` is the Withings user ID; `sn` the 3-letter name on the scale, `fn` the first name, `wt` the starting weight (kg, new people only), `ht` the height (m), `agt` the age, `sx` 0 male / 1 female. |

## Data and privacy

Weigh-ins (`wbs01.db`) and raw messages (`raw.jsonl`, rotated at 5 MB) are stored
unencrypted in the add-on's config folder and may be included in backups. They contain
names and body data: remove those before sharing a log in an issue.

The scale's connection is not encrypted, and anyone on the same network can reach port 80.
Keep it on a network you trust.

## Known limits

- Body fat is not calculated; impedance is published when the scale sends it.
- A weigh-in for an unknown user ID is stored but gets no sensor.
