"""Where the device sat: the picker's routes in the program, and every
recording made with a position saying the same thing through the program and
through the page's browser link.

    python3 tests/test_placement.py

A device whose profile carries a wiring preset goes on a head at one
position, chosen on the page, and every recording from it carries the layout
and that placement. The program builds the placement with the Python library
and the browser link with the JavaScript package, and the two recorders must
write the same montage and placement for the same choice. That is checked
here on the parts of the manifest the placement makes; the rest of a manifest
is the run's own (its times, its samples, the software that made it).
"""
from __future__ import annotations
import json, os, pathlib, shutil, subprocess, sys, tempfile, traceback, types

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import hub                                        # noqa: E402
# No test reaches the network: what the update site offers comes from a
# test's own stand-in, and with none the site cannot be reached.
from tests_support import offline                  # noqa: E402
hub.fetch_image = offline
from intomind import client                       # noqa: E402
from intomind import experiments as X             # noqa: E402
from intomind import placement as PL              # noqa: E402
from intomind import protocol as P                # noqa: E402
from intomind import provenance as prov           # noqa: E402
from tests_support import FakeDev                 # noqa: E402
from test_hub import Req, body_of, held, make_hub, refused, run  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent

#: The IntoMind One's device info, from the protocol's conformance vectors.
ONE = ("0104010402041840420f0020aa4400edf70700a0a1a2a3a4a5a6a7500101070001020304050607086000"
       "f401d00704200010f40000700400002006000000000000000000000000000000000003000000")
ONE_INFO = P.decode_device_info(bytes.fromhex(ONE))

#: What the manifest records about where the electrodes were.
PLACED = ("montage", "montage_error", "montage_matches_device", "montage_source",
          "electrode_layout", "placement")


def one_hub():
    return make_hub(info=ONE_INFO)


def test_a_device_with_a_wiring_preset_says_so_and_one_without_says_nothing():
    caps = one_hub().capabilities()
    assert caps["wiring"] == FakeDev(info=ONE_INFO).profile()["wiring"], "the wiring is not the library's"
    assert caps["wiring"]["layout"]["key"] == "one-locus-4"
    assert make_hub().capabilities()["wiring"] is None, "a hardware version with no preset was given one"


def test_the_positions_and_what_is_under_them_come_from_the_library():
    out = body_of(run(hub.api_positions(Req())))
    assert out["positions"] == PL.positions() and out["regions"] == list(PL.REGIONS.values())
    assert [p["key"] for p in out["positions"]][-1] == "other"
    assert body_of(run(hub.api_regions(Req(position="CPz")))) == PL.regions_under("CPz")
    assert body_of(run(hub.api_regions(Req(position="other")))) == []
    assert refused(hub.api_regions, Req(position="Zz")) == 400
    try:
        run(hub.api_regions(Req(position="Zz")))
    except hub.web.HTTPException as e:
        assert e.text == ('"Zz" is not a position. There are 78 on offer, the 10-10 codes and "other" for anywhere '
                          "else, its place written in the note, and the list of where the device sits offers every "
                          "one. The 32 names of places on the head, such as top-of-head and nape, are accepted as "
                          "well."), e.text


def test_a_run_on_a_device_with_a_preset_says_where_it_sat_and_refuses_without():
    h = one_hub()
    try:
        run(h.prepare_run(X.REGISTRY["baseline"], {}, "basic", {}))
    except RuntimeError as e:
        assert str(e) == "choose where the device sits first: every recording from it says where it was"
    else:
        raise AssertionError("a run with no position was armed")
    lay = h.dev.profile()["wiring"]["layout"]
    cfg = run(h.prepare_run(X.REGISTRY["baseline"], {}, "basic", {}, dict(position="CPz", note="", over={})))
    assert cfg["electrode_layout"] == lay
    assert cfg["placement"] == PL.placement(lay, position="CPz")
    named = {s["key"]: ["superior-parietal-lobule"] for s in lay["slots"]}
    cfg = run(h.prepare_run(X.REGISTRY["baseline"], {}, "basic", {},
                            dict(position="other", note="the left forearm", over=named)))
    assert cfg["placement"]["sites"] == {s["key"]: "other" for s in lay["slots"]}
    assert cfg["placement"]["note"] == "the left forearm" and cfg["placement"]["over"] == named


def test_a_device_without_a_preset_records_no_layout_or_placement():
    cfg = run(make_hub().prepare_run(X.REGISTRY["baseline"], {}, "basic", {}, dict(position="CPz")))
    assert "electrode_layout" not in cfg and "placement" not in cfg


def test_the_run_route_passes_the_position_and_refuses_without_one():
    dev = FakeDev(info=ONE_INFO)
    dev.config = dict(gain=12, rate_sps=500, mode="normal", leadoff=False)
    body = dict(name="baseline", params={}, tier="basic")
    with held(dev):
        assert refused(hub.api_run, Req(body)) == 409
        assert refused(hub.api_run, Req(dict(body, placement=dict(position="Zz")))) == 409
        assert hub.hub.runs == {}, "a refused run holds nothing"


def test_each_device_of_a_run_says_where_it_sat_from_its_own_setup():
    """In a run of several, each device's own setup says where it sits, in
    place of the run's placement, and lands in its own recording beside who
    wears it. A device with a wiring preset and no position refuses the run,
    as one alone does."""
    import dataclasses
    from test_hub import Bench, given, refusal
    with Bench(2) as b:
        for k, d in enumerate(b.devices):
            d.info = dataclasses.replace(ONE_INFO, device_id=b.ids[k])
        first, second = b.ids
        setup = {first: dict(placement=dict(position="CPz", note="", over={}), subject_id="s1"),
                 second: dict(placement=dict(position="O1", note="behind the ear", over={}))}

        async def go():
            await b.connect()
            missing = await refusal(hub.api_run, Req(dict(name="baseline", params=given("baseline", seconds=1),
                                                          setup={first: setup[first]})))
            r = body_of(await hub.api_run(Req(dict(name="baseline", params=given("baseline", seconds=1),
                                                   setup=setup))))
            await b.finish()
            return missing, r
        missing, r = run(go())
        assert missing == (409, "choose where the device sits first: every recording from it "
                                "says where it was"), missing
        lay = FakeDev(info=ONE_INFO).profile()["wiring"]["layout"]
        plain = lambda x: json.loads(json.dumps(x))  # noqa: E731
        assert r["cfgs"][first]["placement"] == plain(PL.placement(lay, position="CPz"))
        assert r["cfgs"][second]["placement"] == plain(PL.placement(lay, position="O1", note="behind the ear"))
        labels = b.heard(r["run"], "done")[0]["labels"]
        metas = [b.meta(n) for n in labels]
        assert [{x["scalp"]["key"] for x in m["placement"]["slots"] if x.get("scalp")} for m in metas] == \
            [{"CPz"}, {"O1"}]
        assert metas[1]["placement"]["note"] == "behind the ear"
        assert all(m["montage_source"] == "placement" for m in metas)
        assert metas[0]["subject_id"] == "s1" and metas[1]["subject_id"] != "s1"


def test_the_page_waits_for_a_position_and_sends_it_with_every_run():
    """The picker on the page itself: it appears for a device with a preset,
    offers the library's positions as text, keeps Record waiting until a
    position is chosen (and, for other, described), and every run carries
    the position and the note, the place in a person's words first."""
    from test_hub import PAGE_ROUTES, render_page, served, _Rendered
    caps = one_hub().capabilities()
    status = served(dict(connected=True, caps=caps, actual={}, devices=[]), device=caps["device_id"])
    hostile = dict(PL.positions()[0], key='Nz"><img src=x onerror=alert(1)>')
    routes = {**PAGE_ROUTES,
              "/api/experiments": [dict(name="baseline", doc="d", params=[], enforced={}, prereg={})],
              "/api/positions": dict(positions=[hostile] + PL.positions(), regions=list(PL.REGIONS.values())),
              "/api/regions/CPz": PL.regions_under("CPz"), "/api/regions/other": [],
              "/api/run": {"ok": True}}
    out = render_page({"scenario": "placement", "status": status, "routes": routes, "experiment": "baseline"})
    assert out["box_hidden"] is False, "a device with a preset shows no picker"
    assert _Rendered(out["options"]["html"]).handlers == [], "a position's name became markup"
    assert out["run_disabled_before"] and out["wait_before"] == "Choose where the device sits to record."
    assert not out["run_disabled_chosen"], "a position was chosen and Record still waits"
    assert "Under CPz, as measured: postcentral gyrus (in 62.5% of one study's participants)" in out["under"]["text"]
    cpz = json.loads(out["run_cpz"][0]["body"])["placement"]
    assert cpz == {"position": "CPz", "note": "", "over": {}}, cpz
    assert out["run_disabled_other"] and out["wait_other"] == "Say where it sits, in your words, to record."
    assert not out["run_disabled_described"]
    other = json.loads(out["run_other"][0]["body"])["placement"]
    assert other == {"position": "other", "note": "the left forearm\n\nheld with a strap", "over": {}}, other
    kept = json.loads(out["kept"][f"ncc.place.{caps['device_id']}"])
    assert kept["position"] == "other" and kept["other"] == "the left forearm", "the choice is not kept for the next recording"


def test_a_device_without_a_preset_shows_no_picker_and_record_does_not_wait():
    from test_hub import PAGE_ROUTES, render_page, served
    caps = make_hub().capabilities()
    status = served(dict(connected=True, caps=caps, actual={}, devices=[]))
    routes = {**PAGE_ROUTES, "/api/experiments": [dict(name="baseline", doc="d", params=[], enforced={}, prereg={})]}
    out = render_page({"scenario": "device_status", "status": status, "routes": routes})
    assert out["place_hidden"] is True, "a device with no preset was shown a picker"
    assert out["run_disabled"] is False, "Record waits for a position on a device that has none to give"


def _program_manifest(choice: dict, tmp: pathlib.Path) -> dict:
    """What the program's recorder writes for a choice: the run's settings as
    the program prepares them, saved by the library's recorder, which every
    experiment saves through, with the same device's info."""
    h = one_hub()
    cfg = run(h.prepare_run(X.REGISTRY["baseline"], {}, "basic", {}, choice))
    dev = client.Device(types.SimpleNamespace(address="02:00:00:00:00:01", name="IntoMind One", details={}))
    dev.info = ONE_INFO
    label = "t_" + choice["position"].lower() + str(len(list(tmp.glob("*.meta.json"))))
    X.Recorder().save(dev, label, dict(cfg, experiment="baseline"), [])
    return json.loads((tmp / f"{label}.meta.json").read_text())


def test_the_program_and_the_browser_record_the_same_placement():
    node = shutil.which("node") or shutil.which("nodejs")
    assert node, "node is not on PATH, so the browser link cannot be run"
    out = pathlib.Path(tempfile.mkdtemp(prefix="cc_placement_")) / "browser.json"
    r = subprocess.run([node, str(HERE / "browser_link.mjs")], capture_output=True, text=True,
                       timeout=450, env=dict(os.environ, PLACEMENT_OUT=str(out)))
    assert out.exists(), f"the browser link wrote no recordings: {r.stdout[-400:]}{r.stderr[-400:]}"
    browser = json.loads(out.read_text())
    assert browser["info"] == ONE, "the browser link recorded with another device"
    before = prov.CAPTURES
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cc_captures_")) / "captures"
    prov.use_captures_dir(tmp)
    try:
        for name, choice in browser["choices"].items():
            mine = _program_manifest(choice, pathlib.Path(prov.CAPTURES))
            theirs = json.loads(browser["manifests"][name])
            for key in PLACED:
                assert json.dumps(mine[key]) == json.dumps(theirs[key]), \
                    f"{name}: {key} differs\n  program: {json.dumps(mine[key])[:300]}\n  browser: {json.dumps(theirs[key])[:300]}"
            assert mine["montage_source"] == "placement", f"{name}: the montage was not built from the placement"
    finally:
        prov.use_captures_dir(before)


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
