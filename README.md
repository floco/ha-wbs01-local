# WBS01 Local

Home Assistant add-on that lets the original **Withings WiFi Body Scale (WBS01)**
work on your own network. No firmware change: the scale uses plain HTTP, so a local
DNS record is enough to point it at Home Assistant. Weigh-ins are published over MQTT.

> **Status: experimental.** The session exchange was checked against a real WBS01
> (firmware 77). The weight message follows the format documented in 2010 and has not
> yet been confirmed on current firmware. Start in `relay` mode.

## Install

1. In Home Assistant, open the add-on store, then the menu, **Repositories**, and add
   `https://github.com/floco/ha-wbs01-local`.
2. Install and start **WBS01 Local**. Port 80 on the Home Assistant host must be free,
   and an MQTT broker must be set up.

Setup, options and undo steps: [wbs01_local/DOCS.md](wbs01_local/DOCS.md).

## Credits

- [Withings Scale Hacking](http://www.prolixium.com/mynews?id=915) (2010), the original protocol write-up
- [cv07nguyend/Withings](https://github.com/cv07nguyend/Withings)

Not affiliated with or endorsed by Withings. MIT licence.
