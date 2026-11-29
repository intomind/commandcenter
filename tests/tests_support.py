"""Shared fakes. Kept out of the test modules so every suite uses one device.

The fake carries a REAL `protocol.DeviceInfo` and borrows the real
`Device.profile` and `Device.can`, so what the tests render from is the
library's own answer rather than a second description of a device that could
drift from it. A capability the contract adds shows up here as soon as a test
sets its bit.

It also streams as the library expects a device to: each packet it is told to
send reaches the library's own consumers first, the packet and then its
samples,
and then the program's callbacks. A run through `Session.run` records it as it
records a device.
"""
from __future__ import annotations
import asyncio

import numpy as np

from intomind import protocol as P
from intomind.client import Device, Sample

FS = 500.0

#: Everything the first device to speak this contract claims. Tests that want
#: a narrower device pass their own set of names.
FULL = ("battery_voltage", "leadoff", "test_signal", "input_short", "update",
        "model", "model_ready", "heads", "pipeline",
        "indicator", "converter_registers", "embeddings")


def caps(*names) -> int:
    return sum(P.CAPABILITIES[n] for n in names)


def device_info(*, channels=4, capabilities=None, rates=(250, 500, 1000),
                embed=64, slots=4, capabilities_high=0,
                device_id="00112233445566", firmware=(1, 4, 6), hardware=(1, 2, 0)) -> P.DeviceInfo:
    """A DeviceInfo as the protocol defines it, not as a test imagines it.
    Its firmware is 1.4.6 unless a test names another: the first firmware
    of the IntoMind device that checks electrode contact. Its hardware is
    1.2.0, which has no wiring preset, unless a test names another."""
    bit = {sps: b for b, sps in P.RATE_BY_INFO_BIT.items()}
    return P.DeviceInfo(
        protocol=(1, 0), firmware=tuple(firmware), channels=channels, adc_bits=24,
        tick_hz=32768, vref_uv=2_420_000,
        capabilities=caps(*(FULL if capabilities is None else capabilities)),
        supported_rates=sum(1 << bit[r] for r in rates),
        device_id=device_id, hardware=hardware,
        model_embed_dim=embed, head_slots=slots, head_max_outputs=8,
        capabilities_high=capabilities_high)


class FakeDev:
    """A device that answers for itself, as the contract requires."""

    ADAPTER = dict(name="intomind.ble", version="1", first_party=True,
                   transport="bluetooth-le")

    connected = True
    name = "IntoMind-FAKE"
    #: 1.4: set when the device ended its stream because USB power appeared.
    ended_by_usb = False

    # The device's own answers, so what the hub renders is what the library
    # composes rather than what this file decided a device looks like, and
    # what it refuses for a capability it does not claim, in its words.
    profile = Device.profile
    can = Device.can
    _require = Device._require

    def __init__(self, dc: float = 1500.0, gaps: int = 0, leadoff: int = 0x00,
                 info: P.DeviceInfo | None = None):
        self.on_sample = None
        self.on_packet = None
        self.on_prediction = None
        self.dc, self.gaps = dc, gaps
        # The lead-off byte the device would report. 0x00 = every electrode on.
        # Contact is decoded from this, never from `dc`.
        self.leadoff = leadoff
        self.streaming = False
        self.commands: list = []
        self.gaps_announced = 0
        self.info = info if info is not None else device_info()
        # What the device is set to, from the device. Empty until a read.
        self.config: dict = {}
        self.predictions_on = False
        self.active_head = 0
        # The chain on the device's signal path: its own default at first.
        self.chain = list(P.default_chain(500))
        self.chain_origin = "default"
        self._heads = [P.Head(0, "valid", 3, "aabbccdd11223344", "focus"),
                       P.Head(1, "empty", 0, "0" * 16, "")]
        # 1.2: the light, the registers, the encoder's output.
        self.indicator_level = "reserved"
        self.identified: list = []
        # 1.3: the name and the adjective the device keeps, and its cadence.
        self.device_name = ("", "")
        self.interval_s, self.interval_min_s = 0, 4
        self.embeddings_form = "off"
        self.on_embedding = None
        self.on_usb_stop = None
        # The library's own consumers of each sample, packet, window and
        # prediction, apart from the callbacks above, which are the program's.
        self._taps: dict = {"sample": [], "packet": [], "window": [], "prediction": []}
        # The count a start or a reset restarts, the index it restarts at,
        # and the device's clock, which nothing restarts.
        self.sample, self.first_index, self.ticks = 0, 0, 0
        # Whether a cable is in, as the status says it, and the battery
        # level it reports, one level both in its status and when its
        # battery is read.
        self.usb = False
        self.battery_percent = 61
        # The slot it started from, why, and how often it has started.
        self.boot = P.BootInfo(0, "power on", True, 6)
        # What the model reads, and the bias, which nothing reads back.
        self.input_source, self.input_stages = "stream", []
        self.bias = "off"
        self._on_disconnect = None

    # --- the link ----------------------------------------------------------
    async def connect(self):
        self.connected = True
        return self

    async def disconnect(self):
        self.connected = False
        self.streaming = False

    async def calibrate_clock(self):
        return dict(n_syncs=5, skew=1.0, residual_ms=0.01, max_half_rtt_ms=1.0)

    async def time_sync(self):
        return None

    def clock_quality(self):
        return dict(n_syncs=5, skew=1.0, residual_ms=0.01)

    def fs_effective(self, packets):
        return float(packets[-1].sample_rate_hz or 0) if packets else 0.0

    # --- what the library's own consumers hear -----------------------------
    def _tap(self, kind, fn):
        """Add one of the library's own consumers, as `client.Device` does,
        and give back how to take it off."""
        taps = self._taps[kind]
        taps.append(fn)

        def off():
            for i, f in enumerate(taps):
                if f is fn:
                    del taps[i]
                    return
        return off

    def _hand(self, kind, item):
        for fn in tuple(self._taps[kind]):
            fn(self, item)

    def feed(self, n: int = 5):
        """One packet of `n` samples, as a streaming device sends it and in
        the order `client.Device` hands it on: the packet and then each of
        its samples to the library's consumers, and then the packet to
        `on_packet` and each sample to `on_sample`. Nothing while the device
        is not streaming or its link is down."""
        if not (self.connected and self.streaming):
            return
        rate = int(self.config.get("rate_sps", 500))
        active = bool(self.config.get("leadoff"))
        first, rows, samples = self.sample, [], []
        for _ in range(n):
            counts = tuple(1000 * (c + 1) + self.ticks % 50 for c in range(self.info.channels))
            ticks = int(self.ticks * self.info.tick_hz / rate)
            samples.append(Sample(index=self.sample, device_time=ticks,
                                  host_time=1_767_225_600.0 + self.ticks / rate,
                                  channels=counts, uv=tuple(0.0298 * c for c in counts),
                                  leadoff=self.leadoff, gap_before=False, leadoff_active=active))
            rows.append(list(counts))
            self.sample += 1
            self.ticks += 1
        # Its lead-off bits are its judgment from the stream's first sample,
        # and from firmware 1.4.7 each packet says so in data flag bit 5.
        p = P.Packet(discontinuity=first == self.first_index, leadoff_active=active,
                     mode=self.config.get("mode", "normal"), usb_present=False,
                     samples_lost_before=0, index=first,
                     device_time=int((self.ticks - n) * self.info.tick_hz / rate),
                     leadoff=self.leadoff, gain=int(self.config.get("gain", 12)),
                     sample_rate_hz=rate, counts=rows,
                     leadoff_judged=active and self._from_1_4_7())
        self._hand("packet", p)
        for s in samples:
            self._hand("sample", s)
        if self.on_packet:
            self.on_packet(self, p)
        if self.on_sample:
            for s in samples:
                self.on_sample(self, s)

    def predict(self, p):
        """One prediction of the head the device runs, as the device sends
        it and in the order `client.Device` hands it on: to the library's
        consumers, and then to `on_prediction`. Nothing while its predictions
        are off or its link is down."""
        if not (self.connected and self.predictions_on):
            return
        self._hand("prediction", p)
        if self.on_prediction:
            self.on_prediction(self, p)

    def _window(self, w):
        """One whole window of the encoder's output: to the library's
        consumers, and then to `on_embedding`."""
        self._hand("window", w)
        if self.on_embedding:
            self.on_embedding(self, w)

    async def _embeddings_for(self, form, take):
        """Hand every whole window to `take`, with embeddings on, as
        `client.Device` does for the library's own consumers, and give back
        how to undo it, leaving embeddings as they were found."""
        found = self.embeddings_form
        off = self._tap("window", take)
        if found in (None, "off"):
            await self.set_embeddings(form)

        async def undo():
            off()
            if found in (None, "off") and self.embeddings_form not in (None, "off"):
                await self.set_embeddings("off")
        return undo

    # --- configuration -----------------------------------------------------
    async def refresh_config(self):
        self.config.setdefault("gain", 12)
        self.config.setdefault("rate_sps", 500)
        self.config.setdefault("mode", "normal")
        self.config.setdefault("leadoff", False)
        if self.can("pipeline"):
            self.config["processing"] = dict(
                origin=self.chain_origin, stages=[s.as_dict() for s in self.chain],
                description=P.describe_chain(self.chain, self.config["rate_sps"]))
        if self.can("indicator"):
            self.config["indicator"] = self.indicator_level
        if self.can("model_cadence"):
            self.config["model_interval_s"] = self.interval_s
            self.config["model_interval_min_s"] = self.interval_min_s
        if self.can("device_name"):
            self.config["name"], self.config["adjective"] = self.device_name
            self.config["composed_name"] = P.compose_name(*self.device_name)
        return dict(self.config)

    # --- 1.3: the name and the cadence -------------------------------------
    async def get_name(self):
        if not self.can("device_name"):
            raise RuntimeError("this device does not claim the device_name capability")
        return self.device_name

    async def set_name(self, name, adjective):
        if not self.can("device_name"):
            raise RuntimeError("this device does not claim the device_name capability")
        if not P.name_fits(name, adjective):
            raise ValueError("does not fit")
        self.device_name = (name, adjective)
        self.commands.append((P.OPCODES["set_name"], P.encode_name_parts(name, adjective)))

    async def model_interval(self):
        if not self.can("model_cadence"):
            raise RuntimeError("this device does not claim the model_cadence capability")
        return P.ModelInterval(self.interval_s, self.interval_min_s)

    async def set_model_interval(self, seconds):
        if not self.can("model_cadence"):
            raise RuntimeError("this device does not claim the model_cadence capability")
        if seconds != 0 and seconds < self.interval_min_s:
            raise RuntimeError("op 0x88 -> status 1")
        self.interval_s = int(seconds)
        self.commands.append((P.OPCODES["set_model_interval"], int(seconds)))

    # --- the processing chain ----------------------------------------------
    def _chain_op(self):
        if not self.can("pipeline"):
            raise RuntimeError("this device does not claim the pipeline capability")
        if self.streaming:
            raise RuntimeError("op -> status 3")   # busy, as the device answers

    async def pipeline(self):
        if not self.can("pipeline"):
            raise RuntimeError("this device does not claim the pipeline capability")
        return P.PipelineState(self.chain_origin, list(self.chain))

    async def set_pipeline(self, stages):
        self._chain_op()
        P.check_chain(stages, self.config.get("rate_sps", 500))
        self.chain, self.chain_origin = list(stages), "host"
        self.commands.append((P.OPCODES["set_pipeline"], P.encode_chain(stages)))

    async def clear_pipeline(self):
        self._chain_op()
        self.chain, self.chain_origin = [], "host"
        self.commands.append((P.OPCODES["clear_pipeline"], None))

    async def restore_pipeline_default(self):
        self._chain_op()
        self.chain = list(P.default_chain(self.config.get("rate_sps", 500)))
        self.chain_origin = "default"
        self.commands.append((P.OPCODES["restore_pipeline_default"], None))

    async def set_gain(self, gain):
        if gain not in P.GAIN_BY_CODE:
            raise ValueError(f"this device has no gain {gain}x")
        self.config["gain"] = int(gain)

    async def set_rate(self, sps):
        self.config["rate_sps"] = int(sps)

    def _from_1_4_7(self) -> bool:
        """Whether its firmware is 1.4.7 or later."""
        return tuple(self.info.firmware) >= (1, 4, 7)

    async def set_mode(self, mode):
        # The device runs one model at a time (1.3): no generator while the
        # foundation model is in use. From firmware 1.4.7 it generates no
        # synthetic signal while lead-off detection is on (protocol 1.4,
        # section 32.2).
        if int(mode) == P.MODES["synthetic"] and (
                getattr(self, "predictions_on", False)
                or getattr(self, "embeddings_form", "off") not in (None, "off")
                or (self._from_1_4_7() and self.config.get("leadoff"))):
            raise RuntimeError("op 0x20 -> status 3")
        self.config["mode"] = P.MODE_BY_CODE[int(mode)]

    async def set_leadoff(self, on):
        if not self.can("leadoff"):
            raise RuntimeError("this device does not detect lead-off")
        # From firmware 1.4.7 it does not detect lead-off while the
        # synthetic signal is the source (protocol 1.4, section 32.2).
        if on and self._from_1_4_7() and self.config.get("mode") == "synthetic":
            raise RuntimeError("op 0x30 -> status 3")
        self.commands.append((P.OPCODES["set_leadoff"], 1 if on else 0))
        self.config["leadoff"] = bool(on)

    # --- the light, the registers, embeddings (1.2) --------------------------
    async def indicator(self):
        if not self.can("indicator"):
            raise RuntimeError("this device does not claim the indicator capability")
        return self.indicator_level

    async def set_indicator(self, level):
        if not self.can("indicator"):
            raise RuntimeError("this device does not claim the indicator capability")
        if level not in P.INDICATOR_LEVELS:
            raise ValueError(level)
        self.indicator_level = level
        self.commands.append((P.OPCODES["set_indicator"], P.INDICATOR_LEVELS[level]))

    async def identify(self, seconds=5):
        if not self.can("indicator"):
            raise RuntimeError("this device does not claim the indicator capability")
        self.identified.append(int(seconds))
        self.commands.append((P.OPCODES["identify"], int(seconds)))

    async def converter_registers(self):
        if not self.can("converter_registers"):
            raise RuntimeError("this device does not claim the converter_registers capability")
        if self.streaming:
            raise RuntimeError("op -> status 3")
        values = bytes.fromhex("3c95d1e00065656565" + "00" * 11 + "0f200000")
        return P.ConverterRegisters(P.CONVERTER_FAMILIES[1], 1, 0, values)

    async def set_embeddings(self, form, on_window=None):
        if not self.can("embeddings"):
            raise RuntimeError("this device does not claim the embeddings capability")
        self.embeddings_form = form
        if on_window is not None:
            self.on_embedding = on_window
        self.commands.append((P.OPCODES["set_embeddings"], P.EMBEDDING_FORMS[form]))
        # A device that streams answers with a whole window at once here, so
        # a test sees the collection finish without waiting on a model.
        if form != "off" and self.streaming and (self.on_embedding or self._taps["window"]):
            w = P.EmbeddingWindow(index=1000, device_time=123456, window_samples=2000,
                                  encoder_id="1122334455667788", input_source="stream",
                                  embed_dim=4, gap_in_window=False, duty_reduced=False,
                                  leadoff_in_window=False,
                                  embedding=[1, 2, 3, 4] if form in ("window", "both") else None,
                                  tokens=[[1, 2, 3, 4]] * (self.info.channels * 20) if form in ("tokens", "both") else None)
            self._window(w)

    # --- the model ---------------------------------------------------------
    async def model_info(self):
        return P.ModelInfo("ready", self.active_head, self.predictions_on,
                           "1122334455667788", (1, 0, 0), tokens_per_channel=20,
                           pass_ms=3150, interval_s=self.interval_s,
                           generator=self.can("synthetic"))

    async def heads(self):
        return self.active_head, list(self._heads)

    async def select_head(self, slot):
        self.active_head = int(slot)

    #: The library's own, which checks that a head fits the device's model
    #: before anything is sent, and carries it with `transfer`.
    upload_head = Device.upload_head

    async def transfer(self, image, target="app", slot=0, progress=None):
        """A head carried to the device and checked there as the device
        checks one, by its own hash, then kept in the slot named, replacing
        what that slot held. This stand-in carries no update image."""
        if target != "head":
            raise NotImplementedError("this stand-in carries heads alone")
        h = P.decode_head(bytes(image))
        self._heads = sorted([x for x in self._heads if x.slot != slot]
                             + [P.Head(int(slot), "valid", h.out_dim, h.head_id, h.name, h.encoder_id)],
                             key=lambda x: x.slot)
        return "verified"

    async def set_predictions(self, on):
        if self.active_head is None:
            raise RuntimeError("no head is selected")
        self.predictions_on = bool(on)

    # --- the stream --------------------------------------------------------
    def _restart_count(self):
        """The count a start or a reset restarts: at index 1 in the
        synthetic signal from firmware 1.4.7 (protocol 1.4, section 31.1),
        and at 0 otherwise, as it always has here."""
        synthetic = self.config.get("mode") == "synthetic" and self._from_1_4_7()
        self.sample = self.first_index = 1 if synthetic else 0

    async def start(self, samples_per_packet: int = 25):
        # A start restarts the count, as the device's does.
        self.streaming, self.ended_by_usb = True, False
        self._restart_count()

    async def reset_epoch(self):
        self.commands.append((P.OPCODES["reset_epoch"], None))
        self._restart_count()

    async def stop(self):
        # A device answers a stop with ok whether or not it is streaming,
        # as the firmware does.
        self.streaming = False

    async def command(self, op, arg=None, timeout=6.0):
        self.commands.append((op, arg))
        return b""

    # --- the status, the battery, how it started, the computers it knows ----
    async def read_status(self):
        """The status, read, and kept in `status` as the library keeps it."""
        rate = int(self.config.get("rate_sps", 500))
        self.status = P.Status(streaming=self.streaming, mode=self.config.get("mode", "normal"),
                               gain=int(self.config.get("gain", 12)), sample_rate_hz=rate,
                               charger="charging" if self.usb else "no input", battery_percent=self.battery_percent,
                               leadoff=self.leadoff, usb_present=self.usb, buffer_high_watermark=False,
                               dropped_total=0, buffer_fill=0)
        return self.status

    async def battery(self):
        self._require("battery_voltage", "report its battery")
        self.commands.append((P.OPCODES["get_battery"], None))
        return P.Battery(3920, self.battery_percent, "charging" if self.usb else "no input")

    async def boot_info(self):
        self.commands.append((P.OPCODES["get_boot_info"], None))
        return self.boot

    async def clear_bonds(self):
        self.commands.append((P.OPCODES["clear_bonds"], None))

    # --- what the model reads, and the bias ----------------------------------
    async def prediction_input(self):
        self._require("model", "run a model")
        stages = self.chain if self.input_source == "stream" else self.input_stages
        return P.PredictionInput(self.input_source, list(stages))

    async def set_prediction_input(self, source, stages=()):
        self._require("model", "run a model")
        stages = list(stages)
        if source == "own_chain":
            P.check_chain(stages, self.config.get("rate_sps", 500), list(P.CONTRACT_CATALOG))
        self.input_source, self.input_stages = source, stages
        self.commands.append((P.OPCODES["set_prediction_input"], P.encode_prediction_input(source, stages)))

    async def set_bias(self, mode):
        self._require("bias_drive", "drive a bias electrode")
        if mode not in P.BIAS_MODES:
            raise ValueError(f"bias mode is one of {list(P.BIAS_MODES)}, not {mode!r}")
        if self.streaming:
            raise RuntimeError("op 0x32 -> status 3 (busy)")
        self.bias = mode
        self.commands.append((P.OPCODES["set_bias"], P.BIAS_MODES[mode]))

    async def bias_diagnostic(self):
        self._require("bias_drive", "drive a bias electrode")
        self.commands.append((P.OPCODES["get_bias_diagnostic"], None))
        return P.BiasDiagnostic(12, 3, 5, 20)

    async def pipeline_catalog(self):
        self._require("pipeline", "run a processing chain")
        self.commands.append((P.OPCODES["get_pipeline_catalog"], None))
        return list(P.CONTRACT_CATALOG)

    # The update service is the One's, below: an update is run against it
    # alone, which loses what the device loses.


async def offline(url: str, timeout: float = 300) -> bytes:
    """The program's fetch in the tests, which reach no network: the update
    site cannot be reached unless a test serves its own, and this fails as
    the program's own fetch fails on a site it cannot reach."""
    import hub
    raise hub.SiteError("site.unreachable")


def envelope(target="app", slot_link=1, counter=5, body=1200) -> bytes:
    """An image as IntoMind wraps one: its plain envelope, then what a device
    decrypts, which for the stand-in starts with the image's security
    counter."""
    import struct
    head = (P.ENVELOPE_MAGIC + bytes([1, P.UPDATE_TARGETS[target], slot_link if target == "app" else 0xFF, 1])
            + bytes(range(16)) + struct.pack("<I", body) + b"\0" * 4)
    return head + bytes([counter]) + bytes((i * 7) & 0xFF for i in range(body - 1))


def fake_sample(*uv, leadoff: int = 0, judged: bool = True):
    """A sample as the library hands one: `judged` is its `leadoff_judged`,
    False before the device's first lead-off judgment of a stream from
    firmware 1.4.6."""
    return type("S", (), dict(uv=tuple(uv), leadoff=leadoff, leadoff_judged=judged))()


def fake_prediction(slot: int = 0, outputs=(0.9, 0.05, 0.05), **flags):
    return P.Prediction(
        head_slot=slot, head_id="aabbccdd11223344", index=1000,
        device_time=123456, window_samples=2000,
        gap_in_window=flags.get("gap", False),
        duty_reduced=flags.get("duty", False),
        leadoff_in_window=flags.get("leadoff", False),
        outputs=list(outputs),
        input_source=flags.get("source", "stream"))


class FakeCapture:
    """A capture shaped the way `export` reads one, so the export route can be
    tested with nothing on disk. `export` takes a `load=` for exactly this."""

    fs = FS
    lsb_uv = 0.0298
    repairs: list = []

    def __init__(self, n: int = 500, nch: int = 2):
        self.nch = nch
        self.counts = np.tile(np.arange(n, dtype=np.int64) % 997, (nch, 1))
        self.meta = dict(label="fake", n=n, fs_effective=self.fs)

    def uv(self, c):
        return self.counts[c] * self.lsb_uv


# ---------------------------------------------------------------------------
# The IntoMind One as an update meets it, at its Bluetooth link.
#
# The program's update runs on the library's own Device, so this stand-in is
# the device on the far side of the link: the library's transfer, activate
# and reads reach it through `Client`, which stands in for the Bluetooth
# library's client, and it answers each as the device does. It is never
# kinder than the device: what the device loses, this loses.

import struct as _struct
import zlib as _zlib

try:
    from bleak.exc import BleakError as _BleakError
except ImportError:                                    # pragma: no cover
    class _BleakError(Exception):
        pass

#: The model a One runs, by its name and its id.
MODEL_NAME, MODEL_ID = "Mu 171K", "e2f9b60f411f0e73"
#: The verdicts and states the protocol gives, by name.
_VERDICT = {v: k for k, v in P.VERIFY_RESULTS.items()}
_STATE = {"idle": 0, "receiving": 1, "complete": 2, "failed": 3}
_REASON = {v: k for k, v in P.BOOT_REASONS.items()}


class SystemRefused(_BleakError):
    """The host's system refusing a connection outright."""


class One:
    """An IntoMind One as it behaves in an update.

    Two firmware copies, A and B, each holding a version and the security
    counter of the file that put it there, and the copy it runs, confirmed
    or on trial. A model, working or not, by its id. While it writes to its
    memory, once for every 4096 bytes of a transfer's content after the
    32-byte envelope, it acts on nothing, keeps at most 8 incoming messages
    of any kind, and loses the rest with no answer. A request lost is never
    answered, and the host's system gives up on it after `GIVES_UP_S`. It
    restarts `RESTART_S` after it answers ACTIVATE, is away `AWAY_S`, and
    comes back with the same address. Times are in seconds, scaled down."""

    FLASH_S = 0.003
    GIVES_UP_S = 0.25
    RESTART_S = 0.2
    AWAY_S = 0.25
    QUEUE = 8
    CHUNK = 244
    ROOM = {"app": 0x60000, "weights": 0x200000}
    KEY = 1
    #: Where a transfer it garbles holds a byte that does not match what
    #: was sent: past the envelope, within the first eight writes.
    GARBLED_AT = 132

    def __init__(self, device_id="0011223344556677", address="02:00:00:00:01:01", firmware=(1, 4, 5),
                 *, model=MODEL_ID, battery=61, charger="no input", counter=4, name="IntoMind One",
                 hardware=(1, 1, 7)):
        self.device_id, self.address, self.name = device_id, address, name
        #: The hardware version its Device Info reports, 1.1.7 as every One
        #: on firmware since 1.3.7 reports, or None for a device that
        #: reports none, whose Device Info is the short layout of 0.1.
        self.hardware = hardware
        self.copies = [dict(version=tuple(firmware), counter=counter), dict(version=tuple(firmware), counter=counter)]
        self.running, self.confirmed, self.reason, self.count = 0, True, "power on", 6
        self.marked, self.trial_starts = None, 0
        # The model: its id, and whether it works. None for no id.
        self.model, self.model_works, self.model_stopped = model, model is not None, False
        self.new_model = None
        self.battery_percent, self.charger = battery, charger
        self.streaming = False
        self.gain_code, self.rate_code = 5, 5
        #: Its signal source, by the protocol's code, whether lead-off
        #: detection is on, and whether it claims the synthetic signal, as a
        #: test sets it.
        self.mode, self.leadoff, self.synthetic = 0, False, False
        #: Whether a weights transfer has written to the weights since it
        #: started, and the copy it does not run since then.
        self.weights_written, self.other_written = False, False
        #: What its boot record says of the copy it does not run, as it
        #: found that copy when it last started (protocol 1.4, section 34):
        #: 3, ran and confirmed itself, until a start finds otherwise.
        self.other_state = 3
        self.transfer = None
        self.writing, self.queue = False, []
        self.client = None
        self.on, self.back_at = True, 0.0
        #: Every message that reached it, as (kind, what), every one it
        #: lost, and every connection made.
        self.heard, self.lost, self.connections = [], [], 0
        #: Every message that reached it while a transfer to it was under
        #: way, from its START to its end.
        self.heard_in_transfer: list = []
        #: What a test sets: the answer to ACTIVATE lost on the air, the
        #: answer not sent at all, a confirmation that fails, the system
        #: refusing a connection, and the device kept away.
        #: Whether its Device Info claims a model, and the model ready, as
        #: it composed it when it last started.
        self.claimed, self.ready = self.claims_model(), self.model_works
        self.activate_answer_lost = False
        self.activate_answer_unsent = False
        self.confirm_fails = False
        self.refuse_connections = False
        self.away = False
        #: A restart the host does not see until it closes the link itself,
        #: a new copy that fails at every start, a mark that does not take,
        #: and a link that drops once a transfer to `copy`, or of `target`,
        #: holds `bytes`. And the count each START answered with.
        self.drop_unseen = False
        self.new_copy_crashes = False
        self.ignores_mark = False
        self.drop_at: dict | None = None
        #: A status ACTIVATE is refused with, for a host that reads it. A
        #: refusal for its memory, flash, comes once it holds no transfer.
        self.refuse_activate: int | None = None
        #: A status FINISH of a transfer that holds every byte is refused
        #: with, and no verdict, as the firmware refuses it when it cannot
        #: write the last of the file to its memory, flash, or holds no
        #: transfer, no transfer, and then it holds none.
        self.refuse_finish: int | None = None
        #: How many of the transfers it begins from now on it holds with
        #: one byte that does not match what was sent, at `GARBLED_AT`, so
        #: that its checksum differs from the file's.
        self.garbles = 0
        self.starts: list = []
        self._deaf = False
        #: Control requests, by name, it leaves unanswered, those it
        #: refuses as unsupported, those it answers busy, and those on which
        #: its link drops, as a test sets them, and, by the name of each of
        #: those, the requests it adds to it at its next start.
        self.silent: set = set()
        self.refuses: set = set()
        self.busy: set = set()
        self.drops: set = set()
        self.from_start: dict = {}
        #: Update requests, by name, it loses as they arrive, as a test sets
        #: them: never acted on and never answered, as a message beyond the
        #: 8 it keeps is lost, so the host's system gives up on the write.
        self.loses: set = set()
        #: The link to it, as a test sets it: None for one that carries
        #: every write, as a link of 247 carries one of 244 bytes, or its
        #: size, as 104 or 23, and what the host's system does with a write
        #: longer than that size less 3: "refuses" it, as BlueZ does,
        #: "drops" it with no sign, as is reported on iOS, or "cuts" it to
        #: that length with no sign, as Android documents. The system
        #: reports no size for it.
        self.link: tuple | None = None

    # --- what it is -----------------------------------------------------------
    @property
    def version(self) -> tuple:
        return self.copies[self.running]["version"]

    def claims_model(self) -> bool:
        """A working model is claimed. Without one, firmware up to 1.4.6
        claims none, and 1.4.7 claims it, not ready, and says it has no
        weights."""
        return self.model_works or self.from_1_4_7()

    def from_1_4_7(self) -> bool:
        """Whether the firmware it runs is 1.4.7 or later."""
        return self.version >= (1, 4, 7)

    def info_bytes(self) -> bytes:
        names = ["leadoff", "battery_voltage", "update"] + (["model"] if self.claimed else []) \
            + (["model_ready"] if self.claimed and self.ready else [])
        caps_ = sum(P.CAPABILITIES[n] for n in names)
        rates = sum(1 << b for b in P.RATE_BY_INFO_BIT)
        out = bytearray(P.INFO_LEN)
        P._INFO_HEAD.pack_into(out, 0, 1, 4, *self.version, 4, 24, 1_000_000, 4_500_000, caps_, rates)
        out[19:27] = bytes.fromhex(self.device_id)
        if self.hardware is None:
            return bytes(out[:P.INFO_V01_LEN])
        out[27] = P.INFO_LEN
        out[28:31] = bytes(self.hardware)
        model = self.claimed
        _struct.pack_into("<HHHBBHH", out, 40, 96 if model else 0, 500, 2000 if model else 0,
                          4 if model else 0, 8 if model else 0, 1024 if model else 0, self.CHUNK)
        _struct.pack_into("<II", out, 52, self.ROOM["app"], self.ROOM["weights"])
        _struct.pack_into("<I", out, 76, P.CAPABILITIES_HIGH["device_name"]
                          | (P.CAPABILITIES_HIGH["synthetic"] if self.synthetic else 0))
        return bytes(out)

    def status_bytes(self) -> bytes:
        charger = {v: k for k, v in P.CHARGER_STATES.items()}[self.charger]
        return P._STATUS.pack(1 if self.streaming else 0, self.mode, self.gain_code, self.rate_code, charger,
                              self.battery_percent, 0, 1 if self.charger != "no input" else 0, 0, 0)

    def boot_bytes(self) -> bytes:
        """Its boot information: eight bytes, and from firmware 1.4.7 four
        more on the copy it does not run (protocol 1.4, section 34): being
        written by an update since it started, with 0.0.0, and otherwise
        what its boot record said of that copy when it last started, with
        the version the copy holds, or 0.0.0 where it holds no image it
        would start."""
        out = _struct.pack("<BBBBI", self.running, _REASON[self.reason], 1 if self.confirmed else 0, 0, self.count)
        if not self.from_1_4_7():
            return out
        if self.other_written:
            return out + bytes([5, 0, 0, 0])
        version = (0, 0, 0) if self.other_state == 0 else self.copies[1 - self.running]["version"]
        return out + bytes([self.other_state, *version])

    def _weights_coming(self) -> bool:
        """Whether a weights transfer to it is under way."""
        t = self.transfer
        return t is not None and t["target"] == "weights" and t["state"] == "receiving"

    def _refused_1_4_7(self, name: str, arg) -> int:
        """The status firmware 1.4.7 refuses a request with that every
        firmware before it took, or 0: synthetic mode and lead-off detection
        refuse each other (protocol 1.4, section 32.2), and the synthetic
        signal refuses a weights transfer under way and a model such a
        transfer left not running (section 32.3)."""
        if not self.from_1_4_7():
            return 0
        broken = self.weights_written and not self.model_works and not self.model_stopped
        if name == "set_mode" and arg == P.MODES["synthetic"]:
            if self.leadoff or (self._weights_coming() and self.mode != arg):
                return 3
            if broken:
                return 2
        if name == "set_leadoff" and arg and self.mode == P.MODES["synthetic"]:
            return 3
        if name == "start_stream" and self.mode == P.MODES["synthetic"]:
            if self._weights_coming():
                return 3
            if broken:
                return 2
        return 0

    # --- the link --------------------------------------------------------------
    async def accept(self, client) -> None:
        """A host connects: refused by the system, or not answered while
        the device is off, away or held by another host. A copy on trial
        confirms itself now, unless its confirmation fails."""
        if self.refuse_connections:
            raise SystemRefused("the system refused the connection")
        loop = asyncio.get_running_loop()
        if self.away or not self.on or loop.time() < self.back_at or self.client is not None:
            await asyncio.sleep(0.02)
            raise asyncio.TimeoutError("the device did not answer the connection")
        self.client, client.connected = client, True
        self.connections += 1
        if not self.confirmed and not self.confirm_fails:
            self.confirmed, self.trial_starts = True, 0

    def let_go(self, client) -> None:
        if self.client is client:
            self.client, self._deaf = None, False
            self.queue = [m for m in self.queue if m[0] is not client]
        client.connected = False

    def drop(self) -> None:
        """The link drops, from the device's side or the air's."""
        c = self.client
        if c is None:
            return
        self.let_go(c)
        c.dropped()

    def _notify(self, uuid, data: bytes) -> None:
        c = self.client
        if c is not None and uuid in c.notified:
            cb = c.notified[uuid]
            asyncio.get_running_loop().call_soon(cb, None, bytearray(data))

    def arrive(self, client, kind, uuid, data, reply) -> None:
        """One message from the host: acted on now, kept while the device
        writes to its memory, or lost beyond the 8 it keeps."""
        if client is not self.client or self._deaf:
            # Restarted under a link the host still holds: nothing is
            # answered, until the link is closed and the request fails.
            return
        msg = (client, kind, uuid, bytes(data or b""), reply)
        self.heard.append(self._what(kind, uuid, data))
        if kind == "write" and uuid == P.UPDATE_CONTROL and self._what(kind, uuid, data)[1] in self.loses:
            self.lost.append(self._what(kind, uuid, data))
            return
        if self.transfer is not None and self.transfer["state"] == "receiving":
            self.heard_in_transfer.append(self._what(kind, uuid, data))
        if self.writing:
            if len(self.queue) < self.QUEUE:
                self.queue.append(msg)
            else:
                self.lost.append(self._what(kind, uuid, data))
            return
        self._act(msg)

    @staticmethod
    def _what(kind, uuid, data):
        if kind == "write" and uuid == P.CONTROL:
            try:
                return ("control", P.decode_request(bytes(data))[0])
            except Exception:                              # noqa: BLE001
                return ("control", "unknown")
        if kind == "write" and uuid == P.UPDATE_CONTROL:
            return ("update", {v: k for k, v in P.UPDATE_OPS.items()}.get(data[0], "unknown"))
        if kind == "write" and uuid == P.UPDATE_DATA:
            return ("data", len(data))
        return (kind, str(uuid))

    def _act(self, msg) -> None:
        client, kind, uuid, data, reply = msg
        if client is not self.client:
            return
        if kind == "read":
            value = self.info_bytes() if uuid == P.DEVICE_INFO else self.status_bytes()
            if reply is not None and not reply.done():
                reply.set_result(bytearray(value))
            return
        if kind == "notify":
            if reply is not None and not reply.done():
                reply.set_result(None)
            return
        if uuid == P.UPDATE_DATA:
            if reply is not None:
                # A write with a response to Update Data is refused.
                if not reply.done():
                    reply.set_exception(_BleakError("the device refused a write with a response to Update Data"))
                return
            self._data(data[:self.CHUNK])
            return
        if reply is not None and not reply.done():
            reply.set_result(None)
        if uuid == P.UPDATE_CONTROL:
            self._update(data)
        elif uuid == P.CONTROL:
            self._control(data)

    def _flash(self) -> None:
        """One write to its memory: nothing is acted on until it is done,
        and then what it kept is acted on in order."""
        self.writing = True

        def done():
            self.writing = False
            while self.queue and not self.writing:
                self._act(self.queue.pop(0))
        asyncio.get_running_loop().call_later(self.FLASH_S, done)

    # --- the control point ------------------------------------------------------
    def _control(self, data: bytes) -> None:
        op = data[0]
        try:
            name, arg = P.decode_request(data)
        except Exception:                                  # noqa: BLE001
            self._notify(P.CONTROL_RESPONSE, bytes([op, 1]))
            return
        if name in self.drops:
            self.drop()
            return
        if name in self.silent:
            return
        status, payload, ends = 0, b"", False
        if name in self.refuses:
            status = 2
        elif name in self.busy:
            status = 3
        elif self._refused_1_4_7(name, arg):
            status = self._refused_1_4_7(name, arg)
        elif name == "start_stream":
            self.streaming = True
        elif name == "stop_stream":
            # Ok whether or not it is streaming, as the firmware answers.
            self.streaming = False
        elif name == "time_sync":
            payload = int(asyncio.get_running_loop().time() * 1_000_000).to_bytes(8, "little")
        elif name == "get_battery":
            payload = _struct.pack("<HBB", 3700, self.battery_percent,
                                   {v: k for k, v in P.CHARGER_STATES.items()}[self.charger])
        elif name == "get_boot_info":
            payload = self.boot_bytes()
        elif name == "get_model_info":
            if not (self.model_works or self.model_stopped) and self.version < (1, 4, 7):
                status = 2
            else:
                state = 3 if self.model_stopped else 2 if self.model_works else 1
                # From firmware 1.4.7 the id reads zero unless the model is
                # ready (protocol 1.4, section 33).
                named = state == 2 if self.from_1_4_7() else self.model_works
                ident = bytes.fromhex(self.model) if named and self.model else bytes(8)
                payload = (bytes([state, 0, 0, 0]) + ident + bytes([1, 0, 0, 1, 0])
                           + _struct.pack("<HH", 3000, 0) + bytes([0]))
        elif name in ("set_gain", "set_rate", "set_mode"):
            if self.streaming:
                status = 3
            elif name == "set_gain":
                self.gain_code = arg
            elif name == "set_rate":
                self.rate_code = arg
            elif arg == P.MODES["synthetic"] and not self.synthetic:
                status = 2
            else:
                self.mode = arg
        elif name == "set_leadoff":
            self.leadoff = bool(arg)
        elif name == "disconnect":
            # From firmware 1.4.7 it answers, then ends the link from its
            # own side (protocol 1.4, section 30). Before it, the request is
            # one it does not know.
            if self.from_1_4_7():
                ends = True
            else:
                status = 1
        elif name in ("set_samples_per_packet", "reset_epoch", "clear_bonds"):
            pass
        else:
            status = 2
        self._notify(P.CONTROL_RESPONSE, bytes([op, status]) + payload)
        if ends:
            asyncio.get_running_loop().call_soon(self.drop)

    # --- the update service ------------------------------------------------------
    def _answer(self, op: str, status: int = 0, payload: bytes = b"") -> None:
        self._notify(P.UPDATE_CONTROL, bytes([P.UPDATE_OPS[op], status]) + payload)

    def _model_ends(self, t) -> None:
        """A model transfer that ends with no verified FINISH: the model
        runs again if nothing was written, and works no more if anything
        was."""
        if t is not None and t["target"] == "weights" and self.model_stopped:
            self.model_stopped = False
            if t["written"]:
                self.model_works, self.weights_written = False, True

    def _update(self, data: bytes) -> None:
        op = {v: k for k, v in P.UPDATE_OPS.items()}.get(data[0])
        t = self.transfer
        if op == "start":
            code, slot, total = _struct.unpack_from("<BBI", data, 1)
            ident = bytes(data[7:15])
            target = {v: k for k, v in P.UPDATE_TARGETS.items()}.get(code)
            if self.streaming:
                return self._answer("start", 3)
            same = t is not None and t["state"] == "receiving" and (t["target"], t["total"], t["id"]) == (target, total, ident)
            if t is not None and t["state"] == "receiving" and not same:
                return self._answer("start", 3)
            if not same:
                self.transfer = t = dict(target=target, total=total, id=ident, held=bytearray(), state="receiving",
                                         refusal=None, verified=False, flushed=0, written=False,
                                         copy=1 - self.running if target == "app" else 0, garbled=self.garbles > 0)
                self.garbles = max(0, self.garbles - 1)
                if target == "weights":
                    self.model_stopped = True
            self.starts.append(len(t["held"]))
            # From firmware 1.4.7 the largest write it takes is the smaller
            # of its own and what the link carries (protocol 1.4, section
            # 29.2), and before it its own whatever the link.
            chunk = min(self.CHUNK, self.link[0] - 3) if self.link and self.from_1_4_7() else self.CHUNK
            return self._answer("start", 0, _struct.pack("<BHI", t["copy"], chunk, len(t["held"])))
        if op == "query":
            if t is None:
                return self._answer("query", 0, _struct.pack("<BII", 0, 0, 0))
            state = {"aborted": "idle"}.get(t["state"], t["state"])
            crc = t.get("crc")
            if crc is None:
                crc = _zlib.crc32(bytes(t["held"])) & 0xFFFFFFFF
            return self._answer("query", 0, _struct.pack("<BII", _STATE[state], len(t["held"]), crc))
        if op == "finish":
            if t is None or t["state"] not in ("receiving", "complete"):
                # With no transfer under way it answers no transfer, with
                # its verdict on one that failed, and a model's transfer
                # that failed ends there. From firmware 1.4.7 a transfer
                # that failed answers verification failed, with the verdict
                # (protocol 1.4, section 29.3).
                if t is not None and t["state"] == "failed" and t["refusal"]:
                    self._model_ends(t)
                    return self._answer("finish", 6 if self.from_1_4_7() else 4, bytes([_VERDICT[t["refusal"]]]))
                return self._answer("finish", 4)
            if t["state"] == "complete":
                # Asked again after it verified, it has no transfer under
                # way: it answers no transfer with the verdict it holds,
                # verified, without verifying again, and a model's transfer
                # ends there. The transfer stays verified for ACTIVATE.
                self._model_ends(t)
                return self._answer("finish", 4, bytes([_VERDICT["verified"]]))
            if len(t["held"]) < t["total"]:
                # Before every byte has arrived, FINISH fails it for good.
                t["state"], t["refusal"] = "failed", "length"
                self._model_ends(t)
                return self._answer("finish", 6, bytes([_VERDICT["length"]]))
            if self.refuse_finish is not None:
                # Refused with a status and no verdict, a model's transfer
                # ending there, as at any FINISH the firmware refuses.
                self._model_ends(t)
                if self.refuse_finish == 4:
                    self.transfer = None
                return self._answer("finish", self.refuse_finish)
            verdict = self._verify(t)
            if verdict != "verified":
                t["state"], t["refusal"] = "failed", verdict
                self._model_ends(t)
                return self._answer("finish", 6, bytes([_VERDICT[verdict]]))
            t["state"], t["verified"] = "complete", True
            if t["target"] == "weights":
                t["written"] = True
            return self._answer("finish", 0, bytes([0]))
        if op == "activate":
            # Only after a verified FINISH: with no transfer it is refused
            # as no transfer, and with one not verified as verification
            # failed, as the firmware refuses it.
            if t is None:
                return self._answer("activate", 4)
            if not t["verified"]:
                return self._answer("activate", 6)
            if self.refuse_activate is not None:
                # Refused as a test sets, it marks nothing and does not
                # restart. A refusal for its memory comes once it has let go
                # of the transfer, as the firmware's does when it cannot
                # write the mark.
                if self.refuse_activate == 5:
                    self.transfer = None
                return self._answer("activate", self.refuse_activate)
            self.transfer = None
            if t["target"] == "app":
                self.marked = t["copy"]
                self.copies[t["copy"]] = dict(version=t["version"], counter=t["counter"])
            else:
                self.new_model = t["model"]
            if self.activate_answer_unsent:
                # The answer cannot be sent, so it does not restart: the
                # mark stays, for the next time it is switched on.
                return
            if not self.activate_answer_lost:
                self._answer("activate", 0)
            asyncio.get_running_loop().call_later(self.RESTART_S, self.restart, "software")
            return
        if op == "abort":
            # ABORT with nothing held is refused as no transfer, as the
            # firmware refuses it. Otherwise it ends the transfer, under
            # way, failed or verified, and with it a model's stop.
            if t is None:
                return self._answer("abort", 4)
            t["state"] = "aborted"
            self._model_ends(t)
            self.transfer = None
            return self._answer("abort", 0)
        self._notify(P.UPDATE_CONTROL, bytes([data[0], 1]))

    def _data(self, chunk: bytes) -> None:
        t = self.transfer
        if t is None or t["state"] != "receiving" or len(t["held"]) >= t["total"]:
            return
        before = len(t["held"])
        t["held"] += chunk[:t["total"] - before]
        if t["target"] == "app":
            self.other_written = True
        if t.get("garbled") and before <= self.GARBLED_AT < len(t["held"]):
            t["held"][self.GARBLED_AT] ^= 0xFF
        if before < P.ENVELOPE_LEN <= len(t["held"]):
            refusal = self._envelope(t)
            if refusal:
                # Refused at its first 32 bytes: the transfer has failed at
                # 32, and every later write is dropped. Its checksum is
                # taken over those 32 bytes from firmware 1.4.7, and over
                # the whole write that brought the 32nd byte before it
                # (protocol 1.4, section 29.3). A model stays stopped until
                # FINISH, ABORT or a restart.
                if not self.from_1_4_7():
                    t["crc"] = _zlib.crc32(bytes(t["held"])) & 0xFFFFFFFF
                del t["held"][P.ENVELOPE_LEN:]
                t["state"], t["refusal"] = "failed", refusal
                return
        content = len(t["held"]) - P.ENVELOPE_LEN
        if content > 0 and content // 4096 > t["flushed"]:
            t["flushed"] += 1
            if t["target"] == "weights":
                t["written"] = True
            self._flash()
        at = self.drop_at
        if at and t["target"] == at["target"] and at.get("copy", t["copy"]) == t["copy"] and len(t["held"]) >= at["bytes"]:
            self.drop_at = None
            asyncio.get_running_loop().call_soon(self.drop)

    def _envelope(self, t) -> str | None:
        head = bytes(t["held"][:P.ENVELOPE_LEN])
        try:
            env = P.decode_envelope(head)
        except Exception:                                  # noqa: BLE001
            return "malformed"
        if env.target != t["target"]:
            return "target"
        if t["target"] == "app" and env.slot_link != t["copy"]:
            return "slot"
        if env.key_id != self.KEY:
            return "key id"
        if env.total_len != t["total"] or t["total"] > self.ROOM[t["target"]]:
            return "length"
        return None

    def _verify(self, t) -> str:
        """What the device finds in what it decrypts: the stand-in reads it
        plainly, the security counter first, then a flag for damage and one
        for a signature that is not IntoMind's, then the firmware's version
        or the model's id."""
        body = bytes(t["held"][P.ENVELOPE_LEN:])
        counter, flags = body[0], body[1]
        if flags & 1:
            return "hash"
        if flags & 2:
            return "signature"
        if t["target"] == "app":
            if counter < self.copies[self.running]["counter"]:
                return "security counter"
            t["version"], t["counter"] = tuple(body[2:5]), counter
        else:
            t["model"] = body[2:10].hex()
        return "verified"

    def hold(self, target: str, file: bytes, n: int, *, wrong: bool = False) -> None:
        """It holds the first `n` bytes of `file`, of `target`, as a
        transfer still under way, as a transfer that broke leaves it. With
        `wrong`, the `n` bytes it holds do not match the file: a write of
        244 bytes in the middle is missing and the bytes after it are held
        in its place, as an older sender that lost a piece leaves them. A
        model's transfer stops the model, as its START does."""
        import hashlib
        held = file[:n // 2] + file[n // 2 + self.CHUNK:n + self.CHUNK] if wrong else file[:n]
        content = max(0, n - P.ENVELOPE_LEN)
        self.transfer = dict(target=target, total=len(file), id=hashlib.sha256(file).digest()[:8],
                             held=bytearray(held), state="receiving", refusal=None, verified=False,
                             flushed=content // 4096, written=target == "weights" and content >= 4096,
                             copy=1 - self.running if target == "app" else 0, garbled=False)
        if target == "weights":
            self.model_stopped = True
        else:
            self.other_written = True

    # --- starting ------------------------------------------------------------------
    def restart(self, why: str = "software") -> None:
        """It restarts: the link drops, it is away a while, and it starts."""
        if self.drop_unseen and self.client is not None:
            self._deaf = True
        else:
            self.drop()
        self.streaming = False
        self.on = False
        self.back_at = asyncio.get_running_loop().time() + self.AWAY_S
        asyncio.get_running_loop().call_later(self.AWAY_S, self.start, why)

    def switch_off_and_on(self) -> None:
        self.restart("power on")

    def start(self, why: str = "power on") -> None:
        """It starts: a marked copy, or one on trial for its next start,
        or after a trial's second start with no host the other copy, with
        the reason. The model is checked, and the built-in head selected."""
        self.on, self.count = True, self.count + 1
        for kind, names in self.from_start.items():
            getattr(self, kind).update(names)
        # What its boot record says of the copy it does not run, as it
        # finds it now: the copy it left for a marked one, which ran and
        # confirmed itself, or was still on trial; a copy it gave up on its
        # trial, refused; a copy an update wrote to and that it did not
        # start, no image it would start; and otherwise as it was.
        if self.marked is not None and self.ignores_mark:
            self.marked, self.reason = None, why
        elif self.marked is not None:
            self.other_state = 3 if self.confirmed else 2
            self.running, self.marked = self.marked, None
            self.confirmed, self.reason, self.trial_starts = False, "update", 1
        elif not self.confirmed:
            self.trial_starts += 1
            if self.trial_starts > 2:
                self.running, self.confirmed, self.reason, self.trial_starts = 1 - self.running, True, "rollback", 0
                self.other_state = 4
            else:
                self.reason = why
        else:
            self.reason = why
        if self.other_written and self.reason not in ("update", "rollback"):
            self.other_state = 0
        t, self.transfer = self.transfer, None
        if t is not None and t["state"] in ("receiving", "aborted", "failed"):
            self._model_ends(t)
        if self.model_stopped:
            self.model_stopped = False
            if t is not None and t["written"]:
                self.model_works = False
        if self.new_model is not None:
            self.model, self.model_works, self.new_model = self.new_model, True, None
        self.streaming = False
        # Its source and lead-off detection are not kept across a start.
        self.mode, self.leadoff = 0, False
        self.weights_written, self.other_written = False, False
        self.claimed, self.ready = self.claims_model(), self.model_works
        if self.new_copy_crashes and not self.confirmed:
            # A new copy that fails at every start restarts before any host
            # can connect, until the device gives it up.
            self.on = False
            asyncio.get_running_loop().call_later(0.01, self.restart, "watchdog")


class Client:
    """The Bluetooth library's client, as the library's Device uses it,
    reaching the stand-in on the air at the address it was made for. A
    request the device loses is never answered, and the system gives up on
    it after `One.GIVES_UP_S`."""

    AIR: dict = {}

    def __init__(self, bd, timeout=30, disconnected_callback=None, **_):
        self.device = self.AIR[getattr(bd, "address", bd)]
        self.on_drop = disconnected_callback
        self.connected = False
        self.notified: dict = {}
        self.waiting: set = set()

    @property
    def is_connected(self) -> bool:
        return self.connected

    async def __aenter__(self):
        await self.device.accept(self)
        return self

    async def __aexit__(self, *exc):
        self.device.let_go(self)
        self._fail_waiting()

    async def disconnect(self):
        await self.__aexit__()

    async def pair(self):
        return True

    def dropped(self) -> None:
        self._fail_waiting()
        if self.on_drop is not None:
            asyncio.get_running_loop().call_soon(self.on_drop, self)

    def _fail_waiting(self) -> None:
        for f in list(self.waiting):
            if not f.done():
                f.set_exception(_BleakError("the link to the device is down"))
        self.waiting.clear()

    async def _ask(self, kind, uuid, data=None, answered=True):
        if not self.connected:
            raise _BleakError("Not connected")
        if not answered:
            self.device.arrive(self, kind, uuid, data, None)
            return None
        f = asyncio.get_running_loop().create_future()
        self.waiting.add(f)
        self.device.arrive(self, kind, uuid, data, f)
        try:
            return await asyncio.wait_for(asyncio.shield(f), One.GIVES_UP_S)
        except asyncio.TimeoutError:
            raise _BleakError("the system gave up on a request the device never answered") from None
        finally:
            self.waiting.discard(f)

    async def read_gatt_char(self, uuid):
        return await self._ask("read", uuid)

    async def write_gatt_char(self, uuid, data, response=False):
        link = self.device.link
        if link is not None and self.connected and len(data) > link[0] - 3:
            size, way = link
            if way == "refuses":
                raise _BleakError("the system refused a write longer than the link carries")
            if way == "drops":
                return None
            data = bytes(data)[:size - 3]
        return await self._ask("write", uuid, data, answered=response)

    async def start_notify(self, uuid, callback):
        self.notified[uuid] = callback
        return await self._ask("notify", uuid)

    async def stop_notify(self, uuid):
        self.notified.pop(uuid, None)


def update_file(target="app", copy=1, version=(1, 4, 6), *, counter=5, model=MODEL_ID, damaged=False,
                unsigned=False, key=1, body=9000, length=None) -> bytes:
    """An update file as IntoMind builds one: its 32-byte envelope, then
    what the device decrypts, which the stand-in reads plainly: the
    security counter, a flag for damage and one for a signature not
    IntoMind's, then the firmware's version or the model's id. `length`
    states another length in the envelope."""
    head = (P.ENVELOPE_MAGIC + bytes([1, P.UPDATE_TARGETS[target], copy if target == "app" else 0xFF, key])
            + bytes(range(16)) + _struct.pack("<I", body if length is None else length) + b"\0" * 4)
    what = bytes(version) if target == "app" else bytes.fromhex(model)
    content = bytes([counter, (1 if damaged else 0) | (2 if unsigned else 0)]) + what
    return head + content + bytes((i * 7) & 0xFF for i in range(body - len(content)))
