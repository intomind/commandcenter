"""The update of a device's firmware and model, through the program and the
page alone.

    python3 tests/test_update.py

One press updates both of the device's firmware copies, or its model, and
every sentence a person reads on the way is one of the words held in
tests/update-words.json. The program's flow runs on
the library against a stand-in that behaves as the device does, written as
tests_support.One; the page alone's runs in tests/browser_link.mjs against
its own stand-in. This suite checks the program's flow, and the page's
Update section rendered from what either link says.
"""
from __future__ import annotations
import asyncio, json, pathlib, re, shutil, sys, tempfile, traceback
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import hub                                                           # noqa: E402
#: The program's own fetch, which the update's tests use against a site of
#: their own, kept before the program's suite replaces it with one that
#: reaches no network.
REAL_FETCH = hub.fetch_image
from aiohttp import web                                              # noqa: E402
from aiohttp.test_utils import TestServer                           # noqa: E402
from intomind import client as C                                     # noqa: E402
from test_hub import HUB_HTML, PAGE_ROUTES, ROOT, Req, make_program, refusal, render_page   # noqa: E402
from tests_support import MODEL_ID, MODEL_NAME, Client, One, update_file   # noqa: E402

#: The sentences an update shows, as tests/update-words.json holds them,
#: byte for byte.
WORDS = json.loads((ROOT / "tests" / "update-words.json").read_text())


def page_words() -> dict:
    """The page's own table of the sentences, `UPDATE_SAY`, as it ships:
    each group on a line of its own, its sentences written as JSON."""
    block = re.search(r"\nconst UPDATE_SAY=\{\n(.*?)\n\};\n", HUB_HTML, re.S)
    assert block, "the page has no UPDATE_SAY"
    out = {}
    for line in block.group(1).splitlines():
        m = re.fullmatch(r"  ([a-z]+):(\{.*\}),?", line)
        assert m, f"a line of the page's UPDATE_SAY is not one group: {line}"
        out[m.group(1)] = json.loads(m.group(2))
    return out


def test_every_sentence_the_page_and_the_program_show_is_in_the_update_words_word_for_word():
    """The words are held in tests/update-words.json, and each sentence
    the program shows and each the page shows is that file's, byte for
    byte, with nothing added. The page shows every group. The program
    shows what is said while what the site
    offers is read and when it cannot be read, when a model waits on the
    firmware and when
    nothing is offered for a device, the steps, the end, the stops and
    their reasons, its refusal of a request while an update runs, and a
    head from the site that could not be fetched."""
    assert set(WORDS) == {"about", "buttons", "lines", "notes", "asks", "steps", "done", "stops", "holds",
                          "heads", "states", "reasons"}, sorted(WORDS)
    page = page_words()
    assert page == {k: v for k, v in WORDS.items() if k != "about"}, \
        sorted(set(page) ^ set(WORDS))
    assert set(hub.UPDATE_SAY) == {"lines", "steps", "done", "stops", "holds", "heads", "reasons"}
    for group, said in hub.UPDATE_SAY.items():
        for key, text in said.items():
            assert WORDS[group].get(key) == text, (group, key, text)
    assert {k: set(v) for k, v in hub.UPDATE_SAY.items()} == {
        "lines": {"model.firmware", "source.reading", "source.unreadable", "source.unreadable.plain", "none.offered"},
        "steps": set(WORDS["steps"]), "done": set(WORDS["done"]), "stops": set(WORDS["stops"]),
        "holds": {"other"}, "heads": {"fetch", "fetch.plain"}, "reasons": set(WORDS["reasons"])}
    assert hub.say("stops", "battery") == "Charge the device above 5%, or plug it in, before updating."
    assert hub.say("steps", "send.first", to="1.4.6", percent=42) == \
        "Sending firmware 1.4.6 to the device: 42%."


def say(group, key, **values) -> str:
    text = WORDS[group][key]
    for k, v in values.items():
        text = text.replace("{" + k + "}", str(v))
    return text


def devices_json(*entries) -> bytes:
    """The site's list of devices, as the download repository writes it:
    each entry a name, the folder its files are in, and the hardware
    versions that folder's firmware is built for."""
    return json.dumps({"devices": [dict(name=n, folder=f, hardware=h) for n, f, h in entries]}, indent=2).encode()


def heads_json(*entries) -> bytes:
    """A model's list of heads, as the download repository writes it: each
    entry a name, what the head gives, and its file."""
    return json.dumps({"heads": [dict(name=n, gives=g, file=f) for n, g, f in entries]}, indent=2).encode()


#: The heads the site offers for Mu 171K, as the download repository lists
#: them.
HEADS = (("age", "age, in years", "age.imh"), ("sex", "a score, higher for female", "sex.imh"))


def head_file(name: str, in_dim: int = 96, model: str = MODEL_ID) -> bytes:
    """A head file in the form the site serves one: it begins IMHD, its
    name is at bytes 10 to 26, zero padded, and the id of the model it was
    trained with at bytes 32 to 40. This one takes an embedding of
    `in_dim` values, the width the stand-in One's model gives."""
    from intomind import protocol as P
    blob = P.build_head([[3] * in_dim], [0], [1.0], name=name, encoder_id=model)
    assert blob[:4] == b"IMHD" and blob[10:26] == name.encode().ljust(16, b"\0") and blob[32:40].hex() == model
    return blob


def site_heads(model: str = MODEL_ID, in_dim: int = 96) -> dict:
    """Mu 171K's heads on the site, by path, as the download repository
    puts them under the model's folder: its list, and each head's file."""
    return {"model/mu-171k/heads.json": heads_json(*HEADS),
            **{f"model/mu-171k/head/{f}": head_file(n, in_dim, model) for n, _, f in HEADS}}


def _body(resp) -> dict:
    return json.loads(resp.text)


class Room:
    """The program with stand-in Ones on the air, reached through the
    library's own Device, its update site served on a port of this test's
    own, its note kept in a folder of its own, and the update's times
    scaled down. Used inside the test's own event loop."""

    TIMES = dict(DROP_WAIT_S=1.2, BOOT_WAIT_S=0.3, FETCH_S=1,
                 RECONNECT_S=dict(first=0.1, longest=0.2, listen=0.3, limit=2.5))
    #: How often the library's clock resync, which the program runs, asks
    #: each device for its clock here.
    CLOCK_S = 0.05

    def __init__(self, *ones):
        self.ones = list(ones)
        self.files, self.fetched, self.hangs = {}, [], set()
        self.closing = None
        self.release()

    def release(self, firmware="1.4.6", model=MODEL_ID, *, device="one", **files):
        """What a release puts on the site, as the download repository
        builds it: the list of devices, a One on hardware 1.1.7 in the
        folder `device`, what that folder offers and its firmware, and the
        model, with no heads, `files` replacing any by its path."""
        version = tuple(int(x) for x in firmware.split("."))
        folder = f"{device}/fw/" + firmware.replace(".", "-")
        self.files = {"devices.json": devices_json(("IntoMind One", device, ["1.1.7"])),
                      f"{device}/latest.json": json.dumps({"firmware": firmware,
                                                          "model": {"name": MODEL_NAME, "id": model}}).encode(),
                      f"{folder}/app-a.imup": update_file("app", 0, version),
                      f"{folder}/app-b.imup": update_file("app", 1, version),
                      "model/mu-171k/weights.imup": update_file("weights", model=model)}
        self.files.update(files)

    async def _serve(self, request):
        path = request.match_info["path"]
        self.fetched.append(path)
        if path in self.hangs:
            await asyncio.wait_for(self.closing.wait(), 30)
        if path not in self.files:
            return web.Response(status=404)
        return web.Response(body=self.files[path])

    async def __aenter__(self):
        self.where = pathlib.Path(tempfile.mkdtemp(prefix="cc_update_"))
        from intomind import session as S
        self.saved = dict(client=C.BleakClient, scan=hub.ble_scan, hub=hub.hub, notes=hub.NOTES,
                          source=hub.UPDATE_SOURCE, fetch=hub.fetch_image, resync=S.Session.resync_loop,
                          times={k: getattr(hub, k) for k in self.TIMES})
        library_loop = S.Session.resync_loop

        def resync_loop(session, period_s=120.0):
            return library_loop(session, self.CLOCK_S)
        S.Session.resync_loop = resync_loop
        C.BleakClient = Client
        Client.AIR = {o.address: o for o in self.ones}

        async def scan(timeout=10.0, on_device=None, stop=None):
            found = [SimpleNamespace(address=o.address, name=o.name, details={}) for o in self.ones
                     if o.on and not o.away]
            for bd in found:
                if on_device is not None:
                    on_device(bd)
            return found
        hub.ble_scan = scan
        hub.hub = self.program = make_program()
        hub.NOTES = self.where / "updates.json"
        for k, v in self.TIMES.items():
            setattr(hub, k, v)
        hub.fetch_image = REAL_FETCH
        self.closing = asyncio.Event()
        app = web.Application()
        app.router.add_get("/release/{path:.*}", self._serve)
        self.server = TestServer(app, host="127.0.0.1")
        await self.server.start_server()
        hub.UPDATE_SOURCE = str(self.server.make_url("/release"))
        self.site = hub.site_name(hub.UPDATE_SOURCE)
        return self

    async def __aexit__(self, *exc):
        for u in list(self.program.units.values()):
            flow = self.program.updates.get(u.id)
            if flow is not None and flow.running:
                flow.cancel()
            await self.program._remove(u)
        if self.program._resync is not None:
            self.program._resync.cancel()
        self.closing.set()
        await self.server.close()
        C.BleakClient, hub.ble_scan, hub.hub = self.saved["client"], self.saved["scan"], self.saved["hub"]
        from intomind import session as S
        S.Session.resync_loop = self.saved["resync"]
        hub.NOTES, hub.UPDATE_SOURCE, hub.fetch_image = self.saved["notes"], self.saved["source"], self.saved["fetch"]
        for k, v in self.saved["times"].items():
            setattr(hub, k, v)
        shutil.rmtree(self.where, ignore_errors=True)

    async def connect(self, k=0):
        """Scan, and connect the k-th One, as a person's pick does."""
        await hub.api_scan(Req())
        await self.program._scan_task
        await hub.api_connect(Req({"address": self.ones[k].address}))
        await self.until(lambda: self.program.site_devices is not None or self.program.latest_error is not None)

    def unit(self, k=0):
        return self.program.units.get(self.ones[k].device_id)

    def update(self, k=0) -> dict:
        u = self.unit(k)
        return u._update_status() if u is not None else None

    async def press(self, k=0, what="firmware"):
        return await hub.api_update_start(Req({"device": self.ones[k].device_id, "what": what}))

    async def until(self, cond, seconds=20.0):
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        while not cond():
            if loop.time() > end:
                raise AssertionError("waited for something that never happened")
            await asyncio.sleep(0.005)

    async def ended(self, k=0, seconds=30.0) -> dict:
        """The update of the k-th One, once it has ended."""
        ident = self.ones[k].device_id
        await self.until(lambda: ident in self.program.updates and not self.program.updates[ident].running,
                         seconds)
        flow = self.program.updates[ident]
        return dict(said=flow.said, head_note=flow.head_note, what=flow.what)

    async def said_now(self, text, k=0, seconds=20.0):
        ident = self.ones[k].device_id
        await self.until(lambda: ident in self.program.updates and self.program.updates[ident].said == text, seconds)


def update_test(fn):
    """A test whose body is a coroutine, run in an event loop of its own."""
    def run():
        asyncio.run(fn())
    run.__name__ = fn.__name__
    run.__doc__ = fn.__doc__
    return run


def _copies(one) -> list:
    return [".".join(map(str, c["version"])) for c in one.copies]


def _ops(one, since=0, kind="control") -> list:
    return [w for k, w in one.heard[since:] if k == kind]


@update_test
async def test_a_firmware_update_runs_both_passes_and_sends_nothing_but_its_own():
    """One press writes the copy the device
    does not run, restarts into it, writes the other and restarts again,
    and ends with done.firmware, both copies holding the new firmware. A
    device that streamed is stopped and streams again after. From the press
    to the end only the update's own messages reach the device and the
    library's clock resync, which the program runs, and nothing is lost. The
    clock resync asks nothing of the device while a file is carried to it,
    and a clock exchange that fails while the device restarts says nothing.
    Each step says its sentence, with its step of two. A restart shows no
    drop, and the state reads restarting meanwhile. The battery level the
    device's status last reported is in its status whenever it is
    connected, with nothing asked of the device for it."""
    one = One()
    async with Room(one) as r:
        await r.connect()
        up = r.update()
        assert up["firmware"] == "available" and up["model"] == "current" and up["model_name"] == MODEL_NAME, up
        assert r.unit().live and one.streaming
        h0, c0, e0 = len(one.heard), one.connections, len(r.program.emitted)
        states, levels, emit = [], [], r.program.emit

        async def watched(m):
            if m.get("type") == "status":
                states.append([(x["state"], x["connected"], (x["update"] or {}).get("said"))
                               for x in m.get("linked", []) if x["device"] == one.device_id])
                levels.extend(x["battery_percent"] for x in m.get("linked", [])
                              if x["device"] == one.device_id and x["connected"])
            await emit(m)
        r.program.emit = watched
        pressed = await r.press()
        done = await r.ended()
        # The device streams once it has taken the start, and the program has
        # the live view on once it has heard the device's answer to it.
        await r.until(lambda: one.streaming and r.unit().live)
        assert pressed.status == 200
        assert done["said"] == say("done", "firmware", to="1.4.6"), done
        assert _copies(one) == ["1.4.6", "1.4.6"] and one.confirmed and one.running == 0
        assert [w for k, w in one.heard[h0:] if k == "update"].count("activate") == 2
        control = set(_ops(one, h0))
        # The update's own: its checks, the stream stopped, the connect steps
        # after each restart, and the stream started again once it ends.
        allowed = {"get_battery", "get_boot_info", "get_model_info", "stop_stream", "set_leadoff", "time_sync",
                   "get_name", "set_samples_per_packet", "reset_epoch", "start_stream"}
        assert control <= allowed, control - allowed
        # The library's connect exchanges the clock once, and the program
        # calibrates it over five more: any beyond those is the clock resync,
        # which ran, and none reached the device while a file was carried.
        assert _ops(one, h0).count("time_sync") > 6 * (one.connections - c0), "the clock resync never ran"
        assert ("control", "time_sync") not in one.heard_in_transfer, one.heard_in_transfer
        assert one.lost == [], one.lost
        # The battery the device's status last reported is in its entry
        # whenever it is connected, from the reads above and nothing more.
        assert levels and set(levels) == {61}, set(levels)
        seen = [s for st in states for _, _, s in st if s]
        for text in ("Step 1 of 2. " + say("steps", "fetch.firmware", to="1.4.6", site=r.site),
                     "Step 1 of 2. " + say("steps", "check.first", to="1.4.6"),
                     "Step 1 of 2. " + say("steps", "restart.first", to="1.4.6"),
                     "Step 2 of 2. " + say("steps", "check.backup"), "Step 2 of 2. " + say("steps", "restart.backup")):
            assert text in seen, (text, sorted(set(seen)))
        assert any(re.fullmatch(r"Step 1 of 2\. Sending firmware 1\.4\.6 to the device: \d+%\.", s) for s in seen)
        assert any(re.fullmatch(r"Step 2 of 2\. Sending firmware 1\.4\.6 to the backup copy: \d+%\.", s) for s in seen)
        assert any(st == "restarting" and not on for x in states for st, on, _ in x), "the state never read restarting"
        said = [m for m in r.program.emitted[e0:] if m.get("device") == one.device_id and m.get("type") in ("note", "error")]
        assert said == [], said
        assert r.update()["firmware"] == "current" and r.unit().live and not hub.NOTES.exists()
        # Up to date, with no button.
        panel = _panel(r)
        assert panel["now"] == say("lines", "firmware.current", to="1.4.6") and panel["app_hidden"], panel


def _panel(r, k=0, press=(), **routes) -> dict:
    """The page's Update section, rendered by the page from the program's
    status, and what each press sent and asked."""
    status = json.loads(json.dumps(r.program.status(), default=str))
    out = render_page({"scenario": "operations", "routes": {**PAGE_ROUTES, **routes}, "statuses": [status],
                       "press": list(press)})
    return {**out["update"], "presses": out.get("presses", {}), "confirms": out.get("confirms")}


@update_test
async def test_an_update_pressed_while_the_device_connects_waits_for_its_connect_steps():
    """An update pressed while the program's steps after a device connects
    still run, as it can be once what the site offers is known from before,
    waits for them to end before it sends anything: the steps start the
    stream as they do with no press, and the update then runs as from a
    press after them, the stream stopped, both passes sent and the stream
    started again, with nothing said but the update's own. So it is whether
    it is pressed as the steps read what the device is set to, or as they
    start its stream."""
    for step in ("refresh_config", "_start"):
        one = One()
        async with Room(one) as r:
            await r.connect()
            await hub.api_disconnect(Req({"device": one.device_id}))
            reached, go, original = asyncio.Event(), asyncio.Event(), getattr(hub.Unit, step)

            async def held(unit, *a, **kw):
                reached.set()
                await go.wait()
                return await original(unit, *a, **kw)
            setattr(hub.Unit, step, held)
            try:
                connecting = asyncio.get_running_loop().create_task(
                    hub.api_connect(Req({"address": one.address})))
                await asyncio.wait_for(reached.wait(), 20)
                h0, e0 = len(one.heard), len(r.program.emitted)
                pressed = await r.press()
                await asyncio.sleep(0.5)
                early = [w for w in one.heard[h0:] if w != ("control", "time_sync")]
                go.set()
                await connecting
            finally:
                setattr(hub.Unit, step, original)
            assert pressed.status == 200, (step, pressed.text)
            assert early == [], (step, early)
            done = await r.ended()
            assert done["said"] == say("done", "firmware", to="1.4.6"), (step, done)
            await r.until(lambda: one.streaming and r.unit() is not None and r.unit().live)
            assert _copies(one) == ["1.4.6", "1.4.6"], (step, _copies(one))
            said = [m for m in r.program.emitted[e0:] if m.get("device") == one.device_id
                    and m.get("type") in ("note", "error")]
            assert said == [], (step, said)


@update_test
async def test_the_checks_before_anything_is_sent():
    """Under 5 percent and not plugged in, a
    running copy on trial, and a site that cannot be reached, answers an
    error, never answers, offers a file that is not the update asked for,
    or offers a list that cannot be read or names no model with a name and
    an id each stop before anything is sent. A fetch that failed says why,
    and the rest say no reason. At 4 percent plugged in, and at 5 percent,
    the update runs."""
    one = One(battery=4)
    async with Room(one) as r:
        await r.connect()
        h0, e0 = len(one.heard), len(r.program.emitted)
        await r.press()
        assert (await r.ended())["said"] == say("stops", "battery")
        # A stop is said once as an error, in its own sentence, for the
        # page's error notice.
        errors = [m["text"] for m in r.program.emitted[e0:] if m.get("type") == "error" and m.get("device") == one.device_id]
        assert errors == [say("stops", "battery")], errors
        one.charger = "charging"
        await r.press()
        assert (await r.ended())["said"] == say("done", "firmware", to="1.4.6")
        one.charger, one.battery_percent = "no input", 5
        r.release("1.4.7")
        await hub.api_update_check(Req())
        await r.press()
        assert (await r.ended())["said"] == say("done", "firmware", to="1.4.7")
        assert [w for k, w in one.heard[h0:] if k == "update"].count("start") == 4
        # A copy on trial at the press.
        one.confirmed = False
        h0 = len(one.heard)
        r.release("1.4.8")
        await hub.api_update_check(Req())
        await r.press()
        assert (await r.ended())["said"] == say("stops", "starting")
        assert _ops(one, h0, "update") == []
        one.confirmed = True

        def stop(why):
            return say("stops", "fetch.firmware", to="1.4.8", site=r.site, reason=why)
        said = []
        r.files.pop("one/fw/1-4-8/app-b.imup")
        await r.press()
        said.append((await r.ended())["said"])
        r.release("1.4.8")
        r.hangs.add("one/fw/1-4-8/app-a.imup")
        await r.press()
        said.append((await r.ended())["said"])
        r.hangs.clear()
        r.files["one/fw/1-4-8/app-a.imup"] = update_file("app", 1, (1, 4, 8))
        await r.press()
        said.append((await r.ended())["said"])
        r.release("1.4.8")
        for odd in (b"<html>", json.dumps({"firmware": "1.4.8", "model": {"name": MODEL_NAME}}).encode()):
            r.files["one/latest.json"] = odd
            await r.press()
            said.append((await r.ended())["said"])
        r.release("1.4.8")
        site, hub.UPDATE_SOURCE = hub.UPDATE_SOURCE, "http://127.0.0.1:9/release"
        await r.press()
        said.append((await r.ended())["said"].replace("127.0.0.1:9/release", r.site))
        hub.UPDATE_SOURCE = site
        plain = say("stops", "fetch.firmware.plain", to="1.4.8", site=r.site)
        assert said == [stop(say("reasons", "site.status", status=404)), stop(say("reasons", "site.timeout", seconds=1)),
                        plain, plain, plain, stop(say("reasons", "site.unreachable"))], said
        assert _ops(one, h0, "update") == []


@update_test
async def test_a_stopped_update_carries_on_from_the_device_s_own_count():
    """A link that drops while the file
    is sent stops the update, saying the device runs what it ran, and the
    same press again carries on from the device's own count and finishes
    both passes. A device that holds part of another file is told to drop
    it, and the update runs. One restarted after a broken transfer is sent
    the file from the start."""
    one = One()
    async with Room(one) as r:
        await r.connect()
        one.drop_at = dict(target="app", bytes=5000)
        await r.press()
        assert (await r.ended())["said"] == say("stops", "send.first", to="1.4.6", was="1.4.5",
                                                reason=say("reasons", "link"))
        held = len(one.transfer["held"])
        await r.connect()
        s0 = len(one.starts)
        await r.press()
        assert (await r.ended())["said"] == say("done", "firmware", to="1.4.6")
        assert one.starts[s0] >= held and _copies(one) == ["1.4.6", "1.4.6"], (held, one.starts)
    # Part of another file.
    two = One(device_id="0011223344556678", address="02:00:00:00:01:02")
    async with Room(two) as r:
        await r.connect()
        other = update_file("app", 1, (1, 4, 9))
        import hashlib
        two.transfer = dict(target="app", total=len(other), id=hashlib.sha256(other).digest()[:8],
                            held=bytearray(other[:4128]), state="receiving", refusal=None, verified=False,
                            flushed=1, written=False, copy=1)
        h0 = len(two.heard)
        await r.press()
        assert (await r.ended())["said"] == say("done", "firmware", to="1.4.6")
        ops = _ops(two, h0, "update")
        assert ops[:3] == ["start", "abort", "start"], ops[:6]
        # Restarted after a broken transfer: from the start.
        r.release("1.4.7")
        await hub.api_update_check(Req())
        file = r.files["one/fw/1-4-7/app-b.imup"]
        two.transfer = dict(target="app", total=len(file), id=hashlib.sha256(file).digest()[:8],
                            held=bytearray(file[:4128]), state="receiving", refusal=None, verified=False,
                            flushed=1, written=False, copy=1)
        two.restart("software")
        await r.until(lambda: not r.unit().connected)
        await r.until(lambda: two.on)
        await r.connect()
        s0 = len(two.starts)
        await r.press()
        assert (await r.ended())["said"] == say("done", "firmware", to="1.4.7")
        assert two.starts[s0] == 0, two.starts


@update_test
async def test_a_device_that_already_holds_the_whole_file_is_said_to_be_checking_it_before_its_verdict():
    """A device that holds the whole of the same file at the press, as a
    link that dropped once the last write was in leaves it, answers START
    with the file's length, so no data is sent and FINISH asks for its
    verdict next. The library reports that as the whole file, so the line
    goes from the sending sentence to the device checking the file before
    the verdict, and on to the restart, and the update ends with
    done.firmware, both copies holding the new firmware."""
    one = One()
    async with Room(one) as r:
        await r.connect()
        file = r.files["one/fw/1-4-6/app-b.imup"]
        one.hold("app", file, len(file))
        h0, s0, seen, emit = len(one.heard), len(one.starts), [], r.program.emit

        async def watched(m):
            if m.get("type") == "status":
                for x in m.get("linked", []):
                    said = (x["update"] or {}).get("said") if x["device"] == one.device_id else None
                    if said and (not seen or seen[-1] != said):
                        seen.append(said)
            await emit(m)
        r.program.emit = watched
        await r.press()
        done = await r.ended()
        assert done["said"] == say("done", "firmware", to="1.4.6"), done
        assert _copies(one) == ["1.4.6", "1.4.6"] and one.confirmed, one.copies
        asked = [w for k, w in one.heard[h0:] if k in ("update", "data")]
        assert one.starts[s0] == len(file) and asked[:2] == ["start", "finish"], (one.starts[s0:], asked[:4])
        sending, checking, restarting = (say("steps", "prefix", n=1) + say("steps", key, to="1.4.6", percent=0)
                                         for key in ("send.first", "check.first", "restart.first"))
        assert sending in seen and restarting in seen, seen
        assert seen[seen.index(sending):seen.index(restarting) + 1] == [sending, checking, restarting], seen


def _starts_and_drops(one, since=0) -> list:
    """What the device was asked of a transfer's beginning and end since
    `since`: start, and abort, the drop of what it holds."""
    return [w for w in _ops(one, since, "update") if w in ("start", "abort")]


@update_test
async def test_a_leftover_that_does_not_match_the_file_is_dropped_and_sent_again_in_the_same_press():
    """A device that holds part of the same file with bytes that do not
    match it, as an older sender that lost a piece in the middle leaves
    them, carries on from its own count, and the first progress check
    finds its checksum differs from the file's. Within the same press the
    library tells the device to drop what it holds and sends the file once
    more from the start, at the next smaller size, and the update ends as
    it should, with no stop said and no switching off. So for the
    firmware, and for a model, changed and installed: the device was asked
    to start, then to drop, then to start again from zero."""
    one = One()
    async with Room(one) as r:
        await r.connect()
        one.hold("app", r.files["one/fw/1-4-6/app-b.imup"], 4128, wrong=True)
        h0, s0 = len(one.heard), len(one.starts)
        await r.press()
        assert (await r.ended())["said"] == say("done", "firmware", to="1.4.6")
        assert _starts_and_drops(one, h0)[:3] == ["start", "abort", "start"] and one.starts[s0:s0 + 2] == [4128, 0], \
            (_starts_and_drops(one, h0), one.starts[s0:])
        assert _copies(one) == ["1.4.6", "1.4.6"]
    for model in ("aaaaaaaaaaaaaaaa", None):
        one = One(firmware=(1, 4, 7), model=model)
        async with Room(one) as r:
            await r.connect()
            assert r.update()["model"] == ("other" if model else "broken"), r.update()
            one.hold("weights", r.files["model/mu-171k/weights.imup"], 4128, wrong=True)
            h0, s0 = len(one.heard), len(one.starts)
            await r.press(what="model")
            assert (await r.ended())["said"] == say("done", "model", model=MODEL_NAME), model
            assert _starts_and_drops(one, h0)[:3] == ["start", "abort", "start"] and one.starts[s0:s0 + 2] == [4128, 0], \
                (model, _starts_and_drops(one, h0), one.starts[s0:])
            assert one.model_works and one.model == MODEL_ID


@update_test
async def test_a_mismatch_that_repeats_stops_with_the_file_arrived_damaged():
    """When the file the library sends once more from the start, at each
    smaller size, 101 and then 20, also arrives at the device with bytes
    that do not match it, the update stops with the reason that the file
    arrived damaged, saying the device runs what it ran, and the program
    sends nothing again for it. The next press carries the update to its
    end, with no switching off."""
    one = One()
    async with Room(one) as r:
        await r.connect()
        one.hold("app", r.files["one/fw/1-4-6/app-b.imup"], 4128, wrong=True)
        one.garbles = 2
        h0 = len(one.heard)
        await r.press()
        assert (await r.ended())["said"] == say("stops", "send.first", to="1.4.6", was="1.4.5",
                                                reason=say("reasons", "verify.hash"))
        assert _starts_and_drops(one, h0) == ["start", "abort", "start", "abort", "start", "abort"], \
            _starts_and_drops(one, h0)
        assert _copies(one) == ["1.4.5", "1.4.5"] and r.unit().connected
        await r.press()
        assert (await r.ended())["said"] == say("done", "firmware", to="1.4.6")
        assert _copies(one) == ["1.4.6", "1.4.6"]


def _today(r, text: str) -> bool:
    """Whether `text` is one of the sentences a firmware update of 1.4.6
    shows on its way on any link: a step of either pass, with its step of
    two, or its end."""
    if text == say("done", "firmware", to="1.4.6"):
        return True
    for n in (1, 2):
        for key in ("fetch.firmware", "send.first", "check.first", "restart.first", "send.backup", "check.backup",
                    "restart.backup"):
            form = re.escape(say("steps", "prefix", n=n) + say("steps", key, to="1.4.6", site=r.site, percent="\0"))
            if re.fullmatch(form.replace("\\\0", r"\d+").replace("\0", r"\d+"), text):
                return True
    return False


@update_test
async def test_an_update_finishes_on_a_link_that_does_not_carry_writes_of_244_bytes():
    """The size of an update's writes. A link of 104 carries writes of 101
    bytes, and one of 23 writes of 20. A longer write it refuses, as BlueZ
    does, drops with no sign, as is reported on iOS, or cuts to what it
    carries with no sign, as Android documents, and its system reports no
    size for it, so the library starts at 244. When a write is refused, or
    the device's progress check shows the data is not arriving whole, the
    library starts the file again, at 101 and then at 20. On a link of 104
    in each of the three ways, and on one of 23 in each, the update ends
    with done.firmware, both copies holding the new firmware, the file
    started again in each pass and nothing else asked again, and every
    sentence on the way is one the update shows on any link, the
    percentage going back only to 0, where the file starts again. A link of
    23 that cuts each longer write to 20 bytes brings the device a file
    whose first 32 bytes are not those sent: the device refuses it there
    and answers that the transfer failed at 32, with its checksum over
    every byte of every write it was fed, and the library starts the file
    again at 101 and then at 20, the percentage never going up and back
    down. On a link of 247 the writes are of 244 bytes and nothing starts
    again, as before."""
    for size, way in ((104, "refuses"), (104, "drops"), (104, "cuts"), (23, "refuses"), (23, "drops"),
                      (23, "cuts"), (247, "refuses")):
        one = One()
        one.link = (size, way)
        async with Room(one) as r:
            await r.connect()
            h0, seen, emit = len(one.heard), [], r.program.emit

            async def watched(m):
                if m.get("type") == "status":
                    for x in m.get("linked", []):
                        said = (x["update"] or {}).get("said") if x["device"] == one.device_id else None
                        if said and (not seen or seen[-1] != said):
                            seen.append(said)
                await emit(m)
            r.program.emit = watched
            await r.press()
            done = await r.ended()
            assert done["said"] == say("done", "firmware", to="1.4.6"), (size, way, done)
            assert _copies(one) == ["1.4.6", "1.4.6"] and one.confirmed, (size, way, one.copies)
            again = {104: ["abort", "start"], 23: ["abort", "start", "abort", "start"], 247: []}[size]
            asked = [w for k, w in one.heard[h0:] if k == "update" and w != "query"]
            assert asked == (["start"] + again + ["finish", "activate"]) * 2, (size, way, asked)
            taken = [w for k, w in one.heard[h0:] if k == "data"]
            assert max(taken) == min(size - 3, 244), (size, way, max(taken))
            assert all(_today(r, s) for s in seen), (size, way, [s for s in seen if not _today(r, s)])
            for n, send in ((1, "send.first"), (2, "send.backup")):
                head = say("steps", "prefix", n=n) + say("steps", send, to="1.4.6", percent="")[:-2]
                percents = [int(s[len(head):-2]) for s in seen if s.startswith(head)]
                assert percents and all(b >= a or b == 0 for a, b in zip(percents, percents[1:])), \
                    (size, way, n, percents)
                if (size, way) == (23, "cuts"):
                    assert all(b >= a for a, b in zip(percents, percents[1:])), (size, way, n, percents)


@update_test
async def test_a_file_refused_at_its_first_32_bytes_is_answered_as_the_device_answers_it():
    """As the firmware does it. A file whose first 32
    bytes the device refuses fails there: every later write is dropped, the
    progress check says the transfer failed at 32 bytes, with the checksum
    over the whole write that brought the 32nd byte on firmware 1.4.6 and
    over those 32 bytes from 1.4.7, and FINISH answers with the device's
    verdict, no transfer on 1.4.6 and verification failed from 1.4.7. A
    model's transfer refused so leaves the model stopped until that FINISH,
    or an ABORT, after which it runs again, since nothing was written."""
    import hashlib, itertools, struct, zlib
    from intomind import protocol as P
    for firmware, (target, file, verdict, end) in itertools.product(
            ((1, 4, 6), (1, 4, 7)), (("app", update_file("app", 1, key=2), "key id", "finish"),
                                     ("app", update_file("app", 0), "slot", "finish"),
                                     ("weights", update_file("weights", key=2), "key id", "finish"),
                                     ("weights", update_file("weights", key=2), "key id", "abort"))):
        one = One(firmware=firmware)
        newer = firmware >= (1, 4, 7)
        answers = []
        one.client = SimpleNamespace(notified={P.UPDATE_CONTROL: lambda _sender, data: answers.append(bytes(data))})

        async def ask(write: bytes) -> bytes:
            n = len(answers)
            one._update(write)
            await asyncio.sleep(0)
            return answers[n]
        started = await ask(P.encode_update_start(target, 0, len(file), hashlib.sha256(file).digest()[:8]))
        assert started[:2] == bytes([P.UPDATE_OPS["start"], 0]), started
        first = file[:One.CHUNK]
        one._data(first)
        one._data(file[One.CHUNK:2 * One.CHUNK])
        assert one.model_stopped is (target == "weights"), (target, one.model_stopped)
        checked = await ask(P.encode_update_op("query"))
        crc = zlib.crc32(first[:32] if newer else first)
        assert checked == bytes([P.UPDATE_OPS["query"], 0]) + struct.pack("<BII", 3, 32, crc), (firmware, checked)
        ended = await ask(P.encode_update_op(end))
        code = {v: k for k, v in P.VERIFY_RESULTS.items()}[verdict]
        assert ended == (bytes([P.UPDATE_OPS["finish"], 6 if newer else 4, code]) if end == "finish"
                         else bytes([P.UPDATE_OPS["abort"], 0])), (firmware, target, verdict, end, ended)
        assert not one.model_stopped and one.model_works, (target, end, one.model_stopped, one.model_works)


@update_test
async def test_a_finish_asked_again_after_one_that_verified_is_answered_as_the_device_answers_it():
    """As the firmware does it. FINISH asked again after one that verified
    finds no transfer under way, and answers no transfer with the verdict
    it holds, verified, without verifying again. The transfer stays
    verified, so ACTIVATE still puts it in force, and a model's transfer
    ends there, its model working no more, since its weights were
    written."""
    import hashlib
    from intomind import protocol as P
    for target, file in (("app", update_file("app", 1)), ("weights", update_file("weights"))):
        one = One(firmware=(1, 4, 7))
        answers = []
        one.client = SimpleNamespace(notified={P.UPDATE_CONTROL: lambda _sender, data: answers.append(bytes(data))})

        async def ask(write: bytes) -> bytes:
            n = len(answers)
            one._update(write)
            await asyncio.sleep(0)
            return answers[n]
        await ask(P.encode_update_start(target, 0, len(file), hashlib.sha256(file).digest()[:8]))
        for at in range(0, len(file), One.CHUNK):
            one._data(file[at:at + One.CHUNK])
        verified = await ask(P.encode_update_op("finish"))
        again = await ask(P.encode_update_op("finish"))
        assert (verified, again) == (bytes([P.UPDATE_OPS["finish"], 0, 0]), bytes([P.UPDATE_OPS["finish"], 4, 0])), \
            (target, verified, again)
        assert not one.model_stopped and one.model_works is (target == "app"), \
            (target, one.model_stopped, one.model_works)
        one.activate_answer_unsent = True
        one._update(P.encode_update_op("activate"))
        assert one.transfer is None and (one.marked == 1 if target == "app" else one.new_model == MODEL_ID), \
            (target, one.transfer, one.marked, one.new_model)


@update_test
async def test_the_device_s_refusals_are_said_with_their_reasons():
    """A device that refuses the file at its
    first 32 bytes stops the update in the refusal's sentence with the
    device's reason, as a file refused at the end is said: the library asks
    FINISH for the verdict and tells the device to drop the file, and
    nothing else is sent. FINISH refusing a damaged file, a wrong
    signature and an older file gives each reason.
    ACTIVATE refused, which the program reads, stops with the reason, and
    the device runs what it ran."""
    one = One()
    async with Room(one) as r:
        await r.connect()
        said, h0 = [], len(one.heard)
        for kw in (dict(key=2), dict(damaged=True), dict(unsigned=True), dict(counter=3)):
            r.files["one/fw/1-4-6/app-b.imup"] = update_file("app", 1, (1, 4, 6), **kw)
            await r.press()
            said.append((await r.ended())["said"])
            if kw == dict(key=2):
                assert _ops(one, h0, "update") == ["start", "query", "finish", "abort"], _ops(one, h0, "update")
                assert _copies(one) == ["1.4.5", "1.4.5"] and r.unit().connected
        r.release()
        assert said == [say("stops", "refused.first", to="1.4.6", was="1.4.5", reason=say("reasons", k))
                        for k in ("verify.key", "verify.hash", "verify.signature", "verify.counter")], said
        one.refuse_activate = 5
        await r.press()
        assert (await r.ended())["said"] == say("stops", "restart.first", to="1.4.6", was="1.4.5",
                                                reason=say("reasons", "device.memory"))
        assert _copies(one)[0] == "1.4.5" and one.running == 0 and r.unit().connected


@update_test
async def test_an_activate_refused_for_the_device_s_memory_leaves_the_device_holding_no_transfer():
    """The firmware lets go of a verified transfer
    as it acts on ACTIVATE, before it writes the mark that starts the new
    copy, so an ACTIVATE refused because the device could not write that
    mark to its memory leaves it holding no transfer, and the stand-in does
    the same: asked again, ACTIVATE is refused as no transfer, and the
    progress check says the device is idle. The update stops with the
    reason, sends ACTIVATE once, and the device runs what it ran."""
    from intomind import protocol as P
    one = One()
    async with Room(one) as r:
        await r.connect()
        h0 = len(one.heard)
        one.refuse_activate = 5
        await r.press()
        assert (await r.ended())["said"] == say("stops", "restart.first", to="1.4.6", was="1.4.5",
                                                reason=say("reasons", "device.memory"))
        assert _ops(one, h0, "update").count("activate") == 1, _ops(one, h0, "update")
        dev = r.unit().dev
        again = await dev._update(P.encode_update_op("activate"))
        asked = await dev._update(P.encode_update_op("query"))
        assert again.status_name == "no transfer" and asked.ok and asked.payload[0] == 0, (again, asked)
        assert _copies(one) == ["1.4.5", "1.4.5"] and one.running == 0 and r.unit().connected


@update_test
async def test_a_finish_refused_with_a_status_and_no_verdict_stops_as_a_refused_file():
    """A FINISH the device refuses with its status and
    no verdict, as it refuses one when it holds no transfer or cannot write
    the last of the file to its memory, which the library gives as a
    refused finish with the device's status, stops as a file the device
    refused, with the status's reason: in the first pass of a firmware
    update the refused file's sentence, in the one pass of Finish the
    update not finished, and in a model's change the model not running,
    since its weights were written. A status's reason is the status's and
    never a verdict's, as busy, which is the device being busy."""
    one = One()
    async with Room(one) as r:
        await r.connect()
        said = []
        for status in (4, 5):
            one.refuse_finish = status
            await r.press()
            said.append((await r.ended())["said"])
        assert said == [say("stops", "refused.first", to="1.4.6", was="1.4.5", reason=say("reasons", k))
                        for k in ("unknown", "device.memory")], said
        assert _copies(one) == ["1.4.5", "1.4.5"] and r.unit().connected
    one = One(firmware=(1, 4, 6))
    async with Room(one) as r:
        hub.NOTES.write_text(json.dumps({one.device_id: {"firmware": "1.4.6", "backup": "unfinished"}}))
        await r.connect()
        assert r.update()["firmware"] == "unfinished", r.update()
        one.refuse_finish = 4
        await r.press()
        assert (await r.ended())["said"] == say("stops", "unfinished", to="1.4.6", reason=say("reasons", "unknown"))
    one = One(firmware=(1, 4, 7), model="aaaaaaaaaaaaaaaa")
    async with Room(one) as r:
        await r.connect()
        one.refuse_finish = 4
        await r.press(what="model")
        assert (await r.ended())["said"] == say("stops", "model.broken", model=MODEL_NAME,
                                                reason=say("reasons", "unknown"))
        assert not one.model_works
    for said, reason in (("no transfer", "unknown"), ("flash", "device.memory"), ("busy", "device.busy"),
                         ("verification failed", "unknown"), ("invalid argument", "unknown"),
                         ("hash", "verify.hash"), ("key id", "verify.key"), ("target", "unknown")):
        assert hub.stop_reason(RuntimeError(f"the device refused the image: {said}"), True) == (True, reason), said


@update_test
async def test_an_activate_whose_write_fails_stops_as_one_the_device_did_not_restart_for():
    """An ACTIVATE whose write fails, as when the device loses it with no
    answer and the system gives up on it, which the Bluetooth library
    raises, never reached the device, so nothing is set to start: the
    update stops with the reason of a link that dropped, in the first pass
    of a firmware update in the sentence of a device that holds the new
    firmware and did not restart into it, in the one pass of Finish the
    update not finished, and in a model's change the model not running, as
    for an ACTIVATE refused. It is sent once, and no restart is waited for,
    nor said to come at the next switching on."""
    async def ends_or_waits(r, waits) -> tuple:
        """What the update says once it ends, or once it waits saying
        `waits`, and whether it still runs."""
        def got():
            flow = r.program.updates.get(r.ones[0].device_id)
            return flow is not None and flow.said and (not flow.running or flow.said == waits)
        await r.until(got)
        flow = r.program.updates[r.ones[0].device_id]
        return flow.said, flow.running
    one = One()
    async with Room(one) as r:
        await r.connect()
        one.loses = {"activate"}
        count = one.count
        await r.press()
        got = await ends_or_waits(r, say("stops", "unanswered.firmware", to="1.4.6"))
        assert got == (say("stops", "restart.first", to="1.4.6", was="1.4.5", reason=say("reasons", "link")),
                       False), got
        assert one.lost.count(("update", "activate")) == 1 and one.count == count and one.marked is None
        assert _copies(one) == ["1.4.5", "1.4.5"] and r.unit().connected
        one.loses = set()
        await r.press()
        assert (await r.ended())["said"] == say("done", "firmware", to="1.4.6")
    one = One(firmware=(1, 4, 6))
    async with Room(one) as r:
        hub.NOTES.write_text(json.dumps({one.device_id: {"firmware": "1.4.6", "backup": "unfinished"}}))
        await r.connect()
        one.loses = {"activate"}
        await r.press()
        got = await ends_or_waits(r, say("stops", "unanswered.firmware", to="1.4.6"))
        assert got == (say("stops", "unfinished", to="1.4.6", reason=say("reasons", "link")), False), got
    one = One(firmware=(1, 4, 7), model="aaaaaaaaaaaaaaaa")
    async with Room(one) as r:
        await r.connect()
        one.loses = {"activate"}
        await r.press(what="model")
        got = await ends_or_waits(r, say("stops", "unanswered.model", model=MODEL_NAME))
        assert got == (say("stops", "model.broken", model=MODEL_NAME, reason=say("reasons", "link")),
                       False), got


@update_test
async def test_activate_s_answer_lost_and_a_drop_seen_late():
    """An answer to ACTIVATE lost while the
    device restarts is not asked for again, and the update goes on from the
    drop. A device that does not restart is said to hold the new firmware
    for its next start, and the update waits for it to be switched off and
    on and connected, then judges the pass and carries on. A drop seen late
    has the boot information asked, the link closed from this side, and the
    device connected again and judged."""
    one = One()
    async with Room(one) as r:
        await r.connect()
        one.activate_answer_lost = True
        await r.press()
        assert (await r.ended())["said"] == say("done", "firmware", to="1.4.6")
        assert _ops(one, 0, "update").count("activate") == 2
        one.activate_answer_lost = False
        one.activate_answer_unsent = True
        r.release("1.4.7")
        await hub.api_update_check(Req())
        await r.press()
        await r.said_now(say("stops", "unanswered.firmware", to="1.4.7"))
        assert r.program.updates[one.device_id].running and r.unit().connected
        one.activate_answer_unsent = False
        one.switch_off_and_on()
        await r.until(lambda: not r.unit().connected)
        await r.until(lambda: one.on)
        await r.connect()
        assert (await r.ended())["said"] == say("done", "firmware", to="1.4.7")
        one.drop_unseen = True
        r.release("1.4.8")
        await hub.api_update_check(Req())
        await r.press()
        assert (await r.ended())["said"] == say("done", "firmware", to="1.4.8")
        assert _copies(one) == ["1.4.8", "1.4.8"]


@update_test
async def test_a_device_not_back_in_time_waits_for_a_press_on_connect():
    """A device that takes longer than the limit to
    come back, and a reconnect the system refuses, each ask for Connect and
    do not stop, and the press carries the update on."""
    for away in (True, False):
        one = One()
        async with Room(one) as r:
            await r.connect()
            if away:
                one.away = True
            else:
                one.refuse_connections = True
            e0 = len(r.program.emitted)
            await r.press()
            await r.said_now(say("steps", "wait"))
            assert r.program.updates[one.device_id].running
            assert not [m for m in r.program.emitted[e0:] if m.get("type") == "error" and m.get("device") == one.device_id]
            one.away = one.refuse_connections = False
            await r.until(lambda: one.on)
            await r.connect()
            assert (await r.ended())["said"] == say("done", "firmware", to="1.4.6"), away


@update_test
async def test_the_first_pass_is_judged_by_the_copy_the_device_runs():
    """Back on its earlier copy after a
    rollback, back on it for another reason, and on the new copy still on
    trial: each stops with its sentence, and the second pass is not sent."""
    for setting, key in (("new_copy_crashes", "back.first"), ("ignores_mark", "same.first"),
                         ("confirm_fails", "starting.after")):
        one = One()
        async with Room(one) as r:
            await r.connect()
            setattr(one, setting, True)
            await r.press()
            assert (await r.ended())["said"] == say("stops", key, to="1.4.6", was="1.4.5"), setting
            assert _ops(one, 0, "update").count("start") == 1


@update_test
async def test_an_unfinished_backup_is_noted_and_finished_by_its_own_press():
    """A link that drops in the second pass stops with
    the update not finished, and the note for the device says so: the
    section reads the update not finished with Finish the update, whose one
    pass ends with done.firmware and clears the note. The note outlasts the
    program, never shows for another device, and a note for another
    firmware than the device runs is ignored and removed."""
    one, two = One(), One(device_id="0011223344556678", address="02:00:00:00:01:02", firmware=(1, 4, 6))
    async with Room(one, two) as r:
        await r.connect()
        one.drop_at = dict(target="app", copy=0, bytes=5000)
        await r.press()
        assert (await r.ended())["said"] == say("stops", "unfinished", to="1.4.6", reason=say("reasons", "link"))
        assert json.loads(hub.NOTES.read_text()) == {one.device_id: {"firmware": "1.4.6", "backup": "unfinished"}}
        await r.connect()
        assert r.update()["firmware"] == "unfinished"
        panel = _panel(r)
        assert panel["now"] == say("lines", "firmware.unfinished", to="1.4.6") and not panel["app_hidden"] \
            and panel["app_text"] == say("buttons", "finish") and panel["app_note"] == WORDS["notes"]["firmware"], panel
        # The program started again reads the same note.
        program = r.program
        hub.hub = r.program = make_program()
        await program._remove(r.program.units.get(one.device_id) or program.units[one.device_id])
        await r.connect()
        assert r.update()["firmware"] == "unfinished"
        await r.connect(1)
        notes = json.loads(hub.NOTES.read_text())
        hub.NOTES.write_text(json.dumps({**notes, two.device_id: {"firmware": "1.4.9", "backup": "unfinished"}}))
        assert r.update(1)["firmware"] == "current"
        assert two.device_id not in json.loads(hub.NOTES.read_text())
        # Boot information that cannot be read before Finish's one pass
        # stops it with the update not finished.
        one.silent = {"get_boot_info"}
        await r.press()
        assert (await r.ended())["said"] == say("stops", "unfinished", to="1.4.6", reason=say("reasons", "stalled"))
        one.silent = set()
        await r.press()
        assert (await r.ended())["said"] == say("done", "firmware", to="1.4.6")
        assert _copies(one) == ["1.4.6", "1.4.6"] and not hub.NOTES.exists()


@update_test
async def test_a_note_the_device_contradicts_is_dropped():
    """A note the device contradicts is dropped (protocol 1.4, section 34).
    A device on firmware 1.4.7 that connects with no update of it running,
    with a note that its backup copy does not hold 1.4.7 yet, is asked for
    its boot information once. Where the copy it does not run ran,
    confirmed itself and holds 1.4.7, the note is removed and the section
    reads up to date. Where that copy holds the older firmware, or the
    device does not answer or refuses, the note stays and the section
    reads the update not finished, with Finish the update. A device on
    1.4.6 with a note keeps it and is sent what it is sent with none, and
    a device with no note is not asked of its copies and never called
    unfinished from them."""
    def note(one, firmware):
        hub.NOTES.write_text(json.dumps({one.device_id: {"firmware": firmware, "backup": "unfinished"}}))

    def noted(one) -> bool:
        return hub.NOTES.exists() and one.device_id in json.loads(hub.NOTES.read_text())

    def boots(one) -> int:
        return _ops(one).count("get_boot_info")

    def older() -> One:
        one = One(firmware=(1, 4, 7))
        one.copies[1]["version"] = (1, 4, 6)
        return one

    one = One(firmware=(1, 4, 7))
    async with Room(one) as r:
        r.release("1.4.7")
        note(one, "1.4.7")
        await r.connect()
        panel = _panel(r)
        assert not noted(one) and boots(one) == 1, (hub.NOTES.exists() and hub.NOTES.read_text(), boots(one))
        assert r.update()["firmware"] == "current" and r.update()["unfinished"] is False, r.update()
        assert panel["now"] == say("lines", "firmware.current", to="1.4.7") and panel["app_hidden"], panel
    for setting, value in ((None, None), ("silent", {"get_boot_info"}), ("refuses", {"get_boot_info"})):
        one = older() if setting is None else One(firmware=(1, 4, 7))
        if setting is not None:
            setattr(one, setting, value)
        async with Room(one) as r:
            r.release("1.4.7")
            note(one, "1.4.7")
            await r.connect()
            panel = _panel(r)
            assert noted(one) and boots(one) == 1, (setting, hub.NOTES.exists() and hub.NOTES.read_text(), boots(one))
            assert r.update()["firmware"] == "unfinished", (setting, r.update())
            assert panel["now"] == say("lines", "firmware.unfinished", to="1.4.7") and not panel["app_hidden"] \
                and panel["app_text"] == say("buttons", "finish"), (setting, panel)
    sent = []
    for with_note in (False, True):
        one = One(firmware=(1, 4, 6))
        async with Room(one) as r:
            r.release("1.4.7")
            if with_note:
                note(one, "1.4.6")
            await r.connect()
            sent.append([w for w in _ops(one) if w != "time_sync"])
            if with_note:
                assert noted(one) and r.update()["unfinished"] is True and boots(one) == 0, (r.update(), boots(one))
    assert sent[0] == sent[1], sent
    one = older()
    async with Room(one) as r:
        r.release("1.4.7")
        await r.connect()
        assert boots(one) == 0 and r.update()["firmware"] == "current" and r.update()["unfinished"] is False \
            and not hub.NOTES.exists(), (boots(one), r.update())


@update_test
async def test_the_stand_in_says_of_the_copy_it_does_not_run_what_section_34_says():
    """The stand-in on firmware 1.4.7 answers its boot information as
    section 34 says, through an update: before it, the copy it does not run
    ran and confirmed itself holding the firmware it runs; from the first
    byte an update writes to that copy until the device next starts, being
    written, with 0.0.0; after each restart the copy it left, which ran and
    confirmed itself, with what that copy holds. A copy it gave up on its
    trial is refused, with the version it holds, at that start and at the
    next, and a copy an update wrote part of and never put in force holds
    no image it would start, with 0.0.0, once the device next starts."""
    from intomind import protocol as P

    def other(one) -> tuple:
        b = P.decode_boot_info(one.boot_bytes())
        return (b.other_state, b.other_version)

    async def starts_again(one):
        count = one.count
        one.switch_off_and_on()
        loop = asyncio.get_running_loop()
        end = loop.time() + 5
        while not (one.on and one.count > count):
            assert loop.time() < end, "it did not start again"
            await asyncio.sleep(0.005)

    one = One(firmware=(1, 4, 7))
    async with Room(one) as r:
        r.release("1.4.8")
        await r.connect()
        trail = [other(one)]

        async def sample():
            while True:
                if other(one) != trail[-1]:
                    trail.append(other(one))
                await asyncio.sleep(0.001)
        sampler = asyncio.create_task(sample())
        await r.press()
        done = await r.ended()
        sampler.cancel()
        assert done["said"] == say("done", "firmware", to="1.4.8"), done
        assert trail == [(3, "1.4.7"), (5, "0.0.0"), (3, "1.4.7"), (5, "0.0.0"), (3, "1.4.8")], trail
    one = One(firmware=(1, 4, 7))
    async with Room(one) as r:
        r.release("1.4.8")
        await r.connect()
        one.new_copy_crashes = True
        await r.press()
        back = await r.ended()
        at_back = other(one)
        await starts_again(one)
        assert back["said"] == say("stops", "back.first", to="1.4.8", was="1.4.7"), back
        assert at_back == (4, "1.4.8") and other(one) == (4, "1.4.8"), (at_back, other(one))
    one = One(firmware=(1, 4, 7))
    one.hold("app", update_file("app", 1, (1, 4, 8)), 5000)
    holding = other(one)
    await starts_again(one)
    assert holding == (5, "0.0.0") and other(one) == (0, "0.0.0"), (holding, other(one))


@update_test
async def test_everything_is_held_while_an_update_runs():
    """While the update runs every request to
    the device is refused with holds.other and none reaches it: what does
    is the library's clock resync alone, while no file is carried. A head
    from the site is refused alike, and nothing more is fetched. Another
    device's
    controls and runs work meanwhile. Disconnect closes the link at once,
    ends the update with nothing more said, and nothing more is sent."""
    one, two = One(), One(device_id="0011223344556678", address="02:00:00:00:01:02")
    async with Room(one, two) as r:
        r.files.update(site_heads())
        await r.connect()
        await r.connect(1)
        await r.until(lambda: r.update()["heads"])
        one.activate_answer_unsent = True
        await r.press()
        await r.said_now(say("stops", "unanswered.firmware", to="1.4.6"))
        u, ident = r.unit(), one.device_id
        h0, f0 = len(one.heard), len(r.fetched)
        held = say("holds", "other", name=u.dev.name)
        answers = []
        for route, body in ((hub.api_config, {"gain": 6}), (hub.api_live, {"on": True}),
                            (hub.api_contact_check, {}), (hub.api_identify, {}), (hub.api_embeddings, {}),
                            (hub.api_select_head, {"slot": 1}), (hub.api_head_remove, {"slot": 1}),
                            (hub.api_head_fetch, {"name": "age"}),
                            (hub.api_predictions, {"on": True}), (hub.api_set_prediction_input, {"source": "natural"}),
                            (hub.api_clear_bonds, {}), (hub.api_update_start, {"what": "firmware"}),
                            (hub.api_run, {"name": "record", "devices": [ident]})):
            answers.append(await refusal(route, Req({**body, "device": ident})))
        for route in (hub.api_battery, hub.api_boot_info, hub.api_model, hub.api_registers, hub.api_prediction_input,
                      hub.api_pipeline_catalog, hub.api_bias_diagnostic):
            answers.append(await refusal(route, Req(query={"device": ident})))
        assert all(a == (409, held) for a in answers), [a for a in answers if a != (409, held)]
        await asyncio.sleep(0.5)
        assert [w for w in one.heard[h0:] if w != ("control", "time_sync")] == [], one.heard[h0:]
        assert r.fetched[f0:] == [], r.fetched[f0:]
        other = await hub.api_config(Req({"gain": 6, "device": two.device_id}))
        assert other.status == 200 and two.heard[-1][0] in ("control", "read")
        e0 = len(r.program.emitted)
        off = await hub.api_disconnect(Req({"device": ident}))
        assert off.status == 200 and not one.client and ident not in r.program.units
        await asyncio.sleep(0.3)
        assert [w for w in one.heard[h0:] if w != ("control", "time_sync")] == [] and \
            not [m for m in r.program.emitted[e0:] if m.get("device") == ident and m.get("type") in ("note", "error")]


@update_test
async def test_the_model_by_its_name_changed_and_installed():
    """The model shows by its name and never its id. A
    change ends with done.model, and says the built-in head is selected
    again. A model fetch that fails leaves it untouched. A change that stops
    before anything was written leaves it as it was, and one that breaks
    after writing began says the model does not run, the section offering
    Install model, which ends with done.model. A model that does not run
    after the restart says so. Each runs on firmware 1.4.7, from which a
    model's update starts. There, no working model reads broken, with
    Install, and Install works; a stopped Install sends no ABORT, and the
    same press carries on from the device's count. The forms of no working
    model on older firmware are in the test that follows."""
    one = One(firmware=(1, 4, 7), model="aaaaaaaaaaaaaaaa")
    async with Room(one) as r:
        await r.connect()
        assert r.update()["model"] == "other"
        panel = _panel(r)
        assert panel["model"] == say("lines", "model.other", model=MODEL_NAME) and \
            panel["weights_text"] == say("buttons", "model", model=MODEL_NAME) and MODEL_ID not in json.dumps(panel), panel
        await r.press(what="model")
        done = await r.ended()
        assert done["said"] == say("done", "model", model=MODEL_NAME) and one.model == MODEL_ID and one.model_works
        assert r.update()["model"] == "current"
        panel = _panel(r)
        assert panel["model"] == say("lines", "model.current", model=MODEL_NAME) and panel["weights_hidden"] \
            and MODEL_ID not in json.dumps(panel), panel
        # A fetch that fails, and a change stopped before anything was written.
        one.model = "aaaaaaaaaaaaaaaa"
        await r.connect() if not r.unit().connected else None
        await r.unit().read_model_id()
        h0 = len(one.heard)
        r.files.pop("model/mu-171k/weights.imup")
        await r.press(what="model")
        assert (await r.ended())["said"] == say("stops", "fetch.model", model=MODEL_NAME, site=r.site,
                                                reason=say("reasons", "site.status", status=404))
        assert _ops(one, h0, "update") == [] and one.model_works
        # A file that is not the update asked for is said with no reason.
        r.release(**{"model/mu-171k/weights.imup": update_file("app", 1)})
        await r.press(what="model")
        assert (await r.ended())["said"] == say("stops", "fetch.model.plain", model=MODEL_NAME, site=r.site)
        assert _ops(one, h0, "update") == [] and one.model_works
        # A file refused at its first 32 bytes is said with the device's
        # reason, and the model runs as before. The library told the device
        # to drop the file, and the program sends no abort of its own.
        r.release(**{"model/mu-171k/weights.imup": update_file("weights", key=2)})
        h1 = len(one.heard)
        await r.press(what="model")
        assert (await r.ended())["said"] == say("stops", "model.unchanged", model=MODEL_NAME,
                                                reason=say("reasons", "verify.key"))
        assert _ops(one, h1, "update") == ["start", "query", "finish", "abort"], _ops(one, h1, "update")
        assert one.model_works and one.model == "aaaaaaaaaaaaaaaa"
        r.release()
        one.drop_at = dict(target="weights", bytes=5000)
        await r.press(what="model")
        assert (await r.ended())["said"] == say("stops", "model.broken", model=MODEL_NAME,
                                                reason=say("reasons", "link"))
        await r.connect()
        assert r.update()["model"] == "broken"
        panel = _panel(r)
        assert panel["model"] == WORDS["lines"]["model.broken"] and \
            panel["weights_text"] == say("buttons", "install", model=MODEL_NAME), panel
        await r.press(what="model")
        assert (await r.ended())["said"] == say("done", "model", model=MODEL_NAME) and one.model_works
        # A model that does not run after its restart.
        r.release(**{"model/mu-171k/weights.imup": update_file("weights", model="bbbbbbbbbbbbbbbb")})
        one.model = "aaaaaaaaaaaaaaaa"
        await r.unit().read_model_id()
        await r.press(what="model")
        assert (await r.ended())["said"] == say("stops", "model.restart", model=MODEL_NAME)
    # No working model on 1.4.7, which says it has no weights, and a
    # stopped Install.
    one = One(firmware=(1, 4, 7), model=None)
    async with Room(one) as r:
        await r.connect()
        assert r.update()["model"] == "broken" and r.update()["model_needs"] is None, r.update()
        panel = _panel(r)
        assert panel["weights_text"] == say("buttons", "install", model=MODEL_NAME) and not panel["weights_hidden"] \
            and panel["model_note"] == WORDS["notes"]["model"], panel
        one.drop_at = dict(target="weights", bytes=5000)
        h0 = len(one.heard)
        await r.press(what="model")
        assert (await r.ended())["said"] == say("stops", "model.broken", model=MODEL_NAME,
                                                reason=say("reasons", "link"))
        assert "abort" not in _ops(one, h0, "update")
        held = len(one.transfer["held"])
        await r.connect()
        s0 = len(one.starts)
        await r.press(what="model")
        assert (await r.ended())["said"] == say("done", "model", model=MODEL_NAME)
        assert one.starts[s0] >= held, (held, one.starts)
        assert one.model_works and one.model == MODEL_ID


async def _model_tab(r) -> bool:
    """Whether the page, rendered from the program's status and its answer
    about the model, shows the Model tab of the device."""
    status = json.loads(json.dumps(r.program.status(), default=str))
    out = render_page({"scenario": "operations", "statuses": [status], "press": [],
                       "routes": {**PAGE_ROUTES, "/api/model": await r.unit().model()}})
    return not out["model_col_hidden"]


@update_test
async def test_the_model_tab_shows_only_while_the_device_s_model_runs():
    """The Model tab shows only while the device's model runs, as the
    program last read it. A device on firmware 1.4.7 whose model does not
    run claims the model and says it has no weights (protocol 1.4, section
    33), and has no Model tab, as a device on firmware 1.4.6 in that state,
    which claims no model, has none. Once Install has put the model on it,
    the tab shows."""
    for firmware in ((1, 4, 6), (1, 4, 7)):
        one = One(firmware=firmware, model=None)
        async with Room(one) as r:
            await r.connect()
            assert r.update()["installed"]["model_runs"] is False, r.update()
            assert not await _model_tab(r), firmware
            if firmware < (1, 4, 7):
                continue
            await r.press(what="model")
            assert (await r.ended())["said"] == say("done", "model", model=MODEL_NAME)
            assert r.update()["installed"]["model_runs"] is True, r.update()
            assert await _model_tab(r)


@update_test
async def test_a_synthetic_stream_that_cannot_start_after_a_stopped_model_update_is_said():
    """From firmware 1.4.7 the generator behind the synthetic signal is
    installed with the model (protocol 1.4, section 32.3). A model change
    that stops after the device wrote to its weights leaves the model not
    running, and the stop says recording and streaming from the electrodes
    work as before. The synthetic stream that ran at the press then cannot
    start again: the device's refusal is said as a stream that cannot
    start is said when a device connects, in words, and choosing the
    synthetic signal again is refused in the same words."""
    from intomind import protocol as P
    one = One(firmware=(1, 4, 7), model="aaaaaaaaaaaaaaaa")
    one.synthetic = True
    async with Room(one) as r:
        await r.connect()
        assert await r.unit().configure(dict(signal_source="synthetic")) == dict(signal_source="synthetic")
        assert one.mode == P.MODES["synthetic"] and one.streaming and r.unit().live
        r.release(**{"model/mu-171k/weights.imup": update_file("weights", damaged=True)})
        e0 = len(r.program.emitted)
        await r.press(what="model")
        done = await r.ended()
        assert done["said"] == say("stops", "model.broken", model=MODEL_NAME, reason=say("reasons", "verify.hash")) \
            and "Recording and streaming from the electrodes work as before." in done["said"], done
        # The update is marked ended before the program says that the stream
        # could not start again, so the note is waited for.
        said = lambda: [m["text"] for m in r.program.emitted[e0:]
                        if m.get("type") == "note" and m.get("device") == one.device_id]
        await r.until(lambda: bool(said()))
        notes = said()
        assert notes == [f"could not start the device's stream: {hub.NO_SYNTHETIC_WITHOUT_MODEL}"], notes
        assert not one.streaming and r.update()["installed"]["model_runs"] is False
        try:
            await r.unit().configure(dict(signal_source="synthetic"))
        except RuntimeError as e:
            assert str(e) == hub.NO_SYNTHETIC_WITHOUT_MODEL, e
        else:
            raise AssertionError("the synthetic signal was set on a device whose model does not run")


@update_test
async def test_boot_information_that_cannot_be_read_after_a_restart_is_judged_by_the_firmware_reported():
    """After a restart, boot information that cannot be read
    is judged by the firmware the device reports. Running the firmware it
    was sent, the backup copy is not finished; running the one it ran
    before, the update stopped while it was sent. Each with the reason
    that the device stopped answering, and each said once as an error."""
    for mark, key, values in ((True, "unfinished", dict(to="1.4.6")), (False, "send.first", dict(to="1.4.6", was="1.4.5"))):
        one = One()
        one.ignores_mark = not mark
        one.from_start = {"silent": {"get_boot_info"}}
        async with Room(one) as r:
            await r.connect()
            e0 = len(r.program.emitted)
            await r.press()
            done = await r.ended()
            want = say("stops", key, reason=say("reasons", "stalled"), **values)
            errors = [m["text"] for m in r.program.emitted[e0:] if m.get("type") == "error" and m.get("device") == one.device_id]
            assert done["said"] == want and errors == [want], (done, errors)
            one.silent.clear()
            one.from_start = {}


@update_test
async def test_boot_information_that_cannot_be_read_takes_the_failure_s_own_reason():
    """Boot information that cannot be read, at the press and
    after a restart, stops the update with what the failure was: no answer
    is the device having stopped answering, a refusal its status's reason,
    busy while the device streams or otherwise, and a link that drops the
    link. At the press the device runs the firmware it ran before, and after
    the restart the firmware it was sent."""
    cases = (("silent", "stalled", "stalled"), ("busy", "device.streaming", "device.busy"), ("drops", "link", "link"))
    for kind, at_press, after in cases:
        one = One()
        async with Room(one) as r:
            await r.connect()
            assert r.unit().live
            getattr(one, kind).add("get_boot_info")
            await r.press()
            done = await r.ended()
            want = say("stops", "send.first", to="1.4.6", was="1.4.5", reason=say("reasons", at_press))
            assert done["said"] == want, (kind, done)
        one = One()
        one.from_start = {kind: {"get_boot_info"}}
        async with Room(one) as r:
            await r.connect()
            await r.press()
            done = await r.ended()
            want = say("stops", "unfinished", to="1.4.6", reason=say("reasons", after))
            assert done["said"] == want, (kind, done)
            for k in ("silent", "busy", "drops"):
                getattr(one, k).clear()
            one.from_start = {}

@update_test
async def test_a_model_question_with_no_answer_leaves_the_model_unknown_and_check_again_asks_again():
    """A question about the model that gets no answer leaves the model
    unknown: no model line, no model button, nothing said of it. Check
    again asks the device again. One the device refuses is a model that
    does not run."""
    one = One(firmware=(1, 4, 7))
    one.silent = {"get_model_info"}
    async with Room(one) as r:
        await r.connect()
        up, panel = r.update(), _panel(r)
        assert up["model"] is None and up["installed"]["model_runs"] is None, up
        assert panel["model_hidden"] and panel["weights_hidden"] and panel["model_note"] == "", panel
        one.silent.clear()
        h0 = len(one.heard)
        await hub.api_update_check(Req())
        assert ("control", "get_model_info") in one.heard[h0:], one.heard[h0:]
        assert r.update()["model"] == "current", r.update()
    one = One(firmware=(1, 4, 7))
    one.refuses = {"get_model_info"}
    async with Room(one) as r:
        await r.connect()
        assert r.update()["model"] == "broken" and r.update()["installed"]["model_runs"] is False, r.update()


def test_a_reason_is_said_only_when_it_is_known():
    """An answer awaited that did not come, which the library raises as a
    TimeoutError, is the device having stopped answering; a link that is
    down is the link; a file the device refused, at its first 32 bytes or
    at the end, which the library says in the same words, is a refusal
    with its verdict's reason; a transfer the library says is not
    advancing, with no verdict, is the device refusing it; anything else is
    not known."""
    assert hub.stop_reason(TimeoutError("the update service did not answer within 3 seconds"), True) == (False, "stalled")
    assert hub.stop_reason(ValueError("something else"), True) == (False, "unknown")
    assert hub.stop_reason(RuntimeError("the device stopped"), True) == (False, "unknown")
    assert hub.stop_reason(TimeoutError(), False) == (False, "link")
    assert hub.stop_reason(RuntimeError("the device refused the image: key id"), True) == (True, "verify.key")
    assert hub.stop_reason(RuntimeError("the device refused the image: malformed"), True) == (True, "verify.malformed")
    assert hub.stop_reason(RuntimeError("the transfer is not advancing"), True) == (False, "refusing")

@update_test
async def test_nothing_left_to_update_at_the_press_ends_with_nothing_sent():
    """When what the site offers, read again at the press,
    leaves nothing to update for the device, the update ends with nothing
    sent and nothing said, and the section shows what is true. A firmware
    the device runs already, or an older one, is never sent, and neither is
    the model the device runs."""
    for later, line in (("1.4.5", "current"), ("1.4.4", "newer")):
        one = One()
        async with Room(one) as r:
            await r.connect()
            before = r.update()["firmware"]
            r.release(later)
            h0, e0 = len(one.heard), len(r.program.emitted)
            pressed = await r.press()
            done = await r.ended()
            assert before == "available" and pressed.status == 200 and not done["said"], (before, done)
            assert _ops(one, h0, "update") == [] and r.update()["firmware"] == line, (_ops(one, h0, "update"), r.update())
            assert not [m for m in r.program.emitted[e0:] if m.get("type") == "error"]
    one = One(firmware=(1, 4, 7), model="aaaaaaaaaaaaaaaa")
    async with Room(one) as r:
        await r.connect()
        before = r.update()["model"]
        r.release("1.4.7", model="aaaaaaaaaaaaaaaa")
        h0 = len(one.heard)
        await r.press(what="model")
        done = await r.ended()
        assert before == "other" and not done["said"] and _ops(one, h0, "update") == [] \
            and r.update()["model"] == "current", (before, done, r.update())

@update_test
async def test_a_model_s_update_waits_on_firmware_1_4_7():
    """The page and the program change or install a model only on a device
    that runs firmware 1.4.7 or later. On older firmware the model's line
    shows as it would, another model or the model on the device not
    running, in each form older firmware has of no working model: it
    refuses the question, or claims no model after a restart. No model
    button shows, the section says in its place to update the firmware to
    1.4.7 or later first where the site offers it, and the program's route
    refuses a model's update in the same words, with nothing sent. Where
    the site offers no such firmware, the section says nothing of firmware,
    and the route says no update is offered. A model up to date reads so on
    any firmware, and a firmware that cannot be read as three numbers
    counts as older."""
    needs = say("lines", "model.firmware", needs="1.4.7")
    assert hub.MODEL_FIRMWARE == "1.4.7" and HUB_HTML.count("const MODEL_FIRMWARE='1.4.7';") == 1
    assert [hub.model_waits(f) for f in ("1.4.6", "1.4.7", "1.4.10", "1.5.0", "2.0.0", "1.4", "1.4.7-rc1", None)] == \
        [True, False, False, False, False, True, True, True]
    # Another model, a model the device still claims but refuses the
    # question about, and no model claimed after a restart.
    for model, claimed, line in (("aaaaaaaaaaaaaaaa", True, say("lines", "model.other", model=MODEL_NAME)),
                                 (None, True, WORDS["lines"]["model.broken"]),
                                 (None, False, WORDS["lines"]["model.broken"])):
        one = One(firmware=(1, 4, 6), model=model)
        one.claimed = claimed
        async with Room(one) as r:
            r.release("1.4.7")
            await r.connect()
            up = r.update()
            assert up["model_needs"] == "1.4.7" and up["model"] in ("other", "broken"), up
            panel = _panel(r)
            assert panel["model"] == line and panel["weights_hidden"] and panel["model_note"] == needs, panel
            h0 = len(one.heard)
            assert await refusal(hub.api_update_start, Req({"device": one.device_id, "what": "model"})) == (409, needs)
            assert _ops(one, h0, "update") == [], _ops(one, h0, "update")
    # With no firmware 1.4.7 offered, the model's line shows alone, with no
    # button and nothing said of firmware, and the program's route refuses
    # a model's update saying no update is offered, with nothing sent.
    one = One(firmware=(1, 4, 6), model="aaaaaaaaaaaaaaaa")
    async with Room(one) as r:
        await r.connect()
        panel = _panel(r)
        assert r.update()["model_needs"] == "1.4.7" and panel["model"] == say("lines", "model.other", model=MODEL_NAME) \
            and panel["weights_hidden"] and panel["model_note"] == "", panel
        h0 = len(one.heard)
        assert await refusal(hub.api_update_start, Req({"device": one.device_id, "what": "model"})) == \
            (409, WORDS["lines"]["none.offered"])
        assert _ops(one, h0, "update") == [], _ops(one, h0, "update")
    # Up to date on older firmware: no note.
    one = One(firmware=(1, 4, 6))
    async with Room(one) as r:
        await r.connect()
        up = r.update()
        assert up["model"] == "current" and up["model_needs"] is None, up
        panel = _panel(r)
        assert panel["model"] == say("lines", "model.current", model=MODEL_NAME) and panel["weights_hidden"] \
            and panel["model_note"] == "", panel


@update_test
async def test_a_head_selected_before_is_said_selected_no_more_and_the_heads_that_will_not_fit_are_named():
    """In the page, before a working model changes, the heads in
    the person's slots not trained with it are named, and the press then
    starts the model's update. After a restart, a head other than the
    built-in selected at the press is said to be selected no more."""
    one = One(firmware=(1, 4, 7), model="aaaaaaaaaaaaaaaa")
    async with Room(one) as r:
        await r.connect()
        heads = {"supported": True, "heads": [
            dict(slot=0, state="valid", name="built in", encoder_id="0" * 16),
            dict(slot=1, state="valid", name="blink", encoder_id="aaaaaaaaaaaaaaaa"),
            dict(slot=2, state="valid", name="mine", encoder_id=MODEL_ID)]}
        page = _panel(r, press=["weights"], **{"/api/model": heads})
        pressed = page["presses"]["weights"]
        assert pressed["confirms"] == [say("asks", "heads.one", model=MODEL_NAME, heads="blink (slot 1)")], pressed
        assert [(c["url"].split("?")[0], json.loads(c["body"]) if c["body"] else None) for c in pressed["fetches"]] == [
            ("/api/model", None), ("/api/update/start", {"device": one.device_id, "what": "model"})], pressed["fetches"]
        flow = hub.Update(r.program, r.unit(), "model")
        flow.restarted, flow.head, flow.running = True, 1, False
        await flow._end()
        r.program.updates[one.device_id] = flow
        assert _panel(r)["head"] == WORDS["notes"]["head"]


def test_the_page_asks_before_disconnect_and_leaving_during_an_update_and_holds_its_controls():
    """In the page, while the device shown
    takes an update, its controls are disabled; Disconnect asks in the
    update's words; and the page alone asks before it is left, and not
    once the update has ended. The heads from the site are held with the
    rest, and offered again once the update has ended."""
    status = _status_of(running=True, what="model")
    out = render_page({"scenario": "update_hold", "routes": PAGE_ROUTES, "statuses": [status]})
    assert out["disabled"] == {k: True for k in out["disabled"]} and len(out["disabled"]) >= 10, out["disabled"]
    assert out["site_heads"] == [["age", True], ["sex", True]], out["site_heads"]
    assert out["confirms"] == [say("holds", "disconnect.model", name="Unit")], out["confirms"]
    assert out["leave_asked"] is True, out
    after = render_page({"scenario": "update_hold", "routes": PAGE_ROUTES, "statuses": [_status_of(running=False)]})
    assert not any(v for k, v in after["disabled"].items() if k != "#run") and after["leave_asked"] is False, after
    assert after["site_heads"] == [["age", False], ["sex", False]], after["site_heads"]
    assert after["confirms"] == ["Disconnect from Unit?"], after["confirms"]


def _status_of(*, running: bool, what: str = "firmware") -> dict:
    """A status as either link sends it, of one device whose update runs
    or has ended, which runs the model the site offers, and so is offered
    its heads."""
    from test_hub import served, make_hub
    h = make_hub()
    caps = h.capabilities()
    st = served(dict(connected=True, caps=caps, device="Unit"), device="d1")
    st["linked"][0]["update"] = dict(source="https://download.intomind.com", latest=dict(firmware="1.4.6",
                                     model=dict(name=MODEL_NAME, id=MODEL_ID)), latest_error=None, offered=True,
                                     installed=dict(firmware="1.4.5", model=MODEL_ID, model_runs=True),
                                     firmware="available", model="current", model_needs=None, model_name=MODEL_NAME,
                                     unfinished=False,
                                     running=running, what=what, said=None, percent=None, head_note=False,
                                     heads=[dict(name=n, gives=g, file=f) for n, g, f in HEADS])
    st["linked"][0]["state"] = "updating" if running else "streaming"
    return st


def test_an_odd_latest_json_is_refused_in_the_words_of_its_section():
    """A file that is not readable, and one that names no firmware
    version or no model with a name and a sixteen-digit id, is not read;
    the rules of today for an odd file stay. What the program then says is
    held in tests/test_hub.py."""
    good = {"firmware": "1.4.6", "model": {"name": MODEL_NAME, "id": MODEL_ID}}
    assert hub.read_latest(json.dumps(good).encode()) == good
    assert hub.read_latest(b"\xef\xbb\xbf" + json.dumps(good).encode()) == good
    odd = (b"<html>", b'{"firmware": "1.4.6", "model": {"name": "Mu 171K", "id": "e2f9b60f411f0e73"}, "x": NaN}',
           json.dumps({"firmware": "1.4.6", "model": MODEL_ID}).encode(),
           json.dumps({"firmware": "1.4.6", "model": {"name": MODEL_NAME}}).encode(),
           json.dumps({"firmware": "1.4.6", "model": {"id": MODEL_ID}}).encode(),
           json.dumps({"firmware": "1.4.6", "model": {"name": MODEL_NAME, "id": "e2f9"}}).encode(),
           json.dumps({"firmware": ["1.4.6"], "model": good["model"]}).encode())
    assert [hub.read_latest(data) for data in odd] == [None] * len(odd)
    assert hub.update_path("weights", good, None, "one") == "model/mu-171k/weights.imup"
    assert hub.update_path("app", good, 1, "one") == "one/fw/1-4-6/app-b.imup"
    assert hub.update_path("app", good, 0, "one-b") == "one-b/fw/1-4-6/app-a.imup"
    assert hub.head_path("mu-171k", "age.imh") == "model/mu-171k/head/age.imh"


def test_the_site_s_lists_of_devices_and_of_heads_are_read_by_one_rule():
    """The list of devices is read as latest.json is: a byte order mark is
    ignored, NaN is not JSON, and it is an object with a list of devices.
    An entry counts with a text name, a folder of lowercase letters,
    digits and hyphens, and a list of hardware versions each of three
    numbers; one that does not is passed over beside one that does, and a
    list with none that counts is not read. A device is found by the
    hardware version it reports, under the first entry that holds it, and
    one that reports none, or one no entry holds, has no entry. A model's
    list of heads counts an entry with a text name, a text gives and a
    file of letters, digits, hyphens and one dot ending .imh, passes over
    the rest, and one that cannot be read offers none. The page alone
    reads both by the same rule, held in tests/browser_link.mjs."""
    one = dict(name="IntoMind One", folder="one", hardware=["1.1.7"])
    good = devices_json(("IntoMind One", "one", ["1.1.7"]))
    assert hub.DEVICES == "devices.json" and hub.LATEST == "latest.json" and hub.HEADS == "heads.json"
    assert hub.read_devices(good) == [one] and hub.read_devices(b"\xef\xbb\xbf" + good) == [one]
    passed = [dict(name=1, folder="x", hardware=["1.1.5"]), dict(name="X", folder="One", hardware=["1.1.5"]),
              dict(name="X", folder="x/y", hardware=["1.1.5"]), dict(name="X", folder="x", hardware="1.1.5"),
              dict(name="X", folder="x", hardware=["1.1"]), dict(name="X", folder="x", hardware=[1, 1, 5]),
              dict(folder="x", hardware=["1.1.5"]), "one", None]
    assert hub.read_devices(json.dumps({"devices": passed + [one]}).encode()) == [one]
    for odd in (b"<html>", json.dumps({"devices": passed}).encode(), json.dumps({"devices": []}).encode(),
                json.dumps({"devices": one}).encode(), json.dumps([one]).encode(),
                b'{"devices": [{"name": "IntoMind One", "folder": "one", "hardware": ["1.1.7"], "x": NaN}]}'):
        assert hub.read_devices(odd) is None, odd
    two = hub.read_devices(devices_json(("IntoMind One", "one", ["1.1.7", "1.1.8"]), ("Other", "other", ["1.1.7", "2.0.0"])))
    assert [hub.device_entry(two, h) and hub.device_entry(two, h)["folder"] for h in ("1.1.7", "1.1.8", "2.0.0", "1.1.5", None)] \
        == ["one", "one", "other", None, None]
    assert hub.device_entry(None, "1.1.7") is None
    heads = [dict(name=n, gives=g, file=f) for n, g, f in HEADS]
    assert hub.read_heads(heads_json(*HEADS)) == heads
    passed = [dict(name="a", gives="b", file="a.imh.imh"), dict(name="a", gives="b", file="../a.imh"),
              dict(name="a", gives="b", file="a.bin"), dict(name="a", gives="b", file="a b.imh"),
              dict(name="a", gives=3, file="a.imh"), dict(gives="b", file="a.imh"), "age.imh"]
    assert hub.read_heads(json.dumps({"heads": passed + heads[:1]}).encode()) == heads[:1]
    assert [hub.read_heads(odd) for odd in (b"<html>", b"{}", json.dumps({"heads": "age.imh"}).encode())] == [[], [], []]


def test_the_page_keeps_the_screen_on_while_it_is_in_front():
    """The page takes the screen's wake lock when it is visible and
    focused, lets it go when it loses focus or is hidden, and takes it again
    on its return; in a browser without one nothing is taken and nothing
    else changes."""
    out = render_page({"scenario": "wake", "routes": PAGE_ROUTES})
    assert out["steps"] == [["start", ["take screen"]], ["blur", ["let go"]], ["focus", ["take screen"]],
                            ["hidden", ["let go"]], ["visible", ["take screen"]]], out["steps"]
    bare = render_page({"scenario": "wake", "no_wake_lock": True, "routes": PAGE_ROUTES})
    assert all(log == [] for _, log in bare["steps"]), bare["steps"]


@update_test
async def test_firmware_is_offered_only_to_a_device_the_site_s_list_names():
    """Firmware by device, in the program. A One on hardware 1.1.7 is
    offered firmware as before, from the folder the site's list names for
    1.1.7, here not `one`, and the update fetches from that folder alone.
    A device on another hardware version, and one that reports none, reads
    its firmware and that no update is offered for it, shows Check again
    and no button that updates, Check again reads the list once more, and
    the route refuses an update in those words, with nothing fetched past
    the list and nothing sent."""
    one = One()
    async with Room(one) as r:
        r.release(device="one-b")
        await r.connect()
        up = r.update()
        assert up["offered"] is True and up["firmware"] == "available" and up["latest"]["firmware"] == "1.4.6", up
        # The heads of the model it runs are read once what the site offers
        # is said, so what the update fetches is counted from that read on.
        await r.until(lambda: "model/mu-171k/heads.json" in r.fetched)
        f0 = len(r.fetched)
        await r.press()
        assert (await r.ended())["said"] == say("done", "firmware", to="1.4.6")
        assert _copies(one) == ["1.4.6", "1.4.6"]
        assert r.fetched[:2] == ["devices.json", "one-b/latest.json"] and sorted(r.fetched[f0:]) == \
            ["one-b/fw/1-4-6/app-a.imup", "one-b/fw/1-4-6/app-b.imup", "one-b/latest.json"], r.fetched
        assert not [p for p in r.fetched if p.startswith("one/")], r.fetched
    none = WORDS["lines"]["none.offered"]
    for hardware in ((1, 1, 5), None):
        one = One(hardware=hardware)
        async with Room(one) as r:
            r.files.update(site_heads())
            await r.connect()
            await asyncio.sleep(0.2)
            up = r.update()
            assert up["offered"] is False and up["latest"] is None and up["latest_error"] is None \
                and up["firmware"] == "plain" and up["model"] is None and up["heads"] == [], (hardware, up)
            panel = _panel(r, press=["check"])
            assert panel["now"] == say("lines", "firmware.plain", now="1.4.5") and panel["source"]["text"] == none \
                and "warn" not in panel["source"]["className"] and panel["app_hidden"] and panel["weights_hidden"] \
                and panel["model_hidden"], (hardware, panel)
            assert not panel["check_hidden"] and not panel["check_disabled"] \
                and panel["check_text"] == WORDS["buttons"]["check"], (hardware, panel)
            assert [(c["url"], json.loads(c["body"])) for c in panel["presses"]["check"]["fetches"]] == \
                [("/api/update/check", {})], panel["presses"]
            _body(await hub.api_update_check(Req()))
            assert r.fetched == ["devices.json", "devices.json"] and r.update()["offered"] is False, (hardware, r.fetched)
            h0 = len(one.heard)
            for what in ("firmware", "model"):
                assert await refusal(hub.api_update_start, Req({"device": one.device_id, "what": what})) == (409, none)
            assert _ops(one, h0, "update") == [] and r.fetched == ["devices.json", "devices.json"], (hardware, r.fetched)


@update_test
async def test_a_list_of_devices_that_cannot_be_read_offers_nothing_until_check_again_reads_it():
    """A list that cannot be reached, answers an error, gives no answer in
    time, cannot be read, or holds no entry that counts is said as what the
    site offers is said, with its reason or with none; nothing is offered,
    and the route refuses until Check again reads it. An entry that does
    not count is passed over beside one that does."""
    one = One()
    async with Room(one) as r:
        await r.connect()
        good = r.files["devices.json"]

        async def check(**files):
            r.files.update(files)
            got = _body(await hub.api_update_check(Req()))
            up = r.update()
            assert up["latest_error"] == got["error"] and up["latest"] is None and up["offered"] is None \
                and up["firmware"] == "plain", (got, up)
            assert await refusal(hub.api_update_start, Req({"device": one.device_id, "what": "firmware"})) == \
                (409, say("lines", "source.unreadable.plain", site=r.site))
            return got["error"]
        said = []
        r.files.pop("devices.json")
        said.append(await check())
        r.hangs.add("devices.json")
        said.append(await check(**{"devices.json": good}))
        r.hangs.clear()
        for odd in (b"<html>", devices_json(("IntoMind One", "One", ["1.1.7"]), ("IntoMind One", "one", ["1.1"])),
                    json.dumps({"devices": []}).encode()):
            said.append(await check(**{"devices.json": odd}))
        site, hub.UPDATE_SOURCE = hub.UPDATE_SOURCE, "http://127.0.0.1:9/release"
        got = _body(await hub.api_update_check(Req()))
        hub.UPDATE_SOURCE = site
        said.append(got["error"].replace("127.0.0.1:9/release", r.site))

        def words(reason):
            return say("lines", "source.unreadable", site=r.site, reason=reason)
        plain = say("lines", "source.unreadable.plain", site=r.site)
        assert said == [words(say("reasons", "site.status", status=404)), words(say("reasons", "site.timeout", seconds=1)),
                        plain, plain, plain, words(say("reasons", "site.unreachable"))], said
        # Check again reads a list whose first entry does not count and whose second does.
        r.files["devices.json"] = devices_json(("IntoMind One", "one/fw", ["1.1.7"]), ("IntoMind One", "one", ["1.1.7"]))
        got = _body(await hub.api_update_check(Req()))
        assert got == dict(devices=[dict(name="IntoMind One", folder="one", hardware=["1.1.7"])],
                           latest=dict(one=dict(firmware="1.4.6", model=dict(name=MODEL_NAME, id=MODEL_ID))), error=None), got
        assert r.update()["offered"] is True and r.update()["firmware"] == "available"
        await r.press()
        assert (await r.ended())["said"] == say("done", "firmware", to="1.4.6")


@update_test
async def test_a_press_before_what_the_site_offers_is_known_is_refused_in_the_words_the_section_shows():
    """A press while what the site offers is still being read, as it is
    when the device has just connected, is refused with source.reading,
    the words the Update section shows meanwhile, and a press once that
    read did not succeed with source.unreadable.plain. Nothing is sent to
    the device."""
    one = One()
    async with Room(one) as r:
        r.hangs.add("devices.json")
        await hub.api_scan(Req())
        await r.program._scan_task
        await hub.api_connect(Req({"address": one.address}))
        await r.until(lambda: "devices.json" in r.fetched)
        h0 = len(one.heard)
        reading = await refusal(hub.api_update_start, Req({"device": one.device_id, "what": "firmware"}))
        up = r.update()
        assert up["latest"] is None and up["latest_error"] is None, up
        panel = _panel(r)
        await r.until(lambda: r.program.latest_error is not None)
        failed = await refusal(hub.api_update_start, Req({"device": one.device_id, "what": "firmware"}))
        assert reading == (409, say("lines", "source.reading", site=r.site)), reading
        assert panel["source"]["text"] == say("lines", "source.reading", site=r.site), panel["source"]
        assert failed == (409, say("lines", "source.unreadable.plain", site=r.site)), failed
        assert _ops(one, h0, "update") == [], _ops(one, h0, "update")


@update_test
async def test_the_heads_the_site_lists_show_for_a_device_that_runs_their_model():
    """Heads from the site, in the program. The heads the site lists for
    Mu 171K are offered to a device that runs it, read as it connects, each
    by its name, what it gives and its file, and to one that runs another
    model none are, and its list is not asked for. An entry that does not
    count is passed over, and a model with no list offers none and says
    nothing. A head is fetched only on a press: its bytes come back as hex,
    byte for byte the file. One that cannot be fetched is said with its
    reason, an error the site answered, no answer in time, or a site that
    cannot be reached, and a head the site does not offer the device is
    said with none."""
    listed = [dict(name=n, gives=g, file=f) for n, g, f in HEADS]
    one, other = One(firmware=(1, 4, 7)), One(device_id="0011223344556678", address="02:00:00:00:01:02",
                                              firmware=(1, 4, 7), model="aaaaaaaaaaaaaaaa")
    async with Room(one, other) as r:
        files = site_heads()
        r.files.update(files)
        await r.connect()
        await r.until(lambda: r.update()["heads"])
        assert r.update()["heads"] == listed and r.update()["latest_error"] is None
        assert [p for p in r.fetched if "/head" in p] == ["model/mu-171k/heads.json"], r.fetched
        f0 = len(r.fetched)
        await r.connect(1)
        await r.until(lambda: len(r.fetched) >= f0 + 2)
        await asyncio.sleep(0.2)
        assert r.update(1)["heads"] == [] and r.update(1)["model"] == "other" and r.update()["heads"] == listed
        assert r.fetched[f0:] == ["devices.json", "one/latest.json", "model/mu-171k/heads.json"], r.fetched[f0:]
        await hub.api_disconnect(Req({"device": other.device_id}))
        # Fetched on a press, byte for byte.
        got = _body(await hub.api_head_fetch(Req({"device": one.device_id, "name": "sex"})))
        assert got == dict(name="sex", gives="a score, higher for female", file="sex.imh",
                           head=files["model/mu-171k/head/sex.imh"].hex()), got
        assert r.fetched[-1] == "model/mu-171k/head/sex.imh"
        # One that cannot be fetched.
        said = []
        r.files.pop("model/mu-171k/head/age.imh")
        said.append(await refusal(hub.api_head_fetch, Req({"device": one.device_id, "name": "age"})))
        r.files.update(files)
        r.hangs.add("model/mu-171k/head/age.imh")
        said.append(await refusal(hub.api_head_fetch, Req({"device": one.device_id, "name": "age"})))
        r.hangs.clear()
        said.append(await refusal(hub.api_head_fetch, Req({"device": one.device_id, "name": "eyes"})))
        site, hub.UPDATE_SOURCE = hub.UPDATE_SOURCE, "http://127.0.0.1:9/release"
        far = await refusal(hub.api_head_fetch, Req({"device": one.device_id, "name": "age"}))
        hub.UPDATE_SOURCE = site
        said.append((far[0], far[1].replace("127.0.0.1:9/release", r.site)))

        def fetch(name, reason=None):
            return (409, say("heads", "fetch", name=name, site=r.site, reason=reason) if reason
                    else say("heads", "fetch.plain", name=name, site=r.site))
        assert said == [fetch("age", say("reasons", "site.status", status=404)),
                        fetch("age", say("reasons", "site.timeout", seconds=1)), fetch("eyes"),
                        fetch("age", say("reasons", "site.unreachable"))], said
        # An entry that does not count, beside one that does, and no list.
        r.files["model/mu-171k/heads.json"] = json.dumps({"heads": [dict(name="eyes", gives="open or closed", file="eyes.bin"),
                                                                    listed[0]]}).encode()
        await hub.api_update_check(Req())
        assert r.update()["heads"] == listed[:1]
        r.files.pop("model/mu-171k/heads.json")
        await hub.api_update_check(Req())
        assert r.update()["heads"] == [] and r.update()["latest_error"] is None and r.update()["firmware"] == "newer"
        assert await refusal(hub.api_head_fetch, Req({"device": one.device_id, "name": "age"})) == fetch("age")


@update_test
async def test_a_model_change_reads_the_heads_of_the_model_it_installed():
    """A device that ran another model is offered no heads; once a model
    change installs the model the site offers, the heads of that model are
    read, and offered."""
    one = One(firmware=(1, 4, 7), model="aaaaaaaaaaaaaaaa")
    async with Room(one) as r:
        r.files.update(site_heads())
        await r.connect()
        await asyncio.sleep(0.2)
        assert r.update()["heads"] == [] and "model/mu-171k/heads.json" not in r.fetched
        await r.press(what="model")
        assert (await r.ended())["said"] == say("done", "model", model=MODEL_NAME)
        assert [h["name"] for h in r.update()["heads"]] == ["age", "sex"] and "model/mu-171k/heads.json" in r.fetched


def test_a_head_from_the_site_goes_into_the_slot_chosen_as_a_head_file_does():
    """A head fetched from the site goes in through the same route as a
    head file a person chose, with its bytes as hex: into the slot chosen,
    empty or replacing what it held, selected when asked. The bytes of the
    same file chosen by a person go in alike. A head that does not fit the
    device's model is refused at the upload, by the library's own check, in
    the same words whichever way it came. Here the stand-in that holds
    heads, whose model is the one the site offers."""
    from test_hub import FakeDev, held, run, site, update_source
    model = "1122334455667788"
    files = {**site(model=model), **site_heads(model, in_dim=64)}
    with update_source(files):
        with held(FakeDev()) as u:
            run(u.read_model_id())
            run(hub.hub.check_latest())
            assert [h["name"] for h in u._update_status()["heads"]] == ["age", "sex"]

            def fetched(name):
                return _body(run(hub.api_head_fetch(Req({"name": name}))))["head"]

            def upload(head, slot, select=False):
                return _body(run(hub.api_head_upload(Req({"head": head, "slot": slot, "select": select}))))
            slots = lambda m: {x["slot"]: (x["name"], x["state"]) for x in m["heads"]}   # noqa: E731
            before = run(u.model())
            assert slots(before)[1] == ("", "empty"), before
            age = upload(fetched("age"), 1, select=True)
            assert slots(age)[1] == ("age", "valid") and age["active_head"] == 1, age
            sex = upload(fetched("sex"), 1)
            assert slots(sex)[1] == ("sex", "valid") and slots(sex)[0] == ("focus", "valid"), sex
            own = upload(files["model/mu-171k/head/age.imh"].hex(), 2)
            mine = {x["slot"]: x for x in own["heads"]}
            assert mine[2]["name"] == "age" and mine[2]["head_id"] == age["heads"][1]["head_id"] \
                and mine[2]["encoder_id"] == model, own
            wide = head_file("age", 96, model)
            files["model/mu-171k/head/age.imh"] = wide
            from_site = run(refusal(hub.api_head_upload, Req({"head": fetched("age"), "slot": 3})))
            from_file = run(refusal(hub.api_head_upload, Req({"head": wide.hex(), "slot": 3})))
            assert from_site == from_file == (409, "this head takes an embedding of 96 and the device's model produces 64"), \
                (from_site, from_file)


def test_the_model_tab_lists_the_heads_from_the_site_and_a_chosen_one_goes_in_as_a_head_file_does():
    """In the page, from the program's status and answers: the Model tab
    lists the heads the site offers for the model the device shown runs,
    under Heads from IntoMind, beside upload a head file, each by its name
    and what it gives. Choosing one asks the link to fetch that head, by its
    name, for that device, and nothing else, and it then shows in the box a
    head file of your own shows in, under A head from IntoMind and its
    name, with the same choice among your slots, each empty or replacing
    what it holds; Upload sends its bytes as Upload sends a file of your
    own. One that cannot be fetched is said in the link's words, and a
    device offered no heads lists none."""
    from test_hub import FakeDev, _answers, _program_status, held, run, site, update_source
    model = "1122334455667788"
    files = {**site(model=model), **site_heads(model, in_dim=64)}
    age = files["model/mu-171k/head/age.imh"].hex()
    with update_source(files):
        with held(FakeDev()) as u:
            run(u.read_model_id())
            run(hub.hub.check_latest())
            fetched = _body(run(hub.api_head_fetch(Req({"name": "age"}))))
            assert fetched["head"] == age
            routes = {**_answers(u), "/api/heads/fetch": fetched, "/api/heads/upload": run(u.model())}
            status = _program_status(u)

            def page(press, **more):
                return render_page({"scenario": "operations", "routes": routes, "statuses": [status],
                                    "press": press, **more})
            site_way, own_way = page(["site:age", "upload:1"]), page([f"file:{age}", "upload:1"])
            refused = say("heads", "fetch", name="sex", site="updates.example/release",
                          reason=say("reasons", "site.status", status=404))
            failed = page(["site:sex"], refused={"/api/heads/fetch": refused})
            status["linked"][0]["update"]["heads"] = []
            none = page([])
    listed = site_way["site_heads"]
    assert listed["from"] == WORDS["heads"]["from"] and not listed["hidden"] and not listed["tools_hidden"] \
        and listed["rows"] == [["age", "age, in years", False], ["sex", "a score, higher for female", False]], listed
    chosen = site_way["presses"]["site:age"]
    assert [(c["url"], json.loads(c["body"])) for c in chosen["fetches"]] == \
        [("/api/heads/fetch", {"device": u.id, "name": "age"})] and chosen["confirms"] == [], chosen
    assert own_way["presses"][f"file:{age}"]["fetches"] == []
    box, own = site_way["head_box"], own_way["head_box"]
    assert box["title"] == say("heads", "source", name="age") and own["title"] == "A head file: mine.imh", (box, own)
    assert {k: v for k, v in box.items() if k not in ("title", "out")} == \
        {k: v for k, v in own.items() if k not in ("title", "out")}, (box, own)
    assert not box["hidden"] and not box["put_hidden"] and box["in_tools"] and box["tool_err"] == "", box
    assert ">slot 1, empty<" in box["slots"] and ">slot 2, empty<" in box["slots"], box["slots"]
    sent = [[(c["url"], json.loads(c["body"])) for c in w["presses"]["upload:1"]["fetches"]] for w in (site_way, own_way)]
    assert sent[0] == sent[1] == [("/api/heads/upload", {"device": u.id, "head": age, "slot": 1, "select": True})], sent
    assert failed["head_box"]["tool_err"] == refused and failed["head_box"]["hidden"], failed["head_box"]
    assert none["site_heads"]["hidden"] and none["site_heads"]["rows"] == [] and none["site_heads"]["from"] == "", \
        none["site_heads"]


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


if __name__ == "__main__":
    sys.exit(main())
