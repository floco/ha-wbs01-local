"""Local server / relay for the Withings WBS01 scale.

The scale POSTs plain HTTP to scalews.withings.net/cgi-bin/{once,session,maint,measure}.
relay: forward to Withings, learn profiles, record weigh-ins.
local: answer the scale ourselves; nothing leaves the network.
"""
import http.client
import json
import logging
import os
import re
import secrets
import sqlite3
import statistics
import threading
import time
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

log = logging.getLogger("wbs01")
SCALE_HOST = "scalews.withings.net"
LOOP_HEADER = "X-WBS01-Relay"
MAX_BODY = 256 * 1024
MAX_RAW_LOG = 5 * 1024 * 1024
YEAR = 365.25 * 86400
WEIGHT, IMPEDANCE = 1, 2
MAC = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}")
OLDEST = 1230768000  # 2009-01-01, the year the scale came out


def clock(now, tz):
    """The scale's time block: UTC offset now, next DST change, offset after it."""
    def offset(ts):
        return int(datetime.fromtimestamp(ts, tz).utcoffset().total_seconds())
    current, lo = offset(now), int(now)
    for _ in range(370):
        hi = lo + 86400
        if offset(hi) != current:
            while hi - lo > 1:
                mid = (lo + hi) // 2
                if offset(mid) == current:
                    lo = mid
                else:
                    hi = mid
            return {"goff": current, "dst": hi, "ngoff": offset(hi)}
        lo = hi
    return {"goff": current, "dst": lo, "ngoff": current}


def parse_measures(form):
    """Return {type: value} from the 'measures' field."""
    data = json.loads(form["measures"])
    items = data["measures"] if isinstance(data, dict) else data
    if not isinstance(items, list) or len(items) > 50:
        raise ValueError("unexpected measures list")
    out = {}
    for m in items:
        kind, value, unit = m["type"], m["value"], m["unit"]
        # Bounds first: an unchecked exponent could use up all CPU and memory.
        if not (isinstance(kind, int) and 0 <= kind <= 1000
                and isinstance(unit, int) and -9 <= unit <= 3
                and isinstance(value, (int, float)) and abs(value) <= 1e9):
            raise ValueError("measure out of range")
        out[kind] = round(value * 10 ** unit, 4)
    return out


def age_on(birth, now):
    """Age in years with one decimal, or None if the date is not usable."""
    try:
        born = datetime.strptime(birth, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    age = round((now - born.timestamp()) / YEAR, 1)
    return age if 0 < age < 130 else None


def lean_mass(user, weight, impedance):
    """Fat-free mass in kg, before calibration (Sun et al. 2003).

    The published equation is for hand-to-foot electrodes, not a foot-to-foot scale,
    so it is only used together with a per-person offset from reference readings.
    """
    index = (user["ht"] * 100) ** 2 / impedance
    if user.get("sx"):
        return -9.53 + 0.69 * index + 0.17 * weight + 0.02 * impedance
    return -10.68 + 0.65 * index + 0.26 * weight + 0.02 * impedance


def body_composition(user, measures, references):
    """BMI, plus fat values when this person has reference readings."""
    weight, impedance = measures.get(WEIGHT), measures.get(IMPEDANCE)
    out = {}
    if not weight or not user.get("ht"):
        return out
    out["bmi"] = round(weight / user["ht"] ** 2, 1)
    offsets = [r["weight"] * (1 - r["fat"] / 100) - lean_mass(user, r["weight"], r["impedance"])
               for r in references if r["id"] == user["id"] and r["weight"] > 0 and r["impedance"] > 0]
    if not impedance or not offsets:
        return out
    lean = lean_mass(user, weight, impedance) + statistics.median(offsets)
    ratio = 100 * (1 - lean / weight)
    if 3 <= ratio <= 70:
        out.update(fat_ratio=round(ratio, 1), fat_mass=round(weight - lean, 2), lean_mass=round(lean, 2))
    return out


class Store:
    def __init__(self, folder):
        self.lock = threading.RLock()
        self.raw_path = os.path.join(folder, "raw.jsonl")
        self.db = sqlite3.connect(os.path.join(folder, "wbs01.db"), check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS weighin (mac TEXT, userid INT, meastime INT,"
                        " received INT, measures TEXT, PRIMARY KEY (mac, userid, meastime))")
        self.db.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
        self.db.commit()

    def get(self, key, default=None):
        with self.lock:
            row = self.db.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.lock, self.db:
            self.db.execute("REPLACE INTO kv VALUES (?,?)", (key, json.dumps(value)))

    def add_weighin(self, mac, userid, meastime, measures):
        """False if this weigh-in was already recorded (the scale retries)."""
        with self.lock, self.db:
            cur = self.db.execute("INSERT OR IGNORE INTO weighin VALUES (?,?,?,?,?)",
                                  (mac, userid, meastime, int(time.time()), json.dumps(measures)))
        return cur.rowcount == 1

    def latest(self):
        """Newest weigh-in per user: {userid: (meastime, {type: value})}."""
        with self.lock:
            rows = self.db.execute("SELECT userid, meastime, measures FROM weighin"
                                   " ORDER BY meastime").fetchall()
        return {u: (t, {int(k): v for k, v in json.loads(m).items()}) for u, t, m in rows}

    def raw(self, **entry):
        entry["time"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.lock:
            if os.path.exists(self.raw_path) and os.path.getsize(self.raw_path) > MAX_RAW_LOG:
                os.replace(self.raw_path, self.raw_path + ".1")
            with open(self.raw_path, "a") as f:
                f.write(json.dumps(entry) + "\n")


class Scale:
    def __init__(self, options, store, tz, on_change=lambda: None):
        self.mode = options.get("mode", "relay")
        self.mac = (options.get("scale_mac") or "").strip().lower().replace("-", ":")
        if self.mac and not MAC.fullmatch(self.mac):
            log.error("scale_mac is not a valid MAC address: every weigh-in will be refused")
        self.upstream = options.get("upstream") or "ws.withings.net"
        profiles = options.get("profiles") or []
        self.removed = {o["id"] for o in profiles if o.get("remove")}
        self.overrides = [{k: v for k, v in o.items() if k != "remove"} for o in profiles if not o.get("remove")]
        self.references = options.get("calibration") or []
        self.store, self.tz, self.on_change = store, tz, on_change

    # --- profiles
    def users(self, now=None):
        """Saved profiles, aged to today, with the add-on options applied on top."""
        now = now or time.time()
        users = {}
        for saved in self.store.get("users", []):
            user = dict(saved)
            learned = user.pop("_learned", now)
            if "agt" in user:
                user["agt"] = round(user["agt"] + (now - learned) / YEAR, 1)
            if user["id"] not in self.removed:
                users[user["id"]] = user
        for o in self.overrides:
            o = {k: v for k, v in o.items() if v is not None}
            birth = o.pop("birth", None)  # ours only, never sent to the scale
            if birth:
                age = age_on(birth, now)
                if age is None:
                    log.error("Profile %s: birth must be a valid date, YYYY-MM-DD", o["id"])
                else:
                    o["agt"] = age
            known = users.get(o["id"])
            if known:
                o.pop("wt", None)  # the measured weight wins over the starting weight
                known.update(o)
            else:
                name = o.get("fn") or o.get("sn") or str(o["id"])
                new = {"id": o["id"], "sn": name[:3].upper(), "wt": 70, "ht": 1.7, "agt": 40,
                       "sx": 0, "fm": 1, "cr": 0, "att": 0, "ft": [], "fn": name}
                new.update(o)
                for t, m in [self.store.latest().get(o["id"], (0, {}))]:
                    if WEIGHT in m:
                        new.update(wt=m[WEIGHT], cr=t)
                users[o["id"]] = new
        return list(users.values())

    def learn(self, reply):
        body = reply.get("body") or {}
        users = (body.get("sp") or {}).get("users")
        if users:
            now = int(time.time())
            self.store.set("users", [dict(u, _learned=now) for u in users])
            self.store.set("ind", body.get("ind") or {})
            log.info("Saved %d profiles from Withings", len(users))

    # --- requests
    def allowed(self, endpoint, form):
        """Requests that store data must carry a valid MAC, and the configured one if set."""
        if endpoint == "session" and form.get("action") == "new":
            field = "auth"
        elif endpoint == "measure":
            field = "macaddress"
        else:
            return True  # these carry no MAC and store nothing but the raw log
        mac = form.get(field, "").lower()
        return bool(MAC.fullmatch(mac)) and (not self.mac or mac == self.mac)

    def record(self, endpoint, form):
        if endpoint == "session" and form.get("action") == "new":
            self.store.set("device", {"mac": form.get("auth", "").lower(),
                                      "firmware": form.get("currentfw", "")[:16],
                                      "battery": int(form["batterylvl"]) if form.get("batterylvl", "").isdigit() else None,
                                      "seen": int(time.time())})
            self.on_change()
        elif endpoint == "measure" and "measures" in form:
            userid, meastime = int(form.get("userid") or 0), int(form["meastime"])
            if not 0 <= userid < 2 ** 53 or not OLDEST <= meastime <= time.time() + 86400:
                raise ValueError("user ID or time out of range")
            measures = parse_measures(form)
            if not self.store.add_weighin(form.get("macaddress", "").lower(), userid, meastime, measures):
                log.info("Weigh-in already recorded, ignored")
                return
            log.info("Weigh-in recorded: user %s, %s", userid, measures)
            users = self.store.get("users", [])
            for u in users:
                if u["id"] == userid and WEIGHT in measures and meastime >= u.get("cr", 0):
                    u.update(wt=measures[WEIGHT], cr=meastime)
            self.store.set("users", users)
            if userid not in {u["id"] for u in self.users()}:
                log.warning("User %s is not a known profile: stored, but no sensor", userid)
            self.on_change()

    def answer(self, endpoint, form):
        if endpoint == "once":
            return {"status": 0, "body": {"once": f"{secrets.token_hex(4)}-{secrets.token_hex(4)}"}}
        if endpoint == "session" and form.get("action") == "new":
            now = int(time.time())
            users = self.users(now)
            if not users:
                log.error("No profiles: run once in relay mode or fill in 'profiles'")
            # tmp/w are live weather from Withings; the scale worked without them in 2010.
            ind = {k: v for k, v in self.store.get("ind", {}).items() if k not in ("tmp", "w")}
            ind = ind or {"lg": "en_GB", "imt": 1, "stp": 1, "f": 1, "g": 98100, "ft": []}
            return {"status": 0, "body": {"sessionid": secrets.token_urlsafe(23),
                                          "sp": {"users": users}, "ind": ind,
                                          "syp": {"utc": now}, "ctp": clock(now, self.tz)}}
        # Same replies as Withings gives (seen with firmware 77).
        if endpoint == "measure":
            return {"status": 0, "body": {"updatetime": int(time.time()), "measuregrps": []}}
        return {"status": 0, "body": {}}

    def forward(self, path, headers, body):
        conn = http.client.HTTPConnection(self.upstream, 80, timeout=10)
        try:
            conn.request("POST", path, body, {
                "Host": SCALE_HOST, "Accept": "*/*", LOOP_HEADER: "1",
                "User-Agent": headers.get("User-Agent", "Withings UserAgent"),
                "Content-Type": headers.get("Content-Type", "application/x-www-form-urlencoded")})
            r = conn.getresponse()
            return r.status, r.read()
        finally:
            conn.close()

    def handle(self, path, headers, body):
        endpoint = path.split("?")[0].removeprefix("/cgi-bin/")
        text = body.decode("utf-8", "replace")
        form = {k: v[0] for k, v in parse_qs(text, keep_blank_values=True).items()}
        if not self.allowed(endpoint, form):
            # Field names only: enough to spot a format change, no personal data.
            log.warning("Refused %s: missing, invalid or unknown MAC (fields: %s)",
                        endpoint[:40], sorted(k[:20] for k in form)[:20])
            return 403, b'{"status":1}'
        try:
            self.record(endpoint, form)
        except Exception:  # the raw log below still has the data
            log.exception("Could not parse %s; see raw.jsonl", endpoint)
        if self.mode == "relay":
            try:
                status, reply = self.forward(path, headers, body)
            except OSError as e:
                log.error("Withings unreachable: %s", e)
                status, reply = 502, b'{"status":1}'
            if endpoint == "session" and form.get("action") == "new" and status == 200:
                try:
                    self.learn(json.loads(reply))
                    self.on_change()
                except Exception:
                    log.exception("Could not read profiles from the Withings reply")
        else:
            status, reply = 200, json.dumps(self.answer(endpoint, form), separators=(",", ":")).encode()
        self.store.raw(mode=self.mode, path=path, request=text, status=status,
                       reply=reply.decode("utf-8", "replace"))
        log.info("%s %s -> %s", endpoint, form.get("action", ""), status)
        return status, reply


def make_handler(scale):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 30

        def reply(self, status, body, close=False):
            # One write: the scale has a tiny TCP window and a simple parser.
            self.close_connection = self.close_connection or close
            head = (f"HTTP/1.1 {status} {http.client.responses.get(status, 'Unknown')}\r\n"
                    f"Date: {self.date_time_string()}\r\nContent-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    + ("Connection: close\r\n" if self.close_connection else "") + "\r\n")
            self.wfile.write(head.encode() + body)

        def do_GET(self):
            ok = self.path == "/health"
            self.reply(200 if ok else 404, b'{"status":0}' if ok else b'{"status":1}')

        def do_POST(self):
            length = self.headers.get("Content-Length", "")
            if not length.isdigit() or int(length) > MAX_BODY:
                return self.reply(413, b'{"status":1}', close=True)
            body = self.rfile.read(int(length))
            if self.headers.get(LOOP_HEADER):
                log.error("Relay loop: 'upstream' points back to this add-on")
                return self.reply(508, b'{"status":1}')
            if not self.path.startswith("/cgi-bin/"):
                return self.reply(404, b'{"status":1}')
            self.reply(*scale.handle(self.path, self.headers, body))

        def log_message(self, *args):
            pass
    return Handler


SENSOR_KEYS = ("weight", "impedance", "bmi", "fat_ratio", "fat_mass", "lean_mass", "last")


class Mqtt:
    def __init__(self, scale, store, cfg):
        import paho.mqtt.client as mqtt
        self.scale, self.store = scale, store
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="wbs01_local")
        if cfg.get("username"):
            self.client.username_pw_set(cfg["username"], cfg.get("password"))
        self.client.on_connect = self.connected
        self.client.connect_async(cfg["host"], int(cfg.get("port") or 1883))
        self.client.loop_start()

    def connected(self, client, userdata, flags, reason, props):
        log.info("MQTT: %s", reason)
        if not reason.is_failure:
            self.publish()

    def sensor(self, dev, key, name, value, **extra):
        if value is None:
            return
        node = dev["mac"].replace(":", "")
        topic = f"wbs01/{node}/{key}"
        self.client.publish(f"homeassistant/sensor/wbs01_{node}/{key}/config", json.dumps({
            "name": name, "unique_id": f"wbs01_{node}_{key}", "state_topic": topic,
            "device": {"identifiers": [f"wbs01_{node}"], "name": "Withings WBS01",
                       "manufacturer": "Withings", "model": "WBS01",
                       "sw_version": str(dev.get("firmware"))}, **extra}), qos=1, retain=True)
        self.client.publish(topic, str(value), qos=1, retain=True)

    def forget(self, dev, uid):
        """Delete a removed person's sensors from Home Assistant (empty retained messages)."""
        node = dev["mac"].replace(":", "")
        for key in SENSOR_KEYS:
            self.client.publish(f"homeassistant/sensor/wbs01_{node}/{uid}_{key}/config", "", qos=1, retain=True)
            self.client.publish(f"wbs01/{node}/{uid}_{key}", "", qos=1, retain=True)

    def publish(self):
        """Publish everything; retained, so safe to repeat."""
        dev = self.store.get("device")
        if not dev or not self.client.is_connected():
            return
        for uid in sorted(self.scale.removed):
            self.forget(dev, uid)
        self.sensor(dev, "battery", "Battery", dev.get("battery"), device_class="battery",
                    unit_of_measurement="%", state_class="measurement", entity_category="diagnostic")
        latest = self.store.latest()
        for u in self.scale.users():
            if u["id"] not in latest:
                continue
            when, m = latest[u["id"]]
            if not OLDEST <= when < 2 ** 33:
                continue
            uid, name = u["id"], u.get("fn") or u.get("sn") or str(u["id"])
            self.sensor(dev, f"{uid}_weight", f"{name} weight", m.get(WEIGHT), device_class="weight",
                        unit_of_measurement="kg", state_class="measurement", suggested_display_precision=1)
            self.sensor(dev, f"{uid}_impedance", f"{name} impedance", m.get(IMPEDANCE),
                        unit_of_measurement="Ω", state_class="measurement")
            body = body_composition(u, m, self.scale.references)
            self.sensor(dev, f"{uid}_bmi", f"{name} BMI", body.get("bmi"),
                        unit_of_measurement="kg/m²", state_class="measurement", icon="mdi:human")
            self.sensor(dev, f"{uid}_fat_ratio", f"{name} fat ratio", body.get("fat_ratio"),
                        unit_of_measurement="%", state_class="measurement", icon="mdi:percent")
            for key, label in (("fat_mass", "fat mass"), ("lean_mass", "fat-free mass")):
                self.sensor(dev, f"{uid}_{key}", f"{name} {label}", body.get(key), device_class="weight",
                            unit_of_measurement="kg", state_class="measurement", suggested_display_precision=1)
            self.sensor(dev, f"{uid}_last", f"{name} last weigh-in",
                        datetime.fromtimestamp(when, timezone.utc).isoformat(), device_class="timestamp")


def mqtt_config(options):
    if options.get("mqtt_host"):
        return {k: options.get(f"mqtt_{k}") for k in ("host", "port", "username", "password")}
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return None
    req = urllib.request.Request("http://supervisor/services/mqtt",
                                 headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)["data"]
    except (OSError, KeyError, ValueError) as e:
        log.error("No MQTT service from Supervisor (%s); set mqtt_host in the options", e)
        return None


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with open(os.environ.get("WBS01_OPTIONS", "/data/options.json")) as f:
        options = json.load(f)
    store = Store(os.environ.get("WBS01_DATA", "/config"))
    scale = Scale(options, store, ZoneInfo(os.environ.get("TZ") or "UTC"))
    cfg = mqtt_config(options)
    if cfg:
        scale.on_change = Mqtt(scale, store, cfg).publish
    else:
        log.warning("MQTT disabled: weigh-ins are stored but not published")
    port = int(os.environ.get("WBS01_PORT", "80"))
    log.info("Listening on port %s, mode=%s", port, scale.mode)
    ThreadingHTTPServer(("", port), make_handler(scale)).serve_forever()


if __name__ == "__main__":
    main()
