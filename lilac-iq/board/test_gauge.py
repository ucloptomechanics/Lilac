"""The gauge drivers and the search, against pretend controllers on pseudo-terminals.
The point of most checks: nothing but read-only queries ever leaves the port."""
import re, sys, time
import gauge as G

ALL = [f["id"] for f in G.FAMILIES]
OPTS = dict(hornet_addresses=[1], pv_addresses=[1])


def near(a, b, tol=1e-3):
    return abs(a - b) <= tol * abs(b)


# 1. the validation: every query, through every family's command grammar
v = G.validate(ALL + ["loopback"], OPTS)
assert not v["blocked"], v["blocked"]
assert v["checked"] >= 45 and v["sets"] == 9
print(f"validation: {v['checked']} query strings x {v['sets']} command sets, none is a command")

# ... and it does catch a clash: these must never pass
for fam, bad in [("hornet", b"#01IG1\r"), ("pfeiffer_tpg", b"SEN,2,2\r"), ("pfeiffer_tpg", b"COM\r"), ("pfeiffer_tpg", b"SAV\r"),
                 ("edwards_tic", b"!C913 1\r"), ("edwards_agc", b"!GW1=1\r"), ("edwards_adc", b"!US1\r"),
                 ("pfeiffer_pv", b"0011001006111111015\r"), ("hornet", b"#0031UHFIG1\r")]:
    assert not G.WHITELIST[fam](bad), bad
    assert any(g(bad) in ("write", "unknown") for g in G.GRAMMARS.values()), bad
body = b"0011074006000000"
assert G._g_pv(body + G.pv_sum(body) + b"\r") == "write"          # a zero adjustment of a DigiLine gauge
assert G.pv_query(123, 309)[:-1] == b"1230030902=?112"            # the manual's own example and checksum
assert G.pv_query(1, 740) == b"0010074002=?106\r"
orig = G.probe_strings
G.probe_strings = lambda fam, o=None: orig(fam, o) + ([b"#01IG1\r"] if fam == "hornet" else [])
assert "hornet" in G.validate(["hornet"])["blocked"]
G.probe_strings = orig
print("validation: refuses switch-on, set, save, zero and continuous-mode strings")

# 2. the port refuses anything off the list
f = G.FakeHornet()
p = G.Port(f.port, 19200, "hornet")
for bad in (b"#01IG1\r", b"#01IG0\r", b"PR1\r", b"!C913 1\r", b"#01RDS\r\n", b""):
    try:
        p.send(bad); raise SystemExit(f"sent {bad!r}")
    except G.GaugeError:
        pass
p.close(); time.sleep(0.3)
assert f.heard == b"", f.heard
print("port: refuses every string off the whitelist (nothing reached the wire)")

# 3. each driver reads its pretend controller
def drive(fake, fam, **o):
    d = G.DRIVERS[fam](fake.port, **o)
    try:
        return d.identify(), d.pressure_mbar()
    finally:
        d.close()

info, mbar = drive(G.FakeTPG("36x"), "pfeiffer_tpg"); assert "TPG362" in info["model"] and info["units"] == "hPa" and near(mbar, 2.5e-6), (info, mbar)
info, mbar = drive(G.FakeTPG("26x", unit=1), "pfeiffer_tpg", channel=2); assert "261/262" in info["model"] and info["units"] == "Torr" and near(mbar, 1e3 * G.TORR)
info, mbar = drive(G.FakeTPG("300", unit=3), "pfeiffer_tpg", channel=2); assert "300" in info["model"] and info["units"] == "Pa" and near(mbar, 10.0), (info, mbar)
assert info["channels"][2]["state"] == "no sensor"
info, mbar = drive(G.FakeTIC(), "edwards_tic"); assert "TIC200" in info["model"] and near(mbar, 3.2e-6), (info, mbar)
assert [c["state"] for c in info["channels"]] == ["on", "on", "not connected"]
info, mbar = drive(G.FakeADC(), "edwards_adc"); assert near(mbar, 4.5e-3) and info["channels"][1]["state"] == "no gauge"
info, mbar = drive(G.FakeADC(agc=True), "edwards_agc"); assert info["firmware"] == "D386520" and near(mbar, 4.5e-3)
info, mbar = drive(G.FakeHornet(0.75), "hornet", units="Torr"); assert near(mbar, 0.75 * G.TORR) and info["firmware"] == "001769-103"
info, mbar = drive(G.FakePV(), "pfeiffer_pv", address=1); assert info["model"] == "Pfeiffer RPT200" and near(mbar, 2.5e-6), (info, mbar)
t = G.FakeTPG("26x", continuous=True); d = G.TPGListen(t.port, channel=2, units="mbar"); assert near(d.pressure_mbar(), 1e3); d.close()
assert t.heard == b"" and t.cont
print("drivers: TPG 36x / 26x / 300, TPG listening, TIC, ADC, AGC, Hornet, Pfeiffer Vacuum protocol read correctly")

# 4. a TIC gauge that is off, an ADC error, a TPG without sensor: an error, never a number
for fake, fam, o in [(G.FakeTIC(), "edwards_tic", dict(channel=3)), (G.FakeTPG("300"), "pfeiffer_tpg", dict(channel=3)),
                     (G.FakeADC(), "edwards_adc", dict(channel=2))]:
    d = G.DRIVERS[fam](fake.port, **o)
    try:
        d.pressure_mbar(); raise SystemExit("a number from a gauge that is off")
    except G.GaugeError:
        pass
    d.close()
print("drivers: a gauge that is off, absent or faulty gives an error, not a pressure")

# 5. the search: every family ticked, every kind of device; it finds the right one, and no device
#    is ever sent anything that changes it (each pretend device keeps count)
def search(fake, fams=ALL):
    steps = []
    r = G.detect([fake.port], fams, OPTS, lambda i, n, t: steps.append((i, n, t)))
    time.sleep(0.2)
    return r, steps

cases = [("TPG 362", G.FakeTPG("36x"), ["pfeiffer_tpg"]), ("TPG 262", G.FakeTPG("26x"), ["pfeiffer_tpg"]),
         ("TPG 300", G.FakeTPG("300"), ["pfeiffer_tpg"]), ("TIC", G.FakeTIC(), ["edwards_tic"]),
         ("ADC", G.FakeADC(), ["edwards_adc"]), ("AGC", G.FakeADC(agc=True), ["edwards_agc"]),
         ("Hornet", G.FakeHornet(), ["hornet"]), ("DigiLine", G.FakePV(), ["pfeiffer_pv"]),
         ("another make (silent)", G.FakeSilent(), [])]
t0 = time.time()
for name, fake, want in cases:
    r, steps = search(fake)
    got = [f["family"] for f in r["found"]]
    assert got == want, (name, got, r["log"])
    assert not fake.changed, (name, fake.changed)
    for s in r["sent"][fake.port]:
        assert any(ok(s.encode("latin1")) for ok in G.WHITELIST.values()), s
    assert steps[0][2].endswith("listening for 1.5 s (nothing is sent)") and steps[-1][2] == "Finished"
    print(f"search, all families ticked, a {name}: found {got or 'nothing'}; {len(r['sent'][fake.port])} queries sent, none changed it")
print(f"  ({(time.time() - t0) / len(cases):.0f} s a search with everything ticked)")

# 6. something already talking: listened to, never written to
for name, fake, model in [("TPG in continuous mode", G.FakeTPG("26x", continuous=True), "by itself"),
                          ("INFICON binary gauge", G.FakeInficon(), "INFICON")]:
    r, _ = search(fake)
    assert len(r["found"]) == 1 and model in r["found"][0]["model"], r["found"]
    assert fake.heard == b"" and not fake.changed and r["sent"][fake.port] == []
    print(f"search with a {name} on the port: recognised by listening; not one byte sent")

# 7. the search goes on after a find; cancel stops it; only ticked families are asked
fake = G.FakeTIC()
r, _ = search(fake, ["edwards_tic", "edwards_adc"])
assert [f["family"] for f in r["found"]] == ["edwards_tic"] and b"?GV1\r" in fake.heard    # went on to ask for an ADC
assert b"PNR" not in fake.heard and b"#" not in fake.heard
r = G.detect([G.FakeSilent().port], ALL, OPTS, cancelled=lambda: True)
assert r["log"][-2] == "Stopped." or "Stopped." in r["log"]
print("search: carries on after a find, asks only the ticked families, and stops when told")

# 8. the adapter check
fake = G.FakeSilent()
c = G.check_adapter(fake.port); assert c["ok"], c
c = G.check_adapter("/dev/ttyUSB99"); assert not c["ok"] and "plugged" in c["steps"][0]["detail"]
class Loop(G.Fake):
    def feed(self, buf):
        self.out(buf); return b""
c = G.check_adapter(Loop().port, loopback=True); assert c["ok"] and "came back" in c["steps"][-1]["detail"], c
c = G.check_adapter(fake.port, loopback=True); assert not c["ok"]
assert not fake.changed
print("adapter check: missing port, open port, loop-back pass and fail")
# makes that are never searched: no family, no query string, and detect() refuses them by name
for make in G.NEVER_SEARCHED:
    assert not any(make in f["id"] for f in G.FAMILIES) and not any(make in k for k in G.WHITELIST)
    for fam in (make, make + "_vsp", make.upper()):
        try:
            G.detect(["/dev/null"], [fam]); raise SystemExit(f"{fam} was searched")
        except G.GaugeError:
            pass
assert any("Thyracont" in s and "never searched" in s for s in G.NOT_SEARCHED) and any("MKS" in s and "never searched" in s for s in G.NOT_SEARCHED)
assert G.adapter_id(dict(vendor="0403", product="6001", serial="A1")) != G.adapter_id(dict(vendor="0403", product="6001", serial="A2"))
print("all gauge checks passed")
