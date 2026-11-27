"""The page's layout, measured in a real browser.

    python3 tests/test_layout.py

The program serves its page here, on a port of this suite's own, holding no
device, one device or two: the stand-ins tests/test_hub.py renders the page
with, the first claiming everything a device can, so every tab of BCI
settings shows with all its blocks. Each reports its battery, the first at
100% and the second at 8%, so the header shows each device's battery
between its light and its name in every state. What the update site offers comes from a
stand-in site of this suite's own: with one device held it lists that
device's hardware and offers the heads of the model it runs, so the Model
tab lists the heads from the site; with two held it lists neither device's
hardware, so the Update tab says no update is offered for the device shown.
tests/page_layout.mjs opens the page in headless Chrome, Chromium or Edge at
each window size of the grid, each phone's size as a phone's browser lays a
page out, by the width the page asks for, with touch, and with reduced
motion asked for, and walks it
through its states: as it loads, each pop-up card open where the state has
it, the card that reports an issue or requests a feature and an error
notice, each in step 1, in step 1 once a report was not taken and in step
2, the device list opened
while the report card is open, the notices of the Command Center's own
update, its offer, its offer refused while a recording runs, the update
under way, done and failed, each settings tab open at
each level, the heads from the update site scrolled into view where the
Model tab lists them, and each way the side panels can be, with no tab open
and with the tallest open. Reports go to a stand-in in the page itself, so
none leaves it. Each state is one check here, named by the size and the
state, and holds what a person needs of the page in it:

- it is laid out at the window's own width, never shrunk to fit;
- it never scrolls as a whole, in either direction;
- every control and text block shows whole, or in an area that scrolls to
  it, and nothing that is neither inside it nor around it lies on it, at
  its middle or its corners;
- the side strips show whole, with nothing on them or under them;
- the header's and the footer's items show whole and apart, each text on
  one line, the logo and the name first and the level switch on one row,
  and each device's battery between its light and its name, on their line;
- the live signal, while it shows, is at least 280 by 160 px, and while a
  panel sits beside it, at least 360 px wide;
- every area that scrolls has a thin scrollbar, dark, in the page's own
  colors;
- one pop-up card at most is open, and it lies under the header as it
  stands and wholly inside the window, and covers nothing in the header or
  a side strip;
- a notice open lies under the header as it stands, above the footer and
  wholly inside the window, and covers nothing in the header, a side strip
  or a card open;
- on a phone, with a settings tab open, its blocks lie one under another,
  each the width of the section, nothing in it reaches past it sideways,
  every control and text in it is reached by scrolling the section itself,
  and the live signal shows under it unless a side panel is open over it.

With each size it checks the panels the page opens on load, and once the
panels as the window narrows and widens, the side strips from the keyboard,
the battery beside the light and the row of settings tabs to a screen
reader, and the device list a person opened while a device connects, which
the program here connects when the browser's script asks it at
/layout/connect. With no device held it checks once the device list the
page opened by itself as a device connects, the connected card showing once
that list has closed. With LAYOUT_SHOTS set to a folder, it saves a screenshot of every
size and state there, and every check with what it found in checks.json.
"""
from __future__ import annotations
import asyncio, json, os, pathlib, shutil, signal, subprocess, sys, tempfile, threading, time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import hub                                                          # noqa: E402
from aiohttp import web                                             # noqa: E402
from test_browser_link import node                                  # noqa: E402
from test_hub import _hub_1_3, attach, make_program, site           # noqa: E402
from tests_support import FakeDev, device_info                      # noqa: E402


def update_site(listed: bool) -> dict:
    """The stand-in update site, by path, as the download repository builds
    it: the stand-ins' hardware, 1.2.0, on its list of devices or not, what
    their folder offers, the model the first stand-in runs, and that
    model's heads, each named and saying what it gives."""
    heads = [dict(name="age", gives="age, in years", file="age.imh"),
             dict(name="sex", gives="a score, higher for female", file="sex.imh")]
    return {**site(), "devices.json": json.dumps({"devices": [dict(
                name="IntoMind One", folder="one", hardware=["1.2.0" if listed else "1.1.7"])]}).encode(),
            "model/mu-171k/heads.json": json.dumps({"heads": heads}).encode()}

#: The page is measured at these window sizes, from the narrowest and
#: shortest it is held to, through a phone held either way and the common
#: laptop and desktop windows, to the widest.
SIZES = ((360, 560), (360, 640), (414, 896), (600, 800), (768, 1024), (800, 560), (900, 700),
         (1024, 768), (1280, 720), (1400, 650), (1400, 900), (1920, 1080), (2560, 1440))
#: These of them are a phone's: the browser lays the page out as a phone's
#: browser does, by the width the page asks for, and takes touch.
PHONES = ((360, 560), (360, 640), (414, 896))
LEVELS = ("basic", "intermediate", "advanced")
DEVICES = ((0, "no device"), (1, "one device"), (2, "two devices"))

#: The browsers this suite can drive are found by these names on the PATH,
#: or in these usual places.
BROWSERS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
            "microsoft-edge", "microsoft-edge-stable", "msedge", "chrome")
PLACES = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
          "/Applications/Chromium.app/Contents/MacOS/Chromium",
          "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
          r"C:\Program Files\Google\Chrome\Application\chrome.exe",
          r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
          r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
          r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")
NO_BROWSER = "The layout suite needs Google Chrome, Chromium or Microsoft Edge installed on this computer."


def find_browser() -> str | None:
    for name in BROWSERS:
        found = shutil.which(name)
        if found:
            return found
    return next((p for p in PLACES if os.path.exists(p)), None)


async def _no_scan(seconds=10.0, on_device=None, stop=None, *more):
    """A scan the page asks for hears nothing, as no radio or network is used."""
    return []


class Served:
    """The program serves its page here on 127.0.0.1, on a port the system
    gives this suite, from a thread of its own, and holds the devices each
    phase of the suite asks for."""

    def __enter__(self):
        self.loop = asyncio.new_event_loop()
        ready = threading.Event()

        def serve():
            asyncio.set_event_loop(self.loop)
            self.loop.run_until_complete(self._start())
            ready.set()
            self.loop.run_forever()
        self.saved = dict(hub=hub.hub, local=hub.LOCAL, scan=hub.ble_scan, fetch=hub.fetch_image)
        hub.ble_scan, hub.fetch_image = _no_scan, self._fetch
        self.site = update_site(True)
        self.thread = threading.Thread(target=serve, daemon=True)
        self.thread.start()
        if not ready.wait(30):
            raise RuntimeError("the program did not start serving its page")
        return self

    async def _start(self):
        app = hub.make_app()
        # The browser's script asks here for a device to connect while the
        # page is open.
        app.router.add_post("/layout/connect", self._connect)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", 0).start()
        self.port = self.runner.addresses[0][1]
        assert self.port not in (8080, 8787, 8788), self.port
        hub.LOCAL = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    async def _connect(self, request):
        """A device connects beside those held, as the program connects
        one: the status the page hears says first that a connection is
        being made, and then holds the device, connected. Asked with
        `unheard`, the page hears neither: the program holds the device,
        connected, and then closes every page's socket, so a page hears it
        connected in the status the program sends as its socket opens
        again."""
        unheard = request.can_read_body and bool((await request.json()).get("unheard"))
        program = hub.hub
        if not unheard:
            program.connecting = True
            await hub.Hub.emit(program, program.status())
        dev = FakeDev(info=device_info(device_id="8899aabbccddee",
                                       capabilities=("leadoff", "battery_voltage", "update")))
        dev.config = dict(gain=12, rate_sps=500, mode="normal", leadoff=False)
        joined = attach(program, dev)
        joined._gain, joined._rate, joined.live = 12, 500, True
        await dev.read_status()
        if unheard:
            for ws in list(program.clients):
                await ws.close()
            return web.json_response(True)
        program.connecting = False
        await hub.Hub.emit(program, program.status())
        return web.json_response(True)

    async def _fetch(self, url: str, timeout=None) -> bytes:
        """A file of the stand-in update site, or the status it answers for
        a path it does not hold."""
        path = url[len(hub.UPDATE_SOURCE.rstrip("/")) + 1:]
        if path not in self.site:
            raise hub.SiteError("site.status", status=404)
        return self.site[path]

    def hold(self, n: int) -> None:
        """The program holds no device, the stand-in that claims
        everything, or it and a second device that claims less, each with
        the battery its status last reported, and has read what the
        stand-in site offers them as a device connecting reads it."""
        async def held():
            if n == 0:
                return make_program()
            self.site = update_site(n == 1)
            first = _hub_1_3()
            first.live, first.dev.battery_percent = True, 100
            await first.dev.read_status()
            if n == 2:
                dev = FakeDev(info=device_info(device_id="66778899aabbcc",
                                               capabilities=("leadoff", "battery_voltage", "update")))
                dev.config = dict(gain=12, rate_sps=500, mode="normal", leadoff=False)
                second = attach(first.hub, dev)
                second._gain, second._rate, second.live = 12, 500, True
                dev.battery_percent = 8
                await dev.read_status()
            await first.read_model_id()
            await first.hub.check_latest()
            return first.hub
        hub.hub = asyncio.run_coroutine_threadsafe(held(), self.loop).result(30)

    def __exit__(self, *exc):
        asyncio.run_coroutine_threadsafe(self.runner.cleanup(), self.loop).result(30)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(30)
        hub.hub, hub.LOCAL = self.saved["hub"], self.saved["local"]
        hub.ble_scan = self.saved["scan"]
        hub.fetch_image = self.saved["fetch"]


def measure(browser: str, served: Served, n: int, label: str, shots: str | None) -> dict:
    """Measure one phase, the page holding `n` devices at every size, and
    give back its checks. The script and the browser it starts run in a
    process group of their own, which ends whole when the script ends or the
    phase runs over its time, before the phase's folder is removed."""
    served.hold(n)
    with tempfile.TemporaryDirectory(prefix="cc_layout_", ignore_cleanup_errors=True) as scratch:
        plan = pathlib.Path(scratch) / "plan.json"
        plan.write_text(json.dumps(dict(browser=browser, profile=str(pathlib.Path(scratch) / "profile"),
                                        url=served.url, devices=n, label=label, sizes=SIZES, phones=PHONES,
                                        levels=LEVELS,
                                        shots=shots, rules=n == 1, itself=n == 0)))
        run = subprocess.Popen([node(), str(HERE / "page_layout.mjs"), str(plan)], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, start_new_session=hasattr(os, "killpg"))
        try:
            out, err = run.communicate(timeout=900)
        except subprocess.TimeoutExpired:
            if hasattr(os, "killpg"):
                os.killpg(run.pid, signal.SIGKILL)
            run.kill()
            run.communicate()
            return dict(checks=[], problems=[f"the browser's script did not end within 900 s with {label}"])
        finally:
            # The browser's helpers can outlive the script by a moment, still
            # writing to the profile: they end before the folder is removed.
            if hasattr(os, "killpg"):
                try:
                    os.killpg(run.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
    try:
        return json.loads(out)
    except ValueError:
        tail = (err.strip().splitlines() or ["no output"])[-1]
        return dict(checks=[], problems=[f"the browser's script ended with {run.returncode}: {tail}"])


def main() -> int:
    shots = os.environ.get("LAYOUT_SHOTS") or None
    browser = find_browser()
    if browser is None:
        print(f"  FAIL  {NO_BROWSER}\n\n0/1 passed")
        return 1
    if shots:
        pathlib.Path(shots).mkdir(parents=True, exist_ok=True)
    started, total, failed, kept = time.monotonic(), 0, [], []
    with Served() as served:
        for n, label in DEVICES:
            out = measure(browser, served, n, label, shots)
            results = [(c["name"], c["problems"]) for c in out["checks"]]
            if out["problems"]:
                results.append((f"the page measured with {label}", out["problems"]))
            kept += [dict(name=name, problems=problems) for name, problems in results]
            for name, problems in results:
                total += 1
                if problems:
                    failed.append(name)
                    shown = problems[:6] + ([f"and {len(problems) - 6} more"] if len(problems) > 6 else [])
                    print(f"  FAIL  {name}: " + "; ".join(shown))
                else:
                    print(f"  PASS  {name}")
    if shots:
        (pathlib.Path(shots) / "checks.json").write_text(json.dumps(kept, indent=1))
    print(f"\n{total - len(failed)}/{total} passed in {time.monotonic() - started:.0f} s")
    return 1 if failed or not total else 0


if __name__ == "__main__":
    sys.exit(main())
