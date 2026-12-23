import http.client, json, sys, tempfile, threading, time, unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
sys.path.insert(0, str(Path(__file__).parents[1] / "wbs01_local"))
sys.path.insert(0, str(Path(__file__).parents[1] / "tools"))
import wbs01
import withings_export as export

MAC = "00:24:e4:00:00:01"
TZ = ZoneInfo("Europe/Brussels")
SESSION = {"status": 0, "body": {"sessionid": "S", "sp": {"users": [
    {"id": 1, "sn": "AAA", "wt": 80.0, "ht": 1.8, "agt": 40.0, "sx": 0, "fm": 129, "cr": 100, "att": 0, "ft": [], "fn": "Anna"}]},
    "ind": {"lg": "fr_BE", "g": 98115, "tmp": 11, "w": 1}, "syp": {"utc": 1}, "ctp": {}}}


def measure(t=1700002000, kg=81250, user=1):
    return {"action": "store", "sessionid": "S", "macaddress": MAC, "userid": user, "meastime": t, "devtype": 1,
            "attribstatus": 0, "measures": json.dumps({"measures": [
                {"value": kg, "type": 1, "unit": -3}, {"value": 583, "type": 2, "unit": 0}]})}


class Base(unittest.TestCase):
    def start(self, **options):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.store = wbs01.Store(self.tmp.name); self.addCleanup(self.store.db.close)
        self.scale = wbs01.Scale(options, self.store, TZ)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), wbs01.make_handler(self.scale))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        self.conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        self.addCleanup(self.conn.close)

    def post(self, endpoint, form, **headers):
        self.conn.request("POST", "/cgi-bin/" + endpoint, urlencode(form),
                          {"Content-Type": "application/x-www-form-urlencoded", **headers})
        r = self.conn.getresponse()
        return r.status, json.loads(r.read())

    new = {"action": "new", "auth": MAC, "hash": "x", "currentfw": 77, "batterylvl": 41}


class Local(Base):
    def test_full_conversation_on_one_connection(self):
        self.start(mode="local"); self.scale.learn(SESSION)
        self.assertRegex(self.post("once", {"action": "get"})[1]["body"]["once"], r"^[0-9a-f]{8}-[0-9a-f]{8}$")
        body = self.post("session", self.new)[1]["body"]
        self.assertEqual(body["sp"]["users"][0]["fn"], "Anna")
        self.assertNotIn("_learned", body["sp"]["users"][0])
        self.assertEqual(body["ind"], {"lg": "fr_BE", "g": 98115})
        self.assertAlmostEqual(body["syp"]["utc"], time.time(), delta=5)
        self.assertEqual(self.post("maint", {"data": "00" * 2700})[1], {"status": 0, "body": {}})
        reply = self.post("measure", measure())[1]
        self.assertAlmostEqual(reply["body"].pop("updatetime"), time.time(), delta=5)
        self.assertEqual(reply, {"status": 0, "body": {"measuregrps": []}})
        self.assertEqual(self.store.latest()[1], (1700002000, {1: 81.25, 2: 583}))
        self.assertEqual(self.post("session", {"action": "delete"})[1], {"status": 0, "body": {}})
        self.assertEqual(self.post("session", self.new)[1]["body"]["sp"]["users"][0]["wt"], 81.25)
        self.assertEqual(self.store.get("device")["battery"], 41)

    def test_retry_is_not_duplicated_and_old_weighin_keeps_weight(self):
        self.start(mode="local"); self.scale.learn(SESSION)
        for _ in range(2):
            self.post("measure", measure())
        self.post("measure", measure(t=1700001500, kg=70000))
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM weighin").fetchone()[0], 2)
        self.assertEqual(self.scale.users()[0]["wt"], 81.25)

    def test_mac_is_required_and_validated(self):
        for options in ({}, {"scale_mac": MAC}):
            self.start(mode="local", **options)
            for mac in ("", "a/b/#", "../x"):
                self.assertEqual(self.post("measure", {**measure(), "macaddress": mac})[0], 403)
                self.assertEqual(self.post("session", {**self.new, "auth": mac})[0], 403)
            # the MAC must be in the field that is stored, not in another one
            self.assertEqual(self.post("measure", {**measure(), "macaddress": "x", "auth": MAC})[0], 403)
            self.assertEqual(self.store.latest(), {}); self.assertIsNone(self.store.get("device"))
            self.assertEqual(self.post("measure", measure())[0], 200)

    def test_out_of_range_values_are_not_stored(self):
        self.start(mode="local")
        def m(**k): return {**measure(), "measures": json.dumps({"measures": [{"value": 1, "type": 1, "unit": 0, **k}]})}
        for form in (m(unit=10**9), m(value=1e30), m(value=float("nan")), m(type="1"),
                     measure(t=10**15), measure(t=5), measure(user=10**30)):
            self.post("measure", form)
        self.assertEqual(self.store.latest(), {})

    def test_bad_measure_is_kept_in_raw_log(self):
        self.start(mode="local")
        self.assertEqual(self.post("measure", {**measure(), "measures": "oops"})[0], 200)
        self.assertIn("oops", Path(self.store.raw_path).read_text())

    def test_profile_options(self):
        self.start(mode="local", profiles=[{"id": 1, "ht": 1.75, "wt": 10}, {"id": 2, "fn": "Bob", "wt": 60}])
        self.scale.learn(SESSION)
        a, b = self.scale.users()
        self.assertEqual((a["ht"], a["wt"], b["sn"], b["wt"]), (1.75, 80.0, "BOB", 60))

    def test_removed_profile_is_not_sent(self):
        self.start(mode="local", profiles=[{"id": 1, "remove": True}, {"id": 2, "fn": "Bob", "remove": False}])
        self.scale.learn(SESSION)
        self.assertEqual([u["id"] for u in self.scale.users()], [2])
        self.assertEqual(self.scale.removed, {1})
        sent = self.post("session", self.new)[1]["body"]["sp"]["users"]
        self.assertEqual([u["id"] for u in sent], [2])
        self.assertNotIn("remove", sent[0])

    def test_removed_profile_loses_its_sensors(self):
        self.start(mode="local", profiles=[{"id": 1, "remove": True}]); self.scale.learn(SESSION)
        self.store.set("device", {"mac": MAC, "firmware": "77", "battery": 41})
        self.store.add_weighin(MAC, 1, 1700002000, {1: 81.25})
        sent = []
        class Client:
            def is_connected(self): return True
            def publish(self, topic, payload, **kw): sent.append((topic, payload, kw.get("retain")))
        m = wbs01.Mqtt.__new__(wbs01.Mqtt); m.scale, m.store, m.client = self.scale, self.store, Client()
        m.publish()
        mine = [x for x in sent if "/1_" in x[0]]
        self.assertTrue(mine)
        self.assertTrue(all(payload == "" and retain for _, payload, retain in mine))
        self.assertIn(("homeassistant/sensor/wbs01_0024e4000001/1_weight/config", "", True), mine)

    def test_age_advances(self):
        self.start(mode="local"); self.scale.learn(SESSION)
        self.assertEqual(self.scale.users(time.time() + wbs01.YEAR)[0]["agt"], 41.0)

    def test_birth_date_sets_age_and_is_not_sent(self):
        self.start(mode="local", profiles=[{"id": 1, "birth": "1980-06-15"}]); self.scale.learn(SESSION)
        now = wbs01.datetime(2026, 6, 15, tzinfo=wbs01.timezone.utc).timestamp()
        self.assertEqual(self.scale.users(now)[0]["agt"], 46.0)
        self.assertNotIn("birth", self.post("session", self.new)[1]["body"]["sp"]["users"][0])
        self.scale.overrides = [{"id": 1, "birth": "1980-13-45"}]
        self.assertAlmostEqual(self.scale.users()[0]["agt"], 40.0, delta=0.1)

    def test_other_mac_refused(self):
        self.start(mode="local", scale_mac="00:24:E4:00:00:02")
        self.assertEqual(self.post("measure", measure())[0], 403)
        self.assertEqual(self.store.latest(), {})


class Relay(Base):
    def test_forwards_and_learns(self):
        self.start(mode="relay")
        with mock.patch.object(self.scale, "forward", return_value=(200, json.dumps(SESSION).encode())) as f:
            self.assertEqual(self.post("session", self.new)[1], SESSION)
        self.assertIn(b"hash=x", f.call_args[0][2])
        self.assertEqual(self.store.get("users")[0]["fn"], "Anna")

    def test_upstream_down_still_records(self):
        self.start(mode="relay")
        with mock.patch.object(self.scale, "forward", side_effect=OSError("down")):
            self.assertEqual(self.post("measure", measure())[0], 502)
        self.assertIn(1, self.store.latest())

    def test_loop_refused(self):
        self.start(mode="relay")
        self.assertEqual(self.post("once", {}, **{wbs01.LOOP_HEADER: "1"})[0], 508)


class Body(unittest.TestCase):
    user = {"id": 1, "ht": 1.8, "sx": 0}
    ref = {"id": 1, "weight": 80.0, "impedance": 500, "fat": 20.0}

    def test_no_reference_gives_bmi_only(self):
        self.assertEqual(wbs01.body_composition(self.user, {1: 80.0, 2: 500}, []), {"bmi": 24.7})
        self.assertEqual(wbs01.body_composition(self.user, {1: 80.0, 2: 500}, [{**self.ref, "id": 2}]), {"bmi": 24.7})

    def test_reference_reading_is_reproduced(self):
        b = wbs01.body_composition(self.user, {1: 80.0, 2: 500}, [self.ref])
        self.assertEqual(b, {"bmi": 24.7, "fat_ratio": 20.0, "fat_mass": 16.0, "lean_mass": 64.0})

    def test_higher_impedance_means_more_fat(self):
        b = wbs01.body_composition(self.user, {1: 80.0, 2: 520}, [self.ref])
        self.assertGreater(b["fat_ratio"], 20.0)

    def test_shoes_on_or_missing_height(self):
        self.assertEqual(wbs01.body_composition(self.user, {1: 80.0}, [self.ref]), {"bmi": 24.7})
        self.assertEqual(wbs01.body_composition({"id": 1}, {1: 80.0, 2: 500}, [self.ref]), {})


class Export(unittest.TestCase):
    CSV = ('Date,"Weight (kg)","Fat mass (kg)","Bone mass (kg)",Comments\n'
           '"2024-07-01 08:10:00",80.0,20.0,,\n"2024-07-01 08:40:00",81.0,,,\n"2026-12-17 08:00:00",70.0,,,\n')

    def test_rows(self):
        out = export.convert(self.CSV.splitlines(), "sensor.anna", TZ, "2026-12-17")
        w = out["sensor.anna_weight"]["stats"]
        self.assertEqual(w, [{"start": "2024-07-01T06:00:00+00:00", "mean": 80.5, "min": 80.0, "max": 81.0}])
        self.assertEqual(out["sensor.anna_fat_ratio"]["stats"][0]["mean"], 25.0)
        self.assertEqual(out["sensor.anna_fat_free_mass"]["stats"][0]["mean"], 60.0)

    def test_french_header(self):
        rows = ['Date,"Poids (kg)","Gras (kg)","Masse osseuse (kg)","Masse musculaire (kg)","Hydratation (kg)",Commentaires',
                '"2024-07-01 08:05:00",80.00,20.00,,,,', '"2024-07-02 08:05:00",80.00,,,,,']
        out = export.convert(rows, "sensor.anna", TZ, None)
        self.assertEqual(len(out["sensor.anna_weight"]["stats"]), 2)
        self.assertEqual([s["mean"] for s in out["sensor.anna_fat_ratio"]["stats"]], [25.0])

    def test_unknown_header(self):
        with self.assertRaises(SystemExit):
            export.convert(["a,b", "1,2"], "sensor.anna", TZ, None)


class Clock(unittest.TestCase):
    def test_matches_withings(self):  # values seen in the real capture
        self.assertEqual(wbs01.clock(1797454693, TZ), {"goff": 3600, "dst": 1806195600, "ngoff": 7200})

    def test_no_dst(self):
        c = wbs01.clock(1797454693, ZoneInfo("UTC"))
        self.assertEqual((c["goff"], c["ngoff"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
