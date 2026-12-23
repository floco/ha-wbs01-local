# Changelog

## 0.3.0

- `remove` in `profiles`: takes a person off the scale in `local` mode and deletes their sensors.
- `tools/withings_export.py` also reads exports with French column names.

## 0.2.0

- BMI sensor for everyone.
- Fat ratio, fat mass and fat-free mass, estimated for people with `calibration` readings.
- `birth` in `profiles`, so ages stay correct over the years.
- `tools/withings_export.py` converts a Withings data export for import into Home Assistant.

## 0.1.2

- Local mode now gives the same replies as Withings.
- Weight message confirmed with a real WBS01 (firmware 77).

## 0.1.1

- Security: require a valid scale MAC on requests that store data, and reject out-of-range values and times.

## 0.1.0

- First version: relay and local modes, MQTT discovery.
