"""What the hub and its page must be true about.

    python3 tests/test_hub.py

No device, no BLE, no network. Three things are checked here that nothing else
can check: that the runner arms a recording without touching the instrument,
that the page renders from what the device declared rather than from a list
kept in the page, and that the server answers only its own machine.
"""
from __future__ import annotations
import asyncio, inspect, json, pathlib, re, shutil, subprocess, sys, \
       tempfile, traceback, warnings

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import hub                                        # noqa: E402
# No test reaches the network: what the update site offers comes from a
# test's own stand-in, and with none the site cannot be reached.
from tests_support import offline                  # noqa: E402
hub.fetch_image = offline
from intomind import analysis as A                # noqa: E402
from intomind import experiments as X             # noqa: E402
from intomind import export as EXPORT             # noqa: E402
from intomind import instrument as I              # noqa: E402
from intomind import protocol as P                # noqa: E402
from intomind import provenance as prov           # noqa: E402
from html.parser import HTMLParser                # noqa: E402
from tests_support import (FULL, FakeDev, device_info,  # noqa: E402
                           envelope, fake_prediction, fake_sample)

HUB_HTML = (pathlib.Path(__file__).resolve().parent.parent
            / "web" / "index.html").read_text()
HUB_PY = (pathlib.Path(__file__).resolve().parent.parent
          / "hub.py").read_text()
DOCS = pathlib.Path(__file__).resolve().parent.parent / "docs"
ROOT = pathlib.Path(__file__).resolve().parent.parent


def make_program():
    """The program with nothing connected and no radio, keeping every message
    it sends in `emitted`."""
    h = hub.Hub()
    h.emitted = []

    async def emit(m):
        h.emitted.append(m)
    h.emit = emit
    return h


def attach(h, dev, address=None):
    """Hold `dev` in the program `h`, as a device the scan heard and the
    session connected is held, and give back its Unit."""
    h.session.devices.append(dev)
    return h._hold(dev, address or f"02:00:00:00:00:{len(h.units) + 1:02x}")


def make_hub(*, dc=1500.0, info=None, config=None):
    """A program holding one stand-in device, given back as that device's
    Unit, whose `hub` is the program. Every message the program sends is in
    `emitted`."""
    h = make_program()
    dev = FakeDev(dc=dc, info=info)
    dev.config = dict(config if config is not None else
                      dict(gain=12, rate_sps=500, mode="normal",
                           leadoff=False))
    u = attach(h, dev)
    u._gain, u._rate = 12, 500
    u.emitted = h.emitted
    return u


class held:
    """`dev` held by the program the routes answer from, and let go after."""

    def __init__(self, dev):
        self.dev = dev

    def __enter__(self):
        self.before, hub.hub = hub.hub, make_program()
        return attach(hub.hub, self.dev)

    def __exit__(self, *exc):
        hub.hub = self.before


CONSENT = {"who": "ada", "granted_utc": "2026-07-10T06:00:00Z"}


def run(coro):
    return asyncio.run(coro)


class Req:
    """The three things a route reads off a request: its body, its query and
    its path's parts."""

    def __init__(self, body=None, query=None, **match):
        self._body = body or {}
        self.query = dict(query or {})
        self.match_info = match
        self.headers = {}

    async def json(self):
        return self._body


def body_of(response):
    return json.loads(response.body)


def refused(fn, *a, **kw):
    """The status a route refused with, or None if it did not refuse."""
    try:
        run(fn(*a, **kw))
    except hub.web.HTTPException as e:
        return e.status
    return None


# ------------------------------------------- experiments never set settings
def test_a_run_arms_without_configuring_the_instrument():
    """The settings the user set are the settings they get at Record. A run
    reads the configuration and records at it. It issues no configuration
    command of its own."""
    h = make_hub()
    h.dev.commands.clear()
    cfg = run(h.prepare_run(X.REGISTRY["berger"], {}, "basic", {}))
    assert h.dev.commands == [], f"the run configured the device: {h.dev.commands}"
    assert cfg["config_before"]["gain"] == 12


def test_the_manifest_records_the_configuration_the_device_reported():
    """Whatever the instrument is set to at Record is what the capture
    records, read back from the device rather than remembered."""
    h = make_hub(config=dict(gain=6, rate_sps=250, mode="test", leadoff=True))
    cfg = run(h.prepare_run(X.REGISTRY["berger"], {}, "advanced", {}))
    assert cfg["gain"] == 6 and cfg["rate"] == 250
    assert cfg["signal_source"] == "test"
    assert cfg["effective_settings"]["gain"] == 6


def test_the_manifest_never_claims_a_register_read():
    """There are no registers in this contract, so nothing here may write a
    key that says there were. A manifest carrying `regs_before` from this
    application would be claiming a read that did not happen."""
    h = make_hub()
    cfg = run(h.prepare_run(X.REGISTRY["berger"], {}, "basic", {}))
    assert "regs_before" not in cfg and "regs" not in cfg
    assert "rld" not in cfg, "the bias drive setting is not part of this contract"


def test_the_run_model_has_no_advice_machinery():
    """The run model applies no advised settings: there is no
    resolve_advised, no AdviceViolation, and no experiment declares advised
    or free settings."""
    assert not hasattr(I, "resolve_advised")
    assert not hasattr(I, "AdviceViolation")
    for name, spec in X.REGISTRY.items():
        assert "advised" not in spec and "free" not in spec, \
            f"{name} declares setting opinions: {spec}"


def test_enforcement_mechanism_refuses_a_declared_precondition():
    """check_enforced refuses a run whose declared precondition is not met,
    and it never reconfigures the device."""
    try:
        I.check_enforced({"name": "synthetic",
                          "enforced": {"consent": "required"}}, {})
    except I.EnforcedViolation:
        return
    raise AssertionError("check_enforced let a run past a declared precondition it does not meet")


def test_registry_declares_nothing_enforced_per_run():
    """No protocol declares an enforced setting, and runs start only from
    here. `check_enforced` is the mechanism for one, tested above."""
    for name, spec in X.REGISTRY.items():
        assert not spec["enforced"], \
            f"{name} declares an enforced per-run setting: {spec['enforced']}"


def test_no_experiment_declares_a_gate_that_nothing_evaluates():
    """No experiment may declare a `gates=[...]` list, because nothing
    evaluates one: prepare_run does not read it. A safety check that does
    not run would claim to catch failures it cannot catch."""
    for name, spec in X.REGISTRY.items():
        assert "gates" not in spec, (
            f"{name} declares gates {spec.get('gates')!r}. Nothing evaluates "
            f"gates. Either evaluate them in prepare_run, with a test that "
            f"shows it, or do not declare them.")


def test_a_clean_run_records_its_preregistered_plan():
    h = make_hub()
    cfg = run(h.prepare_run(X.REGISTRY["berger"], {"consent": CONSENT},
                            "basic", {}))
    assert cfg["preregistered_analysis"]["test"] == "wilcoxon_paired_blocks"
    assert cfg["effective_settings"]["gain"] == 12


def test_there_is_no_preflight_and_nothing_can_refuse_a_run():
    """Nothing checks a run before it records: no probe on every Run, no
    report panel, no override machinery, and no contact test pushing current
    through the electrodes while they measure. Press Run and it records."""
    for dead in ("preflight", "take_probe", "Probe", "gate_contact",
                 "gate_rld_regulating", "gate_mains_below", "GateReport"):
        assert not hasattr(I, dead), f"the library has {dead}"
    assert not hasattr(hub, "GateFailure"), "the program has a way to refuse a run before it records"


# ---------------------------------------------------------------- no register layer
def test_there_is_no_register_layer_and_nothing_stubs_it():
    """The register level is not part of this contract. A stub that answers
    with an empty dict is worse than nothing: it reports a device with no
    settings, which is a different claim from having no register access."""
    for dead in ("_refresh_regs_usb", "refresh_filter", "set_filters",
                 "enable_contact_detection"):
        assert not hasattr(hub.Hub, dead), f"Hub has {dead}"
    for dead in ("api_regs", "api_filter", "GENERIC_PROFILE", "DEVICE_PROFILES"):
        assert not hasattr(hub, dead), f"hub.py defines {dead}"
    for dead in ("intomind.shell", "decode_state", "RLD_PRESETS", "set_rld",
                 "get_regs", "get_rldout", "get_filters", "has_register_read",
                 "has_bias_control", "has_configurable_filters", "_regs"):
        assert dead not in HUB_PY, f"hub.py reaches for {dead}"


def test_nothing_in_the_page_displays_a_register_or_filter_control():
    """A control whose route does not exist is a button that fails, so the
    page has no register or filter panel. The bias is the protocol's own
    operation, on a device that claims the bias_drive capability, set
    through the library's set_bias and the package's setBias, and never
    through a register."""
    for dead in ("dfHp", "dfLp", "dfBands", "dfApply", "dfAddBand", "dfSummary",
                 "regionTabs", "syncFilterPanel", "renderFilterSummary",
                 "/api/filter", "/api/regs", "cfgRld",
                 "m.shell", "m.regs", "asleep"):
        assert dead not in HUB_HTML, f"the page carries {dead}"
    link = HUB_HTML[HUB_HTML.index("/* ==== the browser link:"):]
    assert "d.link.session.setBias(mode)" in link and "await self.dev.set_bias(mode)" in HUB_PY


def test_there_is_one_control_path_and_no_console_behind_it():
    """A second control path is a second answer about what the instrument is
    set to, and the two drift. The link is the only one."""
    h = make_hub()
    assert not hasattr(h, "shell")
    assert "shell" not in json.dumps(h.status()), \
        "the status advertises a console"
    assert "Shell" not in HUB_PY and "shell" not in HUB_PY, \
        "hub.py knows about a console"


# ------------------------------------------- capabilities are the device's answer
def test_the_app_holds_no_table_of_specific_hardware():
    """Capabilities are the device's own answer, not a lookup in the
    application. An app that keeps a table of specific hardware cannot be
    extended by code it does not ship."""
    class Anon:
        pass
    gen = hub.profile_for(Anon())
    assert gen["controls"] == {}, \
        "an object that declares nothing is given controls it never claimed"


def test_the_controls_the_page_gets_are_the_devices_own_profile():
    """`capabilities()` passes the device's profile through. Anything it
    composed itself would be this application describing hardware."""
    h = make_hub()
    caps = h.capabilities()
    declared = h.dev.profile()["controls"]
    assert set(caps["controls"]) == set(declared), \
        "the application added or dropped a control the device declared"
    for k, v in declared.items():
        got = dict(caps["controls"][k])
        # Only this application's own answer is added, and nothing the device
        # said is changed on the way through.
        assert got.pop("settable") in (True, False)
        assert got == v, f"{k} was rewritten on the way to the page"
    assert set(caps["controls"]) >= {"gain", "sample_rate", "signal_source",
                                     "leadoff", "predictions"}
    assert caps["channels"] == 4 and caps["rates"] == [250, 500, 1000]
    assert caps["transport"] == "bluetooth-le"


def test_a_narrower_device_gets_a_narrower_control_set():
    """The profile is read rather than assumed: a device that claims
    nothing optional offers gain and rate and not one control more."""
    h = make_hub(info=device_info(channels=2, capabilities=(), rates=(250,)))
    caps = h.capabilities()
    assert set(caps["controls"]) == {"gain", "sample_rate"}
    assert caps["controls"]["sample_rate"]["options"] == [250]
    assert caps["channels"] == 2


def test_the_page_holds_no_gain_rate_or_mode_list():
    """The page renders whatever the device reported. A list of gains, rates
    or modes in the page describes one device and misdescribes the rest."""
    script = HUB_HTML[HUB_HTML.index("<script>"):]
    for dead in ("[1,2,4,6,8,12,24]", "[250,500,1000]", "GAIN_OPTIONS",
                 "RATE_OPTIONS", "'normal','test','short'"):
        assert dead not in script, f"the page carries a fixed list: {dead}"
    r = script[script.index("function renderControls"):]
    r = r[:r.index("\nasync function applyConfig")]
    assert "Object.keys(ctl)" in r, \
        "renderControls iterates over something other than the device's controls"
    assert "ctl[k].options" in r, "the options are not the device's options"
    assert "supported!==false" in r, \
        "a control the device says it does not support would still render"


def test_a_control_with_no_options_is_not_rendered_as_a_select():
    """`predictions` is a panel, not a dropdown. Rendering it as a select
    would produce an empty one, which is a control that does nothing."""
    r = HUB_HTML[HUB_HTML.index("function renderControls"):]
    r = r[:r.index("\nasync function applyConfig")]
    assert "Array.isArray(ctl[k].options)" in r, \
        "a control with no options would render as an empty select"


def test_the_level_decides_what_is_seen_and_what_is_seen_may_be_changed():
    """Each level shows what is needed at it, and whatever it shows of a
    setting may be changed there, where the device lets it be changed: a
    control this application cannot apply is stated, never offered. What a
    reader has to be able to find out at every level, a signal that is not
    the electrodes and contact detection on, is said above the signal."""
    r = HUB_HTML[HUB_HTML.index("function renderControls"):]
    r = r[:r.index("\nasync function applyConfig")]
    assert "const shown=names.filter(k=>reaches(level(k)));" in r and "for(const k of shown){" in r, \
        "the level does not decide which settings are seen"
    body = r[r.index("for(const k of shown){"):]
    assert "if(!editable(k)){" in body and "class=kv" in body, \
        "a control that cannot be changed is not stated"


def test_a_setting_the_device_does_not_report_leaves_no_panel_behind():
    """A panel for something the device cannot do reads as a fault in the
    device. Contact and the model are both declared, so both are conditional."""
    assert "id=contactCol hidden" in HUB_HTML
    assert "id=modelCol hidden" in HUB_HTML
    assert "$('#contactCol').hidden=!lo||(lo.supported===false&&!loWhy)" in HUB_HTML


def test_the_trace_is_labeled_from_the_packet_the_library_actually_decodes():
    """The trace takes its rate and gain from the packet as the library
    decodes it. The packet here is packed with the protocol's own struct and
    read by its own decoder, so a field the program reads that a decoded
    packet does not carry fails here."""
    h = make_hub()
    # Packed with the protocol's own struct, so a header change breaks this
    # test rather than passing over a packet nothing can decode.
    raw = P._DATA.pack(P.PACKET_EEG, 0, 0, 1000, 12345, 1, 0,
                       P.CODE_BY_GAIN[12], P.CODE_BY_RATE[500])
    pkt = P.decode_packet(raw + b"\x00\x01\x02" * 4, channels=4)
    h.on_packet(h.dev, pkt)
    assert h._gain == 12 and h._rate == 500
    assert h.actual_state()["rate"] == 500


def test_configuration_is_verified_against_the_devices_own_read_back():
    """A write the device rounded or refused has to surface at the moment it
    is applied, not in a manifest that says something the instrument was not."""
    h = make_hub()
    applied = run(h.configure(dict(gain=6, sample_rate=250,
                                   signal_source="test")))
    assert applied == dict(gain=6, sample_rate=250, signal_source="test")
    assert h.actual_state()["gain"] == 6 and h.actual_state()["rate"] == 250

    async def deaf(_g):
        pass                           # accepts the write, changes nothing
    h.dev.set_gain = deaf
    try:
        run(h.configure(dict(gain=24)))
    except RuntimeError as e:
        assert str(e) == "asked for the gain to be 24, and the device reports 6", e
        return
    raise AssertionError("a setting the device did not take was reported applied")


def test_a_mains_region_at_250_carries_only_the_bands_the_rate_can_represent():
    """At 250 samples a second a region's higher harmonics sit above what
    the rate can represent, and the device refuses them. The region is the
    bands that fit: 48 to 52 and 98 to 102 Hz for 50 Hz mains, 58 to 62 Hz
    for 60 Hz."""
    h = make_hub(config=dict(rate_sps=250))
    run(h.dev.refresh_config())
    for region, bands in (("50", [(480, 520), (980, 1020)]), ("60", [(580, 620)])):
        assert run(h.configure(dict(mains=region))) == dict(mains=region)
        st = h.actual_state()
        assert st["mains"] == region
        notches = [tuple(s["params"]) for s in st["processing"]["stages"] if s["name"] == "notch"]
        assert notches == bands, (region, notches)


def test_the_mains_region_and_the_chain_are_applied_read_back_and_the_live_view_resumes():
    """The device runs the chain and refuses a change while streaming, so
    the hub pauses the live view, applies, resumes, and reads back what the
    device says it runs. Never a raw-or-filtered flag: the words say what
    the signal is."""
    h = make_hub()
    run(h.dev.refresh_config())
    assert h.actual_state()["mains"] == "both", "the device's default notches both mains"
    assert h.actual_state()["processing"]["origin"] == "default"

    h.live = True
    h.dev.streaming = True
    applied = run(h.configure(dict(mains="60")))
    assert applied == dict(mains="60")
    assert h.live and h.dev.streaming, "the live view resumed"
    st = h.actual_state()
    assert st["mains"] == "60"
    names = [s["name"] for s in st["processing"]["stages"]]
    assert names == ["highpass", "notch", "notch", "notch", "lowpass"], names
    assert st["processing"]["description"].startswith("high-pass 0.5 Hz, notch 58 to 62 Hz")

    applied = run(h.configure(dict(processing=dict(highpass_hz=1.0, lowpass_hz=40, notches=[[48, 52]]))))
    assert [s["name"] for s in applied["processing"]] == ["highpass", "notch", "lowpass"]
    assert h.actual_state()["processing"]["description"] == "high-pass 1 Hz, notch 48 to 52 Hz, low-pass 40 Hz"
    assert h.actual_state()["mains"] == "custom"

    assert run(h.configure(dict(processing="natural"))) == dict(processing="natural")
    assert h.actual_state()["processing"]["description"] == "natural signal"
    assert h.actual_state()["mains"] == "none"
    assert run(h.configure(dict(processing="default"))) == dict(processing="default")
    assert h.actual_state()["processing"]["origin"] == "default"

    # A chain the device would refuse is refused in words, before the wire.
    try:
        run(h.configure(dict(processing=dict(highpass_hz=0.5, lowpass_hz=400))))
    except Exception as e:
        assert "nine tenths" in str(e), e
    else:
        raise AssertionError("a corner above Nyquist was applied")


def test_a_device_that_runs_no_chain_is_not_asked_for_one():
    h = make_hub(info=device_info(capabilities=tuple(c for c in FULL if c != "pipeline")))
    run(h.dev.refresh_config())
    assert h.actual_state()["processing"] is None and h.actual_state()["mains"] is None
    assert "processing" not in h.capabilities()["controls"]
    try:
        run(h.configure(dict(mains="50")))
    except RuntimeError as e:
        assert "no processing chain" in str(e)
    else:
        raise AssertionError("a device without a chain was sent one")
    assert h.dev.commands == []


def test_a_control_this_app_cannot_apply_is_stated_and_never_offered():
    """A device may declare a control the library has no setter for. Showing
    its value is honest and offering a dropdown that reaches nothing is not,
    so the server says which ones it can drive and the page reads that."""
    h = make_hub()
    ctl = h.capabilities()["controls"]
    assert ctl["gain"]["settable"] is True
    assert ctl["predictions"]["settable"] is False, \
        "predictions is a panel, and the settings list must not claim it"
    try:
        run(h.configure(dict(impedance_range="low")))
    except RuntimeError as e:
        assert "cannot set impedance range. It can set the adjective, the bias, the gain" in str(e), e
    else:
        raise AssertionError("a setting with no setter behind it was accepted")
    r = HUB_HTML[HUB_HTML.index("function renderControls"):]
    r = r[:r.index("\nasync function applyConfig")]
    assert "const editable=k=>ctl[k].settable!==false;" in r, \
        "the page offers a control the server cannot apply"


# ---------------------------------------------------------------- the model
def test_a_device_with_no_model_answers_that_it_has_none():
    h = make_hub(info=device_info(capabilities=("leadoff",)))
    assert run(h.model()) == dict(supported=False)


def test_a_body_too_large_is_refused_as_too_large():
    """A file of training windows from many sessions can pass the size the
    server takes, and a body refused for its size is said to be one, not a
    body that is not JSON."""
    class Big(Req):
        async def json(self):
            raise hub.web.HTTPRequestEntityTooLarge(max_size=1, actual_size=2)
    assert refused(hub.api_head_train, Big()) == 413


def test_a_device_with_a_model_reports_its_heads():
    h = make_hub()
    m = run(h.model())
    assert m["supported"] is True and m["ready"] is True
    assert m["embedding"] == 64 and m["slots"] == 4
    slots = {x["slot"]: x for x in m["heads"]}
    assert slots[0]["name"] == "focus" and slots[0]["usable"] is True
    assert slots[1]["usable"] is False, "an empty slot is offered as selectable"


def test_a_head_can_be_selected_and_predictions_turned_on_and_off():
    h = make_hub()
    assert run(h.select_head(1))["active_head"] == 1
    assert run(h.set_predictions(True))["predictions_on"] is True
    assert run(h.set_predictions(False))["predictions_on"] is False
    assert h.prediction is None, "a stale prediction survived predictions off"


def test_a_prediction_carries_the_head_that_produced_it():
    """Two heads give different answers about the same four seconds, so an
    output without its head is not a result. The flags ride along too: a
    window with a gap in it produced that number and the page has to say so."""
    h = make_hub()
    h.hub._loop = asyncio.new_event_loop()
    try:
        h.on_prediction(h.dev, fake_prediction(slot=2, gap=True))
    finally:
        h.hub._loop.close()
    p = h.prediction
    assert p["head_slot"] == 2 and p["head_id"] == "aabbccdd11223344"
    assert p["outputs"] == [0.9, 0.05, 0.05]
    assert p["gap_in_window"] is True
    assert h.status()["prediction"]["head_slot"] == 2
    # Over generated signal, the device's own mark reaches the page.
    h.hub._loop = asyncio.new_event_loop()
    try:
        h.on_prediction(h.dev, fake_prediction(slot=2, source="synthetic"))
    finally:
        h.hub._loop.close()
    assert h.prediction["input_source"] == "synthetic"


def test_the_model_panel_appears_only_when_the_device_claims_a_model():
    """Rendered from the capability, not from whether a head happens to be
    present: a device with a model and no heads still has a model panel, and
    one without a model has none."""
    s = HUB_HTML[HUB_HTML.index("function syncModelPanel"):]
    s = s[:s.index("async function loadModel")]
    assert "controls||{}).predictions" in s, \
        "the model panel is shown on something other than the capability"
    assert "$('#modelCol').hidden=!has" in s

    assert "predictions" in make_hub().capabilities()["controls"]
    narrow = make_hub(info=device_info(capabilities=("leadoff",)))
    assert "predictions" not in narrow.capabilities()["controls"]


def test_the_prediction_readout_names_its_head_and_its_flags():
    s = HUB_HTML[HUB_HTML.index("function renderPrediction"):]
    s = s[:s.index("\n}")]
    assert "head_slot" in s and "head_id" in s
    for flag in ("gap_in_window", "leadoff_in_window", "duty_reduced", "input_source==='synthetic'"):
        assert flag in s, f"a prediction's {flag} is not shown"


def test_the_page_trains_a_head_only_through_the_library_or_the_package():
    """A head has to match the device exactly, so the page computes none of
    its own: the program trains one with the library, and the browser link
    with the package's model functions, which are held to the library."""
    begin = HUB_HTML.index("/* ==== the browser link:")
    end = HUB_HTML.index("/* ==== the browser link ends here")
    page, link = HUB_HTML[:begin] + HUB_HTML[end:], HUB_HTML[begin:end]
    assert "trainHead" not in page and "blockedFolds" not in page
    assert "M.trainHead(" in link and "M.blockedFolds(" in link
    for route in ("/api/heads/train", "/api/heads/upload", "/api/heads/remove", "/api/training/"):
        assert route in page, f"the page does not use {route}"


def _head(slot, name, state="valid"):
    return dict(slot=slot, state=state, name=name, outputs=1, head_id="cc", usable=True,
                encoder_id="e2f9b60f411f0e73", trained_beside_this_encoder=True)


def test_a_trained_head_is_scored_in_words_and_offered_only_the_persons_slots():
    """After head training the page says how the head did on windows it
    never trained on, against chance, or why there is none. The head goes in
    one of the person's slots, never the device's own, with the option to
    select it, and each head in those slots can be taken out. The interval
    head training needs is offered as one press before the run."""
    def status(interval):
        return _status_1_3(name="Ada", adjective="Blue", composed_name="Ada's Blue IntoMind One",
                           signal_source="electrodes", model_interval=interval, model_interval_min=4)
    slots = [_head(0, "built in"), _head(1, "fo<b>cus"), _empty_slot(2), _empty_slot(3), _empty_slot(4)]
    model = {**MODEL_1_3, "slots": 4, "heads": slots, "active_head": 0}
    after = {**model, "heads": slots[:2] + [_head(2, "Eyes closed")] + slots[3:], "active_head": 2}
    label = "head_training_g24_20261102-120000"
    exp = dict(name="head_training", doc="Train a head to tell two states apart.",
               params=[dict(name="pair", type="select", default="mental", choices=["eyes", "jaw", "mental"]),
                       dict(name="rep_length", type="number", default=15), dict(name="reps", type="number", default=8),
                       dict(name="note", type="text", default="")])

    def saved(**k):
        return dict(type="saved", label=label, meta=dict(n=100, fs_effective=500.0, gaps_announced=0), **k)
    out = render_page({"scenario": "training", "tier": "intermediate", "status": served(status(30)),
                       "status_after": served(status(0)),
                       "routes": {**PAGE_ROUTES, "/api/experiments": [exp], "/api/model": model,
                                  "/api/config": {"applied": {"model_cadence": 0}},
                                  "/api/heads/upload": after, f"/api/training/{label}": {"windows": []}},
                       "messages": [saved(head=None, score=None, no_head="no windows of Eyes closed were kept, "
                                          "and a head that tells two states apart needs both"),
                                    saved(head="494d4844", no_head=None,
                                          score=dict(accuracy=0.95, correct=19, total=20, chance=0.5))]})
    assert out["interval_hidden"] is False and "one window every 30 s" in out["interval_why"], out["interval_why"]
    # The setting names the device shown, as every route about one device does.
    assert [json.loads(c["body"]) for c in out["interval_fetches"] if c["body"]] == [{"device": "d1", "model_cadence": 0}]
    assert out["interval_hidden_after"] is True
    assert out["tools_hidden"] is False
    none, head = out["shown"]
    assert none["score"] == "No windows of Eyes closed were kept, and a head that tells two states apart needs both."
    assert none["put_hidden"] and not none["hidden"]
    assert head["score"] == ("On windows it never trained on, it was right on 19 of 20 (95%). "
                             "Always guessing the more common state would be right 50% of the time.")
    assert not head["put_hidden"] and not head["data_hidden"]
    assert "slot 0" not in head["slots"], "the device's own slot was offered"
    assert '<option value="1">slot 1, replacing fo&lt;b&gt;cus</option>' in head["slots"], head["slots"]
    assert '<option value="4">slot 4, empty</option>' in head["slots"]
    assert [json.loads(c["body"]) for c in out["upload"] if c["url"] == "/api/heads/upload"] == \
        [{"device": "d1", "head": "494d4844", "slot": 2, "select": True}]
    assert out["after"] == "It is in slot 2."
    m = out["model"]["html"]
    assert 'data-remove="1"' in m and 'data-remove="0"' not in m, m
    assert 'data-remove="2"' in out["model_after"]["html"]
    assert "onclick" not in out["model_after"]["html"]


# ---------------------------------------------------------------- exports
def _exports_tmp():
    d = pathlib.Path(tempfile.mkdtemp(prefix="cc_exports_"))
    hub.EXPORTS = d
    return d


def _capture_on_disk(label="t_cc_export", n=1500, nch=2, tmp=None, judged=None):
    """A real capture in a temporary captures directory, so the export route
    is exercised end to end rather than against a stub. The signal has a
    millivolt excursion on purpose: a fixture that sat at zero would make a
    16-bit container look lossless. Given `tmp`, whose captures directory is
    already the one in use, it is written there, beside the others. Given
    `judged`, every sample's lead-off is marked a verdict on contact or not,
    as the library marks it."""
    if tmp is None:
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="cc_captures_"))
        prov.use_captures_dir(tmp / "captures")
    pathlib.Path(A.CAPTURES).mkdir(parents=True, exist_ok=True)
    fs, vref, gain, bits = 500.0, 2_420_000, 12, 24
    lsb = (2.0 * vref) / (gain * (1 << bits))
    t = np.arange(n) / fs
    counts = np.stack([
        ((1500.0 * (c + 1) + np.linspace(0, 8000.0, n)
          + 20.0 * np.sin(2 * np.pi * 10 * t)) / lsb).astype(np.int64)
        for c in range(nch)])
    idx = np.arange(n, dtype=np.int64)
    extra = {} if judged is None else dict(leadoff_judged=np.full(n, bool(judged)))
    np.savez_compressed(
        pathlib.Path(A.CAPTURES) / f"{label}.npz", counts=counts, index=idx,
        device_ticks=idx, host_time=idx / fs,
        leadoff=np.zeros(n, np.uint8), gap_before=np.zeros(n, bool), **extra)
    (pathlib.Path(A.CAPTURES) / f"{label}.meta.json").write_text(json.dumps(
        dict(label=label, n=n, fs_effective=fs, vref_uv=vref, gain=gain,
             adc_bits=bits, device_name="fixture")))
    prov.write_checksums(label)
    return label, tmp


def test_every_format_the_library_writes_is_offered():
    """The page offers what the library can write, fetched rather than listed
    in the page, so a format it gains is not one the page has to be told."""
    offered = body_of(run(hub.api_formats(Req())))
    assert [x["name"] for x in offered] == list(EXPORT.FORMATS)
    assert len(EXPORT.FORMATS) == 6, "six formats, and the page offers all six"
    assert "let FORMATS=[]" in HUB_HTML and "api('/api/formats')" in HUB_HTML


def test_the_export_route_writes_through_the_library_and_nothing_else():
    """One exporter. A second writer here would be a second set of rules about
    what a capture means, and the two would drift."""
    src = inspect.getsource(hub.api_export)
    assert "EXPORT.export" in src
    for own in ("np.savez", "csv.writer", "open(", "write_text"):
        assert own not in src, f"api_export writes a file itself: {own}"
    assert "EDF." not in HUB_PY, "the hub calls a format writer directly"


def test_an_export_reports_what_it_measured_on_the_file_it_wrote():
    """Every format answers with the same keys plus a measurement of what it
    cost on THIS capture, and the route passes that through unchanged. A
    24-bit container returns the counts and 16-bit EDF+ does not, and both say
    so with a number rather than a claim about the format in general."""
    label, tmp = _capture_on_disk()
    out = _exports_tmp()
    try:
        summaries = {}
        for fmt in EXPORT.FORMATS:
            r = body_of(run(hub.api_export(
                Req({"labels": [label], "format": fmt}))))
            assert r["errors"] == [], r["errors"]
            s = r["exported"][0]
            summaries[fmt] = s
            assert (out / f"{label}{EXPORT.SUFFIX[fmt]}").exists(), \
                f"{fmt} reported success and wrote no file"
            for key in ("label", "path", "format", "channels", "samples",
                        "sample_rate_hz", "lossy", "counts_recovered"):
                assert key in s, f"the {fmt} summary has no {key}"
        assert summaries["bdf"]["counts_recovered"] is True, \
            "24 bits did not return a 24-bit record"
        assert summaries["npz"]["counts_recovered"] is True
        assert summaries["edf"]["lossy"] is True, \
            "EDF+ is 16 bits over a 24-bit record and has to say so"
        assert summaries["edf"]["max_error_uv"] > summaries["bdf"]["max_error_uv"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(out, ignore_errors=True)


def test_the_export_cli_uses_the_same_exporter_as_the_page():
    """A file written from the command line and a file written from the page
    have to be the same file, which they are not if two writers produce them.
    The CLI also has to be refused by the same provenance gate."""
    cli = ROOT / "tools" / "export.py"
    assert cli.exists(), "there is no export CLI"
    src = cli.read_text()
    assert "from intomind import export" in src and "export.export(" in src
    assert "from intomind import edf" not in src, \
        "the CLI writes a format directly, behind the exporter's refusal"
    assert "export.FORMATS" in src, "the CLI offers a list of its own"
    assert "samples_dropped" in src, \
        "recorded samples left out of the file would go unmentioned"
    assert not (ROOT / "tools" / "export_edf.py").exists(), \
        "a CLI named for one format exports only that format"


def test_the_page_states_the_measured_cost_rather_than_a_claim():
    s = HUB_HTML[HUB_HTML.index("function exportSummary"):]
    s = s[:s.index("async function doExport")]
    assert "counts_recovered" in s and "max_error_uv" in s
    assert "lsb_uv" in s, "an error with no LSB beside it is not a scale"
    assert "omitted" in s, "an array that was not written would go unmentioned"
    assert "samples_filled" in s, "holes filled in the file would go unmentioned"
    assert "tail_filled" in s, "the filler completing the last block would go unmentioned"
    assert "samples_before_restart" in s, \
        "samples left out at the start would go unmentioned"
    assert "samples_dropped" in s, \
        "recorded samples left out of the file would go unmentioned"
    for state in ("'checked'", "'partly checked'", "'not checked'", "'not known'"):
        assert state in s, f"whether contact was checked would go unsaid: {state}"
    assert "electrode_off_stretches" in s, "stretches with an electrode off would go unmentioned"


def test_the_export_line_says_its_errors_in_microvolts():
    """The summary's error, LSB and step keys are named for microvolts and
    hold microvolts, and the export line says each in them."""
    base = dict(label="r", format="bdf", samples=10, channels=2, counts_recovered=True,
                max_error_uv=0.000122, lsb_uv=0.000244)
    out = render_page({"scenario": "export_summary", "routes": PAGE_ROUTES, "summaries": [
        base, dict(base, format="csv", max_error_uv=None, resolution_uv=0.001)]})
    said = out["lines"]
    assert said == [
        "r as BDF: 10 samples, 2 channels, every value comes back as recorded, largest error 0.000122 µV against "
        "an LSB of 0.000244 µV.",
        "r as CSV: 10 samples, 2 channels, every value comes back as recorded, written to 0.00100 µV."], said


def test_the_export_line_says_samples_left_out_at_the_start_came_before_the_count_was_reset():
    """A recording whose sample count starts again in its first second
    begins with samples from before the reset, and the library exports it
    from the reset. The line says that, as the library's own docstring does,
    and never that the samples came before the recording started."""
    out = render_page({"scenario": "export_summary", "routes": PAGE_ROUTES, "summaries": [
        dict(label="r", format="edf", samples=10, channels=1, samples_before_restart=3)]})
    line = out["lines"][0]
    assert "3 samples from before the sample count was reset are left out" in line, line
    assert "before the recording started" not in line, line


def test_an_unknown_format_is_refused_with_the_ones_that_exist():
    assert refused(hub.api_export, Req({"labels": ["x"], "format": "wav"})) == 400
    assert refused(hub.api_export, Req({"labels": [], "format": "npz"})) == 400


def test_a_label_is_a_name_and_never_a_path():
    """The only thing between a label from a browser and the filesystem."""
    for bad in ("../secret", "a/b", "..\\b", ".hidden", ""):
        assert not hub._safe_label(bad), f"{bad!r} was accepted as a label"
    assert hub._safe_label("eyes_open_2026-01-01")
    assert refused(hub.api_download,
                   Req(fmt="npz", label="../../etc/passwd")) == 400
    assert refused(hub.api_download, Req(fmt="wav", label="a")) == 400


def test_a_download_comes_from_the_exports_directory_not_the_captures():
    """A capture is checksummed and frozen and an export is regenerable. A
    directory holding both invites a ledger that counts the wrong files."""
    src = inspect.getsource(hub.api_download)
    assert "EXPORTS" in src and "A.CAPTURES" not in src


# ---------------------------------------------------------------- lead-off
def test_contact_current_never_runs_in_the_background():
    """The test current is pushed through the very electrodes that are
    measuring microvolts. On a marginal electrode it rails the input and
    flattens the channel. It runs for an explicit check, or when the operator
    turns it on, and never by default."""
    h = make_hub()
    assert h.contact_enabled is False
    src = inspect.getsource(hub.Hub.connect) + inspect.getsource(hub.Hub._connect) \
        + inspect.getsource(hub.Hub._ready) + inspect.getsource(hub.Hub._hold) + inspect.getsource(hub.Unit.__init__)
    assert "set_leadoff(True)" not in src and "set_leadoff(1)" not in src, \
        "lead-off is switched on at connect"
    assert "set_leadoff" in inspect.getsource(hub.Unit.check_contact)


def test_quiesce_clears_leadoff_on_connect():
    """A known state has to be made known, not assumed.

    Lead-off lives in the device and survives the host restarting, the app
    reconnecting and the link dropping. A program that switched it on and
    stopped without switching it off leaves the current flowing into every
    electrode until something writes it off. The host asserts the state it
    wants at connect rather than inheriting whatever the last session left
    behind.
    """
    h = make_hub()
    h.dev.commands.clear()
    h.contact_enabled = True         # as a previous session left it
    h._contact = [True, True]        # and a stale cached verdict

    h.dev.streaming = True           # a stale stream from an earlier process
    run(h.quiesce())

    assert (P.OPCODES["set_leadoff"], 0) in h.dev.commands, \
        "quiesce() did not turn lead-off OFF. The device keeps pushing " \
        "current into every electrode until something writes it off."
    assert h.contact_enabled is False, "stale contact-detection flag survived connect"
    # One indicator per channel the device has, all of them unknown. A fixed
    # count smaller than a device's channel count would stop reporting the
    # electrodes past it.
    assert h._contact == [None] * h.dev.info.channels, \
        "a cached contact verdict survived connect"


def test_a_contact_check_leaves_the_stream_running():
    """The check must stop the device, because the firmware refuses the change
    while streaming, and then put it back. The `live` flag still says True
    while the hardware is stopped, so `set_live` goes by whether the device
    is streaming, not by the flag."""
    h = make_hub()
    h.live = True
    h.dev.streaming = False          # the device is stopped, as a check leaves it
    run(h.set_live(True))
    assert h.dev.streaming is True, "the stream was not restarted after a check"
    assert h.live is True


def test_contact_can_be_checked_twice_and_the_stream_survives_both():
    """Both checks read the hardware rather than a flag.

    1. The check stops the device while the `live` flag still says True, and
       `set_live` restarts the stream anyway.
    2. A check calls stop() only on a device that is streaming.
    """
    h = make_hub()
    h.live = True
    h.dev.streaming = True

    stops, orig_stop = [], h.dev.stop

    async def counting_stop():
        stops.append(h.dev.streaming)      # was it actually streaming?
        await orig_stop()
    h.dev.stop = counting_stop

    # feed the lead-off bits the device would report while the check runs:
    # more than those until the device's first judgment, 0.512 s in or later
    # (256 of them at this device's 500 sps), which alone leave no judged
    # samples behind
    import hub as _hubmod
    real_sleep = _hubmod.asyncio.sleep

    async def patched(sec):
        if sec == 1.0:
            for _ in range(400):
                h.on_sample(h.dev, fake_sample(1.0, 2.0, leadoff=0x00))
        await real_sleep(0)
    _hubmod.asyncio.sleep = patched
    try:
        r1 = run(h.check_contact(seconds=1.0))
        assert h.dev.streaming is True, "stream dead after the first check"
        r2 = run(h.check_contact(seconds=1.0))
        assert h.dev.streaming is True, "stream dead after the second check"
    finally:
        _hubmod.asyncio.sleep = real_sleep

    assert r1["ok"] and r2["ok"], "a repeat check failed"
    assert all(stops), "stop() was called on a device that was not streaming"
    assert h.contact_enabled is False, "the check left the current on"


def test_the_page_hears_detection_on_for_the_length_of_a_contact_check():
    """The page says the signal may be distorted whenever detection is on,
    so the program tells it as the check turns the current on, and again as
    it turns it off, not only once the verdict is in."""
    h = make_hub()
    h.live = True
    h.dev.streaming = True

    def said():
        mine = [x for m in h.emitted if m.get("type") == "status" for x in m["linked"] if x["device"] == h.id]
        return mine[-1]["contact_detection"] if mine else None

    import hub as _hubmod
    real_sleep = _hubmod.asyncio.sleep
    during = []

    async def patched(sec):
        if sec == 3.0:
            during.append(said())
            for _ in range(400):
                h.on_sample(h.dev, fake_sample(1.0, 2.0, leadoff=0x00))
        await real_sleep(0)
    _hubmod.asyncio.sleep = patched
    try:
        r = run(h.check_contact())
    finally:
        _hubmod.asyncio.sleep = real_sleep
    assert r["ok"], r
    assert during == ["on"], f"the page was not told detection is on during the check: {during}"
    assert said() == "off", "the page was not told detection is off again"


def test_a_contact_check_reads_everything_it_collected_while_the_live_view_flushes():
    """The live view's flush empties the lead-off readings every 80 ms, so
    the check judges from what it collected itself, never from the list the
    flush empties, which would hold only the last flush's leftovers, or
    nothing once the readings stop before the check does. Here an electrode
    is off for most of the check and back on for the end of it: read from
    everything the check collected, minus the readings until the device's
    first judgment, 0.512 s in or later -- 256 readings here at this
    device's 500 sps, the protocol's section 28.3 dead zone before the first
    judgment, which the library marks not judged -- it has no contact, and
    read from the last 80 ms, it does."""
    h = make_hub()
    h.dev.streaming = True
    off, on = 0x02, 0x00                     # bit 1 is channel 2

    async def scenario():
        flusher = asyncio.create_task(h.hub.flusher())

        async def device():
            # 28 packets of 18 samples, 504 readings, all inside the check:
            # the first 20 packets with channel 2 off.
            while not h.contact_enabled:
                await asyncio.sleep(0.005)
            i = 0
            for k in range(28):
                for _ in range(18):
                    h.on_sample(h.dev, fake_sample(1.0, 2.0, leadoff=off if k < 20 else on, judged=i >= 256))
                    i += 1
                await asyncio.sleep(0.02)
        feeder = asyncio.create_task(device())
        try:
            return await h.check_contact(seconds=1.0)
        finally:
            flusher.cancel()
            feeder.cancel()
    r = run(scenario())
    assert r["ok"], f"the check found no readings: {r}"
    assert r["n"] == 248, \
        f"the check judged {r['n']} of the 504 readings minus those until the device's first judgment, 0.512 s in or later"
    # One verdict per channel the device has: four on this one.
    assert r["channels"] == [True, False, True, True], \
        f"an electrode off for most of the check reads {r['channels']}"


def test_contact_before_the_streams_first_judgment_is_not_read_as_a_verdict():
    """The protocol's section 28.3: from firmware 1.4.6 every bit reads 0
    until the device's first judgment, 0.512 s in or later, here 256
    readings at this device's 500 sps, which the library marks not judged,
    and that is not a verdict. An electrode off only during that dead zone,
    and on for the rest, must read on. Read whole, dead zone included, 256
    of the 504 readings are off, a majority, and the channel would wrongly
    read off."""
    h = make_hub()
    h.dev.streaming = True
    off, on = 0x02, 0x00                     # bit 1 is channel 2

    async def scenario():
        flusher = asyncio.create_task(h.hub.flusher())

        async def device():
            while not h.contact_enabled:
                await asyncio.sleep(0.005)
            i = 0
            for _ in range(28):
                for _ in range(18):
                    h.on_sample(h.dev, fake_sample(1.0, 2.0, leadoff=off if i < 256 else on, judged=i >= 256))
                    i += 1
                await asyncio.sleep(0.02)
        feeder = asyncio.create_task(device())
        try:
            return await h.check_contact(seconds=1.0)
        finally:
            flusher.cancel()
            feeder.cancel()
    r = run(scenario())
    assert r["ok"], f"the check found no readings: {r}"
    assert r["n"] == 248, \
        f"the check judged {r['n']} of the 504 readings minus those until the device's first judgment, 0.512 s in or later"
    assert r["channels"] == [True, True, True, True], \
        f"an electrode off only before the stream's first judgment reads {r['channels']}"


def test_a_contact_check_reads_every_sample_the_library_marks_judged():
    """The check leaves out the samples the library marks not judged, and
    only those: where the library marks every sample judged, the check
    reads all 504 of them, dropping none of its own for the time until the
    device's first judgment, 0.512 s in or later."""
    h = make_hub()
    h.dev.streaming = True

    async def scenario():
        async def device():
            while not h.contact_enabled:
                await asyncio.sleep(0.005)
            for _ in range(28):
                for _ in range(18):
                    h.on_sample(h.dev, fake_sample(1.0, 2.0, leadoff=0x02))
                await asyncio.sleep(0.02)
        feeder = asyncio.create_task(device())
        try:
            return await h.check_contact(seconds=1.0)
        finally:
            feeder.cancel()
    r = run(scenario())
    assert r["ok"] and r["n"] == 504, f"the check judged {r.get('n')} of 504 readings, every one judged: {r}"
    assert r["channels"] == [True, False, True, True], r


def test_a_contact_check_that_ends_before_the_first_judgment_says_so():
    """A check whose samples all came before the device's first judgment
    has no verdict to give, and says why rather than reading them."""
    h = make_hub()
    h.dev.streaming = True

    async def scenario():
        async def device():
            while not h.contact_enabled:
                await asyncio.sleep(0.005)
            for _ in range(5):
                for _ in range(18):
                    h.on_sample(h.dev, fake_sample(1.0, 2.0, leadoff=0x00, judged=False))
                await asyncio.sleep(0.02)
        feeder = asyncio.create_task(device())
        try:
            return await h.check_contact(seconds=0.3)
        finally:
            feeder.cancel()
    r = run(scenario())
    assert r == dict(ok=False, reason="the check ended before the device's first judgment, 0.512 s in or later"), r


def test_live_contact_reads_unknown_until_the_devices_first_judgment():
    """With detection on, the live view leaves out the samples the library
    marks not judged: their bits read 0, which says neither attached nor
    off, so contact reads unknown until the device's first judgment of the
    stream, then what it judged, and unknown again when a stream starts
    over before its first judgment."""
    h = make_hub()
    h.contact_enabled = True

    def contact_after(*samples):
        for s in samples:
            h.on_sample(h.dev, s)
        run(h.flush())
        return [m for m in h.emitted if m.get("type") == "data"][-1]["contact"]
    before = contact_after(*[fake_sample(1.0, 2.0, 3.0, 4.0, leadoff=0x00, judged=False) for _ in range(18)])
    mixed = contact_after(*[fake_sample(1.0, 2.0, 3.0, 4.0, leadoff=0x00, judged=False) for _ in range(6)],
                          *[fake_sample(1.0, 2.0, 3.0, 4.0, leadoff=0x02) for _ in range(12)])
    again = contact_after(*[fake_sample(1.0, 2.0, 3.0, 4.0, leadoff=0x00, judged=False) for _ in range(18)])
    assert before == [None, None, None, None], f"contact before the first judgment reads {before}"
    assert mixed == [True, False, True, True], f"contact read from the judged samples alone reads {mixed}"
    assert again == [None, None, None, None], f"contact before a new stream's first judgment reads {again}"


def test_live_contact_is_never_judged_from_bits_sent_before_detection_was_on():
    """Bits a device sends while its lead-off detection is off read 0 and
    say nothing of contact. Samples that arrived before detection was
    turned on, and had not yet gone to the page, leave live contact
    unknown, never every electrode attached, and contact is judged from
    what the device sends after."""
    h = make_hub()

    def contact_after(*samples):
        for s in samples:
            h.on_sample(h.dev, s)
        run(h.flush())
        return [m for m in h.emitted if m.get("type") == "data"][-1]["contact"]
    for _ in range(18):
        h.on_sample(h.dev, fake_sample(1.0, 2.0, 3.0, 4.0, leadoff=0x00))
    run(h.set_contact_detection(True))
    stale = contact_after()
    judged = contact_after(*[fake_sample(1.0, 2.0, 3.0, 4.0, leadoff=0x02) for _ in range(18)])
    assert stale == [None, None, None, None], f"contact from bits sent before detection was on reads {stale}"
    assert judged == [True, False, True, True], f"contact from the bits sent after reads {judged}"


def test_the_reference_electrode_is_never_among_the_judged_channels():
    """The protocol's section 28.3: the reference electrode is not judged, and no bit
    stands for it. A device with a bias electrode besides its reference has
    two electrodes this check never speaks of, and a verdict names exactly
    the channels the device reports, never one more for either."""
    info = device_info(channels=4, capabilities=(*FULL, "bias_drive"))
    h = make_hub(info=info)
    h.dev.streaming = True

    async def scenario():
        async def device():
            while not h.contact_enabled:
                await asyncio.sleep(0.005)
            for _ in range(40):
                for _ in range(18):
                    h.on_sample(h.dev, fake_sample(1.0, 2.0, 3.0, 4.0, leadoff=0x00))
                await asyncio.sleep(0.02)
        feeder = asyncio.create_task(device())
        try:
            return await h.check_contact(seconds=1.0)
        finally:
            feeder.cancel()
    r = run(scenario())
    assert r["ok"], f"the check found no readings: {r}"
    assert len(r["channels"]) == 4 == info.channels, (
        f"{len(r['channels'])} electrodes were judged, and this device reports "
        f"{info.channels} channels besides its reference")


def test_gain_is_accepted_while_detection_is_on_and_a_real_mismatch_still_caught():
    """The protocol's section 28.2: while lead-off detection is on, Status reports gain 1,
    whatever gain was asked for, and the gain asked for takes effect once
    detection goes off. The read-back check must accept that difference
    while detection runs, and still catch a real mismatch once it does
    not."""
    h = make_hub()
    run(h.configure(dict(leadoff=True)))
    assert h.contact_enabled is True

    async def pinned(_gain):
        # The device takes the write, as the protocol's section 28.2 says it does, but
        # Status keeps reporting gain 1 for as long as detection runs.
        h.dev.config["gain"] = 1
    h.dev.set_gain = pinned
    applied = run(h.configure(dict(gain=24)))
    assert applied == dict(gain=24), "a gain asked for while detection is on was refused"

    run(h.configure(dict(leadoff=False)))
    assert h.contact_enabled is False

    async def deaf(_gain):
        pass                           # accepts the write, changes nothing
    h.dev.set_gain = deaf
    try:
        run(h.configure(dict(gain=12)))
    except RuntimeError as e:
        assert "device reports" in str(e)
    else:
        raise AssertionError("a gain mismatch with detection off was accepted")


def test_the_light_is_a_setting_the_device_confirms_and_identify_is_an_act():
    """The light's level goes through configure like any setting, is read
    back from the device, and shows in the reported configuration; identify
    is a route of its own, refused without a link or on a device without a
    light."""
    h = make_hub()
    applied = run(h.configure(dict(indicator="verbose")))
    assert applied["indicator"] == "verbose"
    assert h.dev.indicator_level == "verbose"
    assert (P.OPCODES["set_indicator"], 2) in h.dev.commands
    run(h.dev.refresh_config())
    assert hub.Unit._reported(h.dev.config)["indicator"] == "verbose"
    try:
        run(h.configure(dict(indicator="loud")))
    except RuntimeError as e:
        assert "level" in str(e)
    else:
        raise AssertionError("a level the contract does not define was applied")
    assert run(h.identify(3)) == dict(seconds=3)
    assert h.dev.identified == [3]
    # A device without a light is not asked.
    h2 = make_hub(info=device_info(capabilities=("battery_voltage",)))
    try:
        run(h2.identify(3))
    except RuntimeError:
        pass
    else:
        raise AssertionError("a device without a light was asked to identify")
    before, hub.hub = hub.hub, make_program()
    try:
        assert refused(hub.api_identify, Req(dict(seconds=5))) == 409
    finally:
        hub.hub = before
    with held(h.dev):
        assert refused(hub.api_identify, Req(dict(seconds=99))) == 400


def test_the_registers_are_read_in_words_with_the_live_view_paused():
    """The device answers busy while it converts, so the read stops the
    stream and restarts it; the words are the library's, not the page's."""
    h = make_hub()
    h.live = True
    h.dev.streaming = True
    r = run(h.registers())
    assert r["family_code"] == 1 and len(bytes.fromhex(r["values"])) == 24
    assert r["words"]["data_rate_sps"] == 500
    assert r["words"]["channels"][0]["input"] == "test signal"
    assert h.dev.streaming is True, "the live view was not restarted after the read"
    h2 = make_hub(info=device_info(capabilities=("battery_voltage",)))
    try:
        run(h2.registers())
    except RuntimeError:
        pass
    else:
        raise AssertionError("a device without register reading was asked")


def test_embeddings_are_collected_from_the_live_stream_into_a_file():
    """The device sends embeddings only while it streams, so the collection
    needs the live view; it runs as a job the status reports, turns the form
    off when done, and writes what arrived beside the captures."""
    h = make_hub()
    h.live = False
    try:
        run(h.collect_embeddings(1, "both"))
    except RuntimeError as e:
        assert str(e) == hub.NOT_STREAMING == ("the device sends its encoder's output only while it streams, "
                                                "and it is not streaming now"), e
    else:
        raise AssertionError("a collection started without a stream")
    h.live = True
    h.dev.streaming = True
    tmp = tempfile.mkdtemp()
    before = A.CAPTURES
    A.CAPTURES = pathlib.Path(tmp)
    try:
        async def go():
            job = await h.collect_embeddings(1, "both")
            assert job["running"] is True and job["target"] == 1
            for _ in range(40):
                await asyncio.sleep(0.05)
                if not h.embeddings_job["running"]:
                    break
            return dict(h.embeddings_job)
        job = run(go())
        assert job["error"] is None, job
        assert job["got"] == 1, "the fake device answers one window per request"
        assert h.dev.embeddings_form == "off", "the form was left on"
        written = json.loads((pathlib.Path(tmp) / job["file"]).read_text())
        assert written["tokens_per_channel"] == 20 and written["channels"] == 4
        assert written["windows"][0]["embedding"] == [1, 2, 3, 4]
        assert len(written["windows"][0]["tokens"]) == 80
        assert h.status()["embeddings"]["file"] == job["file"]
    finally:
        A.CAPTURES = before
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_device_that_cannot_detect_leadoff_is_not_offered_a_contact_check():
    """The route refuses rather than sending an operation the device never
    claimed, which would come back as an unsupported-opcode error."""
    with held(FakeDev(info=device_info(capabilities=()))):
        assert refused(hub.api_contact_check, Req()) == 409


#: What the library says, in the device's leadoff control and in its
#: refusal to turn detection on, of an IntoMind One on firmware 1.4.5.
CANNOT_CHECK = "This device's firmware (1.4.5) cannot check electrode contact. Update it to 1.4.6 or later."


def test_a_contact_check_on_firmware_that_cannot_check_contact_is_refused_in_the_profiles_words_before_anything_is_sent():
    """An IntoMind One on firmware older than 1.4.6 cannot check electrode
    contact. The library's profile says so in the device's leadoff control,
    `supported` false with `why`, and the program refuses a contact check in
    that sentence, its own version in it, before it stops the stream or
    sends anything, through the route and through the program's own call."""
    h = make_hub(info=device_info(firmware=(1, 4, 5)))
    h.live = True
    h.dev.streaming = True
    h.dev.commands.clear()
    control = h.capabilities()["controls"]["leadoff"]
    assert control["supported"] is False and control["options"] == [False] and control["why"] == CANNOT_CHECK, control
    try:
        run(h.check_contact())
    except RuntimeError as e:
        assert str(e) == CANNOT_CHECK, e
    else:
        raise AssertionError("a contact check ran on firmware that cannot check contact")
    assert h.dev.commands == [] and h.dev.streaming is True and h.contact_enabled is False, h.dev.commands
    dev = FakeDev(info=device_info(firmware=(1, 4, 2)))
    dev.streaming = True
    with held(dev):
        assert run(refusal(hub.api_contact_check, Req())) == (
            409, "This device's firmware (1.4.2) cannot check electrode contact. Update it to 1.4.6 or later.")
    assert dev.commands == [] and dev.streaming is True, dev.commands
    # A device on 1.4.6 is offered the check, and the program asks nothing
    # of its firmware version itself.
    assert make_hub().cannot_check_contact() is None
    assert "_JUDGES_FROM" not in HUB_PY and "(1, 4, 6)" not in HUB_PY


def test_contact_detection_turned_on_on_firmware_that_cannot_check_contact_is_refused_before_the_live_view_pauses():
    """Contact detection is a setting that stays on through runs and
    recordings. Turned on, on a device whose profile says it cannot check
    contact, it is refused in the profile's sentence before the live view
    pauses and before anything is sent. Turned off, it is not refused."""
    h = make_hub(info=device_info(firmware=(1, 4, 5)))
    h.live = True
    h.dev.streaming = True
    h.dev.commands.clear()
    for on in (True, "on", "true", 1):
        try:
            run(h.configure({"leadoff": on, "gain": 6}))
        except RuntimeError as e:
            assert str(e) == CANNOT_CHECK, e
        else:
            raise AssertionError(f"contact detection was turned on with {on!r}")
    assert h.dev.commands == [] and h.dev.streaming is True and h.contact_enabled is False, h.dev.commands
    assert run(h.configure({"leadoff": False})) == {"leadoff": False}
    assert (P.OPCODES["set_leadoff"], 0) in h.dev.commands
    dev = FakeDev(info=device_info(firmware=(1, 4, 5)))
    dev.config = dict(gain=12, rate_sps=500, mode="normal", leadoff=False)
    with held(dev):
        assert run(refusal(hub.api_config, Req({"leadoff": True}))) == (409, CANNOT_CHECK)
    assert dev.commands == [], dev.commands


def test_the_page_shows_why_in_place_of_the_contact_check_and_of_contact_detection_on_firmware_that_cannot_check_contact():
    """Where the contact check is, a device whose leadoff control is not
    supported shows the control's `why` and is offered no check; the
    configuration offers no contact detection and states the sentence in
    its place, at every level, and says nothing of what detection costs.
    A device on 1.4.6 is offered both."""
    import html as _html
    h = make_hub(info=device_info(firmware=(1, 4, 5)))
    h.live = True
    for tier in ("basic", "intermediate", "advanced"):
        out = _operations(h, tier=tier)
        c = out["contact"]
        assert c["col_hidden"] is False and c["btn_hidden"] is True and c["out_hidden"] is True, c
        assert c["why_hidden"] is False and c["why"] == CANNOT_CHECK, c
        if tier == "basic":
            continue
        cfg = out["devcfg"]["html"]
        rows = {_html.unescape(k): _html.unescape(v) for k, v in _rows(cfg).items()}
        assert rows.get("Contact detection") == CANNOT_CHECK, (tier, rows)
        assert 'data-k="leadoff"' not in cfg, tier
        assert "Contact detection is the only way" not in cfg and "while contact detection is on takes" not in cfg, tier
    ok = make_hub()
    ok.live = True
    out = _operations(ok, tier="intermediate")
    c = out["contact"]
    assert c["col_hidden"] is False and c["btn_hidden"] is False and c["out_hidden"] is False and c["why_hidden"] is True, c
    assert 'data-k="leadoff"' in out["devcfg"]["html"] and "Contact detection is the only way" in out["devcfg"]["html"]
    # The page reads the control, and compares no firmware versions.
    assert "1.4.6" not in HUB_HTML[HUB_HTML.index("function renderDevice"):HUB_HTML.index("function renderControls")]


# ---------------------------------------------------------------- the page
def test_the_cue_box_is_hidden_when_nothing_is_cued():
    """An unlabeled box holding one em dash reads as broken."""
    assert "<div id=cue class=hidden></div>" in HUB_HTML
    assert "$('#cue').textContent='—'" not in HUB_HTML


def test_the_button_label_has_exactly_one_source():
    """A message that names the button takes its name from link_action, the
    same place the button's label comes from, so the two always match."""
    assert "def link_action" in HUB_PY
    body = "\n".join(l for l in HUB_PY.splitlines()
                     if "Press " in l and not l.strip().startswith("#"))
    assert "link_action" in body, "a message hard-codes the button name"
    assert "m.link_action" in HUB_HTML, "the page does not render the served label"


def test_nothing_connects_by_itself():
    """None of the programs connects automatically; they
    list the devices on the air and connect the one picked. With two devices
    in a room the first to answer is not the one meant."""
    main_src = HUB_PY[HUB_PY.index("async def main("):]
    assert "hub.connect(" not in main_src, "the hub connects on start"
    assert "discover_and_connect" not in HUB_PY, "something connects whatever answers first"
    assert '"/api/reconnect"' not in HUB_PY
    assert hub.link_action(True) == "Disconnect" and hub.link_action(False) == "Connect"
    h = make_hub()
    h.dev.connected = False
    try:
        run(h.hub.connect("02:00:00:00:00:09"))
    except RuntimeError as e:
        assert "not heard" in str(e)
    else:
        raise AssertionError("a device no scan heard was connected")


def test_the_list_names_each_device_and_numbers_twins():
    from types import SimpleNamespace as NS
    h = make_hub().hub
    h.heard = {a: NS(address=a, name=n) for a, n in [
        ("AA:00:00:00:00:01", "Ada's IntoMind One"), ("AA:00:00:00:00:02", "IntoMind One"),
        ("AA:00:00:00:00:03", "Ada's IntoMind One")]}
    assert [d["label"] for d in h.devices()] == ["Ada's IntoMind One", "IntoMind One", "Ada's IntoMind One 2"]
    assert h.status()["devices"][2]["address"] == "AA:00:00:00:00:03"


def test_the_page_lists_devices_as_text_and_connects_only_the_one_clicked():
    hostile = '"><img src=x onerror=alert(1)>'
    status = dict(connected=False, connecting=False, link_action="Connect", scanning=True,
                  devices=[dict(address="AA:00:00:00:00:01", name="IntoMind One", label="IntoMind One"),
                           dict(address="AA:00:00:00:00:02", name=hostile, label=hostile)],
                  caps={}, actual={})
    out = render_page({"scenario": "picker", "status": status,
                       "routes": {**PAGE_ROUTES, "/api/scan": {"scanning": True, "devices": []},
                                  "/api/connect": {}},
                       "click": "AA:00:00:00:00:02"})
    assert out["picker_open"], "a page opened with nothing connected does not list the devices"
    assert out["link"]["text"] == "Connect"
    markup = out["list"]["html"]
    assert "&quot;&gt;&lt;img src=x onerror=alert(1)&gt;" in markup
    assert _Rendered(markup).handlers == [] and "img" not in _Rendered(markup).tags
    assert out["state"]["text"] == "Listening for more"
    bodies = [c for c in out["clicked"] if c["url"] == "/api/connect"]
    assert len(bodies) == 1 and json.loads(bodies[0]["body"]) == {"address": "AA:00:00:00:00:02"}


def test_another_program_listening_is_said_once_each_way():
    """A packet that arrives twice means another program on this computer
    is listening to the device. The library drops the copies; the page says
    why the device is being heard twice, and stops saying it when it stops."""
    h = make_hub()
    h.dev.another_listener = True
    assert h.status()["another_listener"] is True
    run(h._note_listener())
    run(h._note_listener())
    notes = [m for m in h.emitted if m.get("type") == "note" and "another program" in m.get("text", "")]
    assert len(notes) == 1, "said once as it starts, not once a packet"
    h.dev.another_listener = False
    run(h._note_listener())
    assert h.emitted[-1]["type"] == "status" and h.emitted[-1]["another_listener"] is False
    s = HUB_HTML[HUB_HTML.index("function onStatus"):]
    assert "#listenNote" in s[:s.index("\n}")] and "id=listenNote" in HUB_HTML


def test_disconnect_asks_first():
    s = HUB_HTML[HUB_HTML.index("$('#linkBtn').onclick"):]
    s = s[:s.index("};")]
    assert "confirm(" in s and "/api/disconnect" in s


def test_there_is_a_disconnect_and_it_is_reachable():
    assert "async def api_disconnect" in HUB_PY
    assert '"/api/disconnect"' in HUB_PY
    assert "async def disconnect" in HUB_PY
    assert "id=linkBtn" in HUB_HTML


def test_delete_deletes():
    """Not a void flag, not a rename: the files go, every one of them,
    a controller's input and a head's training data among them."""
    where = pathlib.Path(tempfile.mkdtemp(prefix="cc_delete_"))
    before = prov.CAPTURES
    prov.use_captures_dir(where)
    try:
        for ext in (".npz", ".meta.json", ".events.json", ".sha256", ".inputs.npz", ".training.json"):
            (where / f"rec_g12_20261101-000000{ext}").write_text("x")
        h = make_program()
        before_hub, hub.hub = hub.hub, h
        try:
            out = body_of(run(hub.api_delete(Req(dict(labels=["rec_g12_20261101-000000"])))))
        finally:
            hub.hub = before_hub
        assert sorted(out["deleted"][0]["files"]) == sorted(
            [".npz", ".meta.json", ".events.json", ".sha256", ".inputs.npz", ".training.json"]), out
        assert list(where.iterdir()) == [], list(where.iterdir())
    finally:
        prov.use_captures_dir(before)
        shutil.rmtree(where, ignore_errors=True)
    assert "async def api_delete" in HUB_PY
    assert '"/api/delete"' in HUB_PY
    assert hub.RECORDING_FILES == (".npz", ".meta.json", ".events.json", ".sha256", ".inputs.npz",
                                   ".training.json")


def test_analysis_is_chosen_from_the_recording():
    assert "EXP2ANA" in HUB_HTML and "autoPickAnalysis" in HUB_HTML
    for exp in ("saccade", "blink", "jaw_clench", "berger"):
        assert exp in HUB_HTML[HUB_HTML.index("const EXP2ANA"):][:400], \
            f"{exp} has no analysis mapping"


def test_summary_and_psd_run_with_every_analysis():
    """They are the standard read of any recording, not alternatives to the
    experiment-specific one, and the PSD is what keeps the chart from being
    blank."""
    h = HUB_HTML[HUB_HTML.index("async function runAnalysis"):]
    h = h[:h.index("$('#analyze').onclick")]
    assert "analysis:'summary'" in h and "analysis:'psd'" in h
    assert "appendStandard" in h


def test_no_analysis_falls_back_to_raw_json():
    """Every analysis in the registry has a renderer, and JSON is not a
    result."""
    r = HUB_HTML[HUB_HTML.index("function render(r)"):]
    r = r[:r.index("function summaryTable")]
    for name in A.ANALYSES:
        key = "psd" if name == "psd" else name
        assert f"_analysis==='{key}'" in r or key == "psd", \
            f"{name} has no renderer and would dump JSON"


def test_export_offers_data_analysis_or_both():
    assert "id=expWhat" in HUB_HTML
    for w in ("data", "both", "analysis"):
        assert f'data-w={w}' in HUB_HTML, f"export tab missing: {w}"


def test_the_dashboard_does_not_scroll_as_a_page():
    """It is a dashboard, not a document. The viewport holds it exactly and
    each panel scrolls inside itself, so the header and footer never leave the
    screen."""
    css = HUB_HTML[:HUB_HTML.index("</style>")]
    assert "height:100vh" in css and "overflow:hidden" in css, \
        "the body does not pin itself to the viewport"
    assert "min-height:calc(100vh" not in css, \
        "main is sized taller than the space left for it"
    i = css.index("body{")
    body = css[i:css.index("header,", i)]
    assert "display:flex" in body and "flex-direction:column" in body
    main = css[css.index("main{display:grid"):]
    main = main[:main.index("section{")]
    assert "flex:1 1 auto" in main and "min-height:0" in main, \
        "main cannot shrink, so it will push the footer off the bottom"


def test_selecting_a_recording_analyses_it():
    """Pressing a button to see the obvious next thing is an extra step.
    Selection is the request. Debounced, and served from a cache keyed by
    capture and parameters, so a long recording is not recomputed per click."""
    assert "function scheduleAnalyze" in HUB_HTML
    sel = HUB_HTML[HUB_HTML.index("function setSel()"):]
    sel = sel[:sel.index("/* Pressing a button")]
    assert "scheduleAnalyze()" in sel, "selecting a recording does not analyze it"
    assert "setTimeout" in HUB_HTML[HUB_HTML.index("function scheduleAnalyze"):][:300], \
        "scheduleAnalyze does not debounce"
    assert "_ANA_CACHE" in HUB_PY and "_ana_key" in HUB_PY, \
        "there is no analysis cache, so every click recomputes"
    assert "st_mtime_ns" in HUB_PY, "the cache key ignores the file, so it can go stale"


def test_a_mismatched_analysis_warns_but_a_general_one_does_not():
    """Warn only when the recording HAS an expected analysis and a different
    one is chosen. A general recording has no expected analysis, so any choice
    is legitimate and silence is correct."""
    n = HUB_HTML[HUB_HTML.index("function anaNote()"):]
    n = n[:n.index("function setSel()")]
    assert "if(!want){" in n and "return}" in n, \
        "anaNote warns even when the recording has no expected analysis"
    assert "unlikely" in n, "no warning text for a mismatched analysis"
    assert "'warn'" in n, "the mismatch is not marked as a warning"


def test_ui_text_carries_no_em_dashes():
    """Em dashes are not this app's style."""
    body = HUB_HTML[HUB_HTML.index("</style>"):]
    body = body[:body.index("<script>")]
    assert "—" not in body, "an em dash is in the page markup"
    note = HUB_HTML[HUB_HTML.index("function anaNote()"):]
    note = note[:note.index("function setSel()")]
    assert "—" not in note, "the analysis note uses an em dash"


# ---------------------------------------------------------------- the docs
def test_the_command_center_serves_its_own_documentation():
    """Two audiences, kept apart: operating the app, and extending it. Device
    and API documentation are published separately and are not this
    application's to serve."""
    for page in ("user.html", "dev.html", "_style.css"):
        assert (DOCS / page).exists(), f"missing documentation file: {page}"
    assert "async def api_docs" in HUB_PY
    assert '"/docs/{page}"' in HUB_PY, "the documentation is not routed"
    assert 'href="/docs/user"' in HUB_HTML and 'href="/docs/dev"' in HUB_HTML, \
        "the footer does not link to the documentation"


def test_a_refusal_reads_as_the_librarys_sentence_in_words_through_either_link():
    """What a person reads of a refusal is the library's sentence with no
    exception's name before it, and every name taken from code said in
    words. tests/refusals.json holds each case and the words it reads as,
    and tests/browser_link.mjs holds the page's own `said` to the same file,
    so both links give the same words."""
    from intomind import placement as PL
    kinds = dict(RuntimeError=RuntimeError, ValueError=ValueError, TypeError=TypeError,
                 ConnectionError=ConnectionError, TimeoutError=TimeoutError, PlacementError=PL.PlacementError)
    cases = json.loads((ROOT / "tests" / "refusals.json").read_text())
    assert len(cases) >= 15
    for c in cases:
        e = KeyError(c["text"][1:-1]) if c["kind"] == "KeyError" else kinds[c["kind"]](c["text"])
        assert hub.said(e) == c["words"], (c, hub.said(e))
    # No route words a refusal with the exception's name, and the page's
    # browser link writes none of its own.
    assert "type(e).__name__" not in HUB_PY
    link = HUB_HTML[HUB_HTML.index("/* ==== the browser link:"):HUB_HTML.index("/* ==== the browser link ends here")]
    named = re.search(r"['`\"](?:[A-Z][a-z]+)*(?:Error|Refused): [A-Za-z$]", link)
    assert named is None, named


def test_a_refused_setting_says_what_it_takes_in_words():
    """A setting the device cannot take is refused in words that name it as
    a person reads it, and what it may be, never as code writes them."""
    h = make_hub()
    for settings, words in (
            (dict(signal_source="loud"), "the signal source is the electrodes, the test signal, shorted inputs or "
                                         "the synthetic signal, not \"loud\""),
            (dict(indicator="loud"), "the light's level is silent, reserved or verbose, not \"loud\""),
            (dict(mains="40"), "the mains region is 50, 60 or both, not \"40\"")):
        try:
            run(h.configure(settings))
        except RuntimeError as e:
            assert str(e) == words, (settings, e)
        else:
            raise AssertionError(f"{settings} was taken")
    # And the route says the same words, with no exception's name before them.
    dev = FakeDev()
    dev.config = dict(gain=12, rate_sps=500, mode="normal", leadoff=False)
    with held(dev):
        assert run(refusal(hub.api_config, Req(dict(signal_source="loud")))) == (
            409, "the signal source is the electrodes, the test signal, shorted inputs or the synthetic signal, "
                 "not \"loud\"")


def test_nothing_published_speaks_of_a_workbench_or_names_a_recording_of_its_own():
    """What a reader outside the company reads names no workbench and no
    recording by its label. A page that needs an example of either says
    one being tested, or a label written as the library writes one."""
    gate = re.compile(r"on (?:the|this|our) bench|[a-z]+_g\d+_\d{8}-\d{6}", re.I)
    for rel in ("web/index.html", "docs/user.html", "docs/dev.html", "README.md", "CONTRIBUTING.md", "hub.py"):
        found = gate.search((ROOT / rel).read_text())
        assert found is None, (rel, found)


def test_the_app_is_named_neuroscientific_command_center_built_by_intomind():
    """The app's name is Neuroscientific Command Center, built by IntoMind:
    the page's title and header, each guide's title and header, and the
    README say it, and the page and each guide say who built it."""
    assert "<title>Neuroscientific Command Center</title>" in HUB_HTML
    assert "<div class=t>Neuroscientific Command Center</div>" in HUB_HTML
    built_by = 'Built by <a href="https://intomind.com">IntoMind</a>'
    assert 'alt="IntoMind"' in HUB_HTML and built_by in HUB_HTML
    for page, title in (("user.html", "User guide"), ("dev.html", "Developer guide")):
        text = (DOCS / page).read_text()
        assert f"<title>{title} - Neuroscientific Command Center</title>" in text, page
        assert "<span class=t>Neuroscientific Command Center</span>" in text, page
        assert built_by in text, page
    assert "Neuroscientific Command Center, made by IntoMind." in (ROOT / "README.md").read_text()


def test_the_documented_endpoints_are_the_endpoints_that_exist():
    """A documented route that is not routed is a promise the app breaks, and
    a route nobody documented is one nobody can find."""
    dev = (DOCS / "dev.html").read_text()
    routed = {r for r in re.findall(r'web\.(?:get|post)\("(/[^"{]*)"', HUB_PY)
              if r.startswith("/api") or r == "/ws"}
    documented = set(re.findall(r"<code>(?:GET|POST) (/[^<\s]+)</code>", dev))
    documented = {d for d in documented if not d.endswith("}")}
    assert documented <= routed, f"documented but not routed: {documented - routed}"
    assert routed <= documented, f"routed but not documented: {routed - documented}"


def test_the_documentation_describes_no_control_the_app_does_not_have():
    """Documentation for a control the app does not have sends a user
    looking for a panel that is not there."""
    for page in ("user.html", "dev.html"):
        text = (DOCS / page).read_text().lower()
        for dead in ("bias drive", "notch band", "signal filters",
                     "mains supply", "/api/filter"):
            assert dead not in text, f"{page} documents {dead!r}"


def test_the_docs_carry_no_em_dashes_or_prose_semicolons():
    """The guides' prose has no em dashes and no semicolons. Code samples
    keep their own punctuation."""
    for page in ("user.html", "dev.html"):
        text = (DOCS / page).read_text()
        assert "—" not in text, f"{page} contains an em dash"
        prose = re.sub(r"<pre>.*?</pre>", "", text, flags=re.S)
        prose = prose.replace("&copy;", "").replace("&nbsp;", "")
        assert ";" not in prose, f"{page} contains a semicolon in prose"


def _private_words():
    """Words nothing published may contain.

    The words are themselves what they protect, so they are not written in
    this repository: they are read from the file INTOMIND_PRIVATE_WORDS
    names, or from ~/.config/intomind/private-words.tsv. One pattern per
    line, then what it is, "fold" or "exact", and an example the check must
    catch, separated by tabs. Without the file this fails and says why: a
    check that passes where it could not look is not a check."""
    import os
    path = pathlib.Path(os.environ.get("INTOMIND_PRIVATE_WORDS",
                                       "~/.config/intomind/private-words.tsv")).expanduser()
    assert path.is_file(), (f"the private word list is not on this machine ({path}), so what "
                            "this repository may publish cannot be checked. Set INTOMIND_PRIVATE_WORDS to it.")
    out = []
    for line in path.read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            pattern, why, case, example = line.split("\t")
            out.append(((("(?i)" if case == "fold" else "") + pattern), why, example))
    return out


#: Patterns that give nothing away by being written down.
PUBLIC_WORDS = [(r"(?i)[\w.+-]+@gmail\.com", "a personal address", "write to someone@gmail.com"),
                (r"(?i)/home/[a-z]", "a path on somebody's machine", "/home/someone/project")]


def test_nothing_published_names_what_it_must_not():
    """Every tracked file is published, so every tracked file is read: a part
    number or a person in a source comment ships as far as one on a page.
    The file list comes from git, because a list typed here goes stale the
    first time a file is added. This file writes the public patterns'
    made-up examples, so it is held to the private words alone."""
    private = _private_words()
    listed = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True,
                            text=True, check=True).stdout.split()
    assert len(listed) > 20, "git listed almost nothing, so this read almost nothing"
    problems = []
    for rel in listed:
        try:
            text = (ROOT / rel).read_text()
        except (UnicodeDecodeError, FileNotFoundError):
            continue
        patterns = private if rel == "tests/test_hub.py" else PUBLIC_WORDS + private
        for pattern, why, _example in patterns:
            for m in re.finditer(pattern, text):
                if m.group(0).lower() == "loff_statp":
                    continue          # the contract's own field name
                problems.append(f"{rel} names {m.group(0)!r}, which is {why}")
    assert not problems, "\n  " + "\n  ".join(sorted(set(problems)))


def test_the_guard_can_see_a_name():
    """A check that has never been seen to fail is not a check: every
    pattern catches its own example."""
    for pattern, why, example in PUBLIC_WORDS + _private_words():
        assert re.search(pattern, example), f"{example!r} went unseen by the pattern for {why}"


# ---- tools/mark_montage.py
def test_backfill_refuses_captures_whose_prose_disagrees():
    """The guard that stops a montage being pooled across a change of
    electrodes. Checked against the tool's own comparison, not a
    reimplementation."""
    sys.path.insert(0, str(ROOT / "tools"))
    import importlib
    mm = importlib.import_module("mark_montage")
    assert mm._norm("ch1 =  a;\n ch2 = b") == mm._norm("ch1 = a; ch2 = b")
    assert mm._norm("ch1 = a") != mm._norm("ch1 = occipital")


def test_the_tools_print_a_dash_for_a_number_an_analysis_could_not_compute():
    """tools/analyze.py and tools/berger.py print a dash where the library's
    summary or berger gives None for a number it could not compute, rather
    than failing to format it, and read a missing p-value as no evidence
    and a missing slope as not near 0. Each runs as a person runs it, with
    the library's analysis handing back such a result."""
    driver = ("import json, runpy, sys\n"
              "from intomind import analysis as A\n"
              "answer = json.loads(sys.argv[2])\n"
              "A.summary = A.berger = lambda label, **kw: answer\n"
              "tool, sys.argv = sys.argv[1], [sys.argv[1], 't_none']\n"
              "runpy.run_path(tool, run_name='__main__')\n")
    channel = dict(dc_uv=1.0, ac_rms_uv=2.0, pp_over_rms=3.0, saturation_pct=None, psd_5_45=None, psd_100_200=None,
                   rms_1_45_uv=4.0, slope_2_40=None, peak_hz=10.0, psd_60=None, bands=dict(alpha=10.0))
    summary = dict(meta=dict(gain=12), fs=500.0, n=1500, kept_frac=1.0, channels=[channel])
    tested = dict(n_blocks=2, closed=1.2, open=1.0, ratio=1.2, wins=2, p=None, p_floor=0.25, cohens_dz=None)
    berger = dict(label="t_none", analysis_version=5, n_reps=2, block=20.0, capture_sha256="0" * 64,
                  multiple_comparisons=dict(n_tests=2, bonferroni_alpha=0.025), pseudoreplicated=False,
                  channels=[dict(blocks=[dict(rep=1, cond="closed", alpha_abs=1.0, alpha_rel=10.0, clean=3, total=3)],
                                 absolute=tested, relative=tested, denominator_artifact=False,
                                 reference_band_ratio=None, slope_2_40=None, alpha_peak_ratio=None)])
    for tool, answer in (("analyze.py", summary), ("berger.py", berger)):
        r = subprocess.run([sys.executable, "-c", driver, str(ROOT / "tools" / tool), json.dumps(answer)],
                           capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, (tool, r.stderr)
        assert "—" in r.stdout and not re.search(r"\b(?:None|nan|NaN)\b", r.stdout), (tool, r.stdout)
        assert "white" not in r.stdout.lower() and " *" not in r.stdout, (tool, r.stdout)


def test_the_hub_answers_only_its_own_machine():
    """A web page anywhere can make the browser POST to 127.0.0.1, and a
    WebSocket handshake is not subject to the same-origin policy at all. The
    middleware is the whole defense. A wrong Host is a rebound DNS name and a
    foreign Origin is another page's script, and neither may reach a handler."""
    class H:
        def __init__(self, **h):
            self.headers = h

    async def handler(r):
        return "reached"

    async def verdict(req):
        try:
            return await hub.same_machine_only(req, handler)
        except hub.web.HTTPForbidden:
            return "forbidden"

    assert run(verdict(H(Host="localhost:8080"))) == "reached"
    assert run(verdict(H(Host="127.0.0.1:8080",
                         Origin="http://localhost:8080"))) == "reached"
    # DNS rebinding: the attacker's name resolves here, and Host carries it
    assert run(verdict(H(Host="evil.example:8080"))) == "forbidden"
    # a foreign page's fetch or WebSocket carries its own Origin
    assert run(verdict(H(Host="localhost:8080",
                         Origin="https://evil.example"))) == "forbidden"
    # a sandboxed or file:// page sends the literal string "null"
    assert run(verdict(H(Host="localhost:8080", Origin="null"))) == "forbidden"
    assert run(verdict(H())) == "forbidden"


# ------------------------------------------------- the page as an attack surface
#
# A capture's metadata is a file on disk, and a server error message quotes
# back whatever was asked for. Both are drawn into the page, and text drawn
# into markup IS markup: a script there runs inside this page's own origin,
# where `same_machine_only` has already said yes. It can call /api/delete, it
# can call /api/run, which starts a recording on somebody wearing electrodes,
# and it can read the stream off /ws. The same-machine guard is the whole
# defense against a page on the internet, and it is no defense at all against
# a payload that came in through the front door.
#
# These run the page's OWN script, so what is checked is the renderer that
# ships rather than a description of it that could stay right while the page
# goes wrong.

def _node() -> str:
    """Where node is.

    A hard requirement, not a skip. The page's renderers are JavaScript, and a
    check that quietly does not run is not a check.
    """
    exe = shutil.which("node") or shutil.which("nodejs")
    if exe:
        return exe
    nvm = sorted(pathlib.Path.home().glob(".nvm/versions/node/*/bin/node"))
    if nvm:
        return str(nvm[-1])
    raise AssertionError(
        "node is not on PATH, so the page's own renderers cannot be run and "
        "these checks cannot answer. Install node or put it on PATH.")


#: What the page fetches on start-up. A scenario overrides the one it is about.
PAGE_ROUTES = {"/api/experiments": [], "/api/formats": [], "/api/analyses": [],
               "/api/status": {}, "/api/captures": []}


def served(status: dict, device: str = "d1") -> dict:
    """A status as the program serves one, from one device's fields: the
    device at the top, and its own entry in `linked`,
    with no run going and nothing loaded."""
    caps = status.get("caps") or {}
    on = bool(status.get("connected"))
    own = dict(device=device, name=status.get("device") or caps.get("device") or "IntoMind One",
               address=None, connected=on, state="streaming" if on else "disconnected", live=on,
               link_action="Disconnect" if on else "Connect", fw=caps.get("fw"), running=None, run=None,
               another_listener=bool(status.get("another_listener")), actual=status.get("actual") or {},
               caps=caps, contact_detection="unknown", prediction=status.get("prediction"),
               embeddings=status.get("embeddings"), config_err=None)
    return {**dict(type="status", devices=[], scanning=False, connecting=False, runs=[], loaded=[], load_errors=[]),
            **status, "linked": [own] if on else []}


def render_page(scenario: dict) -> dict:
    """Run the page's own renderers over `scenario` and report what they made."""
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(scenario, f)
        path = f.name
    try:
        r = subprocess.run([_node(), str(ROOT / "tests" / "page_render.js"), path],
                           capture_output=True, text=True, timeout=120)
    finally:
        pathlib.Path(path).unlink(missing_ok=True)
    assert r.stdout, f"the page render harness said nothing: {r.stderr}"
    out = json.loads(r.stdout)
    assert "harness_error" not in out, out["harness_error"]
    assert r.returncode == 0, f"the page render harness failed: {r.stderr}"
    return out


class _Rendered(HTMLParser):
    """What a browser would actually build out of a rendered string.

    A substring check answers whether a payload is present. This answers the
    question that matters: whether the browser would make an ELEMENT out of
    it, and whether any attribute on it is a handler. An escaped payload still
    contains the letters `onerror=`, harmlessly, as text.
    """

    def __init__(self, markup):
        super().__init__()
        self.tags, self.handlers = [], []
        self.feed(markup)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        for name, _value in attrs:
            if name.startswith("on"):
                self.handlers.append((tag, name))


def test_a_hostile_capture_manifest_renders_as_text_and_never_as_markup():
    """Anything that can write to the captures directory can write a
    `.meta.json`, and its fields go straight into the recordings list. A
    board revision of `"><img src=x onerror=...>` shows there as text and
    never runs."""
    caps = [dict(label='berger"><img src=x onerror=alert(1)>',
                 board_revision='"><img src=x onerror=alert(2)>',
                 protocol_params=dict(bias="<svg onload=alert(3)>"),
                 n="<b>9</b>", gain="<i>12</i>", fs_effective=500.0,
                 integrity="ok", has_events=True, exploratory=True)]
    out = render_page({"scenario": "captures",
                       "routes": {**PAGE_ROUTES, "/api/captures": caps}})
    markup = out["caps"]["html"]
    assert markup, "the recordings list rendered nothing at all"
    built = _Rendered(markup)
    assert built.handlers == [], f"the list carries event handlers: {built.handlers}"
    assert set(built.tags) <= {"div", "span", "br", "small"}, \
        f"the list built tags this page never writes: {sorted(set(built.tags))}"
    # Escaped, not merely absent: the name still has to be readable.
    assert "&quot;&gt;&lt;img src=x onerror=alert(2)&gt;" in markup, \
        "the board revision did not survive as text"
    assert "&lt;svg onload=alert(3)&gt;" in markup, \
        "the bias setting did not survive as text"
    assert markup.count("berger&quot;&gt;&lt;img src=x onerror=alert(1)&gt;") == 2, \
        "the label is not escaped in both its attribute and its text"


def test_a_recording_whose_link_dropped_is_badged_link_dropped_as_the_guides_say():
    """The library marks a recording saved after its link dropped with
    `aborted` set to "link_lost". The list says "link dropped", the words the
    README and the user guide use, and never a code value."""
    caps = [dict(label="lost", n=10, fs_effective=250.0, integrity="ABORTED", aborted="link_lost"),
            dict(label="own", n=10, fs_effective=250.0, integrity="ABORTED", aborted="by my experiment"),
            dict(label="whole", n=10, fs_effective=250.0, integrity="ok")]
    out = render_page({"scenario": "captures",
                       "routes": {**PAGE_ROUTES, "/api/captures": caps}})
    entries = {e.split('"', 1)[0]: e for e in out["caps"]["html"].split('<div class=cap data-l="')[1:]}
    assert set(entries) == {"lost", "own", "whole"}, entries
    assert "> link dropped</span>" in entries["lost"] and "link_lost" not in entries["lost"], entries["lost"]
    assert "> aborted</span>" in entries["own"] and "link dropped" not in entries["own"], entries["own"]
    assert "link dropped" not in entries["whole"] and "aborted" not in entries["whole"], entries["whole"]


def test_a_recording_shows_its_run_s_bias_setting_where_it_has_one_and_nothing_where_it_has_none():
    """A run's bias setting is in its recording's manifest under
    `protocol_params`, where its setup gave one, as on a device that drives
    a bias electrode, and nowhere else. The recordings list and
    tools/analyze.py show it from there, and show nothing of a bias for a
    recording that has none, as a recording of an IntoMind One has none."""
    caps = [dict(label="driven", n=10, gain=24, fs_effective=250.0, integrity="ok",
                 protocol_params=dict(bias="on", gain=24, note="")),
            dict(label="one", n=10, gain=24, fs_effective=250.0, integrity="ok",
                 protocol_params=dict(gain=24, note="")),
            dict(label="bare", n=10, gain=24, fs_effective=250.0, integrity="ok")]
    out = render_page({"scenario": "captures", "routes": {**PAGE_ROUTES, "/api/captures": caps}})
    entries = {e.split('"', 1)[0]: e for e in out["caps"]["html"].split('<div class=cap data-l="')[1:]}
    assert "<small>n=10 ×24 bias=on fs=250.00</small>" in entries["driven"], entries["driven"]
    for label in ("one", "bare"):
        assert "<small>n=10 ×24 fs=250.00</small>" in entries[label] and "bias" not in entries[label], entries[label]
    driver = ("import json, runpy, sys\n"
              "from intomind import analysis as A\n"
              "answer = json.loads(sys.argv[2])\n"
              "A.summary = lambda label, **kw: answer\n"
              "tool, sys.argv = sys.argv[1], [sys.argv[1], 't_run']\n"
              "runpy.run_path(tool, run_name='__main__')\n")
    channel = dict(dc_uv=1.0, ac_rms_uv=2.0, pp_over_rms=3.0, saturation_pct=0.0, psd_5_45=1.0, psd_100_200=1.0,
                   rms_1_45_uv=4.0, slope_2_40=-1.0, peak_hz=10.0, psd_60=1.0, bands=dict(alpha=10.0))
    heads = {}
    for name, meta in (("driven", dict(gain=24, protocol_params=dict(bias="loop_open"))),
                       ("one", dict(gain=24, protocol_params=dict(gain=24))), ("bare", dict(gain=24))):
        answer = dict(meta=meta, fs=500.0, n=1500, kept_frac=1.0, channels=[channel])
        r = subprocess.run([sys.executable, "-c", driver, str(ROOT / "tools" / "analyze.py"), json.dumps(answer)],
                           capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, (name, r.stderr)
        heads[name] = r.stdout.splitlines()[0]
    assert "  bias=loop_open  " in heads["driven"], heads["driven"]
    assert all("bias" not in heads[k] and "rld" not in heads[k] for k in ("one", "bare")), heads
    assert "rld" not in heads["driven"], heads["driven"]


def test_tools_analyze_says_whether_a_recording_s_signal_was_measured_or_generated():
    """tools/analyze.py says, from a recording's manifest, whether the
    device measured its signal or generated it, as the manifest's
    `synthetic` says, and nothing of it where the manifest does not say, in
    place of a mode no manifest carries."""
    driver = ("import json, runpy, sys\n"
              "from intomind import analysis as A\n"
              "answer = json.loads(sys.argv[2])\n"
              "A.summary = lambda label, **kw: answer\n"
              "tool, sys.argv = sys.argv[1], [sys.argv[1], 't_signal']\n"
              "runpy.run_path(tool, run_name='__main__')\n")
    channel = dict(dc_uv=1.0, ac_rms_uv=2.0, pp_over_rms=3.0, saturation_pct=0.0, psd_5_45=1.0, psd_100_200=1.0,
                   rms_1_45_uv=4.0, slope_2_40=-1.0, peak_hz=10.0, psd_60=1.0, bands=dict(alpha=10.0))
    for meta, said in ((dict(gain=24, synthetic=True), "  signal=generated  "),
                       (dict(gain=24, synthetic=False), "  signal=measured  "),
                       (dict(gain=24, synthetic=None), None), (dict(gain=24), None)):
        answer = dict(meta=meta, fs=500.0, n=1500, kept_frac=1.0, channels=[channel])
        r = subprocess.run([sys.executable, "-c", driver, str(ROOT / "tools" / "analyze.py"), json.dumps(answer)],
                           capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, (meta, r.stderr)
        head = r.stdout.splitlines()[0]
        assert "mode=" not in head and (said in head if said else "signal=" not in head), (meta, head)


def test_tools_saccade_says_after_a_condition_s_count_how_many_of_its_cues_were_left_out_and_why():
    """tools/saccade.py says after a condition's count how many of its cues
    the result's `left_out` says were left out, and why, in the words the
    page shows: near a gap, with a gap inside and outside the recording, in
    that order, each only where it holds any. A condition every cue of
    which was left out, in `left_out` and not among the `conditions`, has
    a line of its own with a count of 0. A condition none of whose cues
    were left out, and a result with no `left_out`, print as before."""
    driver = ("import json, runpy, sys\n"
              "from intomind import analysis as A\n"
              "answer = json.loads(sys.argv[2])\n"
              "A.saccade = lambda label, **kw: answer\n"
              "tool, sys.argv = sys.argv[1], [sys.argv[1], 't_saccade']\n"
              "runpy.run_path(tool, run_name='__main__')\n")
    channels = [dict(deflection_uv=60.0, sign=1, snr=5.0), dict(deflection_uv=-55.0, sign=-1, snr=4.0)]
    conditions = dict(left=dict(n_trials=5, channels=channels, ch1_ch2_corr=-0.9),
                      right=dict(n_trials=8, channels=channels, ch1_ch2_corr=-0.8))
    base = dict(label="t_saccade", analysis_version=16, capture_sha256="0" * 64, conditions=conditions,
                criteria=dict(polarity_inverted_left=True), verdict="FAIL")
    left_out = dict(left=dict(gap_inside=1, gap_nearby=4, outside_recording=0),
                    right=dict(gap_inside=0, gap_nearby=0, outside_recording=0),
                    sham=dict(gap_inside=1, gap_nearby=0, outside_recording=2))
    printed = {}
    for name, answer in (("left_out", dict(base, left_out=left_out)), ("none", base)):
        r = subprocess.run([sys.executable, "-c", driver, str(ROOT / "tools" / "saccade.py"), json.dumps(answer)],
                           capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, (name, r.stderr)
        printed[name] = [l for l in r.stdout.splitlines() if l.startswith("  ") and " n=" in l]
    rows = printed["left_out"]
    assert len(rows) == 3, rows
    assert rows[0].startswith("  left   n=5 (5 left out: 4 near a gap, 1 with a gap inside) ch1 "), rows
    assert rows[1].startswith("  right  n=8   ch1 "), rows
    assert rows[2] == "  sham   n=0 (3 left out: 1 with a gap inside, 2 outside the recording)", rows
    assert [l.replace("n=5 (5 left out: 4 near a gap, 1 with a gap inside)", "n=5  ") for l in rows[:2]] \
        == printed["none"] and "left out" not in "".join(printed["none"]), printed


def test_a_server_error_reaches_the_log_and_the_toast_as_text():
    """An error can quote the caller's own string back at it, as
    `unknown experiment {name}` does, and every route funnels it into the log
    and the toast."""
    msg = "unknown experiment <img src=x onerror=alert(1)>'\"&"
    out = render_page({"scenario": "error_message", "text": msg,
                       "routes": PAGE_ROUTES})
    assert out["log"]["html"] == "", "the log is assembled as markup"
    assert out["toast"]["html"] == "", "the toast is assembled as markup"
    logged = [c["text"] for c in out["log_children"] if c["tag"] == "SPAN"]
    assert logged == [msg], f"the log did not carry the message as text: {logged}"
    shown = [c["text"] for c in out["toast_children"] if c["tag"] == "SPAN"]
    assert msg in shown, f"the toast body is not the message as text: {shown}"


def test_a_marker_name_can_never_become_a_handler():
    """A marker name arrives over the wire, and written into
    `onclick="mark('...')"` a quote in it would be code. The button is built
    and the click closes over the name, so there is nothing to break out of."""
    names = ["rest", "');alert(1);//", 'x" onmouseover="alert(2)',
             "<img src=x onerror=alert(3)>"]
    out = render_page({"scenario": "markers", "names": names, "run": "2a7f9c01",
                       "routes": {**PAGE_ROUTES, "/api/marker": {"ok": True}}})
    assert out["markers"]["html"] == "", "the marker row is written as markup"
    assert [b["text"] for b in out["buttons"]] == names, \
        "a marker name did not survive as its own text"
    for b in out["buttons"]:
        assert b["inline_handlers"] == [], f"{b['text']!r} carries an inline handler"
        assert b["listeners"] == ["click"], f"{b['text']!r} has no bound click"
    for name, posts in zip(names, out["clicked"]):
        assert [p["url"] for p in posts] == ["/api/marker"], \
            f"clicking {name!r} did not mark"
        assert json.loads(posts[0]["body"]) == {"run": "2a7f9c01", "name": name}, \
            "the marker the server is told about is not the one on the button, in its run"


def test_basic_offers_how_long_and_how_many_and_nothing_else():
    """Basic offers an experiment's duration, reps, trials, blocks and
    seconds, and leaves its note and its cues as they are."""
    exp = dict(name="blink", doc="Blinks.", params=[
        dict(name="trials", type="number", default=20), dict(name="hold_s", type="number", default=2.0),
        dict(name="rest_s", type="number", default=3.0),
        dict(name="include_sham", type="select", default="no", choices=["no", "yes"]),
        dict(name="note", type="text", default=""),
        dict(name="tone_start", type="select", default="none", choices=["none", "beep"])])
    base = dict(name="baseline", doc="Rest.", params=[
        dict(name="seconds", type="number", default=60), dict(name="note", type="text", default="")])

    def shown(e):
        out = render_page({"scenario": "params", "experiment": e["name"], "tier": "basic",
                           "routes": {**PAGE_ROUTES, "/api/experiments": [exp, base]}})
        return re.findall(r'data-p="([^"]+)"', out["params"]["html"])
    assert shown(exp) == ["trials", "hold_s", "rest_s"]
    assert shown(base) == ["seconds"]


def test_basic_offers_head_trainings_pair_reps_and_rep_length():
    """Stock training takes the pair, the number of reps and the rep length,
    so Basic offers those three, and leaves the note as it is."""
    exp = dict(name="head_training", doc="Train a head.", params=[
        dict(name="pair", type="select", default="mental", choices=["eyes", "jaw", "mental"]),
        dict(name="rep_length", type="number", default=15), dict(name="reps", type="number", default=8),
        dict(name="note", type="text", default="")])
    out = render_page({"scenario": "params", "experiment": "head_training", "tier": "basic",
                       "routes": {**PAGE_ROUTES, "/api/experiments": [exp]}})
    html = out["params"]["html"]
    assert re.findall(r'data-p="([^"]+)"', html) == ["pair", "rep_length", "reps"], html
    assert "The pair of states" in html and "Rep length, in windows" in html and "Repetitions" in html


def test_a_protocol_parameter_cannot_break_out_of_its_attribute():
    """The protocol form puts a parameter's default into `value="..."` and its
    name into a data attribute. Both come from the server."""
    exp = dict(name="evil", doc="d", enforced=[], prereg={}, params=[
        dict(name="seconds", type="number", default='1" onfocus="alert(1)'),
        dict(name="tone_start", type="select", default="beep_low",
             choices=["beep_low", 'x" onmouseover="alert(2)']),
        dict(name="note", type="textarea",
             default="</textarea><img src=x onerror=alert(3)>"),
        dict(name="markers", type="text",
             default='a"><img src=x onerror=alert(4)>')])
    out = render_page({"scenario": "params", "experiment": "evil",
                       "routes": {**PAGE_ROUTES, "/api/experiments": [exp]}})
    both = out["params"]["html"] + out["marker_edit"]["html"]
    assert both, "the protocol form rendered nothing at all"
    built = _Rendered(both)
    assert built.handlers == [], f"the form carries event handlers: {built.handlers}"
    assert set(built.tags) <= {"label", "input", "select", "option", "span",
                               "textarea", "button"}, \
        f"the form built tags this page never writes: {sorted(set(built.tags))}"
    assert both.count("</textarea>") == 1, \
        "a default closed the textarea it was supposed to sit in"
    assert "&lt;/textarea&gt;&lt;img src=x onerror=alert(3)&gt;" in both
    assert 'data-preview="tone_start"' in both, \
        "the cue preview button does not carry its parameter as data"


def test_the_page_builds_no_handler_out_of_data():
    """An inline handler assembled from a value is that value compiled. No
    amount of escaping makes one safe, so the page builds none."""
    built = re.findall(r'\bon[a-z]+\s*=\s*"[^"]*\$\{[^"]*"', HUB_HTML)
    assert not built, f"a handler is built from data: {built}"
    for dead in ('onclick="mark(', 'onclick="preview('):
        assert dead not in HUB_HTML, f"the page writes {dead}...)"


def test_the_page_carries_a_content_security_policy():
    """Its own origin is the only place the page loads from, and the only
    place it reaches but the update site and the address reports of an
    issue go to. The script and the styles are inline, so they still need 'unsafe-inline': what
    the policy buys is that a payload which did land cannot carry what it
    found to another origin."""
    m = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">',
                  HUB_HTML)
    assert m, "the page declares no Content-Security-Policy"
    policy = {d.split()[0]: d.split()[1:]
              for d in (x.strip() for x in m.group(1).split(";")) if d}
    assert policy.get("default-src") == ["'self'"]
    assert policy.get("connect-src") == ["'self'", "https://download.intomind.com", "https://feedback.intomind.com"], \
        "the page is allowed to reach an origin other than its own, the update site and the address of reports"
    assert "'unsafe-eval'" not in m.group(1)
    assert "*" not in m.group(1), "a wildcard source is not a policy"
    for named in ("script-src", "style-src", "img-src"):
        assert named in policy, f"{named} is left to fall back to default-src"
    assert HUB_HTML.index("Content-Security-Policy") < HUB_HTML.index("<style>"), \
        "the policy is declared after the first thing it governs"


def test_the_read_path_refuses_a_capture_name_nobody_could_have_written():
    """A capture directory is a directory, and a `.meta.json` in it can be
    written by something other than the recorder. A name the library would
    refuse on the way in is skipped, and the caller told how many were, so
    one unreadable name never costs the caller every other capture in the
    collection."""
    before = prov.CAPTURES
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cc_hostile_"))
    try:
        prov.use_captures_dir(tmp / "captures")
        here = pathlib.Path(A.CAPTURES)
        (here / "good.meta.json").write_text('{"n": 10}')
        (here / '"><img src=x onerror=alert(1)>.meta.json').write_text('{"n": 1}')
        (here / ".hidden.meta.json").write_text('{"n": 1}')
        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("always")
            got = A.list_captures()
        assert [c["label"] for c in got] == ["good"], \
            f"a name the library would refuse on the way in was read back: {got}"
        assert any("skipped" in str(w.message) for w in seen), \
            "files were skipped and the caller was never told"
        assert any("2 file(s)" in str(w.message) for w in seen), \
            "the number of skipped files was not reported"
    finally:
        prov.use_captures_dir(before)
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_analysis_route_applies_the_label_rule_the_others_apply():
    """Delete, export and download all check a label before joining it to a
    path. An analysis joins it to a path too."""
    for bad in ("../../etc/passwd", ".hidden", "a/b"):
        assert refused(hub.api_analyze,
                       Req({"analysis": "summary", "labels": [bad]})) == 400, \
            f"{bad!r} was accepted as a capture to analyze"
    for name in ("api_delete", "api_export", "api_download", "api_analyze"):
        assert "_safe_label" in inspect.getsource(getattr(hub, name)), \
            f"{name} joins a label to a path without the rule"


def test_an_analysis_setting_not_a_number_or_out_of_its_range_is_refused_in_words_before_it_runs():
    """A setting typed as text, or a number outside the range the library's
    registry gives it, is refused before the analysis runs, in a sentence
    naming each setting in words, never in Python's own words or as a
    result computed from nothing. tests/analysis_settings.json holds each
    case and its words, and tests/browser_link.mjs holds the page alone to
    the same file, against the package's registry. The label names no
    recording: a refused setting is refused before any recording is read."""
    cases = json.loads((ROOT / "tests" / "analysis_settings.json").read_text())
    assert len(cases) >= 25
    for c in cases:
        got = run(refusal(hub.api_analyze, Req({"analysis": c["analysis"], "labels": ["t_never_read"],
                                                 "params": c["params"]})))
        assert got == (400, c["words"]), (c, got)


def test_a_persons_own_analysis_is_held_to_the_types_and_ranges_its_entry_gives():
    """A person's own analysis states its settings' types, and their ranges
    where it gives them, as the library's registry does: a setting it types
    as a number is refused as text, one it offers choices for is one of
    them, one with a range is held to it, and any finite number is handed
    on where it gives none."""
    A.ANALYSES["t_own"] = dict(fn=lambda label, hp=1.0, mode=0, depth=1.0: dict(label=label, hp=hp, mode=mode,
                                                                                 depth=depth),
                               needs_events=False, doc="Hands back what it was given.",
                               params=[dict(name="hp", type="number", default=1.0),
                                       dict(name="mode", type="select", default=0, choices=[0, 1]),
                                       dict(name="depth", type="number", default=1.0, min=0, max=10)])
    hub._ANA_CACHE.clear()
    try:
        ask = lambda **p: run(refusal(hub.api_analyze, Req({"analysis": "t_own", "labels": ["t_any"],  # noqa: E731
                                                            "params": p})))
        assert ask(hp="x") == (400, 'the high-pass frequency needs a number, not "x"')
        assert ask(mode=3) == (400, "mode is 0 or 1, not 3")
        assert ask(depth=11) == (400, "depth is from 0 to 10")
        assert ask(hp=-5) is None, "a setting whose entry gives no range was held to one"
        answer = body_of(run(hub.api_analyze(Req({"analysis": "t_own", "labels": ["t_any"], "params": {"hp": -5}}))))
        assert answer["hp"] == -5 and answer["mode"] == 0, answer
    finally:
        del A.ANALYSES["t_own"]
        hub._ANA_CACHE.clear()


def strict_json(text: str):
    """`text` read by the rules of JSON itself, under which NaN and Infinity
    are not JSON."""
    def refuse(constant):
        raise ValueError(f"{constant} is not JSON")
    return json.loads(text, parse_constant=refuse)


def test_a_number_an_analysis_could_not_compute_reaches_the_page_as_null():
    """A result holding a number that is not a number, or is infinite, as a
    person's own analysis loaded with --load may hand back, reaches the page
    as JSON it can read: each such value is null, in the answer the analysis
    route gives and in the one it gives again from what it keeps."""
    import textwrap
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cc_not_a_number_"))
    (tmp / "mine.py").write_text(textwrap.dedent('''\
        import math
        import numpy as np
        from intomind import analysis
        analysis.ANALYSES["t_not_a_number"] = dict(
            fn=lambda label: dict(label=label, nan=math.nan, inf=math.inf, minus_inf=-math.inf,
                                  each=[1.5, math.nan, np.float64("inf")], inside=dict(x=np.float32("nan")),
                                  fine=2.5),
            needs_events=False, doc="Numbers it could not compute.", params=[])
        '''))
    analyses = dict(A.ANALYSES)
    hub._ANA_CACHE.clear()
    try:
        loaded, failed = hub.load_own([str(tmp / "mine.py")])
        assert failed == [] and loaded[0]["analyses"] == ["t_not_a_number"], (loaded, failed)
        ask = Req({"analysis": "t_not_a_number", "labels": ["t_any"]})
        first = strict_json(run(hub.api_analyze(ask)).body.decode())
        again = strict_json(run(hub.api_analyze(ask)).body.decode())
    finally:
        A.ANALYSES.clear()
        A.ANALYSES.update(analyses)
        hub._ANA_CACHE.clear()
        shutil.rmtree(tmp, ignore_errors=True)
    assert first == dict(label="t_any", nan=None, inf=None, minus_inf=None, each=[1.5, None, None],
                         inside=dict(x=None), fine=2.5, _analysis="t_not_a_number", _params={}), first
    assert again == {**first, "_cached": True}, again


def _loaded_own(source: str):
    """A person's own file, `source`, loaded with --load, and what it
    registered put away again after."""
    import contextlib, textwrap

    @contextlib.contextmanager
    def held():
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="cc_own_limits_"))
        (tmp / "mine.py").write_text(textwrap.dedent(source))
        experiments, analyses = dict(X.REGISTRY), dict(A.ANALYSES)
        try:
            loaded, failed = hub.load_own([str(tmp / "mine.py")])
            assert failed == [], failed
            yield loaded[0]
        finally:
            X.REGISTRY.clear()
            X.REGISTRY.update(experiments)
            A.ANALYSES.clear()
            A.ANALYSES.update(analyses)
            shutil.rmtree(tmp, ignore_errors=True)
    return held()


def test_an_infinite_limit_a_persons_own_experiment_declares_reaches_the_page_as_null():
    """A person's own experiment may declare a limit that is infinite, or a
    default that is not a number. The list of experiments still reaches the
    page as JSON it can read, each such value null, so the page, which
    reads that list as it loads, goes on."""
    with _loaded_own('''\
            import math
            from intomind.experiments import experiment
            experiment("t_unbounded", "No upper limit.",
                       [dict(name="seconds", type="number", default=math.nan, min=0, max=math.inf)],
                       prereg=dict(floor=-math.inf))(lambda dev, rec, emit, p, ctx: None)
            ''') as loaded:
        assert loaded["experiments"] == ["t_unbounded"], loaded
        listed = strict_json(run(hub.api_experiments(Req())).body.decode())
    entry = next(e for e in listed if e["name"] == "t_unbounded")
    assert entry["params"] == [dict(name="seconds", type="number", default=None, min=0, max=None)] and \
        entry["prereg"] == dict(floor=None), entry


def test_an_infinite_limit_a_persons_own_analysis_declares_reaches_the_page_as_null():
    """A person's own analysis may declare a setting whose limits are
    infinite. The list of analyses still reaches the page as JSON it can
    read, each such limit null, which the page reads as no limit."""
    with _loaded_own('''\
            import math
            from intomind import analysis
            analysis.ANALYSES["t_unbounded"] = dict(
                fn=lambda label, gain=1.0: dict(label=label), needs_events=False, doc="No limits.",
                params=[dict(name="gain", type="float", default=1.0, min=-math.inf, max=math.inf)])
            ''') as loaded:
        assert loaded["analyses"] == ["t_unbounded"], loaded
        listed = strict_json(run(hub.api_analyses(Req())).body.decode())
    entry = next(a for a in listed if a["name"] == "t_unbounded")
    assert entry["params"] == [dict(name="gain", type="float", default=1.0, min=None, max=None)], entry


def test_a_recording_whose_manifest_holds_a_number_that_is_not_a_number_is_listed_with_null():
    """A recording's manifest is passed on as it is read, and a manifest
    may hold NaN or Infinity, as Python writes them. The list of
    recordings still reaches the page as JSON it can read, each such value
    null."""
    before = A.CAPTURES
    label, tmp = _capture_on_disk("t_nan_manifest", n=500)
    try:
        meta = pathlib.Path(A.CAPTURES) / f"{label}.meta.json"
        meta.write_text(json.dumps({**json.loads(meta.read_text()), "fs_effective": float("nan"),
                                    "drift_ppm": float("inf")}))
        listed = strict_json(run(hub.api_captures(Req())).body.decode())
    finally:
        prov.use_captures_dir(before)
        shutil.rmtree(tmp, ignore_errors=True)
    entry = next(c for c in listed if c["label"] == label)
    assert entry["fs_effective"] is None and entry["drift_ppm"] is None, entry


class _Page:
    """A page listening on the program's WebSocket, keeping each message
    as it was sent."""

    def __init__(self):
        self.sent = []

    async def send_str(self, text):
        self.sent.append(text)


def test_a_persons_own_experiments_message_that_is_not_a_number_reaches_the_page_as_null():
    """A message a person's own experiment sends may hold a number that is
    not a number, or is infinite. It reaches the page over the WebSocket as
    JSON the page can read, each such value null, with the run that said
    it."""
    h = hub.Hub()
    page = _Page()
    h.clients.add(page)
    said = hub.Run(h, "t_mine", {}, [])
    run(said.say({"type": "progress", "value": float("nan"), "each": [1.5, float("inf"), -float("inf")],
                  "inside": {"x": np.float64("nan")}}))
    got = strict_json(page.sent[-1])
    assert got == dict(type="progress", value=None, each=[1.5, None, None], inside=dict(x=None), run=said.id,
                       devices=[]), got


def test_a_devices_prediction_that_is_not_a_number_reaches_the_page_as_null():
    """A device's prediction outputs may hold a value that is not a
    number, or is infinite. They reach the page over the WebSocket as JSON
    the page can read, each such value null: in the message that brings
    the prediction, and in the status the WebSocket opens with, which
    carries the device's last prediction."""
    from aiohttp.test_utils import TestClient, TestServer
    h = hub.Hub()
    dev = FakeDev()
    dev.config = dict(gain=12, rate_sps=500, mode="normal", leadoff=False)
    unit = attach(h, dev)
    page = _Page()
    h.clients.add(page)
    saved = hub.hub, hub.LOCAL

    async def go():
        h._loop = asyncio.get_running_loop()
        unit.on_prediction(dev, fake_prediction(outputs=(float("nan"), float("inf"), 0.5)))
        while not page.sent:
            await asyncio.sleep(0.01)
        hub.hub = h
        async with TestClient(TestServer(hub.make_app())) as client:
            hub.LOCAL = {f"127.0.0.1:{client.server.port}"}
            ws = await client.ws_connect("/ws")
            opened = (await ws.receive()).data
            await ws.close()
        return opened
    try:
        opened = run(go())
    finally:
        hub.hub, hub.LOCAL = saved
    message = strict_json(page.sent[0])
    assert message["type"] == "prediction" and message["outputs"] == [None, None, 0.5], message
    status = strict_json(opened)
    assert status["type"] == "status" and status["prediction"]["outputs"] == [None, None, 0.5] and \
        status["linked"][0]["prediction"]["outputs"] == [None, None, 0.5], status


def test_every_route_that_answers_the_status_holds_a_prediction_that_is_not_a_number_as_null():
    """The program's status carries each device's last prediction, whose
    outputs may hold a value that is not a number, or is infinite. Every
    route that answers that status, /api/status, /api/config, /api/connect
    and /api/disconnect, answers JSON the page can read, each such value
    null."""
    with Bench(2) as b:
        async def go():
            await b.connect(0)
            first = b.unit(0)
            first.on_prediction(first.dev, fake_prediction(outputs=(float("nan"), float("inf"), 0.5)))
            answers = {"/api/status": await hub.api_status(Req())}
            answers["/api/config"] = await hub.api_config(Req({"gain": 6, "device": b.ids[0]}))
            answers["/api/connect"] = await hub.api_connect(Req({"address": b.air[1].address}))
            answers["/api/disconnect"] = await hub.api_disconnect(Req({"device": b.ids[1]}))
            return {route: a.body.decode() for route, a in answers.items()}
        got = run(go())
        shown = b.ids[0]
    unreadable = []
    for route, text in got.items():
        try:
            body = strict_json(text)
        except ValueError as e:
            unreadable.append(f"{route}: {e}")
            continue
        status = body["status"] if route == "/api/config" else body
        held = [x["prediction"]["outputs"] for x in status["linked"] if x["device"] == shown]
        if status["prediction"]["outputs"] != [None, None, 0.5] or held != [[None, None, 0.5]]:
            unreadable.append(f"{route}: {status['prediction']}, {held}")
    assert not unreadable, unreadable


def test_a_persons_own_analysis_takes_a_choice_that_is_text_and_refuses_one_its_entry_does_not_offer():
    """A setting whose entry offers choices is one of them, as the library's
    registry says a select is, whether the choices are numbers, text or
    both: a person's own analysis whose choices are text runs with each,
    and a value that is not one of them is refused before it runs, in a
    sentence that lists the choices, text in double quotes. Text is never a
    number, and true is taken where a choice is 1, as the library takes it:
    its own psd runs with filtered given as true. The page's form sends the
    choice itself, as the entry holds it, so a text choice that reads like
    a number arrives as that text and a number as that number, and what it
    sends runs. tests/analysis_choices.json holds the entry, what runs,
    what is refused and what the form sends for what it shows, and
    tests/browser_link.mjs holds the page alone to the same file, through
    the package's registry."""
    held = json.loads((ROOT / "tests" / "analysis_choices.json").read_text())
    A.ANALYSES["t_sided"] = dict(fn=lambda label, side="left", order=1, depth="1": dict(side=side, order=order,
                                                                                         depth=depth),
                                 needs_events=False, doc="Hands back what it was given.", params=held["params"])
    entry = dict(name="t_sided", doc="d", needs_events=False, several=False, params=held["params"])
    caps = [dict(label="t_any", n=1500, gain=12, fs_effective=500.0, integrity="ok")]
    hub._ANA_CACHE.clear()
    try:
        ask = lambda p: Req({"analysis": "t_sided", "labels": ["t_any"], "params": p})  # noqa: E731
        assert len(held["runs"]) >= 4 and len(held["refused"]) >= 8
        for c in held["runs"]:
            answer = body_of(run(hub.api_analyze(ask(c["params"]))))
            assert {k: answer[k] for k in c["gives"]} == c["gives"] and answer["_params"] == c["params"], (c, answer)
        for c in held["refused"]:
            got = run(refusal(hub.api_analyze, ask(c["params"])))
            assert got == (400, c["words"]), (c, got)
        assert len(held["form"]) >= 3
        for c in held["form"]:
            out = render_page({"scenario": "analysis", "selected": ["t_any"], "analysis": "t_sided", "form": c["shows"],
                               "routes": {**PAGE_ROUTES, "/api/analyses": [entry], "/api/captures": caps},
                               "answers": {"t_sided": dict(_analysis="t_sided", _params={})}})
            sent = [a["params"] for a in out["asked"] if a["analysis"] == "t_sided"]
            assert [json.dumps(s, sort_keys=True) for s in sent] == [json.dumps(c["sends"], sort_keys=True)], (c, sent)
            answer = body_of(run(hub.api_analyze(ask(sent[0]))))
            assert json.dumps({k: answer[k] for k in sent[0]}, sort_keys=True) == json.dumps(sent[0], sort_keys=True), answer
    finally:
        del A.ANALYSES["t_sided"]
        hub._ANA_CACHE.clear()
    before = prov.CAPTURES
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cc_choices_"))
    prov.use_captures_dir(tmp / "captures")
    try:
        _capture_on_disk("t_true", tmp=tmp)
        as_true, as_one = (body_of(run(hub.api_analyze(Req({"analysis": "psd", "labels": ["t_true"],
                                                             "params": {"filtered": v}}))))
                           for v in (True, 1))
        assert as_true["_params"] == {"filtered": True} and as_true["curves"] == as_one["curves"], as_true["_params"]
    finally:
        prov.use_captures_dir(before)
        hub._ANA_CACHE.clear()
        shutil.rmtree(tmp, ignore_errors=True)


def test_every_setting_of_the_librarys_analyses_is_said_in_words_the_same_through_either_link():
    """Each setting of the library's analyses has its words, and the page's
    browser link holds the same words as the program. Neither keeps a range
    of its own: each reads every range its registry gives, and the
    library's registry gives no key either leaves unread."""
    names = {p["name"] for spec in A.ANALYSES.values() for p in spec["params"]}
    assert names <= set(hub.ANALYSIS_WORDS), sorted(names - set(hub.ANALYSIS_WORDS))
    read = {"name", "type", "default", "choices", "min", "above", "max", "below", "off", "rate", "samples"}
    keys = {k for spec in A.ANALYSES.values() for p in spec["params"] for k in p}
    assert keys <= read, sorted(keys - read)
    link = HUB_HTML[HUB_HTML.index("/* ==== the browser link:"):HUB_HTML.index("/* ==== the browser link ends here")]
    for k, v in hub.ANALYSIS_WORDS.items():
        assert f"{k}:{chr(39)}{v}{chr(39)}" in link or f'{k}:"{v}"' in link, (k, v)
    for gone in ("ANALYSIS_RANGES", "ANALYSIS_BANDS"):
        assert gone not in HUB_PY and gone not in HUB_HTML, gone


def test_the_contact_panel_shows_each_channels_contact_as_the_device_judged_it():
    """The contact panel shows each channel's contact, the device's own
    judgment as the library reads it, beside its DC and AC figures, and
    never the library's own DC and AC verdict. Where no sample's contact
    was checked, every channel reads "not checked" and the panel says the
    device did not check electrode contact. The page offers no settings for
    the contact analysis, since its two settings set only that verdict."""
    caps = [dict(label=l, n=1500, gain=12, fs_effective=500.0, integrity="ok") for l in ("t_unchecked",)]
    before = prov.CAPTURES
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cc_contact_"))
    prov.use_captures_dir(tmp / "captures")
    hub._ANA_CACHE.clear()
    try:
        _capture_on_disk("t_unchecked", tmp=tmp)
        unchecked = body_of(run(hub.api_analyze(Req({"analysis": "contact", "labels": ["t_unchecked"]}))))
    finally:
        prov.use_captures_dir(before)
        shutil.rmtree(tmp, ignore_errors=True)
        hub._ANA_CACHE.clear()
    assert [c["contact"] for c in unchecked["channels"]] == ["not checked", "not checked"], unchecked
    assert unchecked["leadoff_nonzero_frac"] is None, unchecked
    checked = dict(unchecked, channels=[dict(unchecked["channels"][0], contact="contact"),
                                        dict(unchecked["channels"][1], contact="no contact")])
    anas = [dict(name="contact", doc="d", needs_events=False, several=False,
                 params=[dict(name="dc_min_uv", type="number", default=1000.0),
                         dict(name="ac_min_uv", type="number", default=2.0)])]
    shown = {}
    for name, answer in (("unchecked", unchecked), ("checked", checked)):
        out = render_page({"scenario": "analysis", "selected": ["t_unchecked"], "analysis": "contact",
                           "routes": {**PAGE_ROUTES, "/api/analyses": anas, "/api/captures": caps},
                           "answers": {"contact": answer}})
        shown[name] = out["result"]["html"]
    assert "The device did not check electrode contact during this recording." in shown["unchecked"], shown
    assert shown["unchecked"].count("not checked") == 2, shown["unchecked"]
    assert "contact</td>" in shown["checked"] and "no contact</td>" in shown["checked"], shown["checked"]
    assert "own judgment" in shown["checked"], shown["checked"]
    for html in shown.values():
        assert "NO CONTACT" not in html and "suspect" not in html and "Thresholds" not in html, html
        assert "half-cell" not in html, html
    form = render_page({"scenario": "analysis", "selected": ["t_unchecked"], "analysis": "contact", "form": {},
                        "routes": {**PAGE_ROUTES, "/api/analyses": anas, "/api/captures": caps},
                        "answers": {"contact": unchecked}})["form"]
    assert form == [], form


def test_the_spectrum_table_says_its_band_and_whether_its_spectrum_is_filtered():
    """The table psd and compare answer holds each channel's median power
    spectral density from 5 to 45 Hz of the same spectrum as the curves,
    so the page says so under the table, with what the spectrum is of: the
    signal through each filter that is on, the settings not given taken
    from the analysis's own defaults, or the unfiltered signal. A channel
    with no number reads as a dash, not as 0. The spectrum drawn beside
    another analysis, asked for with no settings, is said to be of the
    unfiltered signal."""
    psd = dict(name="psd", doc="d", needs_events=False, several=False, params=[
        dict(name="filtered", type="select", default=0, choices=[0, 1]), dict(name="fmax", type="number", default=100.0),
        dict(name="nperseg", type="number", default=2048), dict(name="hp", type="number", default=1.0),
        dict(name="lp", type="number", default=45.0), dict(name="notch", type="number", default=60.0),
        dict(name="notch_q", type="number", default=30.0)])
    contact = dict(name="contact", doc="d", needs_events=False, several=False, params=[])
    caps = [dict(label="t_psd", n=1500, gain=12, fs_effective=500.0, integrity="ok")]
    curve = dict(f=[1.0, 10.0, 40.0], p=[3.0, 2.0, 1.0])

    def shown(params, table, analysis="psd", answers=None):
        answer = dict(label="t_psd", fs=500.0, curves=[curve, curve], table=table, _analysis="psd", _params=params)
        out = render_page({"scenario": "analysis", "selected": ["t_psd"], "analysis": analysis,
                           "routes": {**PAGE_ROUTES, "/api/analyses": [psd, contact], "/api/captures": caps},
                           "answers": answers or {"psd": answer}})
        return out["result"]["html"]
    row = dict(label="t_psd", ch1_psd_5_45=2.5, ch2_psd_5_45=None)
    filtered = shown(dict(filtered=1, notch=0), [row])
    plain = shown(dict(filtered=0), [row])
    defaults = shown(dict(filtered=1), [row])
    head = "Each channel's median power spectral density from 5 to 45 Hz, in µV²/Hz, of the same spectrum as the curves above: "
    assert head + "the signal through a 1 Hz high-pass and a 45 Hz low-pass." in filtered, filtered
    assert head + "the unfiltered signal." in plain, plain
    assert head + "the signal through a 1 Hz high-pass, a 60 Hz notch of sharpness 30 and a 45 Hz low-pass." in defaults
    assert "<th>ch1, 5–45 Hz</th><th>ch2, 5–45 Hz</th>" in filtered and "mean" not in filtered, filtered
    assert "<td>2.500</td>" in filtered and "<td>—</td>" in filtered.replace("\n", "").replace(" ", ""), filtered
    beside = shown({}, [row], analysis="contact", answers={
        "contact": dict(label="t_psd", channels=[dict(dc_uv=1500.0, ac_rms_uv=8.0, verdict="contact")],
                        leadoff_nonzero_frac=None, dc_min_uv=1000.0, ac_min_uv=2.0, _analysis="contact", _params={}),
        "psd": dict(label="t_psd", fs=500.0, curves=[curve], table=[row], _analysis="psd", _params={})})
    assert "spectrum above, of the unfiltered signal, in µV²/Hz" in beside, beside


def test_a_number_an_analysis_could_not_compute_reads_as_a_dash_or_in_words():
    """Where an analysis gives None for a number it could not compute, JSON
    carries null, and the page shows a dash in its place, or says in a
    sentence that it could not be computed, rather than failing, showing 0
    or NaN, or reading a missing p-value as significant or a missing slope
    as near 0: the median spectral densities and slope of summary,
    saccade's correlation, jaw's ratio and p, and berger's p-values,
    effect size and slope."""
    caps = [dict(label="t_none", n=1500, gain=12, fs_effective=500.0, integrity="ok")]
    channel = dict(dc_uv=1.0, ac_rms_uv=2.0, pp_over_rms=3.0, rms_1_45_uv=4.0, psd_5_45=None, psd_60_90=None,
                   psd_100_200=None, slope_2_40=None, peak_hz=10.0, psd_60=None, line_hz=60.0, saturation_pct=None,
                   bands={"alpha": 10.0})
    summary = dict(label="t_none", fs=500.0, n=1500, kept_frac=1.0, channels=[channel, channel],
                   _analysis="summary", _params={})
    psd = dict(label="t_none", fs=500.0, curves=[dict(f=[1.0, 10.0], p=[2.0, 1.0])],
               table=[dict(label="t_none", ch1_psd_5_45=None, ch2_psd_5_45=None)], _analysis="psd", _params={})
    saccade = dict(label="t_none", verdict="FAIL", criteria=dict(polarity_inverted_left=False),
                   conditions=dict(left=dict(n_trials=4, ch1_ch2_corr=None,
                                             channels=[dict(deflection_uv=60.0), dict(deflection_uv=-60.0)])),
                   _analysis="saccade", _params={})
    jaw = dict(label="t_none", verdict="FAIL", criteria=dict(power_ratio=False, significant=False),
               params=dict(band=[20.0, 200.0]),
               channels=[dict(n_trials=5, rest=0.0, clench=0.0, ratio=None, wins=0, p=None, p_floor=0.03)],
               _analysis="jaw", _params={})
    block = dict(rep=1, cond="closed", alpha_abs=1.0, alpha_rel=10.0, clean=3, total=3)
    tested = dict(n_blocks=2, closed=1.2, open=1.0, ratio=1.2, wins=2, p=None, p_paired_t=None, cohens_dz=None)
    berger = dict(label="t_none", analysis_version=5, n_reps=2, pseudoreplicated=False,
                  multiple_comparisons=dict(n_tests=2, bonferroni_alpha=0.025),
                  channels=[dict(absolute=tested, relative=dict(tested, ratio=1.1), slope_2_40=None,
                                 alpha_peak_ratio=None, reference_band_ratio=None, denominator_artifact=False,
                                 blocks=[block])],
                  _analysis="berger", _params={})
    answers = dict(summary=summary, psd=psd, saccade=saccade, jaw=jaw, berger=berger)
    anas = [dict(name=k, doc="d", needs_events=False, params=[], several=False) for k in answers]
    shown = {}
    for which in ("summary", "saccade", "jaw", "berger"):
        out = render_page({"scenario": "analysis", "selected": ["t_none"], "analysis": which,
                           "routes": {**PAGE_ROUTES, "/api/analyses": anas, "/api/captures": caps},
                           "answers": answers})
        assert out["error"] == "", (which, out["error"])
        html = out["result"]["html"]
        assert "—" in html and not re.search(r"\b(?:NaN|null|undefined|None)\b", html), (which, html)
        assert "near 0" not in html, (which, html)
        shown[which] = re.sub(r"\s+", "", html)
    assert "<td>PSD5-45</td><td>—</td><td>—</td>" in shown["summary"], shown["summary"]
    assert "<td>sat%</td><td>—</td><td>—</td>" in shown["summary"], shown["summary"]
    assert "<td>60.0</td><td>-60.0</td><td>—</td>" in shown["saccade"], shown["saccade"]
    assert "<td><b>—</b></td><td>0/5</td><td>—</td>" in shown["jaw"], shown["jaw"]
    assert "Noreliableeyes-closedalphachange</b>(ratio1.200,pcouldnotbecomputed)." in shown["berger"], shown["berger"]
    assert "p=—·dz=—" in shown["berger"] and "1/fslope—" in shown["berger"], shown["berger"]


def test_a_number_an_analysis_could_not_compute_reads_as_a_dash_once_the_program_sends_it_as_null():
    """The numbers of a contact, a blink or a summary result that are not
    numbers, or are infinite, reach the page as the program sends them, as
    null, and the page shows a dash in each one's place, as the tools print
    one, rather than failing or showing NaN, null or Infinity. A fraction
    shown as a percent shows the dash alone, as the other cells do: blink's
    detected cell, and the summary's share of the samples that are
    contiguous."""
    nan, inf = float("nan"), float("inf")
    caps = [dict(label="t_nan", n=1500, gain=12, fs_effective=500.0, integrity="ok")]
    contact = dict(label="t_nan", channels=[dict(dc_uv=nan, ac_rms_uv=inf, contact="contact")],
                   _analysis="contact", _params={})
    blink = dict(label="t_nan", verdict="FAIL", criteria=dict(detected=False),
                 conditions=dict(blink=dict(n_trials=3, channels=[dict(mean_pp_uv=nan, pp_ratio=inf,
                                                                        detected_frac=nan, latency_s=-inf)])),
                 _analysis="blink", _params={})
    channel = dict(dc_uv=1.0, ac_rms_uv=2.0, pp_over_rms=3.0, rms_1_45_uv=4.0, psd_5_45=1.0, psd_60_90=1.0,
                   psd_100_200=1.0, slope_2_40=-1.0, peak_hz=10.0, psd_60=1.0, line_hz=60.0, saturation_pct=0.0,
                   bands={"alpha": 10.0})
    summary = dict(label="t_nan", fs=500.0, n=1500, kept_frac=nan, channels=[channel, channel],
                   _analysis="summary", _params={})
    answers = {k: hub.page_json(v) for k, v in dict(contact=contact, blink=blink, summary=summary).items()}
    anas = [dict(name=k, doc="d", needs_events=False, params=[], several=False) for k in answers]
    shown = {}
    for which in answers:
        out = render_page({"scenario": "analysis", "selected": ["t_nan"], "analysis": which,
                           "routes": {**PAGE_ROUTES, "/api/analyses": anas, "/api/captures": caps},
                           "answers": answers})
        assert out["error"] == "", (which, out["error"])
        html = out["result"]["html"]
        assert not re.search(r"\b(?:NaN|null|undefined|None|Infinity)\b", html), (which, html)
        shown[which] = re.sub(r"\s+", "", html)
    assert '<td>ch1</td><tdclass="ok">contact</td><td>—</td><td>—</td>' in shown["contact"], shown["contact"]
    assert "<td>blink</td><td>ch1</td><td>3</td><td>—</td><td>—</td><td>—</td><td>—</td>" in shown["blink"], \
        shown["blink"]
    assert "·1500samples·—contiguous</small>" in shown["summary"] and "—%" not in shown["summary"], \
        shown["summary"]


def _cued(analysis: str, result: dict) -> str:
    """What the page shows of a result of saccade, blink or jaw, sent as
    the program sends it, with no space between one tag and the next."""
    caps = [dict(label="t_cued", n=1500, gain=12, fs_effective=500.0, integrity="ok")]
    answer = dict(label="t_cued", verdict="PASS", criteria=dict(ok=True), _analysis=analysis, _params={}, **result)
    out = render_page({"scenario": "analysis", "selected": ["t_cued"], "analysis": analysis,
                       "routes": {**PAGE_ROUTES, "/api/captures": caps, "/api/analyses": [
                           dict(name=analysis, doc="d", needs_events=False, params=[], several=False)]},
                       "answers": {analysis: hub.page_json(answer)}})
    assert out["error"] == "", out["error"]
    return re.sub(r">\s+<", "><", out["result"]["html"])


#: A blink result's channel, and a saccade result's.
BLINK_CH = dict(mean_pp_uv=150.0, pp_ratio=3.0, detected_frac=1.0, latency_s=0.3)
SACCADE_CH = dict(deflection_uv=60.0, snr=5.0)


def test_a_blink_result_s_count_says_how_many_cues_were_left_out_and_why():
    """A condition's count of trials reads, where any of its cues were left
    out, how many and why, in the result's own `left_out`: near a gap,
    with a gap inside, then outside the recording, each only where it
    holds any. A condition none of whose cues was left out reads its count
    alone."""
    html = _cued("blink", dict(
        conditions=dict(blink=dict(n_trials=2, channels=[BLINK_CH, BLINK_CH]),
                        sham=dict(n_trials=3, channels=[BLINK_CH, BLINK_CH])),
        left_out=dict(blink=dict(gap_inside=1, gap_nearby=4, outside_recording=0),
                      sham=dict(gap_inside=0, gap_nearby=0, outside_recording=0))))
    assert "<tr><td>blink</td><td>ch1</td><td>2 (5 left out: 4 near a gap, 1 with a gap inside)</td>" in html, html
    assert "<tr><td></td><td>ch2</td><td></td>" in html, html
    assert "<tr><td>sham</td><td>ch1</td><td>3</td>" in html and html.count("left out") == 1, html


def test_a_saccade_condition_whose_every_cue_was_left_out_has_a_row_of_its_own():
    """A condition in `left_out` none of whose trials was kept, so not
    among the `conditions`, has a row after the others: its name, a count
    of 0 with how many were left out and why, and a dash in every other
    cell. One with none left out has no row. Every word passes through the
    page's escaping."""
    html = _cued("saccade", dict(
        conditions=dict(left=dict(n_trials=4, ch1_ch2_corr=-0.9, channels=[SACCADE_CH, SACCADE_CH]),
                        right=dict(n_trials=5, ch1_ch2_corr=-0.8, channels=[SACCADE_CH, SACCADE_CH])),
        left_out={"left": dict(gap_inside=0, gap_nearby=0, outside_recording=1),
                  "right": dict(gap_inside=0, gap_nearby=0, outside_recording=0),
                  "sham": dict(gap_inside=0, gap_nearby=2, outside_recording=1),
                  "<i>odd</i>": dict(gap_inside=1, gap_nearby=0, outside_recording=0),
                  "none": dict(gap_inside=0, gap_nearby=0, outside_recording=0)}))
    rows = re.findall(r"<tr>.*?</tr>", html, re.S)
    assert rows[1].startswith("<tr><td>left</td><td>4 (1 left out: 1 outside the recording)</td>"), rows
    assert rows[2].startswith("<tr><td>right</td><td>5</td>"), rows
    assert rows[3] == "<tr><td>sham</td><td>0 (3 left out: 2 near a gap, 1 outside the recording)</td>" \
                      "<td>—</td><td>—</td><td>—</td></tr>", rows
    assert rows[4] == "<tr><td>&lt;i&gt;odd&lt;/i&gt;</td><td>0 (1 left out: 1 with a gap inside)</td>" \
                      "<td>—</td><td>—</td><td>—</td></tr>", rows
    assert "<td>none</td>" not in html and "<i>" not in html, html


def test_a_jaw_result_says_under_its_table_how_many_clench_cues_were_left_out_and_why():
    """Under jaw's table, in small muted text, one line says how many
    clench cues were left out and why, where any were, and nothing where
    none were."""
    channel = dict(n_trials=6, rest=1.0, clench=4.0, ratio=4.0, wins=6, p=0.03)
    shown = {}
    for name, left in (("three", dict(gap_inside=2, gap_nearby=0, outside_recording=1)),
                       ("one", dict(gap_inside=0, gap_nearby=0, outside_recording=1)),
                       ("none", dict(gap_inside=0, gap_nearby=0, outside_recording=0))):
        shown[name] = _cued("jaw", dict(params=dict(band=[20.0, 200.0], test="wilcoxon_paired_trials"),
                                        channels=[channel, channel], left_out=dict(clench=left)))
    line = '</table><small style="color:var(--mut)">{}</small><table><tr><th>criterion</th>'
    assert line.format("3 clench cues left out: 2 with a gap inside, 1 outside the recording") in shown["three"], \
        shown["three"]
    assert line.format("1 clench cue left out: 1 outside the recording") in shown["one"], shown["one"]
    assert "left out" not in shown["none"], shown["none"]


def test_a_result_with_no_left_out_shows_its_counts_as_before():
    """A result of an older library or package, with no `left_out`, shows
    each condition's count alone, no row for a condition it does not hold
    and no line under jaw's table."""
    blink = _cued("blink", dict(conditions=dict(blink=dict(n_trials=3, channels=[BLINK_CH]))))
    saccade = _cued("saccade", dict(conditions=dict(left=dict(n_trials=4, ch1_ch2_corr=-0.9,
                                                              channels=[SACCADE_CH, SACCADE_CH]))))
    jaw = _cued("jaw", dict(params=dict(band=[20.0, 200.0]),
                            channels=[dict(n_trials=6, rest=1.0, clench=4.0, ratio=4.0, wins=6, p=0.03)]))
    assert "<tr><td>blink</td><td>ch1</td><td>3</td><td>150.0</td><td>3.00×</td><td>100%</td><td>0.300</td></tr>" \
        "</table>" in blink, blink
    assert "<tr><td>left</td><td>4</td><td>60.0</td><td>60.0</td><td>-0.900</td></tr></table>" in saccade, saccade
    assert "<td>6/6</td><td>0.03000</td></tr></table><table><tr><th>criterion</th>" in jaw, jaw
    assert not any("left out" in h for h in (blink, saccade, jaw))


#: What the guides say of a number an analysis could not compute, each with
#: its words joined by single spaces.
NOT_COMPUTED = {
    "user.html": ("A number one of the analyses that come with the Command Center could not compute shows as a "
                  "dash, and a sentence that gives it says it could not be computed. A p-value is one where the "
                  "test gives none, as it can where every paired difference is 0. The result of an analysis of "
                  "your own shows as it came, so a number it could not compute reads null."),
    "dev.html": ("A number an analysis could not compute is <code>null</code> in the answer. The page shows a dash "
                 "in its place in a result it has a renderer for, as it has for each of the library's analyses, "
                 "and <code>null</code> in a result it shows as its JSON, as it shows one of an analysis of your "
                 "own."),
}


def test_a_number_a_persons_own_analysis_could_not_compute_reads_null_as_the_guides_say():
    """The page shows the result of a person's own analysis, which it has no
    renderer for, as it came, as JSON, so a number that analysis could not
    compute, which reaches the page as null, reads null, and the guides say
    so. They say the page's own renderers show a dash in its place, as the
    tests above show they do."""
    caps = [dict(label="t_own", n=1500, gain=12, fs_effective=500.0, integrity="ok")]
    answer = dict(label="t_own", ratio=None, fine=2.5, _analysis="t_mine", _params={})
    out = render_page({"scenario": "analysis", "selected": ["t_own"], "analysis": "t_mine",
                       "routes": {**PAGE_ROUTES, "/api/captures": caps, "/api/analyses": [
                           dict(name="t_mine", doc="d", needs_events=False, params=[], several=False)]},
                       "answers": {"t_mine": answer}})
    assert out["error"] == "", out["error"]
    html = out["result"]["html"]
    assert "&quot;ratio&quot;: null," in html and "—" not in html, html
    for page, said in NOT_COMPUTED.items():
        text = " ".join((DOCS / page).read_text().split())
        assert said in text, page
        assert "shows as a dash, and" not in text.replace(said, ""), page


def test_a_cue_cannot_be_read_as_an_option():
    """The cue text goes to the player as one argv element, so nothing parses
    it as a command. What does read it is an option reader, and a value
    starting with a hyphen is taken for a flag rather than words to say."""
    assert refused(hub.api_tone,
                   Req({"tone": "speech", "text": "-x --and-then-some"})) == 400
    assert refused(hub.api_tone, Req({"tone": "none", "text": "ready"})) is None


def test_a_stream_refused_on_usb_power_says_to_unplug():
    """1.4: the device does not stream from the electrodes while plugged in.
    The page says so in words, not as a status number, and does not go live."""
    from intomind.client import Refused
    h = make_hub()

    async def refuse(samples_per_packet=25):
        raise Refused(0x01, 7)
    h.dev.start = refuse
    try:
        run(h.set_live(True))
    except RuntimeError as e:
        assert str(e) == hub.UNPLUG_TO_RECORD, str(e)
    else:
        raise AssertionError("a start refused on USB power went live")
    assert not h.live


def test_the_device_ending_its_stream_on_usb_power_stops_the_view_and_the_run():
    """1.4: plugged in, the device ends its stream. The live view stops, a
    run it is alone in ends where a person's stop would end it, keeping
    what it recorded, and the page says why, naming the device. A run whose
    other devices still send carries on."""
    h = make_hub()
    h.live = True
    other = attach(h.hub, FakeDev(info=device_info(device_id="0011223344556677")))
    alone = hub.Run(h.hub, "record", {}, [h])
    together = hub.Run(h.hub, "baseline", {}, [h, other])
    h.hub.runs.update({alone.id: alone, together.id: together})
    h.dev.ended_by_usb = True
    run(h._usb_stopped())
    assert not h.live
    assert alone.ctx.stop.is_set(), "the run it is alone in ends"
    assert not together.ctx.stop.is_set(), "the run whose other device still sends carries on"
    assert {"type": "error", "text": hub.USB_STOPPED, "device": h.id} in h.emitted
    assert h.emitted[-1]["type"] == "status"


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
    if failed:
        print("failed:", ", ".join(failed))
    return 1 if failed else 0



def _hub_1_3():
    """A device that claims everything 1.3 adds."""
    from tests_support import caps, FULL
    info = device_info(capabilities=list(FULL) + ["model_cadence"],
                       capabilities_high=sum(P.CAPABILITIES_HIGH.values()))
    return make_hub(info=info)


def test_the_name_is_set_as_two_parts_composed_within_the_air_and_read_back():
    h = _hub_1_3()
    applied = run(h.configure(dict(name="Ada", adjective="Blue")))
    assert applied == dict(name="Ada", adjective="Blue")
    st = h.actual_state()
    assert (st["name"], st["adjective"], st["composed_name"]) == ("Ada", "Blue", "Ada's Blue IntoMind One")
    # Too long for the air is refused here, with the composition named.
    try:
        run(h.configure(dict(name="Beatrice", adjective="Purple")))
    except RuntimeError as e:
        assert "29" in str(e) and "Beatrice's Purple IntoMind One" in str(e)
    else:
        raise AssertionError("a name the air cannot carry was sent")
    # One part alone changes one part.
    run(h.configure(dict(adjective="")))
    assert h.actual_state()["composed_name"] == "Ada's IntoMind One"
    # The controls the page renders come from the device's profile.
    ctl = h.dev.profile()["controls"]
    assert ctl["name"]["max_bytes"] == 29 and ctl["name"]["product"] == "IntoMind One"
    assert "synthetic" in ctl["signal_source"]["options"]


def test_the_models_cadence_is_set_and_bounded_by_the_devices_minimum():
    h = _hub_1_3()
    # The control the device declares is the setting's name, so the page
    # renders it as one this application can apply.
    ctl = h.capabilities()["controls"]
    assert ctl["model_cadence"]["settable"] and ctl["name"]["settable"]
    assert run(h.configure(dict(model_cadence=30))) == dict(model_cadence=30)
    assert h.actual_state()["model_interval"] == 30 and h.actual_state()["model_interval_min"] == 4
    try:
        run(h.configure(dict(model_cadence=2)))
    except RuntimeError as e:
        assert "at least 4" in str(e)
    else:
        raise AssertionError("an interval below the device's minimum was sent")
    assert run(h.configure(dict(model_cadence=0))) == dict(model_cadence=0)
    m = run(h.model())
    assert m["pass_ms"] == 3150 and m["interval_s"] == 0 and m["generator"] and m["synthetic"]


def test_the_two_models_are_never_asked_for_together():
    """The generator or the foundation model, never both.
    The device refuses; the hub says why, in words."""
    h = _hub_1_3()
    h.dev.active_head = 1
    run(h.set_predictions(True))
    try:
        run(h.configure(dict(signal_source="synthetic")))
    except RuntimeError as e:
        assert "one AI model at a time" in str(e) and "predictions off" in str(e)
    else:
        raise AssertionError("the generator was started beside the foundation model")
    run(h.set_predictions(False))
    assert run(h.configure(dict(signal_source="synthetic"))) == dict(signal_source="synthetic")
    for ask in (lambda: h.set_predictions(True), lambda: h.collect_embeddings(1, "window")):
        try:
            run(ask())
        except RuntimeError as e:
            assert "one AI model at a time" in str(e)
        else:
            raise AssertionError("the foundation model was asked for while the generator ran")


def _hub_1_4_7(firmware=(1, 4, 7)):
    """A device that claims everything 1.3 adds, on firmware 1.4.7 unless a
    test names another."""
    info = device_info(capabilities=list(FULL) + ["model_cadence"],
                       capabilities_high=sum(P.CAPABILITIES_HIGH.values()), firmware=firmware)
    return make_hub(info=info)


def test_the_synthetic_signal_and_contact_detection_refused_for_each_other_are_said_in_words():
    """From firmware 1.4.7 the device generates no synthetic signal while
    contact detection is on, and checks no contact while the synthetic
    signal is the source (protocol 1.4, section 32.2). The synthetic signal
    asked for while detection is on is said in words of its own, and so are
    detection turned on and a contact check while the signal is the source.
    One apply that turns detection off and chooses the signal sends
    detection off first, and one that chooses the electrodes and turns
    detection on sends detection after the source, so each is applied whole.
    On firmware 1.4.6 the device refuses neither, as before."""
    h = _hub_1_4_7()
    run(h.configure(dict(leadoff=True)))
    try:
        run(h.configure(dict(signal_source="synthetic")))
    except RuntimeError as e:
        assert str(e) == hub.NO_SYNTHETIC_WITH_CONTACT, e
    else:
        raise AssertionError("the synthetic signal was set with contact detection on")
    assert h.dev.config["mode"] == "normal"
    assert run(h.configure(dict(leadoff=False, signal_source="synthetic"))) == \
        dict(leadoff=False, signal_source="synthetic")
    for ask in (lambda: h.configure(dict(leadoff=True)), lambda: h.check_contact(0.05)):
        try:
            run(ask())
        except RuntimeError as e:
            assert str(e) == hub.NO_CONTACT_WITH_SYNTHETIC, e
        else:
            raise AssertionError("contact detection was turned on with the synthetic signal the source")
        assert h.dev.config["mode"] == "synthetic" and h.dev.config["leadoff"] is False and not h.contact_enabled
    assert run(h.configure(dict(signal_source="normal", leadoff=True))) == dict(signal_source="normal", leadoff=True)
    assert h.dev.config["mode"] == "normal" and h.dev.config["leadoff"] is True and h.contact_enabled
    old = _hub_1_4_7(firmware=(1, 4, 6))
    assert run(old.configure(dict(leadoff=True))) == dict(leadoff=True)
    assert run(old.configure(dict(signal_source="synthetic"))) == dict(signal_source="synthetic")
    assert run(old.configure(dict(leadoff=True))) == dict(leadoff=True)
    assert old.dev.config["mode"] == "synthetic" and old.dev.config["leadoff"] is True


def test_a_prediction_after_outputs_the_device_left_out_says_so():
    """A prediction whose data flag bit 1 is set, which from firmware 1.4.7
    also follows an output the device made and the host never got
    (protocol 1.4, section 31.4), says beside it that windows before it are
    missing."""
    h = _hub_1_4_7()
    h.on_prediction(h.dev, fake_prediction(slot=0, duty=True))
    out = render_page({"scenario": "device_status", "status": _program_status(h),
                       "routes": {**PAGE_ROUTES, "/api/model": run(h.model()), "/api/config": {"applied": {}}}})
    said = out["predict"]["html"]
    assert "windows before this one are missing" in said and "skipped" not in said, said


def test_a_device_without_the_claims_gets_no_name_or_cadence_panel_and_no_such_request():
    h = make_hub()
    ctl = h.dev.profile()["controls"]
    assert "name" not in ctl and "model_cadence" not in ctl
    assert "synthetic" not in ctl["signal_source"]["options"]
    for ask in (dict(name="Ada"), dict(model_cadence=30)):
        try:
            run(h.configure(ask))
        except RuntimeError:
            pass
        else:
            raise AssertionError(f"{ask} went to a device that never claimed it")
    assert not any(op in (P.OPCODES["set_name"], P.OPCODES["set_model_interval"]) for op, _ in h.dev.commands)
    # Nor does its model report carry fields its model info never sent.
    m = run(h.model())
    assert m["supported"] and not {"pass_ms", "interval_s", "generator"} & set(m)


def _status_1_3(**actual):
    controls = dict(
        name=dict(supported=True, parts=["name", "adjective"], product="IntoMind One",
                  max_bytes=29, settable=True),
        model_cadence=dict(supported=True, unit="seconds", settable=True),
        predictions=dict(supported=True, ready=True, head_slots=4, embedding=76, settable=False))
    return dict(connected=True, device="IntoMind One",
                caps=dict(device="IntoMind One", channels=4, fw="1.3.1", controls=controls),
                actual=actual)


MODEL_1_3 = dict(supported=True, state="ready", embedding=76, encoder_id="e2f9b60f411f0e73",
                 active_head=None, ready=True, predictions_on=False,
                 pass_ms=3150, interval_s=0, generator=True,
                 heads=[dict(slot=0, state="ready", name="sex", outputs=1, head_id="aa",
                             usable=True, encoder_id="e2f9b60f411f0e73",
                             trained_beside_this_encoder=True),
                        dict(slot=1, state="ready", name="age<b>", outputs=1, head_id="bb",
                             usable=True, encoder_id="1111111111111111",
                             trained_beside_this_encoder=False)])


def _empty_slot(slot):
    return dict(slot=slot, state="empty", name="", outputs=0, head_id="0000000000000000",
                usable=False, encoder_id="0000000000000000", trained_beside_this_encoder=None)


def _model_panel(heads, active_head):
    status = _status_1_3(name="Ada", adjective="Blue", composed_name="Ada's Blue IntoMind One",
                         signal_source="electrodes", model_interval=0, model_interval_min=4)
    model = {**MODEL_1_3, "heads": heads, "active_head": active_head}
    out = render_page({"scenario": "device_status", "status": served(status),
                       "routes": {**PAGE_ROUTES, "/api/model": model, "/api/config": {"applied": {}}}})
    return out["model"]["html"]


def test_the_model_panel_lists_the_heads_on_the_device_and_never_an_empty_slot():
    """The device lists every slot it has, five on the IntoMind One, and an
    empty slot is not a head. With none selected the list says so, rather
    than showing a head as if it were running, which also could not then be
    chosen, because choosing what is shown changes nothing."""
    age = dict(slot=2, state="valid", name="age", outputs=1, head_id="cc", usable=True,
               encoder_id="e2f9b60f411f0e73", trained_beside_this_encoder=True)
    slots = [_empty_slot(0), _empty_slot(1), age, _empty_slot(3), _empty_slot(4)]
    m = _model_panel(slots, None)
    assert "slot 2: age" in m and "1 outputs" in m
    assert not any(f"slot {s}:" in m for s in (0, 1, 3, 4)), m
    assert "empty" not in m and "unnamed" not in m
    assert ">none selected</option>" in m and "No heads on the device" not in m
    # Once a head runs, the list shows it and offers no placeholder.
    m = _model_panel(slots, 2)
    assert "none selected" not in m and "selected" in m.split("slot 2: age")[0].rsplit("<option", 1)[1]
    # A device whose every slot is empty has no heads, and says how to add one.
    m = _model_panel([_empty_slot(s) for s in range(5)], None)
    assert "No heads on the device" in m and "id=headSel" not in m


def test_the_page_names_the_device_within_the_air_and_says_when_its_signal_is_synthetic():
    status = _status_1_3(name="Ada", adjective="Blue", composed_name="Ada's Blue IntoMind One",
                         signal_source="synthetic", model_interval=0, model_interval_min=4)
    status["prediction"] = dict(head_slot=0, head_id="aa", index=0, outputs=[0.5], window_samples=2000,
                                gap_in_window=False, leadoff_in_window=False, duty_reduced=False,
                                input_source="synthetic")
    out = render_page({"scenario": "device_status", "tier": "advanced", "status": served(status),
                       "routes": {**PAGE_ROUTES, "/api/model": MODEL_1_3,
                                  "/api/config": {"applied": {}}},
                       "typed": [["Beatrice", "Purple"], [" Cy ", ""], ["José", "Green"]]})
    assert out["name_col_hidden"] is False
    assert (out["name_in"], out["adj_in"]) == ("Ada", "Blue")
    assert out["preview"]["text"] == "Ada's Blue IntoMind One · 23 of 29 bytes"
    # The device's own current name heads the device column, escaped.
    assert "Ada&#39;s Blue IntoMind One" in out["devinfo"]["html"]
    # Said above the trace, in words.
    assert out["source"]["text"].startswith("Synthetic signal: generated on the device by its signal generator")
    assert "hidden" not in out["source"]["className"]
    too_long, trimmed, accented = out["typed"]
    # Too long for the air: counted, said, and never sent.
    assert too_long["preview"]["text"].startswith("Beatrice's Purple IntoMind One · 30 of 29 bytes")
    assert too_long["disabled"] and too_long["fetches"] == []
    assert "warn" in too_long["preview"]["className"]
    # Spaces at the ends are not part of a name, and the setting names the device shown.
    assert json.loads(trimmed["fetches"][0]["body"]) == {"device": "d1", "name": "Cy", "adjective": ""}
    # Bytes, not letters: é is two, so 25 letters are 26 bytes.
    assert accented["preview"]["text"] == "José's Green IntoMind One · 26 of 29 bytes"
    assert not accented["disabled"]
    # The model panel: what the device measured, its cadence, its generator,
    # and a head trained on another encoder's output, offered and marked.
    m = out["model"]["html"]
    assert "3.15 s" in m and "every window it can" in m and "on the device" in m
    assert "id=cadIn" in m and "at least 4 s between windows" in m
    assert "Trained on the output of another encoder" in m and "age&lt;b&gt;" in m
    assert _Rendered(m).handlers == []
    # An output over generated signal is shown marked, never as a prediction about anyone.
    assert "generated signal, describes no one" in out["predict"]["html"]
    assert "hidden" not in out["predict"]["className"]


def test_a_device_without_the_claims_gets_no_name_panel_and_no_source_note():
    status = _status_1_3(signal_source="normal")
    status["caps"]["controls"] = dict(gain=dict(supported=True, options=[1, 24], settable=True))
    out = render_page({"scenario": "device_status", "status": served(status), "routes": PAGE_ROUTES})
    assert out["name_col_hidden"] is True
    assert out["source"]["text"] == "" and "hidden" in out["source"]["className"]


def test_each_trace_says_its_dc_offset_in_millivolts_from_its_microvolts():
    """The DC offset under a trace is an electrode's, said in millivolts
    from the channel's values in microvolts, the unit both links give every
    channel of an IntoMind device, beside what the device says of the
    electrode's contact."""
    out = render_page({"scenario": "trace_readout", "routes": PAGE_ROUTES, "device": "one-1", "channels": 4,
                       "messages": [{"type": "data", "device": "one-1", "ch1": [1500.0], "ch2": [980.0],
                                     "ch3": [12000.0], "ch4": [2500.0], "dc": [1500.0, 980.0, 12000.0, 2500.0],
                                     "units": ["uV"] * 4, "contact": [True, None, False, None]}]})
    under = [texts[-1] for texts in out["readouts"]]
    assert under == ["DC 1.50 mV   electrode attached", "DC 0.98 mV   contact unknown",
                     "DC 12.00 mV   electrode off", "DC 2.50 mV   contact unknown"], under


# ------------------------------------------------- several devices, several runs
#
# The program holds every device it connects in one Session, and every run goes
# through `Session.run`. These connect stand-in devices through the routes, as
# a person picks them from the scan, and drive runs through the routes too. The
# experiments' clock moves only while one of them waits, and each wait sends
# every streaming device one packet, so a run of minutes takes a moment and
# goes the same way every time.

#: The event loop's own wait, kept before any bench puts a stand-in in the
#: experiments module's place.
REAL_SLEEP = asyncio.sleep


def given(name, **params):
    """An experiment's parameters as the page fills them: its defaults, with
    cues silent, then what is given."""
    out = {d["name"]: d["default"] for d in X.REGISTRY[name]["params"]}
    out.update({k: "none" for k in out if k.startswith("tone_")})
    out.update(params)
    return out


class registered:
    """An experiment of a test's own, registered as an application registers
    one, and taken out after."""

    def __init__(self, name, fn, params=()):
        self.name, self.fn, self.params = name, fn, list(params)

    def __enter__(self):
        X.experiment(self.name, f"A test's own experiment, {self.name}.", self.params)(self.fn)
        return self

    def __exit__(self, *exc):
        X.REGISTRY.pop(self.name, None)


async def refusal(fn, *a):
    """The status and words a route refused with, or None."""
    try:
        await fn(*a)
    except hub.web.HTTPException as e:
        return e.status, e.text
    return None


class Bench:
    """The room the program runs in: `n` stand-in devices on the air for the
    scan to hear and a person to pick, with ids 0000000000000001 and up, the
    experiments' clock, which moves only while one of them waits, each wait
    sending every streaming device one packet, silent cues, a captures folder
    of its own, and a fresh program for the routes, keeping every message it
    sends in `said`. `make` is the stand-in's class."""

    def __init__(self, n, make=FakeDev):
        from types import SimpleNamespace
        self.devices = []
        for k in range(n):
            d = make(info=device_info(device_id=f"{k + 1:016x}"))
            d.config = dict(gain=12, rate_sps=500, mode="normal", leadoff=False)
            self.devices.append(d)
        self.air = [SimpleNamespace(address=f"02:00:00:00:00:{k + 1:02x}", name="IntoMind One",
                                    details={}) for k in range(n)]
        self.ids = [d.info.device_id for d in self.devices]
        self.t, self.waits = 1_767_225_600.0, 0

    async def _sleep(self, seconds):
        self.waits += 1
        self.t += float(seconds)
        for d in self.devices:
            d.feed()
        await REAL_SLEEP(0)

    def __enter__(self):
        import time as _time
        from types import SimpleNamespace
        from intomind import session as S
        self.where = pathlib.Path(tempfile.mkdtemp(prefix="cc_bench_"))
        self.before_captures = prov.CAPTURES
        prov.use_captures_dir(self.where / "captures")
        self.saved = (X.asyncio, X.time, X.cue_sound, hub.ble_scan, S.Device, hub.hub)
        X.asyncio = SimpleNamespace(sleep=self._sleep, Event=asyncio.Event)
        X.time = SimpleNamespace(
            time=lambda: self.t, monotonic=lambda: self.t - 1_767_000_000.0,
            gmtime=lambda secs=None: _time.gmtime(self.t if secs is None else secs),
            localtime=lambda secs=None: _time.localtime(self.t if secs is None else secs),
            strftime=lambda fmt, t=None: _time.strftime(fmt, t if t is not None else _time.localtime(self.t)),
            sleep=_time.sleep, perf_counter=_time.perf_counter)
        X.cue_sound = lambda tone, text="": None
        by_address = {bd.address: d for bd, d in zip(self.air, self.devices)}
        S.Device = lambda bd: by_address[bd.address]

        async def scan(timeout=10.0, on_device=None, stop=None):
            for bd in self.air:
                if on_device is not None:
                    on_device(bd)
            return list(self.air)
        hub.ble_scan = scan
        hub.hub = self.program = make_program()
        self.said = self.program.emitted
        return self

    def __exit__(self, *exc):
        from intomind import session as S
        (X.asyncio, X.time, X.cue_sound, hub.ble_scan, S.Device, hub.hub) = self.saved
        prov.use_captures_dir(self.before_captures)
        shutil.rmtree(self.where, ignore_errors=True)

    async def connect(self, *which):
        """Scan, and connect the devices picked by number, every one when
        none is named, through the routes."""
        await hub.api_scan(Req())
        await self.program._scan_task
        for k in (which or range(len(self.devices))):
            await hub.api_connect(Req({"address": self.air[k].address}))

    def unit(self, k):
        return self.program.units[self.ids[k]]

    async def until(self, cond, limit=50000):
        for _ in range(limit):
            if cond():
                return
            await REAL_SLEEP(0)
        raise AssertionError("waited for something that never happened")

    async def finish(self, *runs):
        """Wait for the runs named, by id, or every run going, to end."""
        tasks = [r.task for k, r in self.program.runs.items() if r.task is not None and (not runs or k in runs)]
        await asyncio.wait_for(asyncio.gather(*tasks), 120)

    def heard(self, run=None, kind=None) -> list:
        return [m for m in self.said if isinstance(m, dict)
                and (run is None or m.get("run") == run) and (kind is None or m.get("type") == kind)]

    def meta(self, label) -> dict:
        return json.loads((self.where / "captures" / f"{label}.meta.json").read_text())

    def events(self, label) -> list:
        return json.loads((self.where / "captures" / f"{label}.events.json").read_text())

    def index(self, label) -> list:
        with np.load(self.where / "captures" / f"{label}.npz") as z:
            return [int(i) for i in z["index"]]

    def finalized(self, label) -> bool:
        return (self.where / "captures" / f"{label}.sha256").exists()


def _markers(events) -> list:
    return [e["cond"] for e in events if e["kind"] == "marker"]


def test_connecting_adds_a_device_and_disconnecting_takes_one_out():
    """Several devices in the program's one Session. Each connection adds
    one, nothing refuses a second, a device already connected is not
    connected twice, and connecting while a run goes is allowed. Letting one
    go takes it out of the session with `Session.disconnect` while the
    others carry on, and a device a run was handed refuses to go."""
    with Bench(3) as b:
        async def go():
            h = b.program
            await b.connect(0, 1)
            assert list(h.units) == b.ids[:2] and h.session.devices == b.devices[:2]
            assert all(u.live and u.dev.streaming for u in h.units.values()), "each device streams"
            again = await refusal(hub.api_connect, Req({"address": b.air[0].address}))
            assert again[0] == 409 and "is already connected" in again[1], again
            r = body_of(await hub.api_run(Req({"name": "record", "params": given("record"),
                                               "devices": [b.ids[0]]})))
            await b.until(lambda: b.heard(r["run"], "elapsed"))
            await hub.api_connect(Req({"address": b.air[2].address}))
            assert list(h.units) == b.ids and h.session.devices == b.devices, \
                "a device connected while a run goes"
            busy = await refusal(hub.api_disconnect, Req({"device": b.ids[0]}))
            assert busy == (409, "record is running"), busy
            body_of(await hub.api_disconnect(Req({"device": b.ids[1]})))
            assert list(h.units) == [b.ids[0], b.ids[2]] and b.devices[1] not in h.session.devices
            assert not b.devices[1].connected and b.unit(0).dev.streaming, "the others carry on"
            assert not [m for m in b.said if m.get("type") == "error"], "letting go is not a drop"
            await hub.api_stop(Req({}))
            await b.finish()
            [done] = b.heard(r["run"], "done")
            assert b.finalized(done["labels"][0])
            body_of(await hub.api_disconnect(Req({"device": b.ids[0]})))
            body_of(await hub.api_disconnect(Req({})))
            assert h.units == {} and h.session.devices == [] and h._resync is None
        run(go())


def test_a_route_about_one_device_names_it_and_may_leave_it_out_with_one():
    """Every route about one device takes `device`, its id: in the body of a
    POST, in the query of a GET. With several connected and none named the
    route says which are connected, and with one it may be left out."""
    with Bench(2) as b:
        async def go():
            await b.connect()
            first, second = b.ids
            for fn, req in [(hub.api_model, Req()), (hub.api_registers, Req()),
                            (hub.api_live, Req({"on": True})), (hub.api_config, Req({"gain": 6})),
                            (hub.api_identify, Req({})), (hub.api_contact_check, Req({})),
                            (hub.api_select_head, Req({"slot": 1})), (hub.api_predictions, Req({"on": False})),
                            (hub.api_embeddings, Req({"windows": 1})),
                            (hub.api_head_upload, Req({"head": "00", "slot": 1})),
                            (hub.api_head_fetch, Req({"name": "age"})),
                            (hub.api_head_remove, Req({"slot": 1})), (hub.api_disconnect, Req({}))]:
                status, text = await refusal(fn, req)
                assert status == 400 and first in text and second in text, (fn.__name__, status, text)
            applied = body_of(await hub.api_config(Req({"gain": 6, "device": second})))
            assert applied["applied"] == {"gain": 6}
            assert b.devices[1].config["gain"] == 6 and b.devices[0].config["gain"] == 12
            assert body_of(await hub.api_identify(Req({"seconds": 3, "device": first}))) == {"seconds": 3}
            assert b.devices[0].identified == [3] and b.devices[1].identified == []
            assert body_of(await hub.api_model(Req(query={"device": first})))["supported"] is True
            assert body_of(await hub.api_registers(Req(query={"device": second})))["family_code"] == 1
            assert body_of(await hub.api_live(Req({"on": False, "device": first}))) == {"live": False}
            assert not b.devices[0].streaming and b.devices[1].streaming
            gone = await refusal(hub.api_model, Req(query={"device": "00000000000000ff"}))
            assert gone[0] == 409 and gone[1].startswith("00000000000000ff is not connected. Connected: ") \
                and first in gone[1] and second in gone[1], gone
            assert (await refusal(hub.api_identify, Req({"device": 7})))[0] == 400
            await hub.api_disconnect(Req({"device": second}))
            assert body_of(await hub.api_model(Req()))["supported"] is True, "one device needs no name"
            assert body_of(await hub.api_identify(Req({"seconds": 2}))) == {"seconds": 2}
        run(go())


def test_the_status_lists_every_device_and_run_and_messages_name_them():
    """`/api/status` lists every device connected with its state, and every
    run going with its devices. Live signal and prediction messages name
    their device, and every run message carries its run and the library's
    devices. The top of the status describes one device, the first
    connected, as the page reads it."""
    with Bench(2) as b:
        async def go():
            await b.connect()
            st = body_of(await hub.api_status(Req()))
            assert [x["device"] for x in st["linked"]] == b.ids
            assert [(x["state"], x["connected"], x["run"]) for x in st["linked"]] == [("streaming", True, None)] * 2
            assert st["runs"] == [] and st["device"] == b.devices[0].name and st["connected"] is True
            assert st["caps"]["device_id"] == b.ids[0], "the top describes the first device connected"
            assert st["loaded"] == [] and st["load_errors"] == []
            for d in b.devices:
                d.feed()
            await b.program.flush_once()
            assert [m["device"] for m in b.heard(kind="data")] == b.ids
            b.program._loop = asyncio.get_running_loop()
            b.unit(1).on_prediction(b.devices[1], fake_prediction(slot=1))
            await REAL_SLEEP(0)
            await REAL_SLEEP(0)
            assert [m["device"] for m in b.heard(kind="prediction")] == [b.ids[1]]
            r = body_of(await hub.api_run(Req({"name": "record", "params": given("record"),
                                               "devices": [b.ids[1]]})))
            st = body_of(await hub.api_status(Req()))
            assert st["runs"] == [dict(run=r["run"], name="record", devices=[b.ids[1]],
                                       params=given("record"))]
            assert {x["device"]: x["run"] for x in st["linked"]} == {b.ids[0]: None, b.ids[1]: r["run"]}
            assert st["running"] == "record"
            await b.until(lambda: b.heard(r["run"], "elapsed"))
            await hub.api_marker(Req({"name": "pressed"}))
            await hub.api_stop(Req({}))
            await b.finish()
            said = b.heard(r["run"])
            assert [m["type"] for m in said][0] == "started" and said[-1]["type"] == "done"
            assert all(m["devices"] == [b.ids[1]] for m in said), [m for m in said if m["devices"] != [b.ids[1]]]
            assert {"started", "markers", "elapsed", "marker", "saved", "done"} <= {m["type"] for m in said}
            assert body_of(await hub.api_status(Req()))["runs"] == []
        run(go())


def test_a_device_another_run_is_recording_is_refused_in_the_librarys_words():
    """Nothing is refused but what would make a recording wrong: a second
    recording of a device restarts its count in the middle of the first, so
    the library refuses it, and the refusal comes back as a 409 in the
    library's words, with the run that has the device. Another device is
    free, and a device that is not connected is said to be."""
    with Bench(2) as b:
        async def go():
            await b.connect()
            first = body_of(await hub.api_run(Req({"name": "record", "params": given("record"),
                                                   "devices": [b.ids[0]]})))
            await b.until(lambda: b.heard(first["run"], "elapsed"))
            out = [await refusal(hub.api_run, Req({"name": "baseline", "params": given("baseline"),
                                                   "devices": [b.ids[0]]})),
                   await refusal(hub.api_run, Req({"name": "baseline", "params": given("baseline")})),
                   await refusal(hub.api_run, Req({"name": "baseline", "params": given("baseline"),
                                                   "devices": ["00000000000000ff"]})),
                   await refusal(hub.api_run, Req({"name": "baseline", "devices": [b.ids[1], b.ids[1]]})),
                   await refusal(hub.api_run, Req({"name": "baseline", "devices": [b.ids[1]],
                                                   "setup": {b.ids[1]: {"wearer": "s1"}}}))]
            free = body_of(await hub.api_run(Req({"name": "baseline", "params": given("baseline", seconds=1),
                                                  "devices": [b.ids[1]]})))
            await hub.api_stop(Req({"run": first["run"]}))
            await b.finish()
            return out, free
        out, free = run(go())
    busy = (f"record is running: IntoMind-FAKE ({b.ids[0]}) is already being recorded, and a second "
            "recording of a device that can restart its sample count restarts that count in the middle of "
            "the first")
    assert out[0] == (409, busy) and out[1] == (409, busy), out[:2]
    assert out[2][0] == 409 and out[2][1].startswith("00000000000000ff is not connected"), out[2]
    assert out[3] == (400, f"devices names {b.ids[1]} twice")
    assert out[4] == (400, "a device's setup takes subject_id and placement, not wearer")
    assert free["devices"] == [b.ids[1]], "a device another run does not have is free"


def test_one_run_naming_no_devices_records_every_device_connected():
    """Every wearer does the same thing at the same time. One run that names
    no devices records every device connected, each saved as its own
    recording, all of them the same run, each with its own wearer, and every
    message it sends says which devices it concerns."""
    with Bench(3) as b:
        async def go():
            await b.connect()
            setup = {i: {"subject_id": f"s{k + 1}"} for k, i in enumerate(b.ids)}
            r = body_of(await hub.api_run(Req({"name": "baseline", "params": given("baseline", seconds=2),
                                               "setup": setup})))
            await b.finish()
            return r
        r = run(go())
        assert r["ok"] is True and r["devices"] == b.ids and list(r["cfgs"]) == b.ids
        assert [r["cfgs"][i]["subject_id"] for i in b.ids] == ["s1", "s2", "s3"]
        [done] = b.heard(r["run"], "done")
        labels = done["labels"]
        assert [n[-17:] for n in labels] == [f"_{i}" for i in b.ids], labels
        runs = [b.meta(n)["run"] for n in labels]
        assert all(x == runs[0] for x in runs) and runs[0]["experiment"] == "baseline"
        assert [b.meta(n)["subject_id"] for n in labels] == ["s1", "s2", "s3"]
        for n in labels:
            assert b.finalized(n) and b.meta(n)["n"] > 0 and len(b.meta(n)["together"]) == 2
        said = b.heard(r["run"])
        assert all(m["devices"] == b.ids for m in said if m["type"] != "saved")
        assert [(m["label"], m["devices"]) for m in said if m["type"] == "saved"] == \
            [(n, [i]) for n, i in zip(labels, b.ids)]


def test_two_runs_at_once_on_different_devices_each_with_its_own_stop_and_markers():
    """Two groups of wearers, each recorded by a run of its own: two runs at
    once, each on its own devices, each with its own Stop and markers. With
    two going, Stop and a marker say which run they mean. The first run's Stop
    leaves the second recording, and each run's recordings hold only its own
    markers."""
    with Bench(3) as b:
        async def go():
            await b.connect()
            a = body_of(await hub.api_run(Req({"name": "record", "params": given("record"),
                                               "devices": [b.ids[0]],
                                               "setup": {b.ids[0]: {"subject_id": "s1"}}})))
            c = body_of(await hub.api_run(Req({"name": "record", "params": given("record"),
                                               "devices": b.ids[1:],
                                               "setup": {b.ids[1]: {"subject_id": "s2"},
                                                         b.ids[2]: {"subject_id": "s3"}}})))
            assert a["run"] != c["run"]
            await b.until(lambda: b.heard(a["run"], "elapsed") and b.heard(c["run"], "elapsed"))
            unsaid = [await refusal(hub.api_stop, Req({})), await refusal(hub.api_marker, Req({"name": "x"}))]
            assert [x[0] for x in unsaid] == [400, 400] and all(a["run"] in x[1] and c["run"] in x[1]
                                                                for x in unsaid), unsaid
            await hub.api_marker(Req({"run": a["run"], "name": "first marker"}))
            await hub.api_marker(Req({"run": c["run"], "name": "second marker"}))
            now = b.waits
            await b.until(lambda: b.waits > now + 10)
            assert body_of(await hub.api_stop(Req({"run": a["run"]}))) == {"ok": True, "run": a["run"]}
            await b.finish(a["run"])
            assert list(b.program.runs) == [c["run"]], "the second run carries on"
            now = b.waits
            await b.until(lambda: b.waits > now + 40)
            assert body_of(await hub.api_stop(Req({}))) == {"ok": True, "run": c["run"]}
            await b.finish()
            late = body_of(await hub.api_stop(Req({"run": a["run"]})))
            assert late == {"ok": False, "reason": f"no run {a['run']} is going"}
            assert body_of(await hub.api_stop(Req({}))) == {"ok": False, "reason": "nothing running"}
            return a, c
        a, c = run(go())
        [first] = b.heard(a["run"], "done")[0]["labels"]
        seconds = b.heard(c["run"], "done")[0]["labels"]
        assert "_000000000000" not in first and [n[-17:] for n in seconds] == [f"_{i}" for i in b.ids[1:]]
        assert _markers(b.events(first)) == ["first marker"]
        assert all(_markers(b.events(n)) == ["second marker"] for n in seconds)
        assert [b.meta(n)["subject_id"] for n in [first] + seconds] == ["s1", "s2", "s3"]
        assert all(len(b.index(n)) > len(b.index(first)) for n in seconds), "the second kept recording"
        assert all(m["devices"] == [b.ids[0]] for m in b.heard(a["run"]))
        assert all(set(m["devices"]) <= set(b.ids[1:]) for m in b.heard(c["run"]))
        assert all(b.finalized(n) for n in [first] + seconds)


def test_one_experiment_hands_one_group_one_experiment_and_the_other_another():
    """Some wearers do one thing while the others do another, at the same
    moment, in one experiment that hands one group the library's berger and
    the other its baseline. One Stop ends both, each device is its own
    recording, and each holds its own group's cues and the marker the person
    pressed."""
    async def two_groups(dev, rec, emit, p, ctx):
        async with asyncio.TaskGroup() as group:
            first = group.create_task(X.berger(dev[:2], rec, emit, given("berger", block=1, reps=1), ctx))
            second = group.create_task(X.baseline(dev[2:], rec, emit, given("baseline", seconds=600), ctx))
        return first.result() + second.result()

    with Bench(4) as b, registered("t_two_groups", two_groups):
        async def go():
            await b.connect()
            r = body_of(await hub.api_run(Req({"name": "t_two_groups", "params": {}})))
            berger, rest = b.ids[:2], b.ids[2:]
            await b.until(lambda: any(m["devices"] == berger for m in b.heard(r["run"], "cue"))
                          and any(m["devices"] == rest for m in b.heard(r["run"], "progress")))
            await hub.api_marker(Req({"name": "pressed"}))
            await b.until(lambda: len(b.heard(r["run"], "saved")) == 2)
            await hub.api_stop(Req({}))
            await b.finish()
            return r
        r = run(go())
        names = b.heard(r["run"], "done")[0]["labels"]
        assert [n.split("_")[0] for n in names] == ["berger", "berger", "baseline", "baseline"], names
        for n in names[:2]:
            conds = [e["cond"] for e in b.events(n)]
            assert "pressed" in conds and {"closed", "open"} <= set(conds), conds
        for n in names[2:]:
            assert [e["cond"] for e in b.events(n)] == ["pressed"], "a group's recordings hold only its own cues"
        assert b.meta(names[0])["together"] == [names[1]] and b.meta(names[2])["together"] == [names[3]]
        assert len({json.dumps(b.meta(n)["run"]) for n in names}) == 1
        assert all(b.finalized(n) and "aborted" not in b.meta(n) for n in names)


def test_a_group_works_while_the_other_rests_and_then_they_swap():
    """One experiment hands one group a task while the other rests, then the
    reverse. The resting devices keep streaming for their live views,
    nothing is sent to them and nothing records them while they rest, and
    each recording counts from where its group started work, unbroken: from
    the reset its own step made, with at most the one packet that arrived
    while the step waited for older packets to drain left out."""
    seen = {}

    async def swap(dev, rec, emit, p, ctx):
        a, b_ = dev[:2], dev[2:]
        resets = [d.commands.count((P.OPCODES["reset_epoch"], None)) for d in b_]
        first = await X.baseline(a, rec, emit, given("baseline", seconds=2), ctx)
        seen["the second group rested"] = [d.commands.count((P.OPCODES["reset_epoch"], None))
                                          for d in b_] == resets
        seen["the second group streamed"] = all(d.streaming for d in b_)
        resets = [d.commands.count((P.OPCODES["reset_epoch"], None)) for d in a]
        second = await X.baseline(b_, rec, emit, given("baseline", seconds=2), ctx)
        seen["the first group rested"] = [d.commands.count((P.OPCODES["reset_epoch"], None))
                                         for d in a] == resets
        seen["the first group streamed"] = all(d.streaming for d in a)
        return first + second

    with Bench(4) as b, registered("t_swap", swap):
        async def go():
            await b.connect()
            stops = [0] * 4
            for k, d in enumerate(b.devices):
                real = d.stop

                async def counted(real=real, k=k):
                    stops[k] += 1
                    await real()
                d.stop = counted
            r = body_of(await hub.api_run(Req({"name": "t_swap", "params": {}})))
            await b.finish()
            return r, stops
        r, stops = run(go())
        assert seen == {"the second group rested": True, "the second group streamed": True,
                        "the first group rested": True, "the first group streamed": True}, seen
        assert stops == [0, 0, 0, 0], "no step stopped a stream it did not start"
        names = b.heard(r["run"], "done")[0]["labels"]
        assert [n[-17:] for n in names] == [f"_{i}" for i in b.ids]
        for n in names:
            index = b.index(n)
            assert index[0] <= 5 and index == list(range(index[0], index[0] + len(index))) \
                and len(index) > 10, (n, index[:3])
        saved = [m for m in b.heard(r["run"]) if m["type"] in ("saved", "progress")]
        first_saved = max(i for i, m in enumerate(saved) if m["type"] == "saved" and m["devices"][0] in b.ids[:2])
        second_worked = min(i for i, m in enumerate(saved) if m["type"] == "progress" and m["devices"] == b.ids[2:])
        assert first_saved < second_worked, "the second group worked only once the first was saved"
        assert len({json.dumps(b.meta(n)["run"]) for n in names}) == 1


def test_a_run_on_one_device_answers_as_the_experiment_run_directly_does():
    """With one device connected and one run going, everything answers as
    the experiment does when it is handed the device and a Recorder of its
    own: the same response, the same messages in the same order, each with
    the run and its device beside what it said, and a recording named as
    that device alone names it. The recording also says which run made it,
    and that none was made with it."""
    with Bench(1) as b:
        async def go():
            await b.connect()
            u = b.unit(0)
            params = given("baseline", seconds=2)
            # Directly: the experiment, handed the device and a Recorder fed
            # by the device's callbacks.
            cfg = await u.prepare_run(X.REGISTRY["baseline"], params, "basic", {})
            rec, old = X.Recorder(), []

            async def emit(m):
                old.append(m)
            u.dev.on_sample = lambda d, s: (rec.on_sample(d, s), u.on_sample(d, s))
            u.dev.on_packet = lambda d, p: (rec.on_packet(d, p), u.on_packet(d, p))
            then = await X.REGISTRY["baseline"]["fn"](u.dev, rec, emit, params, X.RunCtx(emit, cfg))
            u.dev.on_sample, u.dev.on_packet = u.on_sample, u.on_packet
            # Through the program.
            r = body_of(await hub.api_run(Req({"name": "baseline", "params": params, "tier": "basic"})))
            await b.finish()
            return cfg, old, then, r
        cfg, old, then, r = run(go())
    assert set(r) == {"ok", "cfg", "run", "devices", "cfgs"} and r["ok"] is True
    assert r["cfg"] == json.loads(json.dumps(cfg, default=str)) and r["cfgs"] == {b.ids[0]: r["cfg"]}
    said = b.heard(r["run"])
    started, done = said[0], said[-1]
    assert set(started) == {"type", "name", "params", "cfg", "run", "devices", "cfgs"} and started["type"] == "started"
    assert set(done) == {"type", "name", "labels", "run", "devices"} and done["type"] == "done"
    now = said[1:-1]
    assert [(m["type"], sorted(set(m) - {"run", "devices"})) for m in now] == \
        [(m["type"], sorted(m)) for m in old], "the same messages, with the run and its device"
    assert all(m["devices"] == [b.ids[0]] and m["run"] == r["run"] for m in said)
    assert [m["frac"] for m in now if m["type"] == "progress"] == [m["frac"] for m in old if m["type"] == "progress"]
    [label], [before] = done["labels"], then
    pattern = r"baseline_na_g12_\d{8}-\d{6}(_\d+)?"
    assert re.fullmatch(pattern, label) and re.fullmatch(pattern, before), (label, before)
    meta_now = [m for m in now if m["type"] == "saved"][0]["meta"]
    meta_then = [m for m in old if m["type"] == "saved"][0]["meta"]
    assert set(meta_now) - set(meta_then) == {"run", "together"} and set(meta_then) <= set(meta_now)
    assert meta_now["together"] == [] and meta_now["run"]["experiment"] == "baseline"


def test_the_recorder_records_the_streamed_signal():
    """The device streams ONE signal. A run's recording holds exactly what
    arrived on it while it recorded, heard by the library's own path, and
    the live view drew those same samples: there is no second stream to
    reconcile."""
    with Bench(1) as b:
        async def go():
            await b.connect()
            u, drawn = b.unit(0), []
            u.dev.on_sample = lambda d, s: (drawn.append((s.index, s.channels)), u.on_sample(d, s))
            r = body_of(await hub.api_run(Req({"name": "baseline", "params": given("baseline", seconds=2)})))
            await b.finish()
            return r, drawn
        r, drawn = run(go())
        [label] = b.heard(r["run"], "done")[0]["labels"]
        with np.load(b.where / "captures" / f"{label}.npz") as z:
            recorded = list(zip((int(i) for i in z["index"]), (tuple(int(c) for c in col) for col in z["counts"].T)))
    assert recorded, "the recording holds no samples"
    start = drawn.index(recorded[0])
    assert drawn[start:start + len(recorded)] == recorded, "the recording is not what streamed"


def test_a_dropped_link_ends_the_run_it_was_alone_in_and_the_others_carry_on():
    """A device whose link drops ends a run it was alone in, the way a Stop
    does, while a run whose other devices still send carries on, saving it
    as a dropped link. The page is told which device dropped."""
    h = make_hub()
    other = attach(h.hub, FakeDev(info=device_info(device_id="0011223344556677")))
    alone = hub.Run(h.hub, "record", {}, [h])
    together = hub.Run(h.hub, "baseline", {}, [h, other])
    h.hub.runs.update({alone.id: alone, together.id: together})
    h.dev.connected = False
    run(h._announce_drop())
    assert alone.ctx.stop.is_set() and not together.ctx.stop.is_set()
    error = [m for m in h.emitted if m.get("type") == "error"][-1]
    assert error == {"type": "error", "device": h.id,
                     "text": f"The link to {h.named} dropped, so the run \"record\" ended there, keeping what was "
                             "recorded, and the run \"baseline\" carries on with the other devices, saving this one "
                             "as a dropped link."}, error
    # One device, in no run: no run is said to have ended.
    one = make_hub()
    one.dev.connected = False
    run(one._announce_drop())
    assert one.emitted[0] == {"type": "error", "device": one.id,
                              "text": "The link to the device dropped. Press Connect."}, one.emitted[0]
    # One device, in a run: the run is said aborted, by its name in quotes,
    # so a run named record never reads as a word of the sentence.
    lone = make_hub()
    going = hub.Run(lone.hub, "record", {}, [lone])
    lone.hub.runs[going.id] = going
    lone.dev.connected = False
    run(lone._announce_drop())
    assert going.ctx.stop.is_set()
    assert lone.emitted[0] == {"type": "error", "device": lone.id,
                               "text": "The link to the device dropped, so the run \"record\" was aborted, keeping "
                                       "what was recorded. Press Connect."}, lone.emitted[0]
    # Two runs on it, both ended: each named, and the verb agrees.
    pair = make_hub()
    first, second = hub.Run(pair.hub, "record", {}, [pair]), hub.Run(pair.hub, "baseline", {}, [pair])
    pair.hub.runs.update({first.id: first, second.id: second})
    pair.dev.connected = False
    run(pair._announce_drop())
    assert pair.emitted[0]["text"] == ("The link to the device dropped, so the runs \"record\" and \"baseline\" were "
                                       "aborted, keeping what was recorded. Press Connect."), pair.emitted[0]


def test_an_analysis_runs_on_each_recording_or_once_on_all_as_registered():
    """An analysis registered `several` is handed every selected recording
    and run once. Any other runs on each separately: one selected answers
    with that recording's result alone, and several answer `results`, one for each
    recording in order, beside the first one's answer. The spectra of
    several stay their overlay, and `/api/analyses` says which is which."""
    labels = ["t_cc_first", "t_cc_second"]
    before = prov.CAPTURES
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cc_analyses_"))
    prov.use_captures_dir(tmp / "captures")
    handed = []

    def together(lbls, scale=1.0):
        handed.append(list(lbls))
        return dict(labels=list(lbls), scale=scale)

    def picky(label):
        if label == labels[0]:
            raise ValueError("not this one")
        return dict(label=label)

    A.ANALYSES["t_together"] = dict(fn=together, needs_events=False, doc="Every recording at once.",
                                    params=[dict(name="scale", type="number", default=1.0)], several=True)
    A.ANALYSES["t_picky"] = dict(fn=picky, needs_events=False, doc="Refuses the first.", params=[])
    hub._ANA_CACHE.clear()
    try:
        for label in labels:
            _capture_on_disk(label, tmp=tmp)
        listed = {a["name"]: a for a in body_of(run(hub.api_analyses(Req())))}
        assert listed["t_together"]["several"] is True
        assert all(listed[k]["several"] is False for k in ("summary", "psd", "berger", "t_picky"))
        ask = lambda which, lbls, **p: body_of(run(hub.api_analyze(Req({"analysis": which, "labels": lbls,  # noqa: E731
                                                                        "params": p}))))
        one = ask("summary", labels[:1])
        as_always = json.loads(json.dumps({**A.summary(labels[0]), "_analysis": "summary", "_params": {}},
                                          default=float))
        assert one == as_always, "one recording does not answer with its result alone"
        both = ask("summary", labels)
        assert [x["_label"] for x in both["results"]] == labels
        assert {k: v for k, v in both["results"][0].items() if k != "_label"} == as_always
        assert both["results"][1]["channels"] == json.loads(json.dumps(A.summary(labels[1]), default=float))["channels"]
        assert both["channels"] == as_always["channels"], "the first one's answer does not read at the top"
        psd = ask("psd", labels)
        assert psd["kind"] == "compare" and "results" not in psd
        assert [s["label"] for s in psd["series"]] == labels
        out = ask("t_together", labels, scale=2.0)
        assert handed == [labels] and out["labels"] == labels and out["scale"] == 2.0
        assert out["_analysis"] == "t_together" and "results" not in out
        mixed = ask("t_picky", labels)
        assert mixed["results"][0]["_error"] == "not this one"
        assert mixed["results"][1]["label"] == labels[1] and mixed["results"][1]["_label"] == labels[1]
        assert refused(hub.api_analyze, Req({"analysis": "t_picky", "labels": labels[:1]})) == 400
        assert refused(hub.api_analyze, Req({"analysis": "summary", "labels": []})) == 400
    finally:
        A.ANALYSES.pop("t_together", None)
        A.ANALYSES.pop("t_picky", None)
        hub._ANA_CACHE.clear()
        prov.use_captures_dir(before)
        shutil.rmtree(tmp, ignore_errors=True)


def test_your_own_experiments_and_analyses_load_from_files_of_your_own():
    """`--load` takes a Python file, or a folder of them, as often as it is
    given. What a file registers is offered with the library's own, and its
    experiment runs like theirs. A file that fails is reported with its
    error and its line, leaves nothing registered, and the others still
    load, and the status says what loaded and what failed."""
    import textwrap
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cc_load_"))
    mine = tmp / "mine.py"
    mine.write_text(textwrap.dedent('''\
        from intomind import analysis
        from intomind.experiments import baseline, experiment


        @experiment("t_loaded", "A protocol loaded from a file of its own.",
                    [dict(name="seconds", type="number", default=1)])
        async def loaded(dev, rec, emit, p, ctx):
            return await baseline(dev, rec, emit, dict(p, note="", tone_start="none", tone_end="none"), ctx)


        def counted(labels):
            return dict(n=len(labels))


        analysis.ANALYSES["t_loaded_counted"] = dict(fn=counted, needs_events=False, several=True,
                                                     doc="How many recordings.", params=[])
        '''))
    broken = tmp / "broken.py"
    broken.write_text(textwrap.dedent('''\
        from intomind.experiments import experiment
        @experiment("t_half", "Registered, and then the file fails.", [])
        async def half(dev, rec, emit, p, ctx):
            return []
        raise ValueError("this file is broken")
        '''))
    folder = tmp / "more"
    folder.mkdir()
    for name in ("b", "a"):
        (folder / f"{name}.py").write_text(
            "from intomind.experiments import experiment\n"
            f"experiment('t_folder_{name}', 'From a folder.', [])(lambda dev, rec, emit, p, ctx: None)\n")
    args = hub.parse_args(["--load", str(mine), "--load", str(broken), "--load", str(folder),
                           "--load", str(tmp / "missing.py")])
    assert args.load == [str(mine), str(broken), str(folder), str(tmp / "missing.py")]
    experiments, analyses = dict(X.REGISTRY), dict(A.ANALYSES)
    try:
        loaded, failed = hub.load_own(args.load)
        assert [f["path"] for f in loaded] == [str(p.resolve()) for p in (mine, folder / "a.py", folder / "b.py")]
        assert loaded[0]["experiments"] == ["t_loaded"] and loaded[0]["analyses"] == ["t_loaded_counted"]
        assert loaded[1]["experiments"] == ["t_folder_a"] and loaded[2]["experiments"] == ["t_folder_b"]
        assert failed == [dict(path=str(broken.resolve()), error="this file is broken (line 5)"),
                          dict(path=str(tmp / "missing.py"), error="there is no file or folder by that name")]
        assert "t_half" not in X.REGISTRY, "what a broken file registered stayed"
        with Bench(1) as b:
            b.program.loaded, b.program.load_errors = loaded, failed
            assert "t_loaded" in [e["name"] for e in body_of(run(hub.api_experiments(Req())))]
            listed = {a["name"]: a for a in body_of(run(hub.api_analyses(Req())))}
            assert listed["t_loaded_counted"]["several"] is True
            st = body_of(run(hub.api_status(Req())))
            assert st["loaded"] == loaded and st["load_errors"] == failed

            async def go():
                await b.connect()
                r = body_of(await hub.api_run(Req({"name": "t_loaded", "params": {"seconds": 1}})))
                await b.finish()
                return r
            r = run(go())
            [label] = b.heard(r["run"], "done")[0]["labels"]
            assert label.startswith("baseline_") and b.finalized(label)
    finally:
        X.REGISTRY.clear()
        X.REGISTRY.update(experiments)
        A.ANALYSES.clear()
        A.ANALYSES.update(analyses)
        shutil.rmtree(tmp, ignore_errors=True)


def test_files_of_your_own_load_only_from_the_command_line():
    """The program listens on 127.0.0.1 only, and what it loads comes from
    its command line, at start, never from anything sent to it."""
    assert 'TCPSite(runner, "127.0.0.1", port)' in inspect.getsource(hub.serve_page) and hub.PAGE_PORT == 8080
    assert "await serve_page(runner)" in inspect.getsource(hub.main)
    calls = [line.strip() for line in HUB_PY.splitlines() if "load_own(" in line]
    assert calls == ["def load_own(paths) -> tuple:",
                     "hub.loaded, hub.load_errors = load_own(args.load)"], calls
    assert "load_own(args.load)" in inspect.getsource(hub.start)
    routes = re.findall(r'web\.(?:get|post)\("(/[^"]*)"', HUB_PY)
    words = {"load", "plugin", "plugins", "exec", "eval", "import", "code", "script"}
    assert not [r for r in routes if words & set(r.strip("/").split("/"))], routes


def test_the_developer_guides_experiments_load_and_run():
    """The guide's example experiments are run as written: loaded with
    --load, as a person would load them, and run through the routes, the
    cued one on one device, and the two that hand groups their steps on four.
    An example that does not run as written fails here."""
    import html as _html
    blocks = [_html.unescape(b) for b in re.findall(r"<pre><code>(.*?)</code></pre>",
                                                    (DOCS / "dev.html").read_text(), flags=re.S)]
    examples = [b for b in blocks if "@experiment(" in b]
    assert len(examples) == 2, "the guide's example experiments moved"
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cc_guide_"))
    experiments = dict(X.REGISTRY)
    try:
        for k, code in enumerate(examples):
            (tmp / f"example_{k}.py").write_text(code)
        loaded, failed = hub.load_own([str(tmp)])
        assert failed == [], failed
        assert [f["experiments"] for f in loaded] == [["my_protocol"], ["in_turn", "at_once"]]
        with Bench(4) as b:
            async def go():
                await b.connect()
                one = body_of(await hub.api_run(Req({"name": "my_protocol", "devices": [b.ids[0]],
                                                     "params": given("my_protocol", trials=2, hold_s=0.5)})))
                await b.finish()
                turn = body_of(await hub.api_run(Req({"name": "in_turn", "params": given("in_turn", seconds=1)})))
                await b.finish()
                both = body_of(await hub.api_run(Req({"name": "at_once",
                                                      "params": given("at_once", block=1, reps=1)})))
                await b.until(lambda: len(b.heard(both["run"], "saved")) == 2)
                await hub.api_stop(Req({}))
                await b.finish()
                return one, turn, both
            one, turn, both = run(go())
            assert not b.heard(kind="error"), b.heard(kind="error")
            [cued] = b.heard(one["run"], "done")[0]["labels"]
            assert cued.startswith("my_") and b.meta(cued)["experiment"] == "my_protocol"
            # The example shuffles its trials with a fixed seed, and the order
            # played is the order the recording keeps.
            played = [e["cond"] for e in b.events(cued)]
            assert sorted(played) == ["go", "sham"] and played == b.meta(cued)["order"], (played, b.meta(cued).get("order"))
            assert [n[-17:] for n in b.heard(turn["run"], "done")[0]["labels"]] == [f"_{i}" for i in b.ids]
            names = b.heard(both["run"], "done")[0]["labels"]
            assert [n.split("_")[0] for n in names] == ["berger", "berger", "baseline", "baseline"], names
            assert all(b.finalized(n) for n in [cued] + names)
    finally:
        X.REGISTRY.clear()
        X.REGISTRY.update(experiments)
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_routes_answer_over_http_as_they_do_in_these_tests():
    """The same routes through aiohttp itself, on a port of the test's own:
    a POST that names nothing needs no body, a GET names its device in the
    query, a run's id comes back and stops it, and the WebSocket opens with
    the status, which lists every device."""
    from aiohttp.test_utils import TestClient, TestServer
    here = {"Host": "localhost:8080"}
    with Bench(2) as b:
        async def go():
            await b.connect()
            async with TestClient(TestServer(hub.make_app())) as client:
                async def answer(method, url, **kw):
                    r = await client.request(method, url, headers=here, **kw)
                    return r.status, (await r.json() if r.content_type == "application/json" else await r.text())
                out = dict(
                    status=await answer("GET", "/api/status"),
                    stop=await answer("POST", "/api/stop"),
                    disconnect=await answer("POST", "/api/disconnect"),
                    model=await answer("GET", f"/api/model?device={b.ids[1]}"),
                    unnamed=await answer("GET", "/api/model"),
                    run=await answer("POST", "/api/run", json={"name": "record", "params": given("record"),
                                                              "devices": [b.ids[0]]}),
                    battery=await answer("GET", f"/api/battery?device={b.ids[1]}"),
                    bonds=await answer("POST", "/api/clear_bonds", json={"device": b.ids[1]}),
                    update=await answer("POST", "/api/update/start", json={"device": b.ids[1], "what": "firmware"}),
                    check=await answer("POST", "/api/update/check", json={}))
                await b.until(lambda: b.heard(out["run"][1]["run"], "elapsed"))
                out["marker"] = await answer("POST", "/api/marker", json={"name": "pressed"})
                out["stopped"] = await answer("POST", "/api/stop", json={"run": out["run"][1]["run"]})
                await b.finish()
                ws = await client.ws_connect("/ws", headers=here)
                out["ws"] = json.loads((await ws.receive()).data)
                await ws.close()
                return out
        out = run(go())
    assert out["status"][0] == 200 and [x["device"] for x in out["status"][1]["linked"]] == b.ids
    assert out["stop"] == (200, {"ok": False, "reason": "nothing running"})
    assert out["disconnect"][0] == 400 and b.ids[0] in out["disconnect"][1]
    assert out["model"][0] == 200 and out["model"][1]["supported"] is True
    assert out["unnamed"][0] == 400
    assert out["run"][0] == 200 and out["run"][1]["devices"] == [b.ids[0]]
    assert out["marker"][0] == 200 and out["marker"][1]["cond"] == "pressed"
    assert out["stopped"] == (200, {"ok": True, "run": out["run"][1]["run"]})
    assert out["ws"]["type"] == "status" and [x["device"] for x in out["ws"]["linked"]] == b.ids
    assert out["battery"] == (200, dict(millivolts=3920, percent=61, charger="no input"))
    assert out["bonds"] == (200, dict(cleared=True))
    assert out["update"] == (409, "Could not read what download.intomind.com offers. Press Check again."), \
        out["update"]
    assert out["check"] == (200, dict(devices=None, latest={}, error=(
        "Could not read what download.intomind.com offers: the site could not be reached. Press Check again."))), \
        out["check"]


# ------------------------------------------- every operation the device declares
#
# Each operation the library's Device offers a person is offered by the
# program, about the device a route names, and by the page, only where the
# device declares it: in its profile, or by the capability bit behind it.

def test_the_program_calls_every_operation_the_library_offers_a_person():
    """Counted by a call of the operation's name in hub.py or the
    tools. Left uncalled are only those
    the program has no use of its own for: the raw exchange every operation
    is made of, the clock exchange the session's resync makes, the epoch a
    run's recorder restarts, and the abort the library's transfer sends
    itself whenever it stops with the link up."""
    from intomind import client as C
    ops = set(re.findall(r"^    async def ([a-z][a-z0-9_]*)\(", inspect.getsource(C), re.M))
    text = "\n".join([HUB_PY, *(p.read_text() for p in sorted((ROOT / "tools").glob("*.py")))])
    called = {op for op in ops if re.search(rf"\.{op}\(", text)}
    assert len(ops) > 40, f"read {len(ops)} operations, which is too few to be the library's"
    assert ops - called <= {"command", "time_sync", "reset_epoch", "abort_transfer"}, sorted(ops - called)
    for op in ("battery", "boot_info", "clear_bonds", "pipeline_catalog", "prediction_input",
               "set_prediction_input", "set_bias", "bias_diagnostic", "transfer", "activate", "read_status"):
        assert op in called, f"the program never calls {op}"


def test_what_the_device_claims_is_listed_beside_its_profile():
    """The page offers an operation the profile has no control for, such as
    the battery and the update, by the bit behind it, so the program lists
    every capability the device claims, from both words of Device Info, in
    the protocol's order, and nothing it does not."""
    h = make_hub()
    claims = h.capabilities()["claims"]
    assert claims == [n for n in (*P.CAPABILITIES, *P.CAPABILITIES_HIGH) if h.dev.info.can(n)]
    assert {"battery_voltage", "update", "model", "pipeline"} <= set(claims) and "bias_drive" not in claims
    assert make_hub(info=device_info(capabilities=())).capabilities()["claims"] == []
    named = make_hub(info=device_info(capabilities=("leadoff",),
                                      capabilities_high=P.CAPABILITIES_HIGH["device_name"]))
    assert named.capabilities()["claims"] == ["leadoff", "device_name"]


def test_the_battery_how_the_device_started_and_its_bonds_are_each_devices_own_answers():
    """Each is about the device the route names, read from it in its own
    words, and a device that measures no battery is not asked for one."""
    with Bench(2) as b:
        async def go():
            await b.connect()
            b.devices[1].boot = P.BootInfo(1, "update", False, 9)
            return dict(
                battery=body_of(await hub.api_battery(Req(query={"device": b.ids[0]}))),
                boot=body_of(await hub.api_boot_info(Req(query={"device": b.ids[1]}))),
                unnamed=await refusal(hub.api_boot_info, Req()),
                elsewhere=await refusal(hub.api_battery, Req(query={"device": "ffffffffffffffff"})),
                bonds=body_of(await hub.api_clear_bonds(Req({"device": b.ids[1]}))))
        out = run(go())
        cleared = [d for d in b.devices if (P.OPCODES["clear_bonds"], None) in d.commands]
    assert out["battery"] == dict(millivolts=3920, percent=61, charger="no input")
    assert out["boot"] == dict(slot=1, slot_name="B", reason="update", confirmed=False, boot_count=9)
    assert out["unnamed"][0] == 400 and all(i in out["unnamed"][1] for i in b.ids), out["unnamed"]
    assert out["elsewhere"][0] == 409 and out["elsewhere"][1].startswith("ffffffffffffffff is not connected")
    assert out["bonds"] == dict(cleared=True) and cleared == [b.devices[1]]
    with held(FakeDev(info=device_info(capabilities=("leadoff",)))) as u:
        assert run(refusal(hub.api_battery, Req())) == (
            409, "this device does not report its battery: it does not claim the battery voltage capability")
        assert not any(op == P.OPCODES["get_battery"] for op, _ in u.dev.commands)
        assert body_of(run(hub.api_boot_info(Req())))["reason"] == "power on"
    before, hub.hub = hub.hub, make_program()
    try:
        assert run(refusal(hub.api_clear_bonds, Req())) == (409, "The link to the device is down.")
    finally:
        hub.hub = before


def test_what_the_model_reads_is_read_set_and_read_back_with_the_sources_the_device_offers():
    """The stream, the natural signal, or a chain of the model's own, which
    only a device that runs chains is offered. Each is read back from the
    device, and a run's device is refused: what the model reads is what its
    embeddings and outputs come from."""
    h = make_hub()
    got = run(h.prediction_input())
    assert got["source"] == "stream" and got["sources"] == ["stream", "natural", "own_chain"]
    assert got["description"].startswith("high-pass 0.5 Hz") and got["stages"][0] == dict(kind=1, name="highpass", params=[5])
    assert run(h.set_prediction_input("natural")) == dict(source="natural", stages=[], description="natural signal",
                                                         sources=got["sources"])
    own = run(h.set_prediction_input("own_chain", dict(highpass_hz=1, lowpass_hz=40, notches=[[48, 52]])))
    assert own["source"] == "own_chain" and own["description"] == "high-pass 1 Hz, notch 48 to 52 Hz, low-pass 40 Hz"
    assert (P.OPCODES["set_prediction_input"], P.encode_prediction_input("own_chain", [
        P.highpass(1), P.notch(48, 52), P.lowpass(40)])) in h.dev.commands
    for bad, words in ((("own_chain", dict(highpass_hz=0.5, lowpass_hz=400)), "nine tenths"),
                       (("own_chain", None), "described by its stages"),
                       (("synthetic", None), "the model can read the stream as it is, the natural signal or a chain of its own, "
                                               "not \"synthetic\"")):
        try:
            run(h.set_prediction_input(*bad))
        except Exception as e:
            assert words in str(e), (bad, e)
        else:
            raise AssertionError(f"{bad} was sent")
    bare = make_hub(info=device_info(capabilities=("model", "heads")))
    assert run(bare.prediction_input())["sources"] == ["stream", "natural"]
    try:
        run(bare.set_prediction_input("own_chain", dict(highpass_hz=1)))
    except RuntimeError as e:
        assert str(e) == "the model can read the stream as it is or the natural signal, not \"own_chain\"", e
    else:
        raise AssertionError("a device that runs no chain was given one for its model")
    going = hub.Run(h.hub, "record", {}, [h])
    h.hub.runs[going.id] = going
    try:
        run(h.set_prediction_input("stream"))
    except RuntimeError as e:
        assert str(e) == "record is running"
    else:
        raise AssertionError("a run's device had its model pointed elsewhere")
    finally:
        del h.hub.runs[going.id]
    with held(FakeDev(info=device_info(capabilities=("leadoff",)))):
        assert run(refusal(hub.api_set_prediction_input, Req({"source": "stream"}))) == (
            409, "this device does not run a model: it does not claim the model capability")
        assert run(refusal(hub.api_prediction_input, Req()))[0] == 409
        assert run(refusal(hub.api_set_prediction_input, Req({})))[0] == 400


def test_the_bias_is_offered_set_and_shown_only_on_a_device_that_declares_it():
    """The bias is a control of the profile on a device that drives a bias
    electrode, changed from Advanced as the profile says. The device has no
    read of it, so it is unknown until this host sets it, and a device that
    drives none is refused in the library's words with nothing sent."""
    plain = make_hub()
    assert "bias" not in plain.capabilities()["controls"]
    try:
        run(plain.configure(dict(bias="on")))
    except RuntimeError as e:
        assert str(e) == "this device does not drive a bias electrode: it does not claim the bias_drive capability"
    else:
        raise AssertionError("a device without a bias was sent one")
    assert not any(op == P.OPCODES["set_bias"] for op, _ in plain.dev.commands)
    h = make_hub(info=device_info(capabilities=FULL + ("bias_drive",)))
    assert h.capabilities()["controls"]["bias"] == dict(supported=True, tier="advanced",
                                                         options=["off", "on", "loop_open"], settable=True)
    assert h.actual_state()["bias"] is None, "a setting no read answers is unknown until it is set"
    h.live, h.dev.streaming = True, True
    assert run(h.configure(dict(bias="on"))) == dict(bias="on")
    assert h.dev.bias == "on" and h.actual_state()["bias"] == "on" and h.dev.streaming, \
        "the live view paused for the change and resumed"
    try:
        run(h.configure(dict(bias="loud")))
    except ValueError as e:
        assert str(e) == "bias mode is one of ['off', 'on', 'loop_open'], not 'loud'"
    else:
        raise AssertionError("a mode the contract does not define was sent")


def test_the_bias_output_and_the_stage_kinds_are_read_for_the_advanced_lens():
    h = make_hub(info=device_info(capabilities=FULL + ("bias_drive",)))
    assert run(h.bias_diagnostic()) == dict(mean_mv=12, sd_mv=3, min_mv=5, max_mv=20)
    kinds = run(h.pipeline_catalog())
    assert [k["name"] for k in kinds] == ["highpass", "lowpass", "notch"]
    assert kinds[2] == {"kind": 3, "class": "map", "params": 2, "max_instances": 8, "name": "notch"}
    with held(FakeDev(info=device_info(capabilities=("leadoff",)))) as u:
        assert run(refusal(hub.api_bias_diagnostic, Req())) == (
            409, "this device does not drive a bias electrode: it does not claim the bias electrode capability")
        assert run(refusal(hub.api_pipeline_catalog, Req())) == (
            409, "this device does not run a processing chain: it does not claim the processing chain capability")
        assert u.dev.commands == []


def site(firmware="1.4.7", model="1122334455667788", **files) -> dict:
    """What a release puts on the update site, by path, as the download
    repository's build puts it: `devices.json` listing the stand-in's
    hardware, 1.2.0, under the folder `one`, `one/latest.json` naming the
    firmware and the model by its name and its id, the firmware in the
    folder of its version, one file for each copy, and the model in the
    folder of its name, with no heads. Firmware 1.4.7 is newer than the
    stand-in's 1.4.6, and the model's id is the one it runs. `files`
    replaces any of them by path."""
    folder = "one/fw/" + firmware.replace(".", "-")
    out = {"devices.json": json.dumps({"devices": [{"name": "IntoMind One", "folder": "one",
                                                    "hardware": ["1.2.0"]}]}).encode(),
           "one/latest.json": json.dumps({"firmware": firmware, "model": {"name": "Mu 171K", "id": model}}).encode(),
           f"{folder}/app-a.imup": envelope("app", 0, body=12000),
           f"{folder}/app-b.imup": envelope("app", 1, body=12000),
           "model/mu-171k/weights.imup": envelope("weights")}
    out.update(files)
    return out


class update_source:
    """The update source set to `address`, its files served from `files` by
    their path on the site, a path it does not hold answered 404, and every
    address fetched kept in `fetched`, put back after."""

    def __init__(self, files, address="https://updates.example/release"):
        self.files, self.address, self.fetched = files, address, []

    def __enter__(self):
        async def fetch(url, timeout=hub.FETCH_S):
            self.fetched.append(url)
            path = url[len(self.address) + 1:]
            if path not in self.files:
                raise hub.SiteError("site.status", status=404)
            return self.files[path]
        self.saved = hub.UPDATE_SOURCE, hub.fetch_image
        hub.UPDATE_SOURCE, hub.fetch_image = self.address, fetch
        return self

    def __exit__(self, *exc):
        hub.UPDATE_SOURCE, hub.fetch_image = self.saved


def test_what_download_intomind_com_offers_is_read_as_a_device_connects_and_nothing_else_is_fetched():
    """The update site is download.intomind.com. What it offers is read as
    a device that takes updates connects: its devices.json, then the
    latest.json of the folder it names for the device's hardware, then the
    heads.json of the model the device runs, which is the model that
    folder offers. No file is fetched until a press. The device's status
    carries the firmware and model it runs, what the site offers, and what
    of that differs: here the firmware, and not the model, which the device
    already runs. The model has no heads, so none are offered, and nothing
    is said of it."""
    assert hub.UPDATE_SOURCE == "https://download.intomind.com"
    assert (hub.DEVICES, hub.LATEST, hub.HEADS) == ("devices.json", "latest.json", "heads.json")
    with update_source(site(), address=hub.UPDATE_SOURCE) as source:
        with Bench(1) as b:
            async def go():
                await b.connect()
                await b.until(lambda: len(source.fetched) == 3)
                for _ in range(20):
                    await asyncio.sleep(0)
                return b.unit(0).status()["update"]
            status = run(go())
    assert status == dict(source="https://download.intomind.com",
                          latest=dict(firmware="1.4.7", model=dict(name="Mu 171K", id="1122334455667788")),
                          latest_error=None, offered=True, product="IntoMind One",
                          installed=dict(firmware="1.4.6", model="1122334455667788", model_runs=True),
                          firmware="available", model=None, model_needs=None, model_name="Mu 171K", unfinished=False,
                          running=False,
                          what=None, said=None, percent=None, head_note=False, heads=[]), status
    assert source.fetched == ["https://download.intomind.com/devices.json", "https://download.intomind.com/one/latest.json",
                              "https://download.intomind.com/model/mu-171k/heads.json"], source.fetched
    # A device that takes no update asks the site nothing.
    with update_source(site(), address=hub.UPDATE_SOURCE) as source:
        with Bench(1, make=lambda info: FakeDev(info=device_info(device_id=info.device_id,
                                                                 capabilities=("leadoff",)))) as b:
            async def bare():
                await b.connect()
                for _ in range(50):
                    await asyncio.sleep(0)
                return b.unit(0).status()["update"]
            assert run(bare()) is None
    assert source.fetched == []
    # With no source, nothing is offered and the update is refused in words,
    # the words the panel shows, and the page alone has the same.
    assert hub.NO_UPDATE_SOURCE == "No update source is set."
    assert HUB_HTML.count("NO_UPDATE_SOURCE='No update source is set.';") == 2
    saved, hub.UPDATE_SOURCE = hub.UPDATE_SOURCE, ""
    try:
        h = make_hub()
        u = h.status()["update"]
        assert u["source"] is None and u["latest"] is None and u["firmware"] == "plain" and not u["running"], u
        h.live = True
        panel = _operations(h)["update"]
        assert panel["source"]["text"] == hub.NO_UPDATE_SOURCE and "warn" in panel["source"]["className"], panel
        assert panel["check_hidden"] and panel["app_hidden"] and panel["now"] == "Firmware 1.4.6.", panel
        asked = len(h.dev.commands)
        with held(h.dev):
            assert run(refusal(hub.api_update_start, Req({"what": "firmware"}))) == (409, hub.NO_UPDATE_SOURCE)
            assert run(refusal(hub.api_update_start, Req({})))[0] == 400
        assert len(h.dev.commands) == asked
    finally:
        hub.UPDATE_SOURCE = saved


def test_a_site_that_cannot_be_read_is_said_and_nothing_is_offered_until_it_is_read():
    """What the site offers cannot be read when it cannot be reached, when
    it answers with anything but the file, or when the file cannot be read
    or names no firmware version or no model with a name and an id, for
    the site's list of devices and for what the device's folder offers. A
    site that answered with a status or could not be reached is said with
    that reason, and a file that cannot be read or is incomplete is said
    with none, since its cause is not known here. Nothing is offered, an
    update is refused in words before anything is fetched, and Check again
    reads it once more."""
    h = make_hub()
    run(h.read_model_id())
    assert run(h.hub.check_latest()) == dict(devices=None, latest={}, error=(
        "Could not read what download.intomind.com offers: the site could not be reached. Press Check again."))
    u = h.status()["update"]
    assert u["latest"] is None and u["firmware"] == "plain" and u["latest_error"].startswith("Could not read") \
        and u["offered"] is None, u
    with held(h.dev):
        # The program the routes answer from reads the site, as it does when
        # a device connects.
        run(hub.hub.check_latest())
        assert run(refusal(hub.api_update_start, Req({"what": "firmware"}))) == (
            409, "Could not read what download.intomind.com offers. Press Check again.")
    assert h.dev.commands == []
    plain = "Could not read what updates.example/release offers. Press Check again."
    listed = site()["devices.json"]
    one = [dict(name="IntoMind One", folder="one", hardware=["1.2.0"])]
    for files, said in (({}, "Could not read what updates.example/release offers: the site answered 404. Press Check again."),
                        ({"devices.json": listed},
                         "Could not read what updates.example/release offers: the site answered 404. Press Check again."),
                        ({"devices.json": b"<html>not here</html>"}, plain),
                        ({"devices.json": b'{"devices": [{"name": "IntoMind One", "folder": "One", "hardware": ["1.2.0"]}]}'},
                         plain),
                        ({"devices.json": listed, "one/latest.json": b"<html>not here</html>"}, plain),
                        ({"devices.json": listed, "one/latest.json": b'{"firmware": "1.4", "model": {"name": "Mu 171K", "id": "e2f9"}}'}, plain),
                        # A firmware version that is not text, as the page alone refuses it.
                        ({"devices.json": listed, "one/latest.json": b'{"firmware": ["1.4.7"], "model": {"name": "Mu 171K", "id": "1122334455667788"}}'},
                         plain),
                        # NaN and Infinity are not JSON, and the page alone cannot read them.
                        ({"devices.json": listed, "one/latest.json": b'{"firmware": "1.4.7", "model": {"name": "Mu 171K", "id": "1122334455667788"}, "size": NaN}'},
                         plain),
                        ({"devices.json": listed, "one/latest.json": b'{"firmware": "1.4.7", "model": {"name": "Mu 171K", "id": "1122334455667788"}, "size": -Infinity}'},
                         plain),
                        # Digits other than 0 to 9 make no version, as the page alone reads one.
                        ({"devices.json": listed, "one/latest.json": '{"firmware": "١.٤.٧", "model": {"name": "Mu 171K", "id": "1122334455667788"}}'.encode()},
                         plain),
                        ({"devices.json": listed, "one/latest.json": b'{"firmware": "1.4.7", "model": {"name": "Mu 171K"}}'}, plain)):
        with update_source(files):
            got = run(h.hub.check_latest())
            assert got == dict(devices=one if "one/latest.json" in files or "devices.json" in files and files["devices.json"] == listed
                               else None, latest={}, error=said), (files, got)
            u = h.status()["update"]
            assert u["latest"] is None and u["latest_error"] == said and u["firmware"] == "plain", (files, u)
    # A byte order mark at the start is ignored, as the page alone ignores it.
    offered = dict(devices=one, latest=dict(one=dict(firmware="1.4.7", model=dict(name="Mu 171K", id="1122334455667788"))),
                   error=None)
    with update_source(site(**{"one/latest.json": b"\xef\xbb\xbf" + site()["one/latest.json"],
                               "devices.json": b"\xef\xbb\xbf" + site()["devices.json"]})):
        assert run(h.hub.check_latest()) == offered
    with update_source(site()):
        assert run(h.hub.check_latest()) == offered
    assert h.status()["update"]["firmware"] == "available"
    assert any(m.get("type") == "status" for m in h.emitted), "what the site offers was not said to the page"


def test_only_what_differs_from_the_device_s_own_is_offered():
    """Firmware the device already runs, or one older than it, is offered
    nothing, and a press for it is refused in words before anything is
    fetched or sent."""
    with update_source(site(firmware="1.4.6")) as source:
        h = make_hub()
        run(h.read_model_id())
        run(h.hub.check_latest())
        assert h.status()["update"]["firmware"] == "current"
        with held(h.dev):
            run(hub.hub.check_latest())
            assert run(refusal(hub.api_update_start, Req({"what": "firmware"}))) == (
                409, "the device already runs firmware 1.4.6, and the newest updates.example/release offers is 1.4.6")
    # The first device read its model, which is the one the site offers,
    # so its heads were read too. The second, held anew, has not read it.
    at = "https://updates.example/release/"
    assert source.fetched == [at + "devices.json", at + "one/latest.json", at + "model/mu-171k/heads.json",
                              at + "devices.json", at + "one/latest.json"] and h.dev.commands == [], source.fetched
    with update_source(site(firmware="1.4.2")):
        old = make_hub()
        run(old.hub.check_latest())
        assert old.status()["update"]["firmware"] == "newer"


def test_the_program_keeps_the_update_s_times_as_the_page_alone_does():
    """A fetch gives up after 60 seconds, the link has 15 seconds to drop
    after ACTIVATE and the boot information is then waited for 3, and the
    device is connected again after waits doubling from 1 second to 8 for
    60 seconds: the same in the program and in the page alone. Each keeps
    its devices' clocks fresh with its library's own loop."""
    alone = re.search(r"const TIMES=\{fetch:(\d+),drop:(\d+),boot:(\d+),first:(\d+),longest:(\d+),listen:(\d+),"
                      r"limit:(\d+),", HUB_HTML)
    assert alone, "the page alone keeps no TIMES"
    fetch, drop, boot, first, longest, listen, limit = map(int, alone.groups())
    assert (hub.FETCH_S, hub.DROP_WAIT_S, hub.BOOT_WAIT_S) == (fetch, drop, boot) == (60, 15, 3)
    assert hub.RECONNECT_S == dict(first=first, longest=longest, listen=listen, limit=limit) == \
        dict(first=1, longest=8, listen=15, limit=60)
    assert hub.BATTERY_FLOOR == 5 and "const BATTERY_FLOOR=5;" in HUB_HTML
    assert HUB_PY.count("asyncio.create_task(self.session.resync_loop())") == 1
    assert "if(!resyncing){resyncing=true;chain.resyncLoop().catch(()=>{})}" in HUB_HTML


def test_the_plugged_in_stop_is_a_state_of_its_own_until_the_cable_is_out():
    """A device that stops its stream because USB power appeared, or refuses
    one for it, is plugged in, and says so, until its status says the cable
    is out. Then its live view starts again by itself and that is said, as
    the page does with no program behind it."""
    from intomind.client import Refused
    saved, hub.UNPLUG_POLL_S = hub.UNPLUG_POLL_S, 0
    try:
        h = make_hub()
        h.live, h.dev.streaming = True, True

        async def go():
            h.dev.usb, h.dev.streaming = True, False
            await h._usb_stopped()
            seen = [h.state_name(), h.status()["state"]]
            for _ in range(20):
                await asyncio.sleep(0)
            seen.append(h.state_name())
            h.dev.usb = False
            for _ in range(500):
                await asyncio.sleep(0)
                if h.live:
                    break
            return seen
        seen = run(go())
        assert seen == ["plugged in", "plugged in", "plugged in"], seen
        assert h.live and h.dev.streaming and h.state_name() == "streaming" and not h.plugged
        assert {"type": "note", "text": hub.CABLE_OUT, "device": h.id} in h.emitted
        # Connected while plugged in: the start is refused, and the state says why.
        h2 = make_hub()

        async def refuse(samples_per_packet=25):
            raise Refused(0x01, 7)
        h2.dev.start = refuse

        async def connect_plugged():
            try:
                await h2.set_live(True)
            except RuntimeError:
                pass
            return h2.state_name()
        assert run(connect_plugged()) == "plugged in"
    finally:
        hub.UNPLUG_POLL_S = saved


def test_a_device_plugged_in_is_not_asked_its_status_while_it_takes_an_update():
    """The status of a device plugged in with its stream stopped for it is
    read every second, and not while it takes an update, which holds it
    from the press to the end. Once the update ends its status is read
    again, and once the cable is out its live view starts again."""
    from types import SimpleNamespace
    saved, hub.UNPLUG_POLL_S = hub.UNPLUG_POLL_S, 0
    try:
        h = make_hub()
        h.live, h.dev.streaming = True, True
        reads = []
        status = h.dev.read_status

        async def read_status():
            reads.append(h.updating)
            return await status()
        h.dev.read_status = read_status

        async def go():
            h.hub._loop = asyncio.get_running_loop()
            h.dev.usb, h.dev.streaming = True, False
            await h._usb_stopped()
            for _ in range(20):
                await asyncio.sleep(0)
            plugged = len(reads)
            h.hub.updates[h.id] = SimpleNamespace(running=True, phase="updating", what="firmware",
                                                  said=None, percent=None, head_note=False)
            for _ in range(50):
                await asyncio.sleep(0)
            during = len(reads)
            h.hub.updates[h.id].running = False
            h.dev.usb = False
            for _ in range(500):
                await asyncio.sleep(0)
                if h.live:
                    break
            return plugged, during
        plugged, during = run(go())
        assert plugged > 0, "the status of a device plugged in was not read"
        assert True not in reads and during == plugged, f"the status was read {reads.count(True)} times during an update"
        assert len(reads) > during, "the status was not read again after the update"
        assert h.live and h.dev.streaming and not h.plugged, "the live view did not start once the cable was out"
    finally:
        hub.UNPLUG_POLL_S = saved


def _reported(percent, usb=False):
    """The library's `Status` as a read of the device's status gives it, its
    battery level `percent`, or None for a device that reports none."""
    return P.Status(streaming=not usb, mode="normal", gain=12, sample_rate_hz=500,
                    charger="charging" if usb else "no input", battery_percent=percent, leadoff=0,
                    usb_present=usb, buffer_high_watermark=False, dropped_total=0, buffer_fill=0)


def test_each_devices_status_gives_the_battery_its_own_status_last_reported():
    """Each device's entry in the status gives `battery_percent`, the
    battery level the device's own status last reported, as the library
    holds it from its latest read of the status: None until one is read,
    for a device that reports none, and while its link is down. Nothing is
    asked of the device for it. The page shows each device's own between
    its light and its name. Plugged in, the status is read every second, as
    it was before, and a level that changed is in the status sent then."""
    u = make_hub()
    h = u.hub
    entry = lambda unit: next(x for x in h.status()["linked"] if x["device"] == unit.id)
    assert entry(u)["battery_percent"] is None
    asked = list(u.dev.commands)
    run(u.dev.read_status())
    assert entry(u)["battery_percent"] == 61 and u.status()["battery_percent"] == 61
    second = attach(h, FakeDev(info=device_info(device_id="66778899aabbcc")))
    second.dev.battery_percent = 8
    run(second.dev.read_status())
    st = json.loads(json.dumps(h.status(), default=str))
    assert [x["battery_percent"] for x in st["linked"]] == [61, 8], st["linked"]
    routes = {**PAGE_ROUTES, "/api/experiments": [dict(name="baseline", doc="d", params=[], enforced={}, prereg={})],
              "/api/run": {"ok": True, "run": "r1"}}
    out = render_page({"scenario": "units", "link": "server", "routes": routes, "statuses": [st], "experiment": "baseline"})
    assert [t["parts"] for t in out["tabs"]] == [["led", "batt", "name"]] * 2, out["tabs"]
    assert [t["battery"]["label"] for t in out["tabs"]] == ["battery 61%", "battery 8%"], out["tabs"]
    u.dev.status = _reported(None)
    assert entry(u)["battery_percent"] is None
    u.dev.status, u.dev.connected = _reported(60), False
    assert entry(u)["battery_percent"] is None and entry(second)["battery_percent"] == 8
    assert u.dev.commands == asked and second.dev.commands == [], (u.dev.commands, second.dev.commands)
    saved, hub.UNPLUG_POLL_S = hub.UNPLUG_POLL_S, 0
    try:
        p = make_hub()
        p.live, p.dev.streaming = True, True
        levels = iter(range(40, 100))

        async def read_status():
            p.dev.status = _reported(next(levels), usb=True)
            return p.dev.status
        p.dev.read_status = read_status

        async def go():
            p.dev.usb, p.dev.streaming = True, False
            await p._usb_stopped()
            for _ in range(60):
                await asyncio.sleep(0)
            p.plugged = False
        run(go())
        said = [x["battery_percent"] for m in p.emitted if m.get("type") == "status" for x in m["linked"]
                if x["battery_percent"] is not None]
        assert {40, 41, 42} <= set(said) and said == sorted(said), said
    finally:
        hub.UNPLUG_POLL_S = saved



def test_the_program_reads_each_devices_battery_on_a_timer_of_its_own_and_never_during_an_update_or_a_recording():
    """The program reads the status of each connected device on a timer of
    its own, at least once a minute, so the level in its status follows the
    device's own with no reconnect and no change of a setting. A device
    taking an update is not read, so nothing but the update reaches it, and
    neither is one that records."""
    from types import SimpleNamespace
    assert hub.BATTERY_READ_S <= 60
    saved, hub.BATTERY_READ_S = hub.BATTERY_READ_S, 0
    try:
        u = make_hub()
        h = u.hub
        reads = []
        status = u.dev.read_status

        async def read_status():
            reads.append((u.updating, u.run is not None))
            return await status()
        u.dev.read_status = read_status

        async def go():
            async def ticks():
                for _ in range(20):
                    await asyncio.sleep(0)
            task = asyncio.create_task(h.read_levels())
            await ticks()
            first = [x["battery_percent"] for x in h.status()["linked"]]
            u.dev.battery_percent = 58
            await ticks()
            said = [x["battery_percent"] for m in h.emitted if m.get("type") == "status" for x in m["linked"]]
            n0 = len(reads)
            h.updates[u.id] = SimpleNamespace(running=True, phase="updating", what="firmware",
                                              said=None, percent=None, head_note=False)
            await ticks()
            in_update = len(reads) - n0
            h.updates[u.id].running = False
            h.runs["r"] = SimpleNamespace(units=[u])
            n1 = len(reads)
            await ticks()
            in_run = len(reads) - n1
            del h.runs["r"]
            task.cancel()
            return first, said, in_update, in_run
        first, said, in_update, in_run = run(go())
        assert first == [61] and said[-1:] == [58], (first, said)
        assert in_update == 0 and in_run == 0 and not any(a or b for a, b in reads), (in_update, in_run, reads)
    finally:
        hub.BATTERY_READ_S = saved


def test_a_stand_in_device_reports_one_battery_level_in_its_status_and_when_its_battery_is_read():
    """A real device reports one battery level both ways, and so does the
    stand-in the tests make of one."""
    dev = FakeDev(info=device_info())
    for level in (61, 100, 8):
        dev.battery_percent = level
        assert run(dev.read_status()).battery_percent == run(dev.battery()).percent == level, level


# ---- the page: each operation where the device declares it, naming the device

def _program_status(h):
    """The status the program sends, as the page receives it."""
    return json.loads(json.dumps(h.hub.status(), default=str))


def _answers(h, **more):
    """What the program answers about `h`'s device, for the page."""
    routes = {**PAGE_ROUTES, "/api/model": run(h.model()), "/api/config": {"applied": {}},
              "/api/boot_info": run(h.boot_info()), "/api/clear_bonds": {"cleared": True}}
    if h.dev.can("battery_voltage"):
        routes["/api/battery"] = run(h.battery())
    if h.dev.can("model"):
        routes["/api/prediction_input"] = run(h.prediction_input())
    if h.dev.can("pipeline"):
        routes["/api/pipeline_catalog"] = run(h.pipeline_catalog())
    if h.dev.can("bias_drive"):
        routes["/api/bias_diagnostic"] = run(h.bias_diagnostic())
    routes.update(more)
    return routes


def _operations(h, tier="basic", press=(), statuses=None, **more):
    return render_page({"scenario": "operations", "tier": tier, "routes": _answers(h, **more),
                        "statuses": statuses or [_program_status(h)], "press": list(press)})


def _rows(html):
    return dict(re.findall(r"<span class=k>(.*?)</span><span class=v>(.*?)</span>", html))


def test_the_device_panel_shows_the_battery_and_how_it_started_and_forgets_other_computers_only_when_asked():
    """Read for the device shown, from the program, the battery only on a
    device that measures one, and Forget other computers asks first in
    words that say what it does, naming the device, and names it in the
    request."""
    h = make_hub()
    h.live = True
    out = _operations(h, tier="advanced", press=["bonds", "again"])
    rows = _rows(out["reads"]["html"])
    assert rows == {"Battery": "3.92 V, 61%, not charging", "Firmware slot": "A, confirmed",
                    "Why it started": "power on", "Times started": "6"}, rows
    assert _rows(out["devinfo"]["html"])["State"] == "Streaming"
    assert not out["acts_hidden"] and not out["bonds_note_hidden"]
    assert h.capabilities()["operations"] == ["boot_info", "clear_bonds"]
    assert "Each other computer has to pair again before it can connect" in HUB_HTML
    bonds = out["presses"]["bonds"]
    assert bonds["confirms"] == [f"Forget every computer paired with {h.dev.name} except this one? Each of them has to "
                                 f"pair again before it can connect, and {h.dev.name} forgets them when this computer "
                                 "next lets it go."], bonds["confirms"]
    assert [(c["url"], json.loads(c["body"])) for c in bonds["fetches"]] == [("/api/clear_bonds", {"device": h.id})]
    again = [c["url"] for c in out["presses"]["again"]["fetches"]]
    assert again == [f"/api/battery?device={h.id}", f"/api/boot_info?device={h.id}"], again
    asked = [c["url"].split("?")[0] for c in out["fetches"]]
    assert asked.count("/api/battery") == 2 and asked.count("/api/boot_info") == 2
    # A device that measures no battery is not asked for one, and one on
    # trial says what that means.
    bare = make_hub(info=device_info(capabilities=("leadoff", "update")))
    bare.dev.boot = P.BootInfo(1, "rollback", False, 12)
    out = _operations(bare, tier="advanced")
    rows = _rows(out["reads"]["html"])
    assert "Battery" not in rows and not any(c["url"].startswith("/api/battery") for c in out["fetches"])
    assert rows["Firmware slot"].startswith("B, on trial") and rows["Why it started"] == "a rollback to the image it ran before"


def test_every_refusal_of_an_update_the_protocol_defines_is_said_in_a_plain_sentence():
    """A person reads the device's reason for refusing an update in a plain
    sentence of its own, never as the library's short verdict: every verdict
    the protocol defines, on an image and on a head, each said of what was
    refused, and every refusal status of the update service, for starting a
    transfer, a progress check, the image, the head and activating it.
    tests/refusals.json holds each, and tests/browser_link.mjs holds the
    page alone to the same file."""
    verdicts = {v for k, v in P.VERIFY_RESULTS.items() if k}
    statuses = {v for k, v in P.UPDATE_STATUS.items() if k}
    assert verdicts <= set(hub.IMAGE_WORDS) and statuses == set(hub.UPDATE_STATUS_WORDS)
    assert verdicts <= set(hub.HEAD_WORDS)
    cases = {c["text"]: c["words"] for c in json.loads((ROOT / "tests" / "refusals.json").read_text())}
    for v in verdicts:
        text = f"the device refused the image: {v}"
        assert cases.get(text) == hub.said(RuntimeError(text)) and not cases[text].endswith(f": {v}"), (text, cases.get(text))
        text = f"the device refused the head: {v}"
        assert cases.get(text) == hub.said(RuntimeError(text)) and not cases[text].endswith(f": {v}"), (text, cases.get(text))
        assert "the head" in cases[text] and "image" not in cases[text], (text, cases[text])
    for st in statuses:
        text = f"the device refused the head: {st}"
        assert "image" not in hub.said(RuntimeError(text)), (text, hub.said(RuntimeError(text)))
    for st in statuses:
        said = [w for t, w in cases.items() if t.endswith(f": {st}") and t.startswith("the device refused")]
        assert said and not any(w.endswith(f": {st}") for w in said), (st, said)
    for act in ("to start the transfer", "a progress check", "to activate the image"):
        assert hub.said(RuntimeError(f"the device refused {act}: busy")) == (
            f"the device refused {act} because the device is streaming or another transfer is under way")


def test_a_head_the_device_refuses_is_refused_in_words_saying_why_of_the_head():
    """A head the device refuses at the end of its transfer, which the
    library calls the head in its refusal, comes back from the upload as a
    409 that says in a plain sentence why the device refused the head."""
    with Bench(1) as b:
        async def go():
            await b.connect()
            u = b.unit(0)

            async def refused(blob, slot, select=False):
                raise RuntimeError(f"the device refused the head: {P.VERIFY_RESULTS[8]}")
            u.dev.upload_head = refused
            return await refusal(hub.api_head_upload, Req({"head": "494d4844", "slot": 1}))
        out = run(go())
    assert out == (409, "the device refused the head because the head's dimensions do not fit this device"), out


def test_the_advanced_lens_holds_the_diagnostics_each_where_the_device_declares_it():
    """The Advanced lens is a column only Advanced shows, and in it each
    diagnostic appears only on a device that declares it, read on a press
    that names the device."""
    assert 'class="setcol tier-adv" id=diagCol hidden' in HUB_HTML
    diag = HUB_HTML[HUB_HTML.index("id=diagCol"):HUB_HTML.index("id=modelCol")]
    for box in ("id=regBox", "id=biasBox", "id=catalogBox"):
        assert box in diag, box
    assert "tier-int\" id=regCol" not in HUB_HTML, "the registers are a diagnostic, in the Advanced lens"
    h = make_hub()
    h.live = True
    out = _operations(h, tier="advanced", press=["catalog"])
    assert out["diag"] == dict(col_hidden=False, reg_hidden=False, bias_hidden=True, catalog_hidden=False)
    assert [c["url"] for c in out["presses"]["catalog"]["fetches"]] == [f"/api/pipeline_catalog?device={h.id}"]
    assert _rows(out["catalog"]["html"])["notch"] == "kind 3, map, 2 parameters, up to 8 in a chain"
    biased = make_hub(info=device_info(capabilities=FULL + ("bias_drive",)))
    biased.live = True
    out = _operations(biased, tier="advanced", press=["bias"])
    assert out["diag"]["bias_hidden"] is False and out["bias_err"] == ""
    assert _rows(out["bias"]["html"]) == {"mean": "12 mV", "spread": "3 mV", "lowest": "5 mV", "highest": "20 mV"}
    assert [c["url"] for c in out["presses"]["bias"]["fetches"]] == [f"/api/bias_diagnostic?device={biased.id}"]
    none = make_hub(info=device_info(capabilities=("leadoff",)))
    assert _operations(none, tier="advanced")["diag"]["col_hidden"] is True


def test_the_bias_is_rendered_from_the_profile_and_changed_in_advanced():
    biased = make_hub(info=device_info(capabilities=FULL + ("bias_drive",)))
    biased.live = True
    adv = _operations(biased, tier="advanced")["devcfg"]["html"]
    assert '<select data-k="bias"><option value="" selected disabled>unknown</option>' in adv
    assert '<option value="loop_open" >loop open</option>' in adv
    assert "The bias is off at power on" in adv
    for tier in ("basic", "intermediate"):
        cfg = _operations(biased, tier=tier)["devcfg"]["html"]
        assert 'data-k="bias"' not in cfg and "<span class=k>Bias</span>" not in cfg, tier
    assert "Bias" not in _operations(make_hub(), tier="advanced")["devcfg"]["html"]


def test_what_the_model_reads_renders_from_the_program_and_is_changed_from_intermediate():
    """Stated and changed from Intermediate, from the device's answer, with
    the sources the program lists: the stream as it is and the natural
    signal from Intermediate, and a chain of the model's own, applied with
    its stages, in Advanced. Each change names the device shown."""
    h = make_hub()
    h.live = True
    run(h.read_model_id())
    middle = _operations(h, tier="intermediate")["pin"]
    assert middle["hidden"] is False and re.findall(r'value="([^"]+)"', middle["options"]) == ["stream", "natural"]
    out = _operations(h, tier="advanced", press=["natural", "own"])
    pin = out["pin"]
    assert pin["hidden"] is False and pin["chain_hidden"] is True
    assert _rows(pin["now"])["Model reads"].startswith("the stream, as it is, high-pass 0.5 Hz")
    assert re.findall(r'value="([^"]+)"', pin["options"]) == ["stream", "natural", "own_chain"]
    natural = out["presses"]["natural"]["fetches"]
    assert [(c["url"], json.loads(c["body"])) for c in natural] == [("/api/prediction_input", {"device": h.id, "source": "natural"})]
    assert out["presses"]["own_open"]["fetches"] == [] and out["pin_chain_open"] is True
    own = out["presses"]["own"]["fetches"]
    assert [json.loads(c["body"]) for c in own] == [{"device": h.id, "source": "own_chain",
                                                     "chain": {"highpass_hz": 1, "lowpass_hz": 40, "notches": [[48, 52]]}}]
    assert 'id=pinBox class=tier-int' in HUB_HTML and 'id=pinChain class=tier-adv' in HUB_HTML, \
        "what the model reads is stated from Intermediate, and a chain of its own in Advanced"
    # A device with no model has no such panel and is never asked.
    bare = make_hub(info=device_info(capabilities=("leadoff",)))
    out = _operations(bare)
    assert out["pin"]["hidden"] is True and not any(c["url"].startswith("/api/prediction_input") for c in out["fetches"])


def test_every_device_state_is_shown_the_plugged_in_stop_and_the_test_and_synthetic_signals_among_them():
    """In the device panel, in the device's tab and its light, and on its
    trace: plugged in, which says to unplug it, and a signal that is not
    the electrodes, which the trace says beside the device's name."""
    h = make_hub()
    h.live, h.plugged = False, True
    out = _operations(h)
    state = _rows(out["devinfo"]["html"])["State"]
    assert state == "Plugged in, so stopped: it does not record on USB power. Unplug it to record.", state
    assert out["tabs"][0]["led"] == "led amber" and out["tabs"][0]["title"] == state
    assert out["traces"] == [f"{h.dev.name} (plugged in)"] and out["led"] == dict(text=f"{h.dev.name} plugged in",
                                                                                 className="led amber")
    for mode, words in (("synthetic", "a synthetic signal"), ("test", "the test signal"), ("short", "shorted inputs")):
        s = make_hub(config=dict(gain=12, rate_sps=500, mode=mode, leadoff=False))
        s.live = True
        out = _operations(s)
        assert _rows(out["devinfo"]["html"])["State"] == f"Streaming {words}"
        assert out["traces"] == [f"{s.dev.name} ({words})"] and "hidden" not in out["source_note"]["className"]
    gone = make_hub()
    gone.dev.connected = False
    gone.why = "The link to the device dropped"
    out = _operations(gone)
    assert _rows(out["devinfo"]["html"])["State"] == gone.why
    assert out["update"]["col_hidden"] is True and out["acts_hidden"] is True


def test_the_page_reaches_its_own_origin_and_the_update_site_alone_and_names_the_site_the_program_names():
    """The update is the one place the page may reach beyond its own origin
    but the address reports of an issue go to: the policy names its own
    origin, the update site's and that address, and the page and
    the program name the same site and the same files of what it offers:
    its list of devices, what a device's folder offers, and a model's
    heads."""
    assert "const UPDATE_SOURCE='https://download.intomind.com';" in HUB_HTML
    assert hub.UPDATE_SOURCE == "https://download.intomind.com"
    m = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', HUB_HTML)
    assert "connect-src 'self' https://download.intomind.com https://feedback.intomind.com;" in m.group(1)
    assert "updateSource:UPDATE_SOURCE" in HUB_HTML, "the browser link is not handed the page's address"
    assert "const DEVICES='devices.json', LATEST='latest.json', HEADS='heads.json';" in HUB_HTML
    assert (hub.DEVICES, hub.LATEST, hub.HEADS) == ("devices.json", "latest.json", "heads.json")


def test_a_page_port_already_taken_stops_the_program_with_a_plain_sentence():
    """Another program on the page's port stops the program as it starts,
    with a sentence saying what is wrong and what to do, in place of the
    operating system's "[Errno 98]" and a traceback."""
    import socket
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen()
    port = taken.getsockname()[1]
    try:
        async def go():
            runner = hub.web.AppRunner(hub.web.Application())
            await runner.setup()
            try:
                await hub.serve_page(runner, port)
            except SystemExit as e:
                return str(e)
        said = run(go())
    finally:
        taken.close()
    assert said == (f"another program is already using port {port}, where the Command Center serves its page. "
                    "Close that program, or the Command Center already running, and start it again"), said
    assert "Errno" not in said
    assert "await serve_page(runner)" in inspect.getsource(hub.main)


def test_the_program_refuses_to_start_on_a_library_older_than_the_one_it_needs():
    """The program needs the intomind library 1.4.5 or later, and the
    README's install line asks for it. Started on an older library, the
    program says so in two sentences and ends with a status that is not 0,
    before it sets anything up. Its numbers are compared: a version whose
    numbers are above the needed ones is new enough whatever follows them,
    one whose numbers equal them and that marks a release before them, as
    1.4.5rc1 does, is older, and one that states no numbers counts as
    older."""
    import os
    needed = "1.4.5"
    words = "The Command Center needs the intomind library " + needed + " or later. This computer has {}."
    assert hub.LIBRARY_NEEDED == needed
    for older in ("1.4.3", "1.3.9", "0.9.12", "1.4", "1.4.5rc1", "1.4.5a1", "1.4.5b2", "1.4.5.dev0", "1.4.3.post1",
                  "unknown"):
        assert hub.library_too_old(older) == words.format(older), older
    for none in (None, ""):
        assert hub.library_too_old(none) == words.format("one that states no version"), none
    for fine in (needed, "1.4.10", "1.10.0", "2.0.0", "1.4.6rc1", "1.4.6.dev1", "1.5", "1.4.5.post1"):
        assert hub.library_too_old(fine) is None, fine
    readme = (ROOT / "README.md").read_text()
    assert "    pip install 'intomind[analysis]>=" + needed + "' aiohttp\n" in readme
    assert "The program needs the intomind library " + needed + " or later." in readme
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cc_library_"))
    try:
        (tmp / "intomind").mkdir()
        (tmp / "intomind" / "__init__.py").write_text('__version__ = "1.4.3"\n')
        r = subprocess.run([sys.executable, str(ROOT / "hub.py")], env={**os.environ, "PYTHONPATH": str(tmp)},
                           cwd=tmp, capture_output=True, text=True, timeout=60)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    assert r.returncode != 0 and r.stderr == words.format("1.4.3") + "\n" and r.stdout == "", \
        (r.returncode, r.stdout, r.stderr)


def test_the_operating_systems_common_errors_are_said_in_plain_sentences():
    """An error of the operating system's that reaches a person, alone or at
    the end of the library's sentence, says what is wrong and what to do, in
    place of its number and its own words. One not listed is left as it is."""
    for text, words in [
        ("nothing can listen on 0.0.0.0 port 9000: [Errno 98] error while attempting to bind on address "
         "('0.0.0.0', 9000): [errno 98] address already in use",
         "nothing can listen on 0.0.0.0 port 9000: another program is already using that port. Close that "
         "program, or choose another port"),
        ("nothing can listen on 0.0.0.0 port 9000: [Errno 98] Address already in use",
         "nothing can listen on 0.0.0.0 port 9000: another program is already using that port. Close that "
         "program, or choose another port"),
        ("nothing can listen on 127.0.0.1 port 80: [Errno 13] error while attempting to bind on address "
         "('127.0.0.1', 80): [errno 13] permission denied",
         "nothing can listen on 127.0.0.1 port 80: this computer does not let the Command Center use that "
         "port. On Linux and macOS a port below 1024 needs an administrator, so choose a port of 1024 or more"),
        ("[Errno 13] Permission denied: '/somewhere/exports/a.edf'",
         "this user may not open /somewhere/exports/a.edf. Check its permissions"),
        ("[Errno 16] Device or resource busy: '/somewhere/captures/a.npz'",
         "another program is using /somewhere/captures/a.npz. Close that program and try again"),
        ("[Errno 5] Input/output error",
         "the device or disk stopped answering, as one does when it is unplugged. Check its connection and "
         "try again"),
        ("[Errno 28] No space left on device", "the disk is full. Free some space and try again"),
        ("[Errno 9999] Something unusual", "[Errno 9999] Something unusual"),
    ]:
        assert hub.in_words(text) == words, (text, hub.in_words(text))
    assert hub.said(OSError(98, "Address already in use")) == \
        "another program is already using that port. Close that program, or choose another port"
    assert hub.said(PermissionError(13, "Permission denied", "/somewhere/x")) == \
        "this user may not open /somewhere/x. Check its permissions"


# ---- BCI settings: a row of tabs, each opening its own section

#: The tabs in their order, each with its blocks in theirs, by heading.
SETTINGS_TABS = [("Device", ["Connected device", "Name", "Light"]),
                 ("Signal", ["Electrode contact", "Configuration", "Signal filters"]),
                 ("Model", ["Model"]), ("Diagnostics", ["Diagnostics"]), ("Update", ["Update"])]

#: Every control in BCI settings, by id, and each place the page renders
#: controls into: the configuration's, and the model's and heads'.
SETTINGS_CONTROLS = ["readAgain", "bondsBtn", "nameIn", "adjIn", "nameApply", "contactBtn", "mainsSel", "fHp",
                     "fLp", "fNotch", "fApply", "fDefault", "fNatural", "identifyBtn", "updCheck", "updApp",
                     "updWeights", "regBtn", "biasBtn", "catalogBtn", "pinSel", "pinHp", "pinLp", "pinNotch",
                     "pinApply", "embN", "embForm", "embBtn", "trainFile", "headFile"]
SETTINGS_RENDERED_INTO = ["devcfg", "modelBody"]


class _SettingsBlocks(HTMLParser):
    """The blocks of BCI settings as a browser builds them from the page:
    each block's tab, its heading, and every id and control inside it."""
    VOID = {"input", "br", "img", "hr", "meta", "link", "source", "wbr"}

    def __init__(self):
        super().__init__()
        self.stack, self.blocks, self._heading = [], [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "setcol" in (a.get("class") or "").split():
            self.blocks.append(dict(tab=a.get("data-tab"), heading=None, ids=[], controls=[]))
            a["_block"] = self.blocks[-1]
        block = next((x["_block"] for _, x in reversed(self.stack) if "_block" in x), a.get("_block"))
        if block is not None:
            if a.get("id"):
                block["ids"].append(a["id"])
                if tag in ("button", "input", "select", "textarea"):
                    block["controls"].append(a["id"])
            if tag == "h4" and block["heading"] is None:
                self._heading = block
        if tag not in self.VOID:
            self.stack.append((tag, a))

    def handle_endtag(self, tag):
        while self.stack and self.stack.pop()[0] != tag:
            pass

    def handle_data(self, data):
        if self._heading is not None:
            self._heading["heading"], self._heading = data.strip(), None


def _settings_markup():
    """The row, its tabs as (data-tab, text), and the section's blocks."""
    bar = HUB_HTML[HUB_HTML.index("<nav id=setBar"):]
    bar = bar[:bar.index("</nav>")]
    tabs = re.findall(r"<button data-tab=(\w+)[^>]*>([^<]*)</button>", bar)
    box = HUB_HTML[HUB_HTML.index("<div id=settings>"):HUB_HTML.index("<main id=main>")]
    p = _SettingsBlocks()
    p.feed(box)
    return bar, tabs, p.blocks


def _settings(statuses, tier="basic", steps=()):
    """BCI settings with the statuses given, at the level given, through the
    steps given. The program answers the status the page asks for when the
    level changes with the last status given."""
    return render_page({"scenario": "settings_tabs", "tier": tier, "statuses": statuses,
                        "routes": {**PAGE_ROUTES, "/api/status": statuses[-1] if statuses else {}},
                        "steps": list(steps)})


def _settings_devices():
    """No device; a device that offers everything; one that offers lead-off alone.
    Each has had its model read, as its connection reads it."""
    full = _hub_1_3()
    narrow = make_hub(info=device_info(capabilities=("leadoff",)))
    full.live = narrow.live = True
    run(full.read_model_id())
    run(narrow.read_model_id())
    return dict(none=[served(dict(connected=False))], full=[_program_status(full)],
                narrow=[_program_status(narrow)])


def test_bci_settings_is_a_row_of_tabs_under_the_header_in_order():
    """Under the header, across the window, a slim row: BCI settings as a
    quiet label at its left end, then Device, Signal, Model, Diagnostics
    and Update, each a button that opens the one section under
    the row. Nothing in the header opens the settings."""
    assert not re.search(r"id=setTab\b|#setTab'", HUB_HTML), "the header still has its settings tab"
    header_end, bar_at = HUB_HTML.index("</header>"), HUB_HTML.index("<nav id=setBar")
    assert header_end < bar_at < HUB_HTML.index("<div id=settings>"), "the row is not between the header and the section"
    bar, tabs, _ = _settings_markup()
    assert re.search(r"<nav id=setBar[^>]*>\s*<span id=setLabel title=\"BCI settings\">BCI settings</span>", bar), \
        "BCI settings is not the label at the row's left end"
    assert [t for _, t in tabs] == [name for name, _ in SETTINGS_TABS], tabs
    for tab, _ in tabs:
        button = re.search(rf"<button data-tab={tab} ([^>]*)>", bar).group(1)
        assert button == "aria-controls=settings aria-expanded=false", (tab, button)
    css = HUB_HTML[:HUB_HTML.index("</style>")]
    assert "header,#setBar,#settings,footer{flex:0 0 auto}" in css
    row = css[css.index("#setTabs{"):]
    row = row[:row.index("}")]
    assert "display:flex" in row and "overflow-x:auto" in row, "the tabs do not stay on one row that slides sideways"
    assert "scrollbar-width:none" in row, "the row shows a scrollbar when it slides"
    assert "white-space:nowrap" in css[css.index("#setTabs button{"):][:300]


def test_every_block_of_the_settings_is_in_exactly_one_tab_in_order():
    """Each block names its tab, one of the row's, and keeps its heading,
    its ids and its controls: Forget other computers stays in Connected
    device, and the model, what it reads, Embeddings and Your own training
    stay in Model."""
    _, tabs, blocks = _settings_markup()
    names = dict(tabs)
    assert all(b["tab"] in names for b in blocks), [(b["heading"], b["tab"]) for b in blocks]
    held = [(name, [b["heading"] for b in blocks if names[b["tab"]] == name]) for name, _ in SETTINGS_TABS]
    assert held == SETTINGS_TABS, held
    by = {b["heading"]: b for b in blocks}
    assert {"devActs", "bondsBtn", "bondsNote", "readAgain"} <= set(by["Connected device"]["ids"])
    assert {"modelBody", "pinBox", "pinSel", "embBox", "headTools"} <= set(by["Model"]["ids"])
    model = HUB_HTML[HUB_HTML.index("id=modelCol"):HUB_HTML.index("<main id=main>")]
    assert "<h4>Embeddings</h4>" in model and "<h4>Your own training</h4>" in model
    assert {"regBox", "biasBox", "catalogBox"} <= set(by["Diagnostics"]["ids"])


def test_one_tab_is_open_at_most_a_second_press_closes_it_and_another_swaps_it_in():
    """A press drops a tab's section down with that tab's blocks alone, a
    press on another tab swaps it in, and a second press on the open tab
    closes the section. The DOM says so the moment each press is made: the
    open tab is open and expanded, and the section open."""
    out = _settings(_settings_devices()["full"], steps=[
        dict(press="Device"), dict(press="Signal"), dict(press="Signal"), dict(press="Update"),
        dict(press="Model"), dict(press="Model")])
    assert out["start"]["open"] == [] and out["start"]["section_open"] is False, out["start"]
    want = [("Device", ["Connected device", "Name", "Light"]),
            ("Signal", ["Electrode contact", "Signal filters"]),
            (None, None), ("Update", ["Update"]), ("Model", ["Model"]), (None, None)]
    for step, (tab, blocks) in zip(out["steps"], want):
        if tab is None:
            assert step["open"] == step["expanded"] == [] and step["section_open"] is False, step
        else:
            assert step["open"] == step["expanded"] == [tab] and step["section_open"] is True, step
            assert step["blocks"] == blocks, step


#: The level from which each row, setting and part of BCI settings shows:
#: Basic what a first-time user needs, Intermediate what a person who
#: records changes, Advanced what an engineer reads. A head in one of your
#: slots is a row of its own, "slot 1: ...", shown with your slots.
LEVEL_NAMES = ("basic", "intermediate", "advanced")
ROW_LEVELS = {"Device": "basic", "Firmware": "basic", "State": "basic", "Battery": "basic",
              "Hardware": "intermediate", "Channels": "intermediate", "Resolution": "intermediate",
              "Link": "intermediate", "Works on": "intermediate", "Model reads": "intermediate",
              "Vendor": "advanced", "Protocol": "advanced", "Firmware slot": "advanced",
              "Why it started": "advanced", "Times started": "advanced", "Embedding": "advanced",
              "Encoder": "advanced", "One pass": "advanced", "Generator": "advanced"}
SETTING_LEVELS = {"gain": "intermediate", "sample_rate": "intermediate", "leadoff": "intermediate",
                  "indicator": "intermediate", "signal_source": "advanced", "bias": "advanced"}
#: The controls and notes with an id each tab holds, each by the level from which it shows.
PART_LEVELS = {
    "Device": {"devinfo": "basic", "devReads": "basic", "devicesNote": "basic", "nameIn": "basic", "adjIn": "basic",
               "nameApply": "basic", "identifyBtn": "basic", "devActs": "intermediate", "readAgain": "intermediate",
               "bondsBtn": "intermediate", "bondsNote": "intermediate"},
    "Signal": {"contactBtn": "basic", "contactOut": "basic", "mainsSel": "basic", "cfgCol": "intermediate",
               "filterNow": "intermediate", "fHp": "intermediate", "fLp": "intermediate", "fNotch": "intermediate",
               "fApply": "intermediate", "fDefault": "intermediate", "fNatural": "intermediate"},
    "Model": {"modelBody": "basic", "pinBox": "intermediate", "pinSel": "intermediate", "embBox": "intermediate",
              "embBtn": "intermediate", "headTools": "intermediate", "trainFile": "intermediate",
              "headFile": "intermediate"},
}
MODEL_LEVELS = {"headSel": "basic", "predSel": "basic", "cadIn": "intermediate", "In your slots": "intermediate",
                "data-remove": "intermediate"}


def _from(level: str, at: str) -> bool:
    return LEVEL_NAMES.index(at) >= LEVEL_NAMES.index(level)


def _levels(status: dict, routes: dict) -> dict:
    """BCI settings at each level, from `status`, with the answers in
    `routes`, as the page renders them."""
    return render_page({"scenario": "levels", "statuses": [status],
                        "routes": {**PAGE_ROUTES, **routes, "/api/status": status}})["levels"]


def _holds_levels(levels: dict, where: str) -> None:
    """Each tab at each level shows exactly what that level shows: its
    blocks, its rows, its settings, its controls and notes, and what the
    model reads, each level adding to the one before. Diagnostics shows in
    Advanced alone, and Update at every level."""
    every = levels["advanced"]
    for at in LEVEL_NAMES:
        seen = levels[at]
        assert seen["tabs"] == [t for t in every["tabs"] if t != "Diagnostics" or at == "advanced"], (where, at, seen["tabs"])
        device = seen["Device"]
        assert device["blocks"] == ["Connected device", "Name", "Light"], (where, at, device["blocks"])
        rows = [k for k, _ in device["rows"]]
        assert rows == [k for k, _ in every["Device"]["rows"] if _from(ROW_LEVELS[k], at)], (where, at, rows)
        battery = dict(device["rows"])["Battery"]
        assert (" V, " in battery) == _from("intermediate", at) and "%" in battery, (where, at, battery)
        signal = seen["Signal"]
        assert signal["blocks"] == ["Electrode contact"] + (["Configuration"] if _from("intermediate", at) else []) \
            + ["Signal filters"], (where, at, signal["blocks"])
        assert signal["settings"] == [k for k in every["Signal"]["settings"]
                                      if _from(SETTING_LEVELS.get(k, "intermediate"), at)], (where, at, signal["settings"])
        assert signal["applies"] == _from("intermediate", at), (where, at)
        model = seen["Model"]
        rows = [k for k, _ in model["rows"]]
        assert rows == [k for k, _ in every["Model"]["rows"]
                        if _from("intermediate" if k.startswith("slot ") else ROW_LEVELS[k], at)], (where, at, rows)
        assert model["model"] == [w for w in every["Model"]["model"] if _from(MODEL_LEVELS[w], at)], (where, at, model["model"])
        reads = [v for v, _, _ in model["reads"]]
        assert reads == ([] if at == "basic" else ["stream", "natural"] if at == "intermediate"
                         else [v for v, _, _ in every["Model"]["reads"]]), (where, at, model["reads"])
        for tab, parts in PART_LEVELS.items():
            shown = {p for p in parts if p in seen[tab]["ids"]}
            assert shown == {p for p, level in parts.items() if _from(level, at)}, (where, at, tab, shown)
        assert "Update" in seen["tabs"] and seen["Update"]["blocks"] == ["Update"], (where, at)
    assert every["Signal"]["settings"][:2] == ["gain", "sample_rate"] and "signal_source" in every["Signal"]["settings"], \
        (where, every["Signal"]["settings"])
    assert {"Embedding", "Encoder", "Works on"} <= {k for k, _ in every["Model"]["rows"]}, (where, every["Model"]["rows"])
    assert [v for v, _, _ in every["Model"]["reads"]] == ["stream", "natural", "own_chain"], (where, every["Model"]["reads"])
    assert set(every["Model"]["model"]) == set(MODEL_LEVELS), (where, every["Model"]["model"])
    assert "Diagnostics" in every["tabs"], where


def test_each_level_shows_what_it_is_for_in_bci_settings_with_the_program_and_with_the_page_alone():
    """Basic shows what a first-time user needs, Intermediate adds what a
    person who records changes, and Advanced adds what an engineer reads,
    for an IntoMind One whether the program holds it or the page alone
    does. Whatever a level shows of a setting, it may change there. The
    sentence that sent a person to Intermediate to change the settings is
    gone."""
    h = _hub_1_3()
    h.live = True
    run(h.read_model_id())
    h.dev._heads[1] = P.Head(1, "valid", 2, "1112131415161718", "mine")
    levels = _levels(_program_status(h), _answers(h))
    _holds_levels(levels, "the program")
    basic, middle, every = levels["basic"], levels["intermediate"], levels["advanced"]
    assert basic["Device"]["rows"] == [["Device", "IntoMind-FAKE"], ["Firmware", "1.4.6"], ["State", "Streaming"],
                                       ["Battery", "61%, not charging"]], basic["Device"]["rows"]
    assert [k for k, _ in middle["Device"]["rows"]] == ["Device", "Hardware", "Channels", "Resolution", "Firmware",
                                                        "Link", "State", "Battery"]
    assert dict(middle["Device"]["rows"])["Battery"] == "3.92 V, 61%, not charging"
    assert [k for k, _ in every["Device"]["rows"]] == ["Device", "Vendor", "Hardware", "Channels", "Resolution",
                                                       "Firmware", "Protocol", "Link", "State", "Battery",
                                                       "Firmware slot", "Why it started", "Times started"]
    assert middle["Signal"]["settings"] == ["gain", "sample_rate", "leadoff", "indicator"]
    assert every["Signal"]["settings"] == ["gain", "sample_rate", "signal_source", "leadoff", "indicator"]
    assert [k for k, _ in basic["Model"]["rows"]] == ["State"] and basic["Model"]["model"] == ["headSel", "predSel"]
    assert [k for k, _ in every["Model"]["rows"]] == ["State", "Embedding", "Encoder", "One pass", "Works on",
                                                      "Generator", "slot 1: mine", "Model reads"]
    biased = make_hub(info=device_info(capabilities=list(FULL) + ["model_cadence", "bias_drive"],
                                       capabilities_high=sum(P.CAPABILITIES_HIGH.values())))
    biased.live = True
    run(biased.read_model_id())
    shown = _levels(_program_status(biased), _answers(biased))
    assert "bias" not in shown["intermediate"]["Signal"]["settings"] and "bias" in shown["advanced"]["Signal"]["settings"]
    assert "Switch to Intermediate to change these" not in HUB_HTML
    # The same with the page alone: its own link's status of a stand-in, and
    # its own answers to what the page reads.
    import os
    from test_browser_link import node
    with tempfile.TemporaryDirectory() as scratch:
        to = pathlib.Path(scratch) / "levels.json"
        done = subprocess.run([node(), str(ROOT / "tests" / "browser_link.mjs")], capture_output=True, text=True,
                              timeout=300, env={**os.environ, "LEVELS_TO": str(to)})
        assert done.returncode == 0 and to.exists(), done.stdout[-2000:] + done.stderr[-2000:]
        alone = json.loads(to.read_text())
    _holds_levels(_levels(alone["status"], alone["routes"]), "the page alone")


def test_the_lines_above_the_signal_show_at_basic():
    """Hiding a setting from a level never hides what the signal is: the
    line that says it is not the electrodes and the line that says contact
    detection is on show at Basic, as at every level."""
    h = _hub_1_3()
    h.live = True
    status = _program_status(h)
    entry = dict(status["linked"][0], contact_detection="on",
                 actual=dict(status["linked"][0]["actual"], signal_source="synthetic"))
    status = dict(status, linked=[entry], contact_detection="on", actual=entry["actual"])
    levels = _levels(status, _answers(h))
    for at in LEVEL_NAMES:
        lines = levels[at]["lines"]
        assert lines["source"] and lines["source"].startswith("Synthetic signal: generated on the device"), (at, lines)
        assert lines["detection"] == ["Contact detection is on. The signal may be distorted."], (at, lines)


def test_a_tab_that_shows_nothing_at_a_level_closes_when_the_level_changes_to_it():
    """A device whose Signal tab holds only its Configuration has no Signal
    tab at Basic: open at Intermediate, it closes when the level changes to
    Basic, and is offered again, closed, at Intermediate."""
    plain = make_hub(info=device_info(capabilities=()))
    plain.live = True
    out = _settings([_program_status(plain)], tier="intermediate",
                    steps=[dict(press="Signal"), dict(tier="basic"), dict(tier="intermediate")])
    assert "Signal" in out["start"]["tabs"], out["start"]
    opened, basic, back = out["steps"]
    assert opened["open"] == ["Signal"] and opened["blocks"] == ["Configuration"], opened
    assert "Signal" not in basic["tabs"] and basic["open"] == [] and basic["section_open"] is False, basic
    assert "Signal" in back["tabs"] and back["open"] == [], back


def test_a_tab_shows_only_while_one_of_its_blocks_does_at_each_level_with_and_without_a_device():
    """A tab shows when at least one of its blocks shows: what the device
    shown gives each block to show, and Diagnostics in Advanced alone. With
    no device, Connected device says so. Inside a tab, each block shows by
    its own rule."""
    devices = _settings_devices()
    alone = ["Device"]
    narrow = ["Device", "Signal"]
    everything = ["Device", "Signal", "Model", "Update"]
    want = {"none": dict(basic=alone, intermediate=alone, advanced=alone),
            "full": dict(basic=everything, intermediate=everything,
                         advanced=["Device", "Signal", "Model", "Diagnostics", "Update"]),
            "narrow": dict(basic=narrow, intermediate=narrow, advanced=narrow)}
    for device, statuses in devices.items():
        for tier in ("basic", "intermediate", "advanced"):
            presses = [dict(press="Device")] + ([] if device == "none" else [dict(press="Signal")])
            out = _settings(statuses, tier=tier, steps=presses)
            assert out["start"]["tabs"] == want[device][tier], (device, tier, out["start"]["tabs"])
            device_tab = out["steps"][0]["blocks"]
            if device == "none":
                assert device_tab == ["Connected device"], (tier, device_tab)
                continue
            signal_tab = out["steps"][1]["blocks"]
            configuration = ["Configuration"] if tier != "basic" else []
            if device == "full":
                assert device_tab == ["Connected device", "Name", "Light"], (tier, device_tab)
                assert signal_tab == ["Electrode contact", *configuration, "Signal filters"], (tier, signal_tab)
            else:
                assert device_tab == ["Connected device"], (tier, device_tab)
                assert signal_tab == ["Electrode contact", *configuration], (tier, signal_tab)


def test_a_block_with_nothing_to_show_for_the_device_shown_is_not_shown():
    """Configuration shows only while the device shown is connected: with no
    device, or one whose link is down, it holds nothing, so it starts hidden.
    Connected device always has something to show, with no device the
    sentence that says so, so with no device Device shows and Signal does
    not. A device whose link drops keeps Device, with its state, and Model,
    with the model as last read, and Signal closes."""
    assert re.search(r"<div class=\"setcol tier-int\" id=cfgCol hidden data-tab=signal>\s*<h4>Configuration</h4>", HUB_HTML)
    assert re.search(r"<div class=setcol data-tab=device>\s*<h4>Connected device</h4>", HUB_HTML)
    render = HUB_HTML[HUB_HTML.index("function renderDevice"):HUB_HTML.index("function renderControls")]
    assert "$('#cfgCol').hidden=!m.connected;" in render and "hidden" not in render[:render.index("$('#cfgCol')")]
    devices = _settings_devices()
    alone = render_page({"scenario": "operations", "tier": "basic", "routes": PAGE_ROUTES,
                         "statuses": devices["none"]})["devinfo"]["html"]
    assert "No device is connected. The Command Center still opens recordings and analyzes them." in alone, alone
    none = _settings(devices["none"], steps=[dict(press="Device")])
    assert none["start"]["tabs"] == ["Device"], none["start"]
    assert none["steps"][0]["blocks"] == ["Connected device"], none["steps"][0]
    gone = make_hub()
    run(gone.read_model_id())
    gone.dev.connected = False
    gone.why = "The link to the device dropped"
    out = _settings(devices["full"], steps=[dict(press="Signal"), dict(status=_program_status(gone)),
                                            dict(press="Device")])
    signal, dropped, device = out["steps"]
    assert signal["open"] == ["Signal"], signal
    assert dropped["tabs"] == ["Device", "Model"] and dropped["open"] == [], dropped
    assert dropped["section_open"] is False, dropped
    assert device["open"] == ["Device"] and device["blocks"] == ["Connected device"], device


def test_the_open_section_closes_when_its_tab_stops_applying():
    """Diagnostics open in Advanced closes the moment the level drops to
    Basic, and Model open closes when its device goes. A tab that still
    applies stays open across a change of level."""
    devices = _settings_devices()
    out = _settings(devices["full"], tier="advanced", steps=[
        dict(press="Diagnostics"), dict(tier="basic"), dict(press="Device"), dict(tier="advanced"),
        dict(press="Model"), dict(status=devices["none"][0])])
    diag, basic, device, advanced, model, gone = out["steps"]
    assert diag["open"] == ["Diagnostics"] and diag["blocks"] == ["Diagnostics"], diag
    for seen in (basic["at_once"], basic):
        assert "Diagnostics" not in seen["tabs"] and seen["open"] == [] and seen["section_open"] is False, seen
    assert device["open"] == advanced["open"] == ["Device"] and advanced["section_open"] is True, advanced
    assert model["open"] == ["Model"], model
    assert "Model" not in gone["tabs"] and gone["open"] == gone["expanded"] == [] and gone["section_open"] is False, gone


def test_the_tabs_work_from_the_keyboard():
    """Each tab is a button, so Tab reaches each in order and Enter or Space
    opens and closes it. Left and Right move between the tabs shown, round
    from the last to the first, and Escape closes the open section, which
    inside the section also gives the focus back to its tab."""
    bar, tabs, _ = _settings_markup()
    assert "tabindex" not in bar and len(re.findall(r"<button ", bar)) == len(tabs) == 5
    out = _settings(_settings_devices()["full"], tier="advanced", steps=[
        dict(focus="Device"), dict(key="ArrowRight"), dict(key="ArrowRight"), dict(key="ArrowRight"),
        dict(key="ArrowRight"), dict(key="ArrowRight"), dict(key="ArrowLeft"),
        dict(press="Update"), dict(key="Escape"), dict(press="Signal"), dict(key="Escape", **{"in": "section"}),
        dict(key="Escape")])
    s = out["steps"]
    assert [x["focus"] for x in s[:7]] == ["Device", "Signal", "Model", "Diagnostics", "Update", "Device", "Update"], \
        [x["focus"] for x in s[:7]]
    assert all(x["prevented"] for x in s[1:7]), "an arrow also scrolled the row"
    assert s[7]["open"] == ["Update"] and s[8]["open"] == [] and s[8]["section_open"] is False, s[8]
    assert s[9]["open"] == ["Signal"], s[9]
    assert s[10]["open"] == [] and s[10]["section_open"] is False and s[10]["focus"] == "Signal", s[10]
    assert s[11]["open"] == [] and s[11]["prevented"] is False, s[11]


def test_the_section_eases_open_and_shut_except_where_motion_is_reduced():
    """The section's height eases open and shut, and does not move at all
    for a person whose system asks for reduced motion. Closed, it is not
    visible, so nothing in it takes the focus."""
    css = HUB_HTML[:HUB_HTML.index("</style>")]
    section = css[css.index("#settings{"):]
    section = section[:section.index("}")]
    assert "grid-template-rows:0fr" in section and "visibility:hidden" in section, section
    assert "transition:grid-template-rows" in section, section
    assert "#settings.open{grid-template-rows:1fr;visibility:visible;" in css
    assert "@media (prefers-reduced-motion:reduce){#settings,#settings.open{transition:none}}" in css
    assert ".setcol.offtab{display:none}" in css


def _rule(css, selector):
    rule = css[css.index(selector):]
    return rule[:rule.index("}")]


def test_the_open_tabs_blocks_share_the_row_up_to_a_width_that_reads_well():
    """The open tab's blocks share the row's width: each at least 240px,
    growing to fill the row between them up to 420px, about 65 characters of
    a note, so a tab of one block shows it at 420px, and on a window too
    narrow for two side by side each takes the row's width."""
    css = HUB_HTML[:HUB_HTML.index("</style>")]
    wrap = _rule(css, ".setwrap{")
    assert "display:flex" in wrap and "flex-wrap:wrap" in wrap and "gap:1.4rem" in wrap, wrap
    assert ".setcol{flex:1 1 240px;min-width:0;max-width:420px}" in css
    assert "@media (max-width:540px){.setcol,#modelBody,#pinBox,#embBox,#headTools{max-width:none}}" in css
    assert "auto-fill" not in css and "grid-column:1/-1" not in css, "a block is still held to a grid track"


def test_the_model_tab_lays_its_four_parts_side_by_side_as_many_as_fit():
    """The Model block takes the row, and its four parts, the model and its
    heads, what the model reads, Embeddings and Your own training, share it
    as the tabs' blocks do, under the block's heading, with the model's
    errors under them all. What the model reads stands as its own part: its
    label, and the words under it, left-aligned. The block keeps its id, its
    show rule, and every heading, sentence, control and id in it."""
    css = HUB_HTML[:HUB_HTML.index("</style>")]
    rule = _rule(css, "#modelCol:not([hidden]):not(.offtab){")
    assert "display:flex" in rule and "flex-wrap:wrap" in rule and "flex-basis:100%" in rule and "max-width:none" in rule, rule
    assert "#modelBody,#pinBox,#embBox,#headTools{flex:1 1 240px;min-width:0;max-width:420px}" in css
    assert "#modelCol>h4{flex-basis:100%;" in css and "#modelErr{flex-basis:100%;order:1}" in css
    assert "#modelErr:empty{display:none}" in css
    assert "#pinNow{display:block}" in css and "#pinNow .k,#pinNow .v{display:block;text-align:left}" in css
    assert "$('#pinNow').innerHTML=`<span class=k>Model reads</span><span class=v>" in HUB_HTML
    block = HUB_HTML[HUB_HTML.index("<div class=setcol id=modelCol hidden data-tab=model>"):HUB_HTML.index("<main id=main>")]
    parts = re.findall(r"\n      <(\w+)(?: id=(\w+))?", block)
    assert parts == [("h4", ""), ("div", "modelBody"), ("div", "pinBox"), ("div", "modelErr"), ("div", "embBox"),
                     ("div", "headTools")], parts
    assert "$('#modelCol').hidden=!has;" in HUB_HTML


def test_the_open_section_is_as_tall_as_its_content_while_there_is_room_and_scrolls_inside_past_it():
    """The section is as tall as its blocks while the window has room for
    them above the live area's least height, 320px, which holds the view's
    controls and one channel's trace whole. Past that it takes the room
    there is and scrolls inside itself, its scrollbar thin and dark like the
    panel, and the page never scrolls. The room is what the section and the
    live area hold between them, less 320px, worked out again whenever the
    live area changes height, and never a share of the window."""
    css = HUB_HTML[:HUB_HTML.index("</style>")]
    wrap = _rule(css, ".setwrap{")
    assert "overflow-y:auto" in wrap and "scrollbar-width:thin" in wrap and "scrollbar-color:var(--sb) var(--pn)" in wrap, wrap
    assert "max-height" not in wrap and "vh" not in wrap, wrap
    assert "60vh" not in css, "the section is held to a share of the window"
    body = _rule(css, "body{")
    assert "height:100vh" in body and "overflow:hidden" in body and "overflow-y" not in body, "the page scrolls"
    assert "if(window.ResizeObserver)new ResizeObserver(fitSettings).observe($('#main'));" in HUB_HTML
    out = render_page({"scenario": "settings_room", "routes": PAGE_ROUTES,
                       "heights": [[0, 782], [463, 320], [200, 582]]})
    assert out["live_min"] == 320, out
    assert out["rooms"] == ["462px", "463px", "462px"], out["rooms"]


def test_an_open_tab_keeps_180px_of_room_on_a_short_window_while_the_main_area_keeps_160px():
    """On a window too short for 180px of section and the live area's 320px
    together, an open tab still shows something: the section keeps 180px of
    room and the live area gives up the difference, down to 160px, which
    the main area always keeps. Under 340px between them, the section
    scrolls inside what is left above the main area's 160px, its padding
    taken down to fit where that is less than the padding. Past 500px
    between them, the rule is as before, and the page still never scrolls."""
    assert "const LIVE_MIN=320, SECTION_MIN=180, MAIN_MIN=160;" in HUB_HTML
    assert "Math.max(0,both-LIVE_MIN,Math.min(SECTION_MIN,both-MAIN_MIN))+'px'" in HUB_HTML
    out = render_page({"scenario": "settings_room", "routes": PAGE_ROUTES,
                       "heights": [[0, 200], [0, 300], [0, 340], [0, 400], [180, 220], [0, 500], [0, 520],
                                   [0, 120]]})
    assert out["rooms"] == ["40px", "140px", "180px", "180px", "180px", "180px", "200px", "0px"], out["rooms"]
    assert out["padding"] == ["min(1rem,0px)"] * 2, out["padding"]
    tight = render_page({"scenario": "settings_room", "routes": PAGE_ROUTES, "heights": [[0, 190]]})
    assert tight["rooms"] == ["30px"] and tight["padding"] == ["min(1rem,15px)"] * 2, tight
    css = HUB_HTML[:HUB_HTML.index("</style>")]
    main = css[css.index("main{display:grid"):]
    assert "min-height:0" in main[:main.index("}")], "the live area cannot give up height to the section"


def test_whatever_the_page_hides_does_not_show():
    """Whatever the page's code hides does not show. One rule hides every
    element that carries hidden, marked important, so no rule of an
    element's own, such as a row's flex or a label's block, shows it:
    nothing else in the page's style is marked important, no element's own
    style is, and the one display the code sets is on Connect, which it
    never hides. The elements are found in the code. Through the page:
    the field for a place in a person's words is hidden with a named
    position and shown with other, and Read again and Forget other
    computers are hidden with no device and with a device whose link is
    down."""
    css = HUB_HTML[:HUB_HTML.index("</style>")]
    assert "[hidden]{display:none!important}" in css and ".row[hidden]" not in css
    rules = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    important = sorted(sel.strip() for sel, body in re.findall(r"([^{}]+)\{([^}]*)\}", rules) if "!important" in body)
    assert important == [".hidden", "[hidden]"], important
    markup, script = HUB_HTML[:HUB_HTML.index("<script>")], HUB_HTML[HUB_HTML.index("<script>"):]
    assert "!important" not in markup[markup.index("</style>"):], "an element's own style is marked important"
    hidden = set(re.findall(r"\$\('#(\w+)'\)\.hidden\s*=", script))
    marked = {m.group(1) for m in re.finditer(r"<\w+ [^>]*\bid=(\w+)[^>]*\shidden[\s>]", markup)}
    assert {"devActs", "placeOtherBox"} <= hidden and marked, (hidden, marked)
    assert re.findall(r"(\w+)\.style\.display", script) == ["lb"] and "const lb=$('#linkBtn')" in script
    assert "linkBtn" not in hidden | marked, "the page hides the one element whose display it sets"
    import test_placement as TP
    caps = TP.one_hub().capabilities()
    status = served(dict(connected=True, caps=caps, actual={}, devices=[]), device=caps["device_id"])
    routes = {**PAGE_ROUTES,
              "/api/experiments": [dict(name="baseline", doc="d", params=[], enforced={}, prereg={})],
              "/api/positions": dict(positions=TP.PL.positions(), regions=list(TP.PL.REGIONS.values())),
              "/api/regions/CPz": TP.PL.regions_under("CPz"), "/api/regions/other": [], "/api/run": {"ok": True}}
    out = render_page({"scenario": "placement", "status": status, "routes": routes, "experiment": "baseline"})
    assert out["box_hidden"] is False, out["box_hidden"]
    assert out["other_hidden_before"] is True and out["other_hidden_named"] is True, out
    assert out["other_hidden_other"] is False, out
    devices = _settings_devices()
    none = render_page({"scenario": "operations", "routes": PAGE_ROUTES, "statuses": devices["none"]})
    assert none["acts_hidden"] is True, none["acts_hidden"]
    gone = make_hub()
    gone.dev.connected = False
    gone.why = "The link to the device dropped"
    assert _operations(gone)["acts_hidden"] is True
    full = make_hub()
    full.live = True
    assert _operations(full)["acts_hidden"] is False


def test_the_side_tabs_read_capture_and_recordings_turned_toward_the_signal_with_the_arrow_first():
    """The left side tab reads Capture and the right Recordings, each turned
    on its side with the bottom of its letters toward the middle of the
    window: the left from bottom to top, the right from top to bottom. The
    arrow comes before the first letter and points the way its panel will
    move. Each is a strip of its own at the outer edge of the main area, the
    whole strip a button, its word at its middle, read by a screen reader by
    its word and not its arrow, and marked expanded while its panel is open.
    The tooltips and the panels' headings stay as they are."""
    assert ('<button class=edge id=edgeL title="Experiment panel" aria-controls=colL aria-expanded=true>'
            '<span id=edgeLArrow aria-hidden=true>‹</span><span class=word>Capture</span></button>') in HUB_HTML
    assert ('<button class=edge id=edgeR title="Analysis panel" aria-controls=colR aria-expanded=true>'
            '<span id=edgeRArrow aria-hidden=true>›</span><span class=word>Recordings</span></button>') in HUB_HTML
    main = HUB_HTML[HUB_HTML.index("<main id=main>"):HUB_HTML.index("</main>")]
    order = [main.index(m) for m in ("id=edgeL", "<section id=colL>", "<section id=colM>", "<section id=colR>",
                                     "id=edgeR")]
    assert order == sorted(order), "the strips are not at the outer edges of the main area"
    assert "<h3>Experiment</h3>" in HUB_HTML and "<h3>Analysis</h3>" in HUB_HTML
    css = HUB_HTML[:HUB_HTML.index("</style>")]
    edge = css[css.index(".edge{"):]
    assert "flex-direction:column;" in edge[:edge.index("}")], "the arrow is not above the right tab's word"
    assert "justify-content:center" in edge[:edge.index("}")], "the word is not at the strip's middle"
    assert "position:fixed" not in edge[:edge.index("}")], "the strip lies over the page"
    assert ".edge .word{writing-mode:vertical-rl;" in css, "the words are not turned to read from top to bottom"
    left = css[css.index("#edgeL{"):]
    assert "flex-direction:column-reverse" in left[:left.index("}")], "the arrow is not under the left tab's word"
    assert "#edgeL .word{transform:rotate(180deg)}" in css, "the left tab's word does not read from bottom to top"
    assert "#edgeR .word" not in css, "the right tab's word is turned again"
    out = render_page({"scenario": "side_tabs", "routes": PAGE_ROUTES})
    steps = [dict(left="‹", right="›", left_open=True, right_open=True),
             dict(left="›", right="›", left_open=False, right_open=True),
             dict(left="›", right="‹", left_open=False, right_open=False),
             dict(left="‹", right="‹", left_open=True, right_open=False),
             dict(left="‹", right="›", left_open=True, right_open=True)]
    for s in steps:
        s.update(left_expanded=str(s["left_open"]).lower(), right_expanded=str(s["right_open"]).lower())
    assert out["steps"] == steps, out["steps"]


def test_every_control_the_settings_held_is_reached_through_its_tab():
    """Every control in BCI settings, and every place controls are rendered
    into, is in a block of one tab, and with a device that offers
    everything, in Advanced, opening that tab shows that block. An update
    holds every one of them."""
    _, tabs, blocks = _settings_markup()
    names = dict(tabs)
    where = {i: b for b in blocks for i in b["ids"]}
    for control in SETTINGS_CONTROLS + SETTINGS_RENDERED_INTO:
        assert control in where, f"{control} is in no block of BCI settings"
    assert sorted(c for b in blocks for c in b["controls"]) == sorted(SETTINGS_CONTROLS), \
        "the settings hold a control SETTINGS_CONTROLS does not name"
    out = _settings(_settings_devices()["full"], tier="advanced",
                    steps=[dict(press=name) for name, _ in SETTINGS_TABS])
    shown = {name: step["blocks"] for (name, _), step in zip(SETTINGS_TABS, out["steps"])}
    for control in SETTINGS_CONTROLS + SETTINGS_RENDERED_INTO:
        b = where[control]
        assert b["heading"] in shown[names[b["tab"]]], (control, names[b["tab"]], shown)
    held = HUB_HTML[HUB_HTML.index("function heldControls"):]
    assert "for(const box of ['#settings','#modelCol'])" in held[:400], "an update no longer holds the settings' controls"


if __name__ == "__main__":
    sys.exit(main())
