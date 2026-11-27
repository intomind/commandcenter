"""Several devices at once, in either mode.

    python3 tests/test_units.py

The page speaks one protocol to the program and to the browser link. Every
device connected is listed from the status's `linked` and drawn live, a run
names its `devices` and each one's `setup`, who wears it among them, every
run going has a panel of its own with its Stop and its markers, recordings
made together are one group, an analysis of several shows every result,
what the program loaded is shown, and more devices than were tested on
one computer is a note. The browser link itself is held to stand-in
devices in tests/browser_link.mjs; these check the page's own part of it.
"""
from __future__ import annotations
import json, pathlib, re, sys, traceback

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from test_hub import HUB_HTML, PAGE_ROUTES, make_hub, render_page   # noqa: E402
from test_placement import one_hub                                   # noqa: E402
from intomind import placement as PL                                 # noqa: E402

ADA, BEA, CY = "Ada's Blue IntoMind One", "Bea's Green IntoMind One", "Cy's Red IntoMind One"
EXPERIMENTS = [dict(name="baseline", doc="d", params=[], enforced={}, prereg={}),
               dict(name="record", doc="d", params=[dict(name="markers", type="text", default="one,two")],
                    enforced={}, prereg={})]


def _entry(device, name, device_id, run=None, running=None, rate=500, wiring=True):
    """One device's entry in `linked`, as the program lists it."""
    caps = dict((one_hub() if wiring else make_hub()).capabilities(), device_id=device_id)
    return dict(device=device, name=name, address=None, connected=True, state="streaming", live=True,
                link_action="Disconnect", fw="1.4.2", running=running, run=run, another_listener=False,
                actual=dict(composed_name=name, rate=rate), caps=caps, contact_detection="unknown",
                prediction=None, embeddings=None, config_err=None)


def _status(linked, runs=(), **top):
    """The status as the program sends it: the first device at the top, every
    device in `linked`, every run going in `runs`."""
    first = linked[0] if linked else None
    return dict(dict(type="status", connected=bool(first), connecting=False, scanning=False, devices=[],
                     another_listener=False, link_action="Disconnect" if first else "Connect",
                     device=first["name"] if first else None, fw=first["fw"] if first else None,
                     running=runs[0]["name"] if runs else None, live=bool(first),
                     state=first["state"] if first else "disconnected", actual=first["actual"] if first else {},
                     caps=first["caps"] if first else {}, contact_detection="unknown", prediction=None,
                     embeddings=None, config_err=None, linked=list(linked), runs=list(runs), loaded=[],
                     load_errors=[]), **top)


TWO = [_entry("u1", ADA, "a0a1a2a3a4a5a6a7"), _entry("u2", BEA, "b0b1b2b3b4b5b6b7")]
ROUTES = {**PAGE_ROUTES, "/api/experiments": EXPERIMENTS, "/api/run": {"ok": True, "run": "r1"},
          "/api/stop": {"ok": True}, "/api/marker": {"cond": "one"}, "/api/scan": {"scanning": True, "devices": []},
          "/api/positions": dict(positions=PL.positions(), regions=list(PL.REGIONS.values())),
          "/api/regions/CPz": PL.regions_under("CPz"), "/api/regions/O1": PL.regions_under("O1")}
KEPT = {"ncc.place.b0b1b2b3b4b5b6b7": json.dumps(dict(position="CPz", other="", notes="", over=None))}


def _units(link="browser", statuses=None, steps=(), wearers=(), kept=KEPT):
    return render_page({"scenario": "units", "link": link, "routes": ROUTES, "kept": kept,
                        "statuses": statuses if statuses is not None else [_status(TWO[:1]), _status(TWO)],
                        "first_key": "ncc.place.a0a1a2a3a4a5a6a7", "experiment": "baseline",
                        "wearers": list(wearers), "steps": list(steps)})


def test_a_device_with_lead_off_detection_on_says_so_above_its_traces_in_either_mode():
    """Whenever a device's lead-off detection is on, by the setting or for a
    contact check, its trace block says the signal may be distorted, and only
    its own: a device with detection off or not yet known says nothing."""
    line = "Contact detection is on. The signal may be distorted."
    on, off = dict(TWO[0], contact_detection="on"), dict(TWO[1], contact_detection="off")
    for link in ("server", "browser"):
        out = _units(link, statuses=[_status([on, off])])
        assert out["trace_lines"] == [line, None], (link, out["trace_lines"])
        out = _units(link, statuses=[_status([on, off]), _status([dict(on, contact_detection="off"), TWO[1]])])
        assert out["trace_lines"] == [None, None], (link, out["trace_lines"])


def test_nothing_says_the_program_holds_one_device_at_a_time():
    root = pathlib.Path(__file__).resolve().parent.parent
    for rel in ("web/index.html", "docs/user.html", "README.md"):
        text = (root / rel).read_text().lower()
        assert "connects one device" not in text and "holds one device" not in text, rel


def test_every_device_in_the_status_is_listed_and_drawn_live_in_either_mode():
    """The devices come from `linked`, whichever link sent the status: one
    tab each, the one added last shown, one trace block each labeled with
    its device, as many canvases as it has channels, and Add device offers
    another. Served by the program the press lists what is on the air."""
    for link in ("server", "browser"):
        out = _units(link)
        assert out["tabs_hidden"] is False and out["add_hidden"] is False, link
        assert [t["text"] for t in out["tabs"]] == [ADA, BEA], link
        assert "cur" in out["tabs"][1]["className"], "the device added last is not the one shown"
        assert out["traces"] == [dict(head=ADA, canvases=4), dict(head=BEA, canvases=4)], out["traces"]
        assert out["led"] == "2 devices streaming", out["led"]
        assert "Ada&#39;s Blue IntoMind One" in out["devinfo_first"]["html"], "showing the first device did not show it"
        assert out["fetches_about"] and all(u.endswith("?device=u2") or u.endswith("?device=u1") for u in out["fetches_about"]), \
            out["fetches_about"]
        if link == "browser":
            assert out["chosen"] == [None] and not out["picker_open"], "Add device did not ask the browser for another device"
        else:
            assert out["chosen"] == [] and out["picker_open"], "Add device did not list what is on the air"
    one = render_page({"scenario": "units", "link": "server", "routes": ROUTES, "statuses": [_status(TWO[:1])],
                       "first_key": "ncc.place.a0a1a2a3a4a5a6a7", "experiment": "baseline"})
    assert one["tabs_hidden"] is True and one["add_hidden"] is False and one["traces"] == [dict(head=ADA, canvases=4)]
    assert one["led"] == f"{ADA} streaming" and one["record_from"] == []


def test_a_run_names_its_devices_and_each_ones_setup_with_who_wears_it():
    """With more than one device connected the page asks whom each is worn
    by, and the run carries `devices`, the one shown first, and each one's
    own `setup`: where it sits, and who wears it. Run waits only until
    every device recording can say where it sat."""
    out = _units(wearers=["ada", "bea"])
    assert out["record_from"] == [dict(text=" " + ADA, checked=False, disabled=False, wearer="", placeholder="worn by"),
                                  dict(text=" " + BEA, checked=True, disabled=False, wearer="", placeholder="worn by")], out["record_from"]
    assert out["run_disabled_one"] is False, "the device shown has its position and Run still waits"
    assert out["wait_both"] == f"Choose where {ADA} sits to record."
    assert out["run_disabled_both"] and not out["run_disabled_placed"]
    assert out["run"][0]["url"] == "/api/run", out["run"][0]["url"]
    body = json.loads(out["run"][0]["body"])
    assert body["devices"] == ["u2", "u1"], body["devices"]
    assert body["setup"] == {"u2": {"placement": {"position": "CPz", "note": "", "over": {}}, "subject_id": "bea"},
                             "u1": {"placement": {"position": "O1", "note": "", "over": {}}, "subject_id": "ada"}}, body["setup"]
    assert body["placement"] == {"position": "CPz", "note": "", "over": {}}
    assert "units" not in body and "placements" not in body


def _run_messages(run, device, name="record"):
    return [dict(type="started", run=run, devices=[device], name=name, params={}, cfg={}, cfgs={}),
            dict(type="markers", run=run, devices=[device], names=["one", "two"])]


def test_every_run_going_has_its_own_panel_stop_and_markers():
    """Two runs at once on different devices: each has its panel with the
    devices it records, its markers, its cue and its progress, a marker
    names its run, Stop names its run, the cue box says every run's cue,
    and a run done closes its panel while the other goes on. In the browser
    a device a run has is not offered to another, and Run stays offered
    while a device is free; served by the program it stays offered and is
    marked, since the program refuses only what a step records now."""
    going = [dict(run="A1", name="record", devices=["u1"], params={}), dict(run="B2", name="record", devices=["u2"], params={})]
    busy = [dict(TWO[0], run="A1", running="record"), dict(TWO[1], run="B2", running="record")]
    steps = [dict(send=_run_messages("A1", "u1")),
             dict(send=_run_messages("B2", "u2") + [dict(type="cue", run="B2", devices=["u2"], text="Close your eyes"),
                                                    dict(type="progress", run="A1", devices=["u1"], frac=0.5),
                                                    _status(busy, going)],
                  press=dict(run="A1", marker=0)),
             dict(press=dict(run="B2")),
             dict(send=[dict(type="done", run="A1", devices=["u1"], name="record", labels=["record_x"]),
                        _status([TWO[0], busy[1]], going[1:])]),
             dict(send=[dict(type="done", run="B2", devices=["u2"], name="record", labels=["record_y"]), _status(TWO)])]
    for link in ("browser", "server"):
        out = _units(link, steps=steps)
        assert out["panels_from_status"] == []
        first, second, stopped, one_done, both_done = out["steps"]
        assert [p["title"] for p in first["panels"]] == [f"record on {ADA}"]
        assert first["panels"][0]["markers"] == ["one", "two"]
        assert first["cue_hidden"] and first["run_disabled"] is False
        assert [p["title"] for p in second["panels"]] == [f"record on {ADA}", f"record on {BEA}"], second["panels"]
        assert second["panels"][0]["bar"] == "50.0%" and second["panels"][1]["cue"] == "Close your eyes"
        assert second["cue"] == f"record on {BEA}: Close your eyes" and not second["cue_hidden"]
        assert second["led"] == "Recording record, record"
        assert [json.loads(c["body"]) for c in second["pressed"] if c["url"] == "/api/marker"] == [{"run": "A1", "name": "one"}]
        assert [json.loads(c["body"]) for c in stopped["pressed"] if c["url"] == "/api/stop"] == [{"run": "B2"}]
        rows = {r["text"]: r for r in second["record_from"]}
        assert set(rows) == {f" {ADA} (in record)", f" {BEA} (in record)"}, rows
        if link == "browser":
            assert all(r["disabled"] and not r["checked"] for r in rows.values()), rows
            assert second["run_disabled"] and second["wait"] == "Every device connected is in a run. Stop one, or add a device, to record."
        else:
            assert not any(r["disabled"] for r in rows.values()), rows
            assert not second["run_disabled"] and second["wait"] == ""
        assert [p["id"] for p in one_done["panels"]] == ["B2"] and not one_done["run_disabled"]
        free = {r["text"]: r["disabled"] for r in one_done["record_from"]}
        assert free == {f" {ADA}": False, f" {BEA} (in record)": link == "browser"}, \
            "a device whose run is done is not offered again, or one still in a run is"
        assert both_done["panels"] == [] and both_done["cue_hidden"] and both_done["led"] == "2 devices streaming"


def test_a_run_listed_by_a_status_this_page_did_not_see_start_has_a_panel_too():
    going = [dict(run="C3", name="baseline", devices=["u1", "u2"], params={})]
    busy = [dict(TWO[0], run="C3", running="baseline"), dict(TWO[1], run="C3", running="baseline")]
    out = _units(statuses=[_status(busy, going)], steps=[dict(send=[_status(TWO)])])
    assert out["panels_from_status"] == [dict(id="C3", title=f"baseline on {ADA}, {BEA}", cue="", bar="", markers=[])]
    assert out["steps"][0]["panels"] == [], "a run no status lists any more still has a panel"


def test_more_than_two_devices_or_two_above_250_samples_per_second_is_a_note_never_a_block():
    three = TWO + [_entry("u3", CY, "c0c1c2c3c4c5c6c7")]
    shown = "The Command Center was tested with two devices streaming 250 samples per second each on one computer."
    placed = {**KEPT, "ncc.place.c0c1c2c3c4c5c6c7": KEPT["ncc.place.b0b1b2b3b4b5b6b7"]}
    out = _units(statuses=[_status(three)], kept=placed)
    assert out["load_note"] == f"3 devices are connected, and 3 devices stream above 250 samples per second. {shown} " \
                               "Nothing is refused, so watch each recording for gaps.", out["load_note"]
    assert not out["load_note_hidden"] and out["run_disabled_one"] is False
    assert out["traces"] == [dict(head=n, canvases=4) for n in (ADA, BEA, CY)]
    fast = _units(statuses=[_status(TWO)])
    assert fast["load_note"].startswith("2 devices stream above 250 samples per second. " + shown), fast["load_note"]
    slow = _units(statuses=[_status([dict(e, actual=dict(e["actual"], rate=250)) for e in TWO])])
    assert slow["load_note"] == "" and slow["load_note_hidden"]


def test_each_device_says_its_own_state_in_its_tab_its_trace_and_the_light_in_either_mode():
    """A device plugged in is amber in its tab, says so on its trace and in
    the light, and the other streams on as it was. A device streaming a
    signal that is not its electrodes says which on its trace."""
    plugged = dict(TWO[1], state="plugged in", live=False)
    synthetic = dict(TWO[0], actual=dict(TWO[0]["actual"], signal_source="synthetic"))
    for link in ("server", "browser"):
        out = _units(link, statuses=[_status([synthetic, plugged])])
        assert [t["className"] for t in out["tabs"]] == ["unit", "unit cur"] and out["traces"] == [
            dict(head=f"{ADA} (a synthetic signal)", canvases=4), dict(head=f"{BEA} (plugged in)", canvases=4)], out["traces"]
        assert out["led"] == f"{BEA} plugged in", out["led"]
    leds = render_page({"scenario": "operations", "routes": ROUTES, "statuses": [_status([synthetic, plugged])]})["tabs"]
    assert [t["led"] for t in leds] == ["led green", "led amber"], leds
    assert leds[1]["title"] == "Plugged in, so stopped: it does not record on USB power. Unplug it to record."
    assert leds[0]["title"] == "Streaming a synthetic signal"


def test_the_light_says_each_devices_own_state_in_either_mode():
    """The light says the state of the device: streaming only while it
    streams, connected and not streaming, or taking an update. Several in
    one state are counted, and several in different states are each named
    with theirs."""
    connected = dict(TWO[0], state="connected", live=False)
    updating = dict(TWO[1], state="updating", live=False)
    for link in ("server", "browser"):
        led = lambda linked: _units(link, statuses=[_status(linked)])["led"]
        assert led([connected]) == f"{ADA} connected, not streaming", (link, led([connected]))
        assert led([updating]) == f"{BEA} taking an update"
        assert led([connected, updating]) == f"{ADA} connected, not streaming, {BEA} taking an update"
        assert led([connected, dict(TWO[1], state="connected", live=False)]) == "2 devices connected, not streaming"
        assert led(TWO[:1]) == f"{ADA} streaming" and led(TWO) == "2 devices streaming"
    lights = render_page({"scenario": "operations", "routes": ROUTES, "statuses": [_status([updating])]})["led"]
    assert lights == dict(text=f"{BEA} taking an update", className="led amber"), lights


def test_each_device_shows_its_battery_between_its_light_and_its_name_in_either_mode():
    """The battery level each device's own status reports carry, the latest
    one heard, shows between the device's light and its name: for one
    device beside the light, and for each of several in its own button, each
    with its own level, as a cell filled to the charge and the number, which
    a screen reader reads as "battery 61%". A new status changes it, and a
    device that reports none shows none, its light and its name as they
    were."""
    def shown(level):
        return dict(text=f"{level}%", role="img", label=f"battery {level}%", charge=f"{level}%", cell_hidden=True)
    for link in ("server", "browser"):
        one = _units(link, statuses=[_status([dict(TWO[0], battery_percent=61)])],
                     steps=[dict(send=[_status([dict(TWO[0], battery_percent=58)])]),
                            dict(send=[_status([dict(TWO[0], battery_percent=None)])])])
        assert one["tabs_hidden"] and one["led_battery"] == shown(61), (link, one["led_battery"])
        assert one["led"] == f"{ADA} streaming", one["led"]
        assert [s["led_battery"] for s in one["steps"]] == [shown(58), None], one["steps"]
        assert [s["led"] for s in one["steps"]] == [f"{ADA} streaming"] * 2
        none = _units(link, statuses=[_status([dict(TWO[0], battery_percent=None)])])
        assert none["led_battery"] is None and none["led"] == f"{ADA} streaming", none["led_battery"]
        both = [dict(TWO[0], battery_percent=61), dict(TWO[1], battery_percent=8)]
        later = [dict(TWO[0], battery_percent=60), dict(TWO[1], battery_percent=None)]
        out = _units(link, statuses=[_status(TWO[:1]), _status(both)], steps=[dict(send=[_status(later)])])
        assert [t["parts"] for t in out["tabs"]] == [["led", "batt", "name"]] * 2, out["tabs"]
        assert [t["battery"] for t in out["tabs"]] == [shown(61), shown(8)], out["tabs"]
        assert [t["text"] for t in out["tabs"]] == ["61%" + ADA, "8%" + BEA], out["tabs"]
        assert out["led_battery"] is None and out["led"] == "2 devices streaming", out["led_battery"]
        step = out["steps"][0]
        assert [t["parts"] for t in step["tabs"]] == [["led", "batt", "name"], ["led", "name"]], step["tabs"]
        assert [t["battery"] for t in step["tabs"]] == [shown(60), None] and step["tabs"][1]["text"] == BEA, step["tabs"]
        assert [t["className"] for t in step["tabs"]] == [t["className"] for t in out["tabs"]]
        assert step["led_battery"] is None and step["led"] == "2 devices streaming"


def test_recordings_made_together_are_one_group_by_run():
    """Two recordings of one run, saying the same run and naming each other
    under together, are one group with a head that selects both, each
    saying which were made with it. A recording alone is listed on its own,
    in no group."""
    run = dict(experiment="baseline", started_utc="2026-11-04T10:00:00.000Z")
    caps = [dict(label="baseline_g12_20261104-100000_a0a1a2a3a4a5a6a7", n=500, gain=12, fs_effective=500.0, integrity="ok",
                 has_events=True, run=run, together=["baseline_g6_20261104-100000_b0b1b2b3b4b5b6b7"], subject_id="ada"),
            dict(label="baseline_g6_20261104-100000_b0b1b2b3b4b5b6b7", n=490, gain=6, fs_effective=500.0, integrity="ok",
                 has_events=True, run=run, together=["baseline_g12_20261104-100000_a0a1a2a3a4a5a6a7"], subject_id="bea"),
            dict(label="baseline_g12_20261103-090000", n=500, gain=12, fs_effective=500.0, integrity="ok", has_events=False)]
    out = render_page({"scenario": "captures", "routes": {**PAGE_ROUTES, "/api/captures": caps}})
    html = out["caps"]["html"]
    groups = re.findall(r'<div class=capgroup><div class=caphead data-g="([^"]+)"[^>]*>([^<]+)</div>', html)
    assert groups == [("baseline_g12_20261104-100000_a0a1a2a3a4a5a6a7|baseline_g6_20261104-100000_b0b1b2b3b4b5b6b7",
                       "2 recordings together: baseline at 2026-11-04T10:00:00.000Z")], groups
    assert "together: baseline_g6_20261104-100000_b0b1b2b3b4b5b6b7" in html
    assert "together: baseline_g12_20261104-100000_a0a1a2a3a4a5a6a7" in html
    assert "worn by ada" in html and "worn by bea" in html
    assert html.count("class=capgroup") == 1 and html.count("class=cap ") == 3
    # Recordings from the package, which name each other under together without a run, group too.
    bare = [dict(c, run=None) for c in caps[:2]]
    html = render_page({"scenario": "captures", "routes": {**PAGE_ROUTES, "/api/captures": bare}})["caps"]["html"]
    assert html.count("class=capgroup") == 1 and "2 recordings together: a run" in html


def test_an_analysis_of_several_recordings_shows_every_result():
    """An analysis that takes several recordings together is offered as
    such. One that takes one runs on each, and every result is shown under
    its recording's name, a failed one saying why in its place: nothing
    analyzes only the first silently."""
    anas = [dict(name="summary", doc="d", needs_events=False, params=[], several=False),
            dict(name="t_compare", doc="d", needs_events=False, params=[], several=True)]
    channel = dict(dc_uv=1.0, ac_rms_uv=2.0, pp_over_rms=3.0, rms_1_45_uv=4.0, psd_5_45=5.0, psd_100_200=6.0,
                   slope_2_40=-1.2, peak_hz=10.0, psd_60=0.1, saturation_pct=0.0, bands={"alpha": 10.0})
    first = dict(label="first", fs=500.0, n=100, kept_frac=1.0, channels=[channel], _analysis="summary", _params={}, _label="first")
    answer = dict(first, results=[first, dict(_analysis="summary", _params={}, _label="second", _error="not this one")])
    caps = [dict(label=l, n=100, gain=12, fs_effective=500.0, integrity="ok") for l in ("first", "second")]
    out = render_page({"scenario": "analysis", "selected": ["first", "second"], "analysis": "summary",
                       "routes": {**PAGE_ROUTES, "/api/analyses": anas, "/api/captures": caps, "/api/analyze": answer}})
    assert '<option value="t_compare">t_compare (all selected together)</option>' in out["options"], out["options"]
    assert '<option value="summary">summary</option>' in out["options"]
    assert out["asked"][0] == {"analysis": "summary", "labels": ["first", "second"], "params": {}}
    html = out["result"]["html"]
    assert html.index("first</h4>") < html.index("second</h4>"), html
    assert "<p class=err>not this one</p>" in html
    assert html.count("<table>") == 1, "the first recording's result is not the one table shown"


def test_what_the_program_loaded_is_shown_and_offered_as_the_librarys_own():
    exps = EXPERIMENTS + [dict(name="t_loaded", doc="d", params=[], enforced={}, prereg={})]
    anas = [dict(name="summary", doc="d", needs_events=False, params=[], several=False),
            dict(name="t_counted", doc="d", needs_events=False, params=[], several=True)]
    status = _status(TWO[:1], loaded=[dict(path="/somewhere/mine.py", experiments=["t_loaded"], analyses=["t_counted"]),
                                     dict(path="/somewhere/more/a.py", experiments=[], analyses=[])],
                     load_errors=[dict(path="/somewhere/broken.py", error="this file is broken (line 5)")])
    out = render_page({"scenario": "loaded", "status": status,
                       "routes": {**PAGE_ROUTES, "/api/experiments": exps, "/api/analyses": anas}})
    assert out["box_hidden"] is False
    assert out["lines"] == [dict(text="Loaded /somewhere/mine.py: experiments t_loaded and analyses t_counted.", className="note"),
                            dict(text="Loaded /somewhere/more/a.py: nothing registered.", className="note"),
                            dict(text="Could not load /somewhere/broken.py: this file is broken (line 5)",
                                 className="note warn")], out["lines"]
    assert '<option value="t_loaded">t_loaded (yours)</option>' in out["exp_options"], out["exp_options"]
    assert '<option value="baseline">baseline</option>' in out["exp_options"]
    assert '<option value="t_counted">t_counted (yours) (all selected together)</option>' in out["ana_options"], out["ana_options"]
    quiet = render_page({"scenario": "loaded", "status": _status(TWO[:1]), "routes": PAGE_ROUTES})
    assert quiet["box_hidden"] is True and quiet["lines"] == []


def test_a_file_of_your_own_loads_through_the_browser_link_and_only_there():
    """Opened on its own, the page offers a file picker: the file goes to
    the link, the lists are read again, so what it registered is offered at
    once, and the status that follows marks it as the person's own. A load
    that fails is said beside the picker. Served by the program, no picker:
    files load from its command line alone."""
    mine = dict(name="t_mine", doc="A protocol of my own.", params=[dict(name="seconds", type="number", default=1)],
                enforced={}, prereg={})
    anas = [dict(name="summary", doc="d", needs_events=False, params=[], several=False),
            dict(name="t_counted", doc="d", needs_events=False, params=[], several=True)]
    after = {"/api/experiments": EXPERIMENTS + [mine], "/api/analyses": anas}
    status = _status(TWO[:1], loaded=[dict(path="mine.js", experiments=["t_mine"], analyses=["t_counted"])])
    out = render_page({"scenario": "own_file", "link": "browser", "routes": dict(ROUTES), "after_load": after,
                       "file": "mine.js", "status": status})
    assert out["box_hidden"] is False and out["docs_site_hidden"] is False
    assert out["loaded"] == ["mine.js"] and out["error"] == ""
    assert out["fetched"][:2] == ["/api/experiments", "/api/analyses"], out["fetched"]
    assert '<option value="t_mine">t_mine</option>' in out["exp_options"], out["exp_options"]
    assert '<option value="t_counted">t_counted (all selected together)</option>' in out["ana_options"], out["ana_options"]
    assert out["lines"] == [dict(text="Loaded mine.js: experiments t_mine and analyses t_counted.", className="note")], out["lines"]
    assert '<option value="t_mine">t_mine (yours)</option>' in out["exp_options_marked"], out["exp_options_marked"]
    assert '<option value="t_counted">t_counted (yours) (all selected together)</option>' in out["ana_options_marked"]
    failed = render_page({"scenario": "own_file", "link": "browser", "routes": dict(ROUTES), "file": "notes.txt",
                          "load_fails": "choose a JavaScript file of your own"})
    assert failed["loaded"] == ["notes.txt"] and failed["error"] == "choose a JavaScript file of your own"
    assert failed["fetched"] == [], "the lists were read again after a load that failed"
    served = render_page({"scenario": "own_file", "link": "server", "routes": dict(ROUTES)})
    assert served["box_hidden"] is True and served["docs_site_hidden"] is True
    html = HUB_HTML.lower()
    assert "load your own experiments and analyses" in html
    assert "script-src 'unsafe-inline' 'self' blob:;" in html \
        and "connect-src 'self' https://download.intomind.com https://feedback.intomind.com;" in html, \
        "the page's policy changed"


def test_head_trainings_states_render_from_the_registry_and_basic_shows_them_when_the_pair_is_own():
    states = "Relaxed | Relax. Breathe slowly and let your mind wander.\nMental math | Mental arithmetic."
    def exp(pair):
        return dict(name="head_training", doc="Train a head.", params=[
            dict(name="pair", type="select", default=pair, choices=["eyes", "jaw", "mental", "own"]),
            dict(name="states", type="textarea", default=states),
            dict(name="rep_length", type="number", default=15), dict(name="reps", type="number", default=8),
            dict(name="note", type="text", default="")])
    def shown(pair, tier):
        out = render_page({"scenario": "params", "experiment": "head_training", "tier": tier,
                           "routes": {**PAGE_ROUTES, "/api/experiments": [exp(pair)]}})
        return out["params"]["html"]
    html = shown("own", "basic")
    assert re.findall(r'data-p="([^"]+)"', html) == ["pair", "states", "rep_length", "reps"], html
    assert "Your own states, one to a line: name | cue words" in html and "The pair of states" in html
    assert '<textarea data-p="states">Relaxed | Relax. Breathe slowly and let your mind wander.\nMental math | Mental arithmetic.</textarea>' in html
    assert re.findall(r'data-p="([^"]+)"', shown("mental", "basic")) == ["pair", "rep_length", "reps"]
    assert re.findall(r'data-p="([^"]+)"', shown("mental", "intermediate")) == ["pair", "states", "rep_length", "reps", "note"]


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = []
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
        except Exception as e:
            failed.append(t.__name__)
            print(f"  FAIL  {t.__name__}: {e}")
            if "-v" in sys.argv:
                traceback.print_exc()
    print(f"\n{len(tests) - len(failed)}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
