"""Neuroscientific Command Center, made by IntoMind: live view, experiment runner,
integrated analysis.

    python3 hub.py                      then open http://localhost:8080
    python3 hub.py --load mine.py       with experiments or analyses of your own

You choose and start experiments from the page. Every run persists raw ADC
counts, the device's own configuration and event markers to captures/ before any
analysis touches it. The same analysis library backs this page and the
tools/*.py CLIs, so a number seen here is the number seen there.

This application asks the device what it is and renders that. It holds no
register map, no table of specific hardware and no second control path: the
instrument API is the only way it reaches a device, and what that device
declares is what appears on screen.

It holds every device it connects in one Session. Each connection adds one, a
route about one device names it by its id, and every run goes through
`Session.run`, on any of the devices, alone, in groups, or several runs at once.
"""
import argparse, asyncio, errno, importlib.util, itertools, json, math, os, re, secrets, subprocess, \
    sys, pathlib, time, traceback
from urllib.parse import urlsplit

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import update as UPDATER

#: What the program says when it is started on a folder its updater is
#: changing, word for word as tests/program-update-words.json holds it.
UNDER_WAY = "The Command Center is being updated. It starts by itself when the update is done."
# Started on a folder its updater is changing, the program says so and ends
# at once, before it imports the library the updater may be installing or
# reads a file of its own: the updater starts the program itself when it is
# done. A mark no running updater holds is removed, and the program starts.
if __name__ == "__main__" and UPDATER.under_way(pathlib.Path(__file__).resolve().parent):
    sys.exit(UNDER_WAY)

#: The intomind library this program needs, or a later one: it calls
#: functions that no older library has.
LIBRARY_NEEDED = "1.4.5"


#: What follows a version's numbers when it is a release before them, as
#: Python's packaging spells one: an alpha, a beta, a release candidate or
#: a development release, as in 1.4.4rc1 or 1.4.4.dev1.
_PRE_RELEASE = re.compile(r"[-_.]?(?:a|b|c|rc|alpha|beta|pre|preview|dev)(?![a-z])", re.IGNORECASE)


def library_too_old(installed, needed: str = LIBRARY_NEEDED) -> str | None:
    """What the program says when the intomind library installed, whose
    version is `installed`, is older than the one it needs, or None when
    it is not. Its numbers are compared with the needed ones: a version
    whose numbers are above them is new enough whatever follows them, and
    one whose numbers equal them is older where what follows marks a
    release before them, as in 1.4.4rc1. A version that states no numbers
    counts as older."""
    m = re.match(r"(\d+(?:\.\d+)*)(.*)$", installed, re.ASCII | re.DOTALL) if isinstance(installed, str) else None
    if m:
        mine, want = [int(x) for x in m.group(1).split(".")], [int(x) for x in needed.split(".")]
        width = max(len(mine), len(want))
        mine, want = mine + [0] * (width - len(mine)), want + [0] * (width - len(want))
        if mine > want or mine == want and not _PRE_RELEASE.match(m.group(2)):
            return None
    return (f"The Command Center needs the intomind library {needed} or later. "
            f"This computer has {installed or 'one that states no version'}.")


# Started on an older library, the program says so and ends at once, before
# it sets anything up: what it needs of the library may not be there.
if __name__ == "__main__":
    import intomind
    if (too_old := library_too_old(getattr(intomind, "__version__", None))) is not None:
        sys.exit(too_old)
import numpy as np
import context
from aiohttp import ClientSession, ClientTimeout, web, WSMsgType
from intomind import Session
from intomind.client import Refused, display_names, scan as ble_scan
from intomind import analysis as A
from intomind import experiments as X
from intomind import instrument as I
from intomind import protocol as P
from intomind import export as EXPORT
from intomind import placement as PL
from intomind import model as M
from intomind import audio

HERE = context.bind()


def link_action(connected: bool) -> str:
    """The header button's label, and the ONLY source of it.

    "Disconnect" while a link is live, "Connect" otherwise, and Connect
    lists the devices heard so a person picks one: nothing connects by
    itself but a device picked before, again, once it restarts into an
    update. Messages that tell the user to press it compose their text from
    here, and the page renders the button from `status.link_action`, so a
    message never names a button that is not on screen.
    """
    return "Disconnect" if connected else "Connect"

# ---------------------------------------------------------------------------
# What the device can do is the device's own answer.
#
# `Device.profile()` composes it from the capability bits and the rate mask the
# device reported over the protocol, so hardware IntoMind does not make describes
# itself the same way and gets the same interface. The page renders from this and from
# nothing else: there is no list of gains, rates or modes in this application or
# in the page it serves.


def profile_for(dev) -> dict:
    """What this device can do, as the device itself answers.

    An object with no profile gets no controls rather than a plausible-looking
    default. A control that cannot do anything is worse than an absent one, and
    a default set of them would describe the first device this app met and
    quietly misdescribe every other.
    """
    ask = getattr(dev, "profile", None)
    return dict(ask()) if callable(ask) else dict(vendor=None, hardware=None,
                                                  controls={})


def channel_units(dev) -> list:
    """The unit each channel's values are in, as the page labels it: uV for
    microvolts. The IntoMind device's are all
    microvolts."""
    n = int(getattr(getattr(dev, "info", None), "channels", None) or 0)
    return ["uV"] * n


def channel_names(dev) -> list:
    """Each channel's name: ch1, ch2 and on for
    the IntoMind device, as its profile names them."""
    n = int(getattr(getattr(dev, "info", None), "channels", None) or 0)
    return [f"ch{k}" for k in range(1, n + 1)]


# Which of a device's controls this application knows how to apply, keyed by
# the control name the profile uses and valued by the field `actual_state`
# reports it under. This is a property of THIS APPLICATION, not of any device:
# the library offers a setter for each of these and none for anything else.
#
# A device may declare a control that is not here, and the page still shows its
# value. It shows it read-only, because offering a dropdown that cannot reach
# the device is a control that does nothing.
SETTABLE = {"gain": "gain", "sample_rate": "rate",
            "signal_source": "signal_source", "leadoff": "leadoff",
            # The chain the device runs on its own signal, and the one
            # choice every level of the page gets: which mains to notch.
            "processing": "processing", "mains": "mains",
            # The status lamp's level, kept by the device across power cycles.
            "indicator": "indicator",
            # 1.3: the device's name and adjective, kept by the device and
            # advertised; and how often its model works on a window, set
            # through the control the device calls model_cadence and read
            # back as the interval it reports.
            "name": "name", "adjective": "adjective",
            "model_cadence": "model_interval",
            # The bias, on a device that drives a bias electrode. The device
            # has no read of it, so it is known only from this host's setting.
            "bias": "bias"}

#: Why the device refuses to run its two AI models together (1.3): the
#: generator behind the synthetic signal, or the foundation model behind
#: embeddings and predictions, never both.
ONE_MODEL = ("the device runs one AI model at a time: the generator behind the synthetic "
             "signal, or the foundation model behind embeddings and predictions")
#: 1.4, from firmware 1.4.7: synthetic mode and lead-off detection exclude
#: each other (section 32.2). Said when the synthetic signal is refused while
#: contact detection is on, and when contact detection is refused while the
#: synthetic signal is the source.
NO_SYNTHETIC_WITH_CONTACT = ("the device does not generate the synthetic signal while contact detection is on, "
                             "because detection measures the electrodes and the synthetic signal does not come "
                             "from them. Turn contact detection off first")
NO_CONTACT_WITH_SYNTHETIC = ("the device does not check contact while its signal source is the synthetic signal, "
                             "because a check measures the electrodes and the synthetic signal does not come from "
                             "them. Choose another signal source first")
#: 1.4, from firmware 1.4.7: the generator travels with the model's weights
#: (section 32.3). Said when the synthetic signal, or a stream of it, is
#: refused as unsupported by a device that claims it and whose model does not
#: run.
NO_SYNTHETIC_WITHOUT_MODEL = ("the generator behind the synthetic signal is installed with the model, and the "
                              "model on the device does not run. Install the model first")

#: Said when embeddings are asked of a device that is not streaming.
NOT_STREAMING = "the device sends its encoder's output only while it streams, and it is not streaming now"

#: 1.4: the device does not record while it is plugged in. Said when a
#: stream is refused on USB power, and when the device ends one because it
#: was plugged in.
UNPLUG_TO_RECORD = "The device is plugged in, and it does not record on USB power. Unplug it to record."
USB_STOPPED = ("The device was plugged in, so it stopped recording: it does not record "
               "on USB power. Unplug it to record.")
#: Said when the cable comes out of a device that stopped for it, and its
#: live view starts again.
CABLE_OUT = "the cable is out, so the live view is back"
#: How often a device that stopped on USB power is asked whether the cable is
#: still in, in seconds.
UNPLUG_POLL_S = 1.0
#: How often, in seconds, the program reads the status of each connected
#: device for the battery level it reports: never while the device takes
#: an update or records.
BATTERY_READ_S = 60.0

# ---------------------------------------------------------------------------
# The update: the firmware and the model, signed by IntoMind and carried to
# the device on a person's press, one press each. The firmware's press
# writes both of the device's copies, the one it does not run and then the
# other, each followed by a restart into it. This program never builds,
# signs or reads an image past its plain envelope: it carries IntoMind's.

#: Where the update flow reads what IntoMind offers and fetches its signed
#: update files and its heads from. What it offers, `DEVICES`, `LATEST` and
#: `HEADS`, is read when a device that takes updates connects and when a
#: person presses Check again. A file is fetched only on a person's press,
#: and nothing else is fetched from anywhere. Empty, the flow is shown,
#: off, and says why.
UPDATE_SOURCE = "https://download.intomind.com"

#: The devices the site serves, at its root: each one's name, the folder
#: its files are in, and the hardware versions that folder's firmware is
#: built for. A device whose hardware version no entry holds is offered
#: nothing.
DEVICES = "devices.json"

#: What a device's folder offers it: the newest firmware, by version, and
#: the model a device of that folder runs, by its name and its id, which
#: is the encoder id the device reports.
LATEST = "latest.json"

#: The heads IntoMind offers for a model, in the model's folder, each by
#: its name, what it gives and its file, which is in the folder's `head/`.
#: A model with no heads has no such file.
HEADS = "heads.json"

#: A release's files, by what each updates: the firmware built for each of
#: the device's two copies, and the model. The firmware's are in the folder
#: of its version, `one/fw/1-4-6/`, and the model's in the folder of its
#: name, `model/mu-171k/`.
UPDATE_FILES = {"app": ("app-a.imup", "app-b.imup"), "weights": ("weights.imup",)}

#: Every sentence about an update that this program shows: what is said
#: while what the site offers is read and when it cannot be read, when a
#: model waits on the firmware, and when nothing is offered for a device,
#: each step of an update, its end, each stop and its reason, the refusal
#: of a request to a device taking an update, and a head from the site that
#: could not be fetched. Word for word as tests/update-words.json holds
#: them, which the page holds as well.
UPDATE_SAY = {
    "lines": {
        "model.firmware": "Update the firmware to {needs} or later first.",
        "source.reading": "Reading what {site} offers.",
        "source.unreadable": "Could not read what {site} offers: {reason}. Press Check again.",
        "source.unreadable.plain": "Could not read what {site} offers. Press Check again.",
        "none.offered": "No update is offered for this device.",
    },
    "steps": {
        "prefix": "Step {n} of 2. ",
        "fetch.firmware": "Fetching firmware {to} from {site}.",
        "send.first": "Sending firmware {to} to the device: {percent}%.",
        "check.first": "The device is checking firmware {to}.",
        "restart.first": "The device is restarting into firmware {to}. It connects again by itself.",
        "send.backup": "Sending firmware {to} to the backup copy: {percent}%.",
        "check.backup": "The device is checking its backup copy.",
        "restart.backup": "The device is restarting once more. It connects again by itself.",
        "wait": "The device has not come back yet. Keep it switched on and close by, then press Connect to carry on.",
        "fetch.model": "Fetching model {model} from {site}.",
        "send.model": "Sending model {model} to the device: {percent}%. Predictions wait until this is done.",
        "check.model": "The device is checking model {model}.",
        "restart.model": "The device is restarting with model {model}. It connects again by itself.",
    },
    "done": {
        "firmware": "Done. The device runs firmware {to}, and its backup copy holds {to} too.",
        "model": "Done. The device runs model {model}.",
    },
    "stops": {
        "battery": "Charge the device above 5%, or plug it in, before updating.",
        "starting": "The device has not finished starting the firmware it runs. Disconnect it, connect it again, then press the button again.",
        "fetch.firmware": "Could not fetch firmware {to} from {site}: {reason}. Nothing was sent to the device.",
        "fetch.model": "Could not fetch model {model} from {site}: {reason}. Nothing was sent to the device.",
        "fetch.firmware.plain": "Could not fetch firmware {to} from {site}. Nothing was sent to the device.",
        "fetch.model.plain": "Could not fetch model {model} from {site}. Nothing was sent to the device.",
        "send.first": "The update stopped while firmware {to} was being sent: {reason}. The device runs firmware {was} as before. Press Update the firmware to {to} to carry on.",
        "refused.first": "The device refused firmware {to}: {reason}. It runs firmware {was} as before.",
        "restart.first": "The device holds firmware {to} but did not restart into it: {reason}. It runs firmware {was}. Press Update the firmware to {to} to try again.",
        "unanswered.firmware": "The device holds firmware {to} and starts it the next time it is switched on. Switch it off and on, then press Connect to carry on.",
        "back.first": "The device went back to firmware {was}: firmware {to} did not start. Press Update the firmware to {to} to try again.",
        "same.first": "The device restarted and still runs firmware {was}. Press Update the firmware to {to} to try again.",
        "other": "The device runs firmware {now}, not {to}.",
        "unfinished": "The device runs firmware {to}. The update is not finished: {reason}. Press Finish the update.",
        "starting.after": "The device runs firmware {to} but has not finished starting it. Disconnect it, connect it again, then press Finish the update.",
        "model.unchanged": "The update stopped before the model on the device was changed: {reason}. The device runs its model as before.",
        "unanswered.model": "The device holds model {model} and starts it the next time it is switched on. Switch it off and on, then press Connect to carry on.",
        "model.broken": "The update stopped while model {model} was being sent: {reason}. The model on the device does not run until a model is installed. Recording and streaming from the electrodes work as before. Press Install model {model}.",
        "model.restart": "The device restarted, and model {model} does not run. Press Install model {model} to send it again.",
    },
    "holds": {
        "other": "{name} is taking an update. Wait until it ends.",
    },
    "heads": {
        "fetch": "Could not fetch head {name} from {site}: {reason}.",
        "fetch.plain": "Could not fetch head {name} from {site}.",
    },
    "reasons": {
        "link": "the connection to the device dropped",
        "stalled": "the device stopped answering",
        "refusing": "the device stopped taking the file",
        "backup.start": "the backup copy did not start",
        "site.timeout": "no answer came within {seconds} seconds",
        "site.status": "the site answered {status}",
        "site.unreachable": "the site could not be reached",
        "device.busy": "the device is busy with another transfer",
        "device.streaming": "the device is streaming",
        "device.memory": "the device could not write to its memory",
        "verify.length": "the file's length is not what it states",
        "verify.malformed": "the file is not a valid update",
        "verify.slot": "the file is built for the device's other copy",
        "verify.hash": "the file arrived damaged",
        "verify.signature": "the file is not signed by IntoMind",
        "verify.counter": "the file is older than the firmware the device accepts",
        "verify.key": "the file is not made for this device",
        "unknown": "no reason was given",
    },
}


def say(group: str, key: str, **values) -> str:
    """One sentence of `UPDATE_SAY`, its placeholders filled from
    `values`: `{to}` from `to`, and so on."""
    text = UPDATE_SAY[group][key]
    for k, v in values.items():
        text = text.replace("{" + k + "}", str(v))
    return text


def model_folder(name: str) -> str:
    """The folder of a model's file on the site: its name in lowercase,
    each space made a hyphen, as `mu-171k` for Mu 171K."""
    return str(name).lower().replace(" ", "-")


def update_path(target: str, latest: dict, slot: int | None, folder: str) -> str:
    """Where on the site the file for `target` is, for the firmware or the
    model `latest` offers, and for the firmware the copy it goes to, in
    `folder`, the folder the site's list names for the device."""
    if target == "app":
        return f"{folder}/fw/{latest['firmware'].replace('.', '-')}/{UPDATE_FILES['app'][slot or 0]}"
    return f"model/{model_folder(latest['model']['name'])}/{UPDATE_FILES['weights'][0]}"


def head_path(folder: str, file: str) -> str:
    """Where on the site a head of a model is: under `head/` in the model's
    folder, `folder`, as `model_folder` names it."""
    return f"model/{folder}/head/{file}"


def version_of(text) -> tuple | None:
    """A firmware version as numbers, to compare, or None for one that is
    not three numbers in the digits 0 to 9, as the page alone reads one."""
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", str(text or ""), re.ASCII)
    return tuple(int(x) for x in m.groups()) if m else None


def site_json(data: bytes):
    """A file of the site's, read as JSON, or None when it cannot be read.
    A byte order mark at its start is ignored, and NaN and Infinity, which
    are not JSON, leave it unreadable, as the page alone reads one."""
    def not_json(constant):
        raise ValueError(f"{constant} is not JSON")
    try:
        return json.loads(data.decode("utf-8-sig"), parse_constant=not_json)
    except (UnicodeDecodeError, ValueError):
        return None


def read_devices(data: bytes) -> list | None:
    """The devices the site serves, from its `devices.json`: each entry
    that counts, with its name, its folder and the hardware versions that
    folder's firmware is built for. An entry counts with a text `name`, a
    `folder` of lowercase letters, digits and hyphens, and a list
    `hardware` of versions each of three numbers, and one that does not is
    passed over. None when the file cannot be read, as `read_latest` reads
    one, holds no list `devices`, or holds no entry that counts, as the
    page alone reads it."""
    d = site_json(data)
    entries = d.get("devices") if isinstance(d, dict) else None
    if not isinstance(entries, list):
        return None
    out = []
    for e in entries:
        name, folder, hardware = (e.get("name"), e.get("folder"), e.get("hardware")) if isinstance(e, dict) \
            else (None, None, None)
        if isinstance(name, str) and isinstance(folder, str) and re.fullmatch(r"[a-z0-9-]+", folder, re.ASCII) \
                and isinstance(hardware, list) and all(isinstance(h, str) and version_of(h) for h in hardware):
            out.append(dict(name=name, folder=folder, hardware=list(hardware)))
    return out or None


def device_entry(devices: list | None, hardware: str | None) -> dict | None:
    """The entry of the site's list whose `hardware` holds the hardware
    version a device reports, as the library gives it, "1.1.7". None with
    no list, for a device that reports no version, and for one no entry
    holds. A version appears under one entry only, and the first that
    holds it is taken."""
    if not devices or not hardware:
        return None
    return next((e for e in devices if hardware in e["hardware"]), None)


def read_heads(data: bytes) -> list:
    """The heads the site offers for a model, from its `heads.json`: each
    entry with a text `name`, a text `gives`, and a `file` of letters,
    digits, hyphens and one dot, ending `.imh`. One that is not so is
    passed over, and a file that cannot be read, as `read_latest` reads
    one, offers none, as the page alone reads it."""
    d = site_json(data)
    entries = d.get("heads") if isinstance(d, dict) else None
    out = []
    for e in entries if isinstance(entries, list) else []:
        name, gives, file = (e.get("name"), e.get("gives"), e.get("file")) if isinstance(e, dict) \
            else (None, None, None)
        if isinstance(name, str) and isinstance(gives, str) and isinstance(file, str) \
                and re.fullmatch(r"[A-Za-z0-9-]+\.imh", file, re.ASCII):
            out.append(dict(name=name, gives=gives, file=file))
    return out


def read_latest(data: bytes) -> dict | None:
    """What a device's folder offers, from its `latest.json`: the
    firmware's version and the model a device of that folder runs, by its
    name and its id, each checked. None when the file cannot be read, or
    names no firmware version or no model with a name and an id. A byte
    order mark at its start is ignored, NaN and Infinity, which are not
    JSON, leave it unreadable, and a firmware version that is not text is
    refused, as the page alone reads it."""
    d = site_json(data)
    firmware, model = (d.get("firmware"), d.get("model")) if isinstance(d, dict) else (None, None)
    name, ident = (model.get("name"), model.get("id")) if isinstance(model, dict) else (None, None)
    if version_of(firmware) is None or not isinstance(name, str) or not name.strip() \
            or not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{16}", ident):
        return None
    return dict(firmware=firmware, model=dict(name=name, id=ident))


def site_name(source: str) -> str:
    """The update site as a person reads it: its host."""
    return re.sub(r"^[a-z]+://", "", source or "").rstrip("/")


def firmware_line(installed: str | None, latest: dict | None, unfinished: bool) -> str:
    """Which line the Update section shows of the firmware: "plain" until
    what the site offers is read, "available" when it offers a newer one,
    "newer" when the device runs a newer one, and for the one it offers,
    "unfinished" when this program's note says its backup copy does not
    hold it yet, and "current" otherwise."""
    if latest is None:
        return "plain"
    mine, offer = version_of(installed), version_of(latest["firmware"])
    if mine is None or offer > mine:
        return "available"
    if mine > offer:
        return "newer"
    return "unfinished" if unfinished else "current"


#: The firmware a device runs from which this program changes or installs
#: its model. On older firmware the model's line shows, and no model's
#: update starts.
MODEL_FIRMWARE = "1.4.7"
#: The first firmware whose boot information says what the copy the device
#: does not run holds (protocol 1.4, section 34). A device before it says
#: nothing of that copy.
OTHER_COPY_FROM = "1.4.7"


def model_waits(installed: str | None) -> bool:
    """Whether a model's update waits on the firmware: the device runs
    firmware older than `MODEL_FIRMWARE`, or one that cannot be read as
    three numbers, which counts as older."""
    mine = version_of(installed)
    return mine is None or mine < version_of(MODEL_FIRMWARE)


def model_line(runs: bool | None, model_id: str | None, latest: dict | None) -> str | None:
    """Which line the Update section shows of the model, once what the site
    offers is read and the device's model is known: "current" for a
    working model of the id offered, "other" for a working model of
    another, and "broken" for no working model. None for no line."""
    if latest is None or runs is None:
        return None
    if not runs:
        return "broken"
    return "current" if model_id == latest["model"]["id"] else "other"


NO_UPDATE_SOURCE = "No update source is set."
#: How long a fetch from the update site may take, in seconds.
FETCH_S = 60
#: The battery, in percent, under which an update is refused unless the
#: device is on external power.
BATTERY_FLOOR = 5
#: How long the device has to drop its link after ACTIVATE, and how long
#: its boot information is then waited for, in seconds.
DROP_WAIT_S = 15
BOOT_WAIT_S = 3
#: A device restarting into an update is connected again by itself, as the
#: page alone connects one: tried after a wait that doubles from `first` to
#: `longest`, each try listening for it at most `listen`, until `limit`, in
#: seconds.
RECONNECT_S = dict(first=1, longest=8, listen=15, limit=60)
#: Where this program keeps its note per device whose backup copy is
#: unfinished. It keeps no other state of its own.
NOTES = pathlib.Path.home() / ".local" / "share" / "intomind" / "updates.json"

# ---------------------------------------------------------------------------
# The Command Center's own update. The program looks at the update site for
# a newer Command Center when it starts, and again when a page is opened
# onto it and its last look is more than `PROGRAM_LOOK_S` old. A newer one
# is offered in the page, and on a person's press the program lets its
# devices go, hands over to update.py and stops. update.py fetches the new
# version from the public repository and its library from PyPI, starts the
# program again, and leaves it a note of what happened, which the program
# reads as it starts and tells the page.

#: This Command Center's version, the same as the page's, which a test holds
#: equal. update.py reads a program's version from this line, so it stays
#: written as it is.
COMMAND_CENTER_VERSION = "1.4.5"

#: Where on the update site the newest program is named, with the version of
#: the library it runs on.
PROGRAM_LATEST = "commandcenter/latest.json"

#: How old the program's last look at the site may be, in seconds, before a
#: page opened onto it has it look again.
PROGRAM_LOOK_S = 6 * 3600

#: Every sentence about the Command Center's own update that this program
#: says itself: its refusal of Update now while a recording runs, and what
#: it says when it is started while an update is under way. Its refusal
#: while a device takes an update is the device update's own. Word for word
#: as tests/program-update-words.json holds them, which the page holds as
#: well.
PROGRAM_SAY = {"held.run": "A recording is running. Stop it, then update.", "under.way": UNDER_WAY}

#: Where update.py leaves its note for the program it starts.
PROGRAM_NOTE = UPDATER.NOTE


def read_program_latest(data: bytes) -> dict | None:
    """The newest program the site names, from its `latest.json`: the
    program's version and the version of the library it runs on, each of
    three numbers. None when the file cannot be read, as `site_json` reads
    one, or either is not a version."""
    d = site_json(data)
    program, library = (d.get("program"), d.get("library")) if isinstance(d, dict) else (None, None)
    if UPDATER.version_of(program) is None or UPDATER.version_of(library) is None:
        return None
    return dict(program=program, library=library)


def newer_program(newest: dict | None) -> dict | None:
    """What the site names, when its program is newer than this one by its
    three numbers, or None: an older or equal one is never offered."""
    mine = UPDATER.version_of(COMMAND_CENTER_VERSION)
    if newest is None or mine is None or UPDATER.version_of(newest["program"]) <= mine:
        return None
    return newest


def updater_command() -> list:
    """How the program starts its updater: update.py, beside it, with the
    same Python, and no argument, so the updater fetches only from the
    places it names itself."""
    return [sys.executable, str(HERE / "update.py")]


def start_updater(request: dict):
    """Start the updater as its own process, in a session of its own, so
    nothing sent to this program's terminal reaches it, and hand it
    `request` on its input, which stays open until this program ends: the
    updater changes nothing before then. It gives back the process, which
    the program keeps until it ends. An updater that cannot be handed its
    request is ended, so it never starts a second program."""
    proc = subprocess.Popen(updater_command(), stdin=subprocess.PIPE, start_new_session=True)
    try:
        proc.stdin.write(json.dumps(request).encode("utf-8") + b"\n")
        proc.stdin.flush()
    except Exception:
        proc.kill()
        proc.wait()
        raise
    return proc


def end_program() -> None:
    """End this program at once, once its devices are let go, so the
    updater, which waits for its end, goes on. Nothing is left to save: an
    update is refused while a recording runs."""
    for out in (sys.stdout, sys.stderr):
        try:
            out.flush()
        except Exception:                                # noqa: BLE001
            pass
    os._exit(0)


def read_program_note(folder: pathlib.Path) -> dict | None:
    """The note update.py left for the program in `folder`: what happened,
    "done" or "failed", with the reason it failed, one of update.py's
    reasons. None with no note, a note for another folder, or one that
    cannot be read."""
    try:
        d = json.loads(PROGRAM_NOTE.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(d, dict) or d.get("folder") != str(folder):
        return None
    if d.get("result") == "done" or (d.get("result") == "failed" and d.get("reason") in UPDATER.REASONS):
        return d
    return None


def note_result(note: dict | None) -> dict | None:
    """What the status tells the page of a note: {"result": "done"}, or
    {"result": "failed", "reason": ...}, or None."""
    if note is None:
        return None
    return dict(result="done") if note["result"] == "done" else dict(result="failed", reason=note["reason"])


def program_started(note: dict | None, folder: pathlib.Path) -> None:
    """Once the program in `folder` serves its page, delete the note it
    started with. update.py removes the backup folder itself, once the
    program it started has answered."""
    if note is not None and read_program_note(folder) is not None:
        try:
            PROGRAM_NOTE.unlink()
        except OSError:
            pass


class SiteError(RuntimeError):
    """A fetch from the update site that failed, with the reason a person
    reads, a key of `UPDATE_SAY["reasons"]`, and the values it names."""

    def __init__(self, reason: str, **values):
        super().__init__(say("reasons", reason, **values))
        self.reason, self.values = reason, values


async def fetch_image(url: str, timeout: float | None = None) -> bytes:
    """One of IntoMind's signed update files or heads, fetched on a
    person's press, or one of the lists of what the site offers, given up
    after `timeout` seconds, `FETCH_S` unless given.

    The image is signed and encrypted by IntoMind and checked by the device
    against the key in its own flash. This program only carries it."""
    timeout = FETCH_S if timeout is None else timeout
    try:
        async with ClientSession(timeout=ClientTimeout(total=timeout)) as session:
            async with session.get(url) as r:
                if r.status != 200:
                    raise SiteError("site.status", status=r.status)
                return await r.read()
    except SiteError:
        raise
    except asyncio.TimeoutError:
        raise SiteError("site.timeout", seconds=int(timeout)) from None
    except Exception:                                    # noqa: BLE001
        raise SiteError("site.unreachable") from None


#: The device's verdict on a file it refused, as the reason a person reads.
#: A verdict not named here gives the reason "unknown".
VERDICT_REASONS = {"length": "verify.length", "malformed": "verify.malformed", "slot": "verify.slot",
                   "hash": "verify.hash", "signature": "verify.signature", "security counter": "verify.counter",
                   "key id": "verify.key", "flash": "device.memory"}
#: The device's refusal of a step of an update, by its status, as a reason.
STATUS_REASONS = {"busy": "device.busy", "flash": "device.memory"}
#: Every status the device's update service answers with, by its name.
UPDATE_STATUSES = frozenset(P.UPDATE_STATUS.values())


def stop_reason(e: BaseException, connected: bool) -> tuple[bool, str]:
    """Why an update stopped, from what the library raised: whether the
    device refused the file it was sent, at its first 32 bytes or at the
    end, which the library says in the same words with the device's
    verdict, or with its status where it gave no verdict, and the reason, a
    key of `UPDATE_SAY["reasons"]`: a verdict's, or a status's. A transfer
    the library says is not advancing, with no verdict, is the device
    having stopped taking the file. An answer awaited that
    did not come, which the library raises as a TimeoutError, is the
    device having stopped answering, a link that is down is the link, and
    anything else is not known."""
    text = str(e)
    m = re.match(r"the device refused the image: (.+)$", text)
    if m:
        said = m.group(1)
        if said in UPDATE_STATUSES:
            return True, STATUS_REASONS.get(said, "unknown")
        return True, VERDICT_REASONS.get(said, "unknown")
    m = re.match(r"the device refused (?:to start the transfer|a progress check): (.+)$", text)
    if m:
        return False, STATUS_REASONS.get(m.group(1), "unknown")
    if "the transfer is not advancing" in text:
        return False, "refusing"
    if text.startswith("the device's checksum over"):
        return False, "verify.hash"
    if not connected:
        return False, "link"
    if isinstance(e, TimeoutError):
        return False, "stalled"
    return False, "unknown"


def failure_reason(e: BaseException, connected: bool, streaming: bool = False) -> str:
    """The reason a request to the device that failed gives, everywhere a
    sentence takes one: an answer that did not come,
    which the library raises as a TimeoutError, is the device having
    stopped answering, a link that is down is the link, a refusal, the
    library's `Refused`, is its status's reason, busy while the device
    streams or otherwise, and anything else is not known."""
    if not connected:
        return "link"
    if isinstance(e, TimeoutError):
        return "stalled"
    if isinstance(e, Refused) and e.status_name == "busy":
        return "device.streaming" if streaming else "device.busy"
    return "unknown"


def wrong_file(image: bytes, target: str, copy: int | None) -> bool:
    """Whether a release file is not the update asked for, by what its
    plain envelope says: an update of the right kind and, for the firmware,
    built for the copy it is to be written to."""
    try:
        env = P.decode_envelope(image)
    except Exception:                                    # noqa: BLE001
        return True
    return env.target != target or (target == "app" and env.slot_link != copy)


#: The device panel's operations that no capability bit names, each with
#: what is said when a device does not answer it: every IntoMind device
#: answers both.
OPERATIONS = {"boot_info": "this device does not say which firmware it started or why",
              "clear_bonds": "this device keeps no pairings for this computer to clear"}

#: The notch bands a region's mains needs, fundamental and second harmonic.
MAINS_REGIONS = {"50": (50,), "60": (60,), "both": (50, 60)}

#: What a device's own setup in a run may say: who wears it, and where it sits.
SETUP_KEYS = ("subject_id", "placement")


def _pairs(stages) -> list:
    return [(s.kind, tuple(s.params)) for s in stages]


def _region_bands(hz, rate_sps=None) -> list:
    """A region's mains bands the rate can represent: all of them when the
    rate is not known."""
    return P.mains_bands(hz, rate_sps)


def _mains_of(stages, rate_sps=None) -> str:
    """Which mains a chain's notch bands remove: "50", "60", "both", "none",
    or "custom" for bands that are not a region's, judged by the bands the
    rate can represent."""
    bands = sorted(tuple(s.params) for s in stages if s.kind == P.STAGE_KINDS["notch"])
    if not bands:
        return "none"
    fifty = sorted(tuple(s.params) for s in _region_bands(50, rate_sps))
    sixty = sorted(tuple(s.params) for s in _region_bands(60, rate_sps))
    if bands == fifty:
        return "50"
    if bands == sixty:
        return "60"
    if bands == sorted(fifty + sixty):
        return "both"
    return "custom"


def _stages_from_spec(spec) -> list:
    """A chain from the page's description of one, or from a list of the
    protocol's own stage records."""
    if isinstance(spec, list):
        return [P.Stage(int(s["kind"]), tuple(int(p) for p in s.get("params", []))) for s in spec]
    if not isinstance(spec, dict):
        raise RuntimeError("a chain is 'default', 'natural', a description, or a list of stages")
    stages = []
    hp = spec.get("highpass_hz")
    if hp is not None and hp != "" and float(hp) > 0:
        stages.append(P.highpass(float(hp)))
    for lo, hi in spec.get("notches") or []:
        stages.append(P.notch(float(lo), float(hi)))
    lp = spec.get("lowpass_hz", "auto")
    if lp == "auto":
        stages.append(P.lowpass())
    elif lp is not None and lp != "" and str(lp).lower() != "none":
        stages.append(P.lowpass(float(lp)))
    return stages


def _series(words) -> str:
    """Words as a sentence lists them: "A", "A and B", or "A, B and C"."""
    words = [str(w) for w in words]
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def _runs_named(names) -> str:
    """Runs as a sentence names them, each name in quotes, so a run named
    for its experiment, such as record, never reads as a word of the
    sentence: 'the run "record"', or 'the runs "record" and "baseline"'."""
    quoted = ['"' + str(n) + '"' for n in names]
    return ("the run " if len(quoted) == 1 else "the runs ") + _series(quoted)


def _either(words) -> str:
    """Words as a sentence offers them: "A", "A or B", or "A, B or C"."""
    words = [str(w) for w in words]
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} or {words[-1]}"


# ---------------------------------------------------------------------------
# What a person reads when something is refused.
#
# A refusal reaches the page in the library's own sentence, without the name
# of the exception that carried it, and with every name taken from code said
# in words: a capability's name, a list of values written the way Python
# writes a list, a device's status number, Python's own complaint about a
# whole number, and the device's reason for refusing an update or a step of
# one, each said in a sentence. `said` is the one place this program does it, and the
# page's `said`, in its browser link, does exactly the same, so a person
# reads the same words through either link.

#: The protocol's capability names, in words. A name not listed here is
#: said with its underscores as spaces.
CAPABILITY_WORDS = {"battery_voltage": "battery voltage", "battery_low_flag": "low battery flag",
                    "leadoff": "lead-off detection", "test_signal": "test signal",
                    "dcdc_mode": "DC-DC mode", "input_short": "shorted input",
                    "model_ready": "model ready", "pipeline": "processing chain",
                    "bias_drive": "bias electrode", "indicator": "status light",
                    "converter_registers": "converter registers", "model_cadence": "model cadence",
                    "synthetic": "synthetic signal", "device_name": "device name"}

#: What each of the device's refusal statuses means, in words.
STATUS_WORDS = {"invalid argument": "the request was not valid",
                "unsupported": "the device does not support it",
                "busy": "the device is busy",
                "not streaming": "the device is not streaming",
                "hardware": "the device reported a hardware fault"}

#: Why the device refused an image, by each verdict on an image the protocol
#: defines (`verify_result`, section 9.2 of protocol 1.0), as a person reads
#: it, and the words for the image refused with no reason given. The verdict
#: on a head's dimensions is said of a head, since the protocol gives that
#: verdict for a head alone.
IMAGE_WORDS = {
    "length": "the device refused the image because the image's length differs from the length "
              "the transfer announced",
    "malformed": "the device refused the image because the image's envelope or header is malformed",
    "target": "the device refused the image because the transfer named one kind of update and "
              "the image is of another",
    "slot": "the device refused the image because the image is built for the device's other firmware slot",
    "hash": "the device refused the image because the image's content does not match the image's hash, "
            "so the image was damaged or altered",
    "signature": "the device refused the image because the image's signature is not valid, so the "
                 "device cannot confirm that the image comes from IntoMind",
    "security counter": "the device refused the image because the image's security counter is lower "
                        "than the installed image's",
    "head shape": "the device refused the head because the head's dimensions do not fit this device",
    "flash": "the device could not write the image to its memory",
    "key id": "the device refused the image because the image was signed with a key the device does not hold",
    "no reason given": "the device refused the image and gave no reason",
}

#: Why the device refused a head at the end of its transfer, by each verdict
#: the protocol defines, said of the head as `IMAGE_WORDS` says it of an
#: image, with the words for a head refused with no reason given and for one
#: that failed the device's checks.
HEAD_WORDS = {
    "length": "the device refused the head because the head's length differs from the length "
              "the transfer announced",
    "malformed": "the device refused the head because the head's header is malformed",
    "target": "the device refused the head because the transfer named one kind of update and "
              "the head is of another",
    "slot": "the device refused the head because the head is meant for another slot",
    "hash": "the device refused the head because the head's content does not match the head's hash, "
            "so the head was damaged or altered",
    "signature": "the device refused the head because the head's signature is not valid",
    "security counter": "the device refused the head because the head's security counter is lower "
                        "than the installed head's",
    "head shape": "the device refused the head because the head's dimensions do not fit this device",
    "flash": "the device could not write the head to its memory",
    "key id": "the device refused the head because the head was signed with a key the device does not hold",
    "no reason given": "the device refused the head and gave no reason",
    "verification failed": "the device refused the head because the head failed the device's checks",
}

#: What each refusal status of the update service means (section 9.2 of
#: protocol 1.0), said after "because" for a step of a transfer the device
#: refused: starting it, a progress check, the image or the head, or
#: activating it.
UPDATE_STATUS_WORDS = {"invalid argument": "the request was not valid",
                       "unsupported": "the device does not take that kind of update",
                       "busy": "the device is streaming or another transfer is under way",
                       "no transfer": "the device has no transfer in progress",
                       "flash": "the device could not write to its memory",
                       "verification failed": "the image failed the device's checks"}

_PREFIX = re.compile(r"\b[A-Z][A-Za-z]*(?:Error|Exception|Violation): ")
_KEY = re.compile(r"^KeyError: (?:'([^']*)'|\"([^\"]*)\")$")
_CAPABILITY = re.compile(r"\bthe ([a-z][a-z0-9]*(?:_[a-z0-9]+)*) capability\b")
_STATUS = re.compile(r"\bop(?: 0x[0-9a-fA-F]+)? -> status (\d+)(?: \(([^)]*)\))?(: )?")
#: A value a refusal quotes: text in single quotes, as Python's repr writes
#: it, or in double quotes, as JSON writes it, each with its escapes.
_QUOTED = r"(?:'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")"
_LIST = re.compile(r"\bis one of \[(" + _QUOTED + r"(?:, " + _QUOTED + r")*)\]( or None| or null)?, not ("
                   + _QUOTED + r"|[^\s,;]+)")
_WHOLE = re.compile(r"invalid literal for int\(\) with base 10: (" + _QUOTED + ")")
_FIELD = re.compile(r"\b[\w.]*\(\) got an unexpected keyword argument (" + _QUOTED + ")")
_POSITIONS = re.compile(r"; `placement\.positions\(\)` lists them\.")
_POSITION_KEY = re.compile(r"\bis not a position key\b")
_SCALP = re.compile(r"\bThe (\d+) names in `placement\.SCALP` are accepted as well\.")
#: The settings of the library's experiments whose names are not words, as
#: a sentence names each.
PARAM_WORDS = {"max_seconds": "the time to stop after", "lead_in": "the lead in before the first step",
               "rest_s": "the rest between trials", "hold_s": "the time to hold",
               "center_s": "the time back at center",
               "rep_length": "the rep length", "include_sham": "whether sham trials are included"}
#: The settings of the library's analyses, as a sentence names each, and
#: berger's settling time before each block, which its recording gives. A
#: setting not listed is said with its underscores as spaces.
ANALYSIS_WORDS = {
    "hp": "the high-pass frequency", "lp": "the low-pass frequency", "notch": "the notch frequency",
    "notch_q": "the notch's sharpness", "filtered": "the setting that applies the filters",
    "line_hz": "the mains frequency", "nperseg": "the window length in samples",
    "fmax": "the highest frequency shown", "slope_lo": "the lowest frequency of the slope fit",
    "slope_hi": "the highest frequency of the slope fit", "epoch_s": "the epoch length",
    "ppmax": "the largest peak to peak an epoch may have", "alpha_lo": "the alpha band's low edge",
    "alpha_hi": "the alpha band's high edge", "ref_lo": "the reference band's low edge",
    "ref_hi": "the reference band's high edge", "allow_pseudoreplication": "the setting that allows pooled epochs",
    "pre_s": "the time before the cue", "post_s": "the time after the cue",
    "min_deflection_uv": "the smallest deflection to count",
    "max_corr": "the highest correlation allowed between the channels",
    "min_pp_uv": "the smallest blink to count", "min_detect_frac": "the fraction of trials that must show it",
    "max_latency_sd_s": "the largest spread allowed in its timing",
    "sham_max_pp_ratio": "the largest response allowed on sham trials", "window_s": "the window length",
    "lo_hz": "the band's low edge", "hi_hz": "the band's high edge",
    "min_ratio": "the smallest clench to count", "alpha": "the significance threshold",
    "dc_min_uv": "the contact threshold for the DC offset", "ac_min_uv": "the contact threshold for the AC signal",
    "settle": "the settling time before each block"}
# The library's and the package's refusals of a setting of an analysis name
# it in code and say what it is after it, as "a pre_s of 0 s: pre_s, the
# time each trial starts before its cue, is ...", and a band's high edge
# the same way after "is below". Each is said by its words alone, without
# what the refusal says it is.
_SETTINGS = "|".join(sorted(map(re.escape, ANALYSIS_WORDS), key=len, reverse=True))
_SETTING_GIVEN = re.compile(r"\bcannot be analyzed with (?:an? )?(" + _SETTINGS + r") (of|set to) ")
_SETTING_AND = re.compile(r"(\bcannot be analyzed with [^:]*? and )(?:an? )?(" + _SETTINGS + r") of ")
_SETTING_IS = re.compile(r": (" + _SETTINGS + r"), [^,:.]+?, (is|times)\b")
_SETTING_BELOW = re.compile(r"\bis below (" + _SETTINGS + r"), [^,:.]+?(?=[,.])")
_SETTING_TAKEN = re.compile(r", and (?:an? )?(" + _SETTINGS + r") of ")

_PARAM = re.compile(r"\b(" + "|".join(PARAM_WORDS) + r") (needs a|is not given)\b")
# Refusals of a training file and of a head its windows cannot
# train, and of a notch an
# analysis cannot make, in sentences that name a field of the
# library's or the package's, a literal of either language, a setting of an
# analysis by its name in code or a term of a head's fit, said in words.
_PLAIN = [(re.compile(a), b) for a, b in (
    (r"\bwhose notch_q is\b", "whose sharpness is"),
    (r": notch_q, the notch frequency over the notch's width at half power, is a finite number above 0\.",
     ": a notch's sharpness, its frequency over its width at half power, is a finite number above 0."),
    (r"\bits frequency over notch_q\b", "its frequency over its sharpness"),
    (r"\b(?:adc_bits|adcBits)\b", "the converter's resolution in bits"),
    (r"\b(?:vref_uv|vrefUv)\b", "the converter's reference voltage in microvolts"),
    (r"\bevery row of (?:rows|quantized|embeddings) holds\b", "every embedding holds"),
    (r", and a ridge is chosen from rows of at least two values(?:; give a ridge to fit a head to rows of one "
     r"value)?", ", and the Command Center trains a head only from embeddings of at least two values"),
    (r"\bthe values of (?:quantized|embeddings) are too large: choosing a ridge from them overflows(?: the 64-bit "
     r"floats it is computed in)?", "the embeddings' values are too large to train a head from"),
    (r"\bfitting a head to output \d+'s targets overflows the 64-bit floats the fit is computed in\b",
     "fitting a head to these windows overflows the numbers it is computed in"),
    (r"\ba head fitted to output \d+'s targets needs a bias of (\S+), and a head's bias is a whole number of four "
     r"bytes, -2147483648 to 2147483647\b",
     r"a head fitted to these windows needs a bias of \1, and a head holds its bias as a whole number from "
     r"-2147483648 to 2147483647"),
    (r"\ba head fitted to output \d+'s targets needs a scale of (\S+), which a head's four-byte float cannot hold\b",
     r"a head fitted to these windows needs a scale of \1, which is more than a head can hold"),
    (r"\bthe values of quantized\b", "the values of the embeddings"),
    (r"\bfor quantized\b", "for the embeddings"),
    (r", not (?:None|null)$", ", and none was given"),
)]
_UPDATE = re.compile(r"\bthe device refused (the image|the head|to start the transfer|a progress check|"
                     r"to activate the image): ("
                     + "|".join(re.escape(k) for k in sorted({*IMAGE_WORDS, *HEAD_WORDS, *UPDATE_STATUS_WORDS},
                                                             key=len, reverse=True))
                     + r")\b")


def _unquoted(text: str) -> str:
    """A value as Python's repr quoted it, without the quotes."""
    return text[1:-1] if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"" else text


#: Text as JSON writes it, in double quotes.
_JSON_TEXT = r'"(?:[^"\\\n]|\\.)*"'
#: Text as Python's repr writes it in single quotes, where no letter or
#: digit touches either quote, so an apostrophe, as in "notch's", is never
#: taken for one. Text in double quotes is matched first and kept as it
#: is, so nothing inside it is taken for Python's. These patterns read
#: letters and digits as ASCII, as the page's do.
_PY_TEXT = re.compile(r"(" + _JSON_TEXT + r")|(?<![\w'\"\\])'((?:[^'\\\n]|\\.)*)'(?![\w'])", re.ASCII)
#: Python's True and False, and a value written where there is nothing:
#: the library's None, and the package's null where it stands for a value,
#: after "or" or "not", before "for" or "where", or in a list or an object.
#: Elsewhere null is a word of its own. Text
#: in double quotes is matched first and kept as it is, so none of these
#: is read inside it.
_BARE = re.compile(r"(" + _JSON_TEXT + r")|\b(True|False)\b|\bNone\b|(?<=\bor )null\b|(?<=\bnot )null\b"
                   r"|\bnull(?= for\b| where\b)|(?<=\[)null\b|(?<=, )null(?=[,\]}])|(?<=\": )null\b", re.ASCII)
_LITERAL = r"(?:" + _JSON_TEXT + r"|-?\d+(?:\.\d+)?(?:e[+-]?\d+)?|true|false|none)"
#: A tuple as Python writes one, of the values above: (1,) or ("a", "b").
#: Text in double quotes is matched first and kept as it is.
_TUPLE = re.compile(r"(" + _JSON_TEXT + r")|\((" + _LITERAL + r"(?:, " + _LITERAL + r")+|" + _LITERAL + r",)\)",
                    re.ASCII)


#: An escape in text Python's repr wrote, and what each one-letter escape
#: stands for.
_PY_ESCAPE = re.compile(r"\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|.)")
_PY_ESCAPES = {"\\": "\\", "'": "'", '"': '"', "n": "\n", "r": "\r", "t": "\t"}


def _json_text(m) -> str:
    """Text Python's repr quoted, as JSON quotes it, or as it was where it
    holds an escape Python's repr does not write, and text in double quotes
    as it is."""
    if m.group(1):
        return m.group(1)
    unknown = []

    def escape(e):
        x = e.group(1)
        if len(x) > 1:
            return chr(int(x[1:], 16))
        if x in _PY_ESCAPES:
            return _PY_ESCAPES[x]
        unknown.append(x)
        return e.group(0)
    text = _PY_ESCAPE.sub(escape, m.group(2))
    return m.group(0) if unknown else json.dumps(text, ensure_ascii=False)


def plain_values(text: str) -> str:
    """A refusal with each value it quotes written one way, whether the
    library wrote it in Python's spelling or the package in JavaScript's:
    text in double quotes, as JSON writes it, a list in brackets, true and
    false, and nothing as none. The page's own `plainValues` writes them
    the same way, so a refusal reads alike through either link."""
    text = _PY_TEXT.sub(_json_text, text)
    text = _BARE.sub(lambda m: m.group(1) or (m.group(2) or "none").lower(), text)
    return _TUPLE.sub(lambda m: m.group(1) or f"[{m.group(2).rstrip(',')}]", text)


def _list_in_words(m) -> str:
    items = [_unquoted(x).replace("_", " ") for x in re.findall(_QUOTED, m.group(1))]
    if m.group(2):
        items.append("none")
    value = m.group(3)
    value = "nothing" if value in ("None", "null") else f'"{_unquoted(value)}"' if value[0] in "'\"" else value
    return f"is {_either(items)}, not {value}"


def _status_in_words(m) -> str:
    status = int(m.group(1))
    name = m.group(2) or P.STATUS_CODES.get(status, f"undefined status {status}")
    if status == P.STATUS_USB_POWER and m.group(3):
        # The library says what to do next, after the status: that stays.
        return ""
    words = STATUS_WORDS.get(name)
    tail = f": {words}" if words else f" with status {status}"
    return f"the device refused the request{tail}{m.group(3) or ''}"


def _update_in_words(m) -> str:
    """The library's refusal of an update, said as a person reads it: the
    device's verdict on an image or a head, or its status for a step of the
    transfer."""
    act, reason = m.group(1), m.group(2)
    verdicts = {"the image": IMAGE_WORDS, "the head": HEAD_WORDS}.get(act, {})
    if reason in verdicts:
        return verdicts[reason]
    if reason in UPDATE_STATUS_WORDS:
        return f"the device refused {act} because {UPDATE_STATUS_WORDS[reason]}"
    return m.group(0)


def _errnos(*names) -> set:
    """The numbers this operating system gives the errors named, those it has."""
    return {getattr(errno, n) for n in names if hasattr(errno, n)}


#: The operating system's errors a person meets, by the numbers this one
#: gives them, the names of Windows's own included where it has them.
_IN_USE = _errnos("EADDRINUSE", "WSAEADDRINUSE")
_NOT_ALLOWED = _errnos("EACCES", "EPERM", "WSAEACCES")
_NOT_THERE = _errnos("ENOENT")
_BUSY = _errnos("EBUSY")
_GONE = _errnos("ENODEV", "ENXIO")
_STOPPED = _errnos("EIO")
_FULL = _errnos("ENOSPC")
_READ_ONLY = _errnos("EROFS")


def os_words(no, path: str | None = None, *, binding: bool = False) -> str | None:
    """An error of the operating system's, by its number, as a person reads
    it: what is wrong and what to do. `path` is the file it names,
    and `binding` says it came of listening on a port. None for an error
    not listed."""
    if no in _IN_USE:
        return "another program is already using that port. Close that program, or choose another port"
    if no in _NOT_ALLOWED and binding:
        return ("this computer does not let the Command Center use that port. On Linux and macOS a port below "
                "1024 needs an administrator, so choose a port of 1024 or more")
    if no in _NOT_ALLOWED and path is not None:
        return f"this user may not open {path}. Check its permissions"
    if no in _NOT_ALLOWED:
        return "the operating system does not allow it"
    if no in _NOT_THERE and path is not None:
        return f"there is no {path} on this computer. Check its name"
    if no in _BUSY:
        return (f"another program is using {path}" if path is not None else "another program is using it") \
            + ". Close that program and try again"
    if no in _GONE:
        return "the device is not there. Check that it is plugged in"
    if no in _STOPPED:
        return ("the device or disk stopped answering, as one does when it is unplugged. Check its connection "
                "and try again")
    if no in _FULL:
        return "the disk is full. Free some space and try again"
    if no in _READ_ONLY:
        return "that disk is read-only, so nothing can be written to it"
    return None


#: An error of the operating system's as Python writes it, inside a
#: refusal or alone: its number, then what it says, the address it could
#: not listen on, or the file it names.
_OS_ERROR = re.compile(
    r"\[Errno (-?\d+)\] (?:"
    r"(?P<bind>error while attempting to bind on address \([^)]*\): \[errno -?\d+\] [a-z ]+)"
    r"|[A-Z][^:\n]*?: '(?P<path>[^']*)'"
    r"|[A-Za-z][^:;\n]*)")


def _os_error_in_words(m) -> str:
    return os_words(int(m.group(1)), m.group("path"), binding=m.group("bind") is not None) or m.group(0)


def in_words(text) -> str:
    """A refusal's sentence as a person reads it: no exception's name before
    it, every name taken from code said in words, and every value it quotes
    written one way, as `plain_values` writes it."""
    text = str(text)
    key = _KEY.match(text)
    if key:
        return f'"{key.group(1) if key.group(1) is not None else key.group(2)}" was not found'
    text = re.sub(r"\bBLE link is down\b", "the link to the device is down", _PREFIX.sub("", text))
    text = _CAPABILITY.sub(lambda m: f"the {CAPABILITY_WORDS.get(m.group(1), m.group(1).replace('_', ' '))} capability", text)
    text = _STATUS.sub(_status_in_words, text)
    text = _LIST.sub(_list_in_words, text)
    text = _WHOLE.sub(lambda m: f'"{_unquoted(m.group(1))}" is not a whole number', text)
    text = _FIELD.sub(lambda m: f'it has no field "{_unquoted(m.group(1))}"', text)
    text = _POSITIONS.sub(", and the list of where the device sits offers every one.", text)
    text = _POSITION_KEY.sub("is not a position", text)
    text = _SCALP.sub(r"The \1 names of places on the head, such as top-of-head and nape, are accepted as well.", text)
    for pattern, words in _PLAIN:
        text = pattern.sub(words, text)
    text = _PARAM.sub(lambda m: f"{PARAM_WORDS[m.group(1)]} {m.group(2)}", text)
    text = _SETTING_GIVEN.sub(lambda m: f"cannot be analyzed with {ANALYSIS_WORDS[m.group(1)]} {m.group(2)} ", text)
    text = _SETTING_AND.sub(lambda m: f"{m.group(1)}{ANALYSIS_WORDS[m.group(2)]} of ", text)
    text = _SETTING_IS.sub(lambda m: f": {ANALYSIS_WORDS[m.group(1)]} {m.group(2)}", text)
    text = _SETTING_BELOW.sub(lambda m: f"is below {ANALYSIS_WORDS[m.group(1)]}", text)
    text = _SETTING_TAKEN.sub(lambda m: f", and {ANALYSIS_WORDS[m.group(1)]} of ", text)
    text = _UPDATE.sub(_update_in_words, text)
    text = _OS_ERROR.sub(_os_error_in_words, text)
    return plain_values(text)


def said(e: BaseException) -> str:
    """What a person reads of a refusal or a failure: the library's own
    sentence, in words, or what happened when it gave none."""
    text = in_words(f"KeyError: {e}" if isinstance(e, KeyError) else str(e))
    if text.strip():
        return text
    if isinstance(e, TimeoutError):
        return "no answer came in time"
    if isinstance(e, ConnectionError):
        return "the link to the device is down"
    return "the request failed, and no reason was given"


#: The controls this application sets, in words, for a sentence that names
#: one. A control not listed here is said with its underscores as spaces.
CONTROL_WORDS = {"gain": "the gain", "sample_rate": "the sample rate",
                 "signal_source": "the signal source", "leadoff": "contact detection",
                 "processing": "the signal filters", "mains": "the mains region",
                 "indicator": "the light", "name": "the name", "adjective": "the adjective",
                 "model_cadence": "the model's interval", "bias": "the bias"}

#: What the device's model can read, in words.
INPUT_WORDS = {"stream": "the stream as it is", "natural": "the natural signal",
               "own_chain": "a chain of its own", "synthetic": "the signal the device generates"}

#: The device's signal sources, in words.
SOURCE_WORDS = {"normal": "the electrodes", "test": "the test signal",
                "short": "shorted inputs", "synthetic": "the synthetic signal"}


def _control_words(name) -> str:
    return CONTROL_WORDS.get(name, str(name).replace("_", " "))


def _value_words(control, value) -> str:
    """A control's value, in words: on or off, a signal source by what it
    is, and any other as it is, its underscores as spaces."""
    if isinstance(value, bool):
        return "on" if value else "off"
    if value is None:
        return "unknown"
    if control == "signal_source":
        return SOURCE_WORDS.get(value, str(value))
    return str(value).replace("_", " ")


def _turned_on(value) -> bool:
    """Whether a switch's value in a request turns it on: true, or "on",
    "true" or "1" in any case."""
    return str(value).lower() in ("on", "true", "1")


class Unit:
    """One connected device, and what this program keeps about it: its live
    view, its contact, its last prediction, what was last applied to it, and
    its embeddings collection. What the device is set to stays the device's
    own answer: this holds the view of it, never a second copy."""

    def __init__(self, hub, dev, address: str | None = None):
        self.hub = hub
        self.dev = dev
        #: The address it was connected by, from the scan, so a device whose
        #: link dropped can be picked again by it.
        self.address = address
        self.live = False
        # Lead-off detection is OFF until someone asks for it, because finding
        # out whether an electrode is attached means pushing current through
        # it. With it off every lead-off bit reads 0, which looks exactly like
        # perfect contact, so contact then reads "unknown" and never "ok".
        self.contact_enabled = False
        self._applied: dict = {}
        self._batch = [[], []]
        self._loff: list = []      # lead-off bits per judged sample; contact comes from here
        # How many samples since the last flush came before the device's
        # first lead-off judgment of their stream, whose bits are no verdict.
        self._unjudged = 0
        # A contact check's own readings, kept apart from `_loff`, which the
        # live view's flush empties every 80 ms: each sample's bits, or None
        # for one whose bits are no verdict. None when no check runs.
        self._checking: list | None = None
        self._contact = self._contact_unknown()
        self._gain = None
        self._rate = None
        self._cfg_err = None
        # The model's last output, and the head that produced it. Held so a
        # page that opens mid-session is not blank until the next window.
        self.prediction: dict | None = None
        self.embeddings_job: dict | None = None
        #: The id of the model the device runs, the encoder id it reports,
        #: and whether that model works, read as it connects: None for both
        #: until they are read, and no id for a model that does not work.
        self.model_id: str | None = None
        self.model_runs: bool | None = None
        self._listener_said = False
        #: Set when the program lets the device go, so that the link going
        #: down then is not mistaken for a drop.
        self.released = False
        #: Why the link is as it is, when there is something to say.
        self.why: str | None = None
        #: Set while the device is plugged in with its stream stopped for it,
        #: and the task that asks it whether the cable is still in.
        self.plugged = False
        self._unplug = None
        #: Set while the steps after the connection run, until they end, so
        #: an update pressed meanwhile waits for them. None otherwise.
        self.readying: asyncio.Event | None = None

    @property
    def id(self):
        """The device's id, as it reported it, which every route and message
        names it by."""
        return getattr(getattr(self.dev, "info", None), "device_id", None)

    def firmware(self):
        """The firmware or software version the device states, or None."""
        info = getattr(self.dev, "info", None)
        return getattr(info, "firmware_string", None) or getattr(info, "fw", None)

    @property
    def named(self) -> str:
        """The device as a message names it: its name, and its id."""
        return f"{self.dev.name} ({self.id})"

    @property
    def connected(self) -> bool:
        return bool(self.dev and self.dev.connected)

    @property
    def flowing(self) -> bool:
        """Whether the device can still send what a run records: its link is
        up, and its stream was not ended by USB power."""
        return self.connected and getattr(self.dev, "ended_by_usb", False) is not True

    @property
    def run(self):
        """The run this device was handed, while that run goes, or None."""
        for r in self.hub.runs.values():
            if any(u is self for u in r.units):
                return r
        return None

    @property
    def running(self):
        """The experiment of the run this device was handed, while it goes."""
        r = self.run
        return r.name if r else None

    def _contact_n(self) -> int:
        """How many contact indicators there are: the device's channel count,
        never a fixed number. A fixed number smaller than a device's channel
        count would stop reporting the electrodes past it.
        """
        return I.contact_channels(self.dev) if self.dev else len(self._contact)

    def _contact_unknown(self) -> list:
        return [None] * self._contact_n()

    def on_sample(self, dev, s):
        # Width follows the device (two channels on one, four on another),
        # discovered from the first sample rather than assumed.
        if len(self._batch) != len(s.uv):
            self._batch = [[] for _ in s.uv]
        for lst, v in zip(self._batch, s.uv):
            lst.append(v)
        bits = getattr(s, "leadoff", 0) or 0
        # From firmware 1.4.6 a sample before the device's first lead-off
        # judgment of its stream carries bits that are no verdict, as the
        # library's `leadoff_judged` says, so it is left out of contact.
        judged = getattr(s, "leadoff_judged", True) is not False
        if judged:
            self._loff.append(bits)
        else:
            self._unjudged += 1
        if self._checking is not None:
            self._checking.append(bits if judged else None)

    def on_prediction(self, dev, pred):
        """One window's model output, as the device produced it.

        Kept as the device stated it, including the flags that say the window
        was not clean. A prediction over a window with a gap in it is still a
        prediction the device made, and hiding the flag would make it look
        better than it is.
        """
        self.prediction = dict(
            head_slot=pred.head_slot, head_id=pred.head_id, index=pred.index,
            outputs=[float(x) for x in pred.outputs],
            window_samples=pred.window_samples,
            gap_in_window=pred.gap_in_window,
            leadoff_in_window=pred.leadoff_in_window,
            duty_reduced=pred.duty_reduced,
            # 1.3: a window of generated signal describes no one, and the
            # device says so. Kept so the page can say it too.
            input_source=pred.input_source)
        message = {"type": "prediction", "device": self.id, **self.prediction}
        # bleak notifies from its own thread, so the send is scheduled onto
        # the loop rather than awaited here.
        try:
            self.hub._loop.call_soon_threadsafe(
                lambda: asyncio.create_task(self.hub.emit(message)))
        except Exception:
            pass

    def on_packet(self, dev, p):
        # Each packet header carries the gain and rate its samples were
        # converted at, so the trace is labeled by the wire rather than by
        # what the host last asked for. A run's recording hears its packets
        # by the library's own path, never through here.
        self._gain, self._rate = p.gain, p.sample_rate_hz

    def another_listener(self) -> bool:
        """Whether another program on this computer is listening to the
        device now. The library drops the copies it causes, so the stream
        and any recording are intact either way."""
        return bool(self.connected and getattr(self.dev, "another_listener", False))

    async def _note_listener(self):
        """Say so when another program starts or stops listening, once each
        way, never once a packet."""
        now = self.another_listener()
        if now != self._listener_said:
            self._listener_said = now
            if now:
                await self.hub.emit({"type": "note", "device": self.id,
                                     "text": "another program on this computer is also "
                                     "listening to the device; its copies are dropped"})
            await self.hub.emit(self.hub.status())

    async def flush(self):
        """What arrived since the last flush, to the page, named by the
        device's id."""
        if not self._batch[0]:
            return
        b, self._batch = self._batch, [[] for _ in self._batch]
        lo, self._loff = self._loff, []
        unjudged, self._unjudged = self._unjudged, 0
        # Contact comes from the device's own lead-off detection, never
        # from the DC offset. A floating input drifts above any DC
        # threshold you pick, so a DC threshold would call electrodes on
        # a table "on skin". See instrument.contact_from_leadoff.
        # Decoded at the device's width and in the packing ITS packet
        # contract uses. Two contracts put different bits in the same
        # byte, so the wrong one reports the wrong electrodes rather
        # than failing. Until the device's first judgment of a stream
        # there is no verdict, and contact reads unknown.
        if not self.contact_enabled:
            self._contact = self._contact_unknown()   # not "on"
        elif lo:
            self._contact = I.contact_from_leadoff(
                lo, n_channels=self._contact_n())
        elif unjudged:
            self._contact = self._contact_unknown()

        dc = [float(np.mean(x)) if x else 0.0 for x in b]
        # Each channel's unit beside its values: microvolts, as every
        # channel of an IntoMind device is, which the page reads before it
        # says a channel's offset in millivolts.
        await self.hub.emit({"type": "data", "device": self.id,
                             **{f"ch{i + 1}": x for i, x in enumerate(b)},
                             "dc": dc, "contact": list(self._contact),
                             "gain": self._gain, "rate": self._rate,
                             "units": channel_units(self.dev)})

    def _on_disconnect(self, _dev):
        """A dropped link can never yield a finalized capture. Scheduled onto
        the loop: bleak calls this from its own thread. A device this program let
        go has not dropped, and nothing is said."""
        if self.released:
            return
        self.live = False
        try:
            self.hub._loop.call_soon_threadsafe(
                lambda: asyncio.create_task(self._announce_drop()))
        except Exception:
            pass

    async def _announce_drop(self):
        """A run with no device still sending ends there, as a person's Stop
        ends it, and a run whose other devices still send carries on, saving
        this one as a dropped link. Then it is said, naming the device and
        each run that ended or carries on, and no run when none had it. A
        device taking an update is in no run, and its update carries on: its
        link dropping is the update's, and is not said."""
        if self.updating:
            await self.hub.emit(self.hub.status())
            return
        ended, going = self.hub._end_runs_without_flow(self)
        if len(self.hub.units) == 1:
            # A run is said aborted only when one ended, and by its name.
            text = "The link to the device dropped"
            if ended:
                were = "was" if len(ended) == 1 else "were"
                text += f", so {_runs_named(ended)} {were} aborted, keeping what was recorded"
            text += f". Press {link_action(self.hub.connected)}."
        else:
            text = f"The link to {self.named} dropped"
            if ended:
                text += f", so {_runs_named(ended)} ended there, keeping what was recorded"
            if going:
                carries = "carries" if len(going) == 1 else "carry"
                text += (f", and {_runs_named(going)} {carries} on with the other devices, "
                         "saving this one as a dropped link")
            text += "."
        await self.hub.emit({"type": "error", "text": text, "device": self.id})
        await self.hub.emit(self.hub.status())

    def _on_usb_stop(self, _dev):
        """1.4: the device ended its stream because it was plugged in.
        Onto the loop, like a dropped link."""
        try:
            self.hub._loop.call_soon_threadsafe(
                lambda: asyncio.create_task(self._usb_stopped()))
        except Exception:
            pass

    async def _usb_stopped(self):
        """The live view stops, and a run with no other device still sending
        ends there and keeps what it recorded, the way a person's stop does:
        the samples up to the device's stop are whole. A run whose other
        devices still send carries on. Then the reason, in words."""
        self.live = False
        self.hub._end_runs_without_flow(self)
        self._plugged_in()
        await self.hub.emit({"type": "error", "text": USB_STOPPED, "device": self.id})
        await self.hub.emit(self.hub.status())

    async def _start(self, **kw):
        """Start the stream. On USB power the device refuses, and the
        refusal is said in words, as is a stream of the synthetic signal
        refused as unsupported by a device that claims it and whose model
        does not run (protocol 1.4, section 32.3)."""
        try:
            await self.dev.start(**kw)
        except Refused as e:
            if e.status == P.STATUS_USB_POWER:
                self._plugged_in()
                raise RuntimeError(UNPLUG_TO_RECORD) from e
            if e.status == 2 and self.actual_state().get("signal_source") == "synthetic" and self._no_generator():
                raise RuntimeError(NO_SYNTHETIC_WITHOUT_MODEL) from e
            raise
        self.plugged = False

    def _no_generator(self) -> bool:
        """Whether the device claims the synthetic signal and its model
        does not run, as this program last read the model: from firmware
        1.4.7 the generator behind the signal travels with the model's
        weights (protocol 1.4, section 32.3)."""
        return bool(self.dev.can("synthetic")) and self.model_runs is False

    def _plugged_in(self):
        """The device is plugged in and its stream is stopped for it: its
        state says so until the cable comes out, which it is asked about."""
        self.plugged = True
        if self._unplug is None or self._unplug.done():
            try:
                self._unplug = asyncio.get_running_loop().create_task(self._await_unplug())
            except RuntimeError:
                pass

    async def _await_unplug(self):
        """While the device is plugged in with its stream stopped for it, its
        status is read every second, and once the cable is out the live view
        starts again and that is said, as the page does on its own. A run the
        device was handed gives it back to the live view when it ends. While
        an update is carried to the device, the Command Center sends it
        nothing else until the transfer ends, so its status is not read. A
        battery level the read changed is in the status sent then."""
        while self.plugged and self.connected and not self.released:
            await asyncio.sleep(UNPLUG_POLL_S)
            if self.updating:
                continue
            level = self.battery_percent()
            try:
                st = await self.dev.read_status()
            except Exception:                        # noqa: BLE001
                continue
            if self.battery_percent() != level:
                await self.hub.emit(self.hub.status())
            if st.usb_present or self.running or not self.plugged:
                continue
            try:
                await self.set_live(True)
            except Exception:                        # noqa: BLE001
                continue
            await self.hub.emit({"type": "note", "text": CABLE_OUT, "device": self.id})
            await self.hub.emit(self.hub.status())
            return

    def cannot_check_contact(self) -> str | None:
        """Why this device cannot check electrode contact, in the sentence
        its profile gives in place of a contact check, or None for a device
        whose profile does not say it cannot. The device's leadoff control
        says so, `supported` false with `why`, as the library gives it on an
        IntoMind device whose firmware is older than 1.4.6. This program
        compares no firmware versions of its own: whether a device can check
        contact is the firmware's and the library's to say."""
        control = (profile_for(self.dev).get("controls") or {}).get("leadoff")
        if not isinstance(control, dict) or control.get("supported") is not False:
            return None
        return str(control.get("why") or "this device cannot check electrode contact")

    async def check_contact(self, seconds: float = 3.0) -> dict:
        """Check electrode contact, once, on demand.

        A device whose profile says it cannot check contact is refused in
        the profile's words, before anything is sent to it and before its
        stream is stopped.

        The firmware refuses a lead-off change while the device is streaming,
        so the stream is stopped around each toggle and put back afterwards.
        The trace blinks for the length of the check, which is the cost of an
        explicit check the operator asked for.

        Each electrode's contact is a judgment the device renews every
        0.512 s, and from firmware 1.4.6 the first judgment of a stream
        lands 0.512 s in or later; every bit reads 0 before that, which is
        not a verdict. The verdict here is read from the samples the library
        marks judged alone, `Sample.leadoff_judged`. Three seconds, the
        default, leaves five judgments to read it from.

        This check always leaves the current off again, whatever it was
        before. It is pushed through the very electrodes that are measuring
        microvolts, so it disturbs the signal, and on a marginal electrode it
        drives the input to a rail and flattens the channel. An operator who
        wants it running continuously turns it on as a setting, where the page
        says what that costs.
        """
        refused = self.cannot_check_contact()
        if refused is not None:
            raise RuntimeError(refused)
        was_live = self.live or bool(getattr(self.dev, "streaming", False))

        async def _leadoff(on: bool):
            # The firmware refuses the change while streaming, so the stream
            # comes down first, where it runs.
            if getattr(self.dev, "streaming", False):
                try:
                    await self.dev.stop()
                except Exception:
                    pass
                await asyncio.sleep(0.05)
            await self._set_leadoff(on)

        # The check reads every reading of its own from a list of its own.
        # The live view's list is emptied by the flush every 80 ms, so judged
        # from it a check would see only the last flush's leftovers, or
        # nothing.
        try:
            await _leadoff(True)
            self.contact_enabled = True
            await self.hub.emit(self.hub.status())   # the page says detection is on
            self._checking = []
            await self._start(samples_per_packet=25)
            await asyncio.sleep(seconds)
            loff = self._checking
        finally:
            self._checking = None
            try:
                await _leadoff(False)
            except Exception:
                pass
            self.contact_enabled = False
            self._contact = self._contact_unknown()
            try:
                await self.hub.emit(self.hub.status())
            except Exception:
                pass
            if was_live:                     # put the trace back
                try:
                    await self.set_live(True)
                except Exception:
                    pass

        if not loff:
            return dict(ok=False, reason="no samples arrived during the check")
        # The samples before the device's first judgment read 0 as a
        # stand-in for a verdict rather than one, and read as a verdict that
        # stand-in counts every electrode on for a part of the check that
        # proves nothing. The reference electrode is never among these bits:
        # by the protocol's section 28.3, no bit stands for it, and
        # `_contact_n` never asks for one.
        judged = [b for b in loff if b is not None]
        if not judged:
            return dict(ok=False, reason="the check ended before the device's first judgment, 0.512 s in or later")
        on = I.contact_from_leadoff(judged, n_channels=self._contact_n())
        await self.hub.emit(self.hub.status())
        return dict(ok=True, channels=[bool(x) for x in on], n=len(judged))

    async def set_contact_detection(self, on: bool):
        """Turn lead-off detection on or off, and leave it there.

        Continuous detection is the only way to see an electrode fall off
        mid-recording, and it costs a small current through every electrode.
        Both facts are true at once, so this is the operator's call and the
        page says what it costs rather than deciding for them.
        """
        await self._set_leadoff(on)
        if on:
            # The bits the device sent before detection was on read 0 and
            # say nothing of contact, so contact is judged from what it
            # sends after.
            self._loff, self._unjudged = [], 0
        self.contact_enabled = bool(on)
        if not on:
            self._contact = self._contact_unknown()
        await self.hub.emit(self.hub.status())

    async def _set_leadoff(self, on: bool):
        """Lead-off detection on or off, as the device takes it. Turned on
        while the synthetic signal is the source, the device refuses it busy
        from firmware 1.4.7 (protocol 1.4, section 32.2), and that is said in
        words."""
        try:
            await self.dev.set_leadoff(on)
        except RuntimeError as e:
            if on and self.actual_state().get("signal_source") == "synthetic" and re.search(r"status 3\b", str(e)):
                raise RuntimeError(NO_CONTACT_WITH_SYNTHETIC) from e
            raise

    async def quiesce(self):
        """Force a known state on connect.

        The device half lives in the library (`instrument.quiesce`) because
        every application that connects needs exactly the same thing and a
        second copy would drift. What stays here is this application's own
        view state, which the library has no notion of.
        """
        from intomind.instrument import quiesce as _quiesce
        await _quiesce(self.dev)
        self.contact_enabled = False
        self._contact = self._contact_unknown()

    async def refresh_config(self) -> dict:
        """The single config read, from the device.

        The status characteristic is the whole configuration answer under this
        contract, so this is one read with no second path behind it. It runs at
        connect and after every apply, which is what makes the page's values
        the instrument's values rather than the last thing it was asked for.
        """
        if not self.connected:
            return {}
        try:
            cfg = await self.dev.refresh_config()
            self._cfg_err = None
            return cfg
        except Exception as e:
            self._cfg_err = said(e)
            return dict(getattr(self.dev, "config", {}) or {})

    async def set_live(self, on: bool):
        """Stream for the plot without recording. Nothing reaches disk from
        here: a run's recording is the library's, fed by its own path, and a
        live view must never masquerade as a capture."""
        # The flag is not the truth: the device is. check_contact stops the
        # hardware directly, so `live` can say True while nothing is streaming,
        # and a stream started from the flag alone would leave the trace dead
        # after a check.
        if not self.dev:
            return
        streaming = bool(getattr(self.dev, "streaming", False))
        if on == self.live and streaming == on:
            return
        if on and self.running:
            raise RuntimeError(f"{self.running} is running")
        # An update pressed while the steps after the connection run waits
        # for them, so the stream they start is not held back for it.
        if on and self.updating and self.readying is None:
            raise RuntimeError(self.held_back())
        if on:
            await self._start(samples_per_packet=25)
        else:
            try:
                await self.dev.stop()
            except Exception:
                pass
        self.live = on

    def actual_state(self) -> dict:
        """The instrument's configuration, as the device reported it.

        Never what the UI last requested, never what a protocol defaulted to.
        `refresh_config` fills this from the status characteristic at connect
        and after every apply.
        """
        cfg = dict(getattr(self.dev, "config", {}) or {}) if self.connected else {}
        st = self._reported(cfg)
        # THE READ WINS OVER THE WIRE. Each packet header carries the gain and
        # rate it was converted at, which is the device's own answer but only
        # while packets are arriving: on a stopped device it is whatever the
        # last one said, however long ago. The status read is current, so the
        # wire only fills a field no read has answered yet.
        if st["gain"] is None and self._gain is not None:
            st["gain"] = self._gain
        if st["rate"] is None and self._rate is not None:
            st["rate"] = self._rate
        # Anything still missing after a read is reported as unknown, never
        # guessed. _applied only backfills a field the read has not answered.
        for k, v in self._applied.items():
            if st.get(k) is None:
                st[k] = v
        return st

    @property
    def update(self):
        """The device's update, the one running or the last, or None."""
        return self.hub.updates.get(self.id)

    @property
    def updating(self) -> bool:
        """Whether an update of the device runs now, from the press to its
        end, restarts and reconnects included."""
        flow = self.update
        return bool(flow and flow.running)

    def held_back(self) -> str:
        """The refusal of every request to a device taking an update."""
        return say("holds", "other", name=self.dev.name)

    def _busy(self):
        """Refused, in words, while a run has the device or an update of it
        runs, since either is what its settings, its heads and its stream
        belong to then."""
        if self.running:
            raise RuntimeError(f"{self.running} is running")
        if self.updating:
            raise RuntimeError(self.held_back())

    def state_name(self) -> str:
        """The device's state: taking an update, or restarting for one,
        from the press to the update's end, disconnected or connecting,
        plugged in with its stream stopped for it, whether or not a run
        still has it, streaming, which a run's recording is too, or
        connected with nothing streaming."""
        if self.updating:
            return self.update.phase
        if not self.connected:
            again = self.address is not None and self.hub.connecting_to == self.address
            return "connecting" if again else "disconnected"
        if self.plugged and not self.live:
            return "plugged in"
        if self.running or self.live:
            return "streaming"
        return "connected"

    def contact_detection(self) -> str:
        """The device's own setting when it is known, from this host's setting
        of it or from the packets, and "unknown" before either."""
        return ("on" if self.contact_enabled else
                "unknown" if self.actual_state().get("leadoff") is None else "off")

    def capabilities(self) -> dict:
        """What the connected device can do, for the page to render from.

        The controls are the device's own profile, verbatim. The rest is what
        the device said about itself in Device Info.
        """
        if not self.dev:
            return {}
        info = getattr(self.dev, "info", None)
        prof = profile_for(self.dev)
        # The device's controls, each marked with whether THIS APPLICATION can
        # apply it. The device's own description is passed through untouched
        # and this is added beside it, so the page can state a value it cannot
        # change instead of offering a dropdown that reaches nothing.
        controls = {k: dict(v, settable=k in SETTABLE)
                    for k, v in (prof.get("controls") or {}).items()}
        return dict(
            device=self.dev.name, vendor=prof.get("vendor"),
            # The adapter owns the transport, so it is the one that says what
            # is carrying the samples.
            transport=dict(getattr(self.dev, "ADAPTER", {})).get("transport"),
            hardware=prof.get("hardware"),
            channels=getattr(info, "channels", None),
            adc_bits=getattr(info, "adc_bits", None),
            vref_uv=getattr(info, "vref_uv", None),
            tick_hz=getattr(info, "tick_hz", None),
            rates=list(getattr(info, "rates", []) or []),
            fw=getattr(info, "firmware_string", None) or getattr(info, "fw", None),
            proto=getattr(info, "protocol_string", None),
            device_id=getattr(info, "device_id", None),
            controls=controls,
            # Each channel's name and the unit its values are in, uV.
            channel_names=channel_names(self.dev),
            units=channel_units(self.dev),
            # Every capability the device claims, by the protocol's name for
            # it, from both words of its Device Info: what the page offers an
            # operation by when the profile has no control for it, such as
            # the battery and the update.
            claims=self.claims(),
            # The device panel's operations the device answers, which no
            # capability bit names: how it started, and forgetting other
            # computers. Every IntoMind device answers both, so the page offers each only where it
            # is listed here.
            operations=self.operations(),
            # How the electrodes are wired, which no device reports: the
            # library's preset for this hardware version, or None. With one,
            # the page asks where the device sat, and every recording says.
            wiring=prof.get("wiring"),
        )

    def operations(self) -> list:
        """The device panel's operations the device answers: "boot_info",
        which firmware slot it started from and why, and "clear_bonds",
        forgetting every computer paired with it but this one."""
        return [op for op in OPERATIONS if callable(getattr(self.dev, op, None))]

    def _offers(self, op: str):
        """Refused, in words, for an operation the device does not answer."""
        if op not in self.operations():
            raise RuntimeError(OPERATIONS[op])

    def claims(self) -> list:
        """The capabilities the device claims, in the protocol's order."""
        can = getattr(self.dev, "can", None)
        if not callable(can):
            return []
        return [name for name in (*P.CAPABILITIES, *P.CAPABILITIES_HIGH) if can(name)]

    def battery_percent(self) -> int | None:
        """The battery level, in percent, that the device's own status last
        reported, as the library holds it from its latest read of the
        status: None for a device that reports none or has not yet, and
        while its link is down. Nothing is asked of the device for it."""
        if not self.connected:
            return None
        level = getattr(getattr(self.dev, "status", None), "battery_percent", None)
        return level if isinstance(level, int) and not isinstance(level, bool) else None

    def status(self) -> dict:
        """This device's own state: its id in `device`, its name, how it was
        reached, its link and live view, the run it was handed if one goes,
        and what it is set to and can do."""
        run = self.run
        return dict(device=self.id, name=self.dev.name, address=self.address,
                    connected=self.connected, state=self.state_name(),
                    live=self.live, link_action=link_action(self.connected),
                    fw=self.firmware() if self.connected else None,
                    battery_percent=self.battery_percent(),
                    running=run.name if run else None, run=run.id if run else None,
                    another_listener=self.another_listener(),
                    actual=self.actual_state(), caps=self.capabilities(),
                    contact_detection=self.contact_detection(),
                    prediction=self.prediction,
                    embeddings=self._embeddings_status(),
                    update=self._update_status(),
                    config_err=self._cfg_err, why=self.why)

    async def configure(self, settings: dict) -> dict:
        """Configure the instrument, now, independent of any run.

        Device state is a property of the instrument, not of a protocol. It is
        applied immediately, read back from the device, and compared against
        what was asked for. The live view and any subsequent recording
        therefore always agree.

        A control this application has no way to apply is refused by name
        rather than accepted and dropped. The page already renders it
        read-only, so this is the case where a request was made by hand.
        """
        self._busy()
        if not self.connected:
            raise RuntimeError("the link to the device is down")
        unknown = [k for k in settings if k not in SETTABLE]
        if unknown:
            raise RuntimeError(
                f"this application cannot set {_series(_control_words(k) for k in sorted(unknown))}. "
                f"It can set {_series(_control_words(k) for k in sorted(SETTABLE))}")
        # Contact detection turned on, on a device whose profile says it
        # cannot check contact, is refused in the profile's words before the
        # live view pauses and before anything is sent.
        if "leadoff" in settings and _turned_on(settings["leadoff"]):
            refused = self.cannot_check_contact()
            if refused is not None:
                raise RuntimeError(refused)
        applied = {}
        # The device takes a configuration only between streams, so the live
        # view is paused for the change and resumed after it. A recording is
        # never interrupted: it was refused above.
        was_live = self.live
        if was_live:
            await self.set_live(False)
        try:
            applied.update(await self._apply_settings(settings))
        finally:
            if was_live:
                await self.set_live(True)
        self._applied.update({SETTABLE[k]: v for k, v in applied.items()
                              if k not in ("processing", "mains")})
        cfg = await self.refresh_config()
        # Verify against the device's own read-back, and against the READ
        # rather than against `actual_state`, which backfills an unanswered
        # field with what was requested. Checking the backfill would compare
        # the request against itself and pass every time. The chain verifies
        # itself in `_apply_chain`, against the chain read back.
        reported = self._reported(cfg)
        # The protocol's section 28.2: while lead-off detection is on the device samples at
        # gain 1 and Status says so, whatever gain was asked for. A gain
        # asked for meanwhile is accepted and takes effect once detection
        # goes off, so it is not checked against the read-back while
        # detection is on. `contact_enabled` already reflects this call's own
        # change of it, applied above.
        contact_on = self.contact_enabled
        problems = [f"asked for {_control_words(k)} to be {_value_words(k, v)}, and the device "
                    f"reports {_value_words(k, reported[SETTABLE[k]])}"
                    for k, v in applied.items()
                    if k not in ("processing", "mains")
                    and not (k == "gain" and contact_on)
                    and reported[SETTABLE[k]] is not None
                    and reported[SETTABLE[k]] != v]
        await self.hub.emit(self.hub.status())
        if problems:
            raise RuntimeError("; ".join(problems))
        return applied

    async def _apply_settings(self, settings: dict) -> dict:
        applied = {}
        # Lead-off first, because it goes through the path that also clears the
        # cached contact verdict. Turned on in the same apply as the signal
        # source, it goes after the source: from firmware 1.4.7 the device
        # does not check contact while the synthetic signal is the source,
        # nor generate that signal while it checks contact (protocol 1.4,
        # section 32.2), so detection off goes before the source and on after.
        leadoff_after = "leadoff" in settings and "signal_source" in settings and _turned_on(settings["leadoff"])
        if "leadoff" in settings and not leadoff_after:
            on = _turned_on(settings["leadoff"])
            await self.set_contact_detection(on)
            applied["leadoff"] = on
        if "gain" in settings:
            await self.dev.set_gain(int(settings["gain"]))
            applied["gain"] = int(settings["gain"])
        if "sample_rate" in settings:
            await self.dev.set_rate(int(settings["sample_rate"]))
            applied["sample_rate"] = int(settings["sample_rate"])
        if "signal_source" in settings:
            if settings["signal_source"] not in P.MODES:
                raise RuntimeError(f"the signal source is {_either(SOURCE_WORDS.get(m, m) for m in P.MODES)}, "
                                   f"not \"{settings['signal_source']}\"")
            try:
                await self.dev.set_mode(P.MODES[settings["signal_source"]])
            except RuntimeError as e:
                # The device's own refusal is the authority; this puts it in
                # words: busy with contact detection on, from firmware 1.4.7
                # (protocol 1.4, section 32.2), and otherwise busy with the
                # foundation model; unsupported, on a device that claims the
                # signal, while its model does not run (section 32.3).
                if settings["signal_source"] == "synthetic" and "status 3" in str(e):
                    if self.actual_state().get("leadoff") is True:
                        raise RuntimeError(NO_SYNTHETIC_WITH_CONTACT) from e
                    raise RuntimeError(f"{ONE_MODEL}. Turn predictions off, and let any "
                                       "embeddings collection finish, first") from e
                if settings["signal_source"] == "synthetic" and re.search(r"status 2\b", str(e)) and self._no_generator():
                    raise RuntimeError(NO_SYNTHETIC_WITHOUT_MODEL) from e
                raise
            applied["signal_source"] = settings["signal_source"]
            if leadoff_after:
                await self.set_contact_detection(True)
                applied["leadoff"] = True
        if "bias" in settings:
            # The library refuses a device that drives no bias electrode, and
            # a mode the contract does not define, in its own words.
            mode = str(settings["bias"])
            await self.dev.set_bias(mode)
            applied["bias"] = mode
        if "processing" in settings or "mains" in settings:
            applied.update(await self._apply_chain(settings))
        if "indicator" in settings:
            level = str(settings["indicator"])
            if level not in P.INDICATOR_LEVELS:
                raise RuntimeError(f"the light's level is {_either(P.INDICATOR_LEVELS)}, not \"{level}\"")
            await self.dev.set_indicator(level)
            back = await self.dev.indicator()
            if back != level:
                raise RuntimeError(f"asked for the light at {level} and the device reports {back}")
            applied["indicator"] = level
        if "name" in settings or "adjective" in settings:
            # Both parts go together: the device composes them as one name,
            # and the composition has to fit what the air carries.
            current_name, current_adjective = await self.dev.get_name()
            name = str(settings.get("name", current_name)).strip(" ")
            adjective = str(settings.get("adjective", current_adjective)).strip(" ")
            if not P.name_fits(name, adjective):
                raise RuntimeError(
                    f"\"{P.compose_name(name, adjective)}\" is longer than the {P.NAME_MAX_COMPOSED} bytes "
                    "the device's name may be. Shorten the name or the adjective.")
            await self.dev.set_name(name, adjective)
            applied["name"], applied["adjective"] = name, adjective
        if "model_cadence" in settings:
            seconds = int(settings["model_cadence"])
            mi = await self.dev.model_interval()
            if seconds != 0 and seconds < mi.minimum_s:
                raise RuntimeError(f"the model needs at least {mi.minimum_s} seconds between windows on this device; 0 is every window")
            await self.dev.set_model_interval(seconds)
            applied["model_cadence"] = seconds
        return applied

    # --- the light, the converter's registers, embeddings (1.2) --------------

    async def identify(self, seconds: int = 5) -> dict:
        """Blink the light so this device can be told from others."""
        if not (self.connected and self.dev.can("indicator")):
            raise RuntimeError("this device has no light a host can address")
        await self.dev.identify(int(seconds))
        return dict(seconds=int(seconds))

    async def registers(self) -> dict:
        """The converter's registers, raw and in words. Read only, and only
        while the converter is idle: the device answers busy otherwise, so
        the live view is paused around the read."""
        if not (self.connected and self.dev.can("converter_registers")):
            raise RuntimeError("this device does not offer its converter's registers")
        was_live = self.live and getattr(self.dev, "streaming", False)
        if was_live:
            await self.dev.stop()
        try:
            regs = await self.dev.converter_registers()
        finally:
            if was_live:
                await self._start()
        return dict(family=regs.family, family_code=regs.family_code, first=regs.first,
                    values=regs.values.hex(), words=regs.describe())

    def _embeddings_status(self) -> dict | None:
        job = self.embeddings_job
        return dict(job) if job else None

    async def collect_embeddings(self, windows: int, form: str) -> dict:
        """Gather whole windows of the encoder's output from the device's
        stream and write them to a file in the captures folder, as a
        background job the status reports on. The device must be
        streaming: it sends its encoder's output only while it streams."""
        if not (self.connected and self.dev.can("embeddings")):
            raise RuntimeError("this device does not send its encoder's output")
        if form not in P.EMBEDDING_FORMS or form == "off":
            raise RuntimeError("the form is window, tokens, or both")
        windows = int(windows)
        if not 1 <= windows <= 500:
            raise RuntimeError("ask for 1 to 500 windows")
        if self.actual_state().get("signal_source") == "synthetic":
            raise RuntimeError(f"{ONE_MODEL}. Switch the signal source back to the electrodes first")
        if not (self.live and getattr(self.dev, "streaming", False)):
            raise RuntimeError(NOT_STREAMING)
        self._busy()
        job = self.embeddings_job
        if job and job.get("running"):
            raise RuntimeError("a collection is already running")
        self.embeddings_job = dict(running=True, target=windows, got=0, form=form, file=None, error=None)
        asyncio.get_running_loop().create_task(self._collect_embeddings(windows, form))
        await self.hub.emit(self.hub.status())
        return dict(self.embeddings_job)

    async def _collect_embeddings(self, windows: int, form: str):
        job = self.embeddings_job
        got: list = []

        def take(_dev, w):
            got.append(w)
            job["got"] = len(got)
            asyncio.get_running_loop().create_task(self.hub.emit(self.hub.status()))

        try:
            previous = self.dev.on_embedding
            await self.dev.set_embeddings(form, on_window=take)
            try:
                deadline = asyncio.get_running_loop().time() + 30.0 * windows + 60.0
                while len(got) < windows and asyncio.get_running_loop().time() < deadline:
                    await asyncio.sleep(0.25)
            finally:
                self.dev.on_embedding = previous
                try:
                    await self.dev.set_embeddings("off")
                except Exception:                    # noqa: BLE001
                    pass
            if not got:
                raise RuntimeError("no whole window arrived")
            info = await self.dev.model_info()
            name = f"embeddings-{time.strftime('%Y%m%d-%H%M%S')}.json"
            path = pathlib.Path(A.CAPTURES) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(dict(
                form=form, channels=self.dev.info.channels,
                tokens_per_channel=info.tokens_per_channel, encoder_id=info.encoder_id,
                embed_scale=P.EMBED_SCALE,
                windows=[dict(index=w.index, device_time=w.device_time, window_samples=w.window_samples,
                              input_source=w.input_source, gap_in_window=w.gap_in_window,
                              duty_reduced=w.duty_reduced, leadoff_in_window=w.leadoff_in_window,
                              embedding=w.embedding, tokens=w.tokens) for w in got[:windows]])))
            job.update(running=False, got=len(got[:windows]), file=name)
        except Exception as e:                       # noqa: BLE001
            job.update(running=False, error=said(e))
        await self.hub.emit(self.hub.status())

    async def _apply_chain(self, settings: dict) -> dict:
        """The chain on the device's signal path, and the mains region.

        `processing` is "default", "natural", or a description: a high-pass
        corner or none, a low-pass corner, "auto", or none, and the notch
        bands. `mains` keeps the rest of the chain and replaces its notch
        bands with the region's. Each is read back from the device and
        compared to what was asked, because a chain the device did not take
        is a recording that says the wrong thing about itself.
        """
        can = getattr(self.dev, "can", None)
        if not (callable(can) and self.dev.can("pipeline")):
            raise RuntimeError("this device runs no processing chain")
        applied = {}
        if "processing" in settings:
            spec = settings["processing"]
            if spec == "default":
                await self.dev.restore_pipeline_default()
                state = await self.dev.pipeline()
                if state.origin != "default":
                    raise RuntimeError("asked for the device's default chain and the device reports a host's")
                applied["processing"] = "default"
            elif spec == "natural":
                await self.dev.clear_pipeline()
                state = await self.dev.pipeline()
                if state.stages:
                    raise RuntimeError("asked for the natural signal and the device reports a chain")
                applied["processing"] = "natural"
            else:
                stages = _stages_from_spec(spec)
                await self.dev.set_pipeline(stages)
                state = await self.dev.pipeline()
                if _pairs(state.stages) != _pairs(stages):
                    raise RuntimeError(f"asked for {P.describe_chain(stages)} and the device reports {P.describe_chain(state.stages)}")
                applied["processing"] = [s.as_dict() for s in stages]
        if "mains" in settings:
            region = str(settings["mains"])
            if region not in MAINS_REGIONS:
                raise RuntimeError(f"the mains region is {_either(MAINS_REGIONS)}, not \"{region}\"")
            current = await self.dev.pipeline()
            notch = P.STAGE_KINDS["notch"]
            highpass = [s for s in current.stages if s.kind == P.STAGE_KINDS["highpass"]]
            lowpass = [s for s in current.stages if s.kind == P.STAGE_KINDS["lowpass"]]
            others = [s for s in current.stages if s.kind not in (notch, P.STAGE_KINDS["highpass"], P.STAGE_KINDS["lowpass"])]
            # Only the bands the rate can represent: at 250 samples a second
            # a region's higher harmonics are refused by the device.
            rate = (await self.dev.refresh_config()).get("rate_sps")
            bands = [b for hz in MAINS_REGIONS[region] for b in _region_bands(hz, rate)]
            stages = highpass + bands + others + lowpass
            await self.dev.set_pipeline(stages)
            state = await self.dev.pipeline()
            if _mains_of(state.stages, rate) != region:
                raise RuntimeError(f"asked for the {region} Hz mains and the device reports {_mains_of(state.stages, rate)}")
            applied["mains"] = region
        return applied

    @staticmethod
    def _reported(cfg: dict) -> dict:
        """The device's configuration read, under the names this application
        reports it by. The chain is the device's own words; the mains region
        is read off the chain's notch bands."""
        proc = cfg.get("processing")
        stages = [P.Stage(s["kind"], tuple(s["params"])) for s in (proc or {}).get("stages", [])]
        return dict(gain=cfg.get("gain"), rate=cfg.get("rate_sps"),
                    signal_source=cfg.get("mode"), leadoff=cfg.get("leadoff"),
                    processing=proc, mains=_mains_of(stages, cfg.get("rate_sps")) if proc else None,
                    indicator=cfg.get("indicator"),
                    name=cfg.get("name"), adjective=cfg.get("adjective"),
                    composed_name=cfg.get("composed_name"),
                    model_interval=cfg.get("model_interval_s"),
                    model_interval_min=cfg.get("model_interval_min_s"),
                    # The device has no read of its bias, so no read answers
                    # it, and what this host set is what the page shows.
                    bias=cfg.get("bias"))

    # --- the model, on a device that carries one -----------------------------

    async def model(self) -> dict:
        """The device's model, its head slots, and which one is selected.

        A device that does not claim a model answers that it has none, and the
        page renders nothing rather than an empty panel.
        """
        if not (self.connected and self.dev.can("model")):
            return dict(supported=False)
        info = await self.dev.model_info()
        out = dict(supported=True, state=info.state, ready=info.ready,
                   predictions_on=info.predictions_on,
                   encoder_id=info.encoder_id,
                   weights_version=".".join(str(x) for x in info.weights_version),
                   active_head=info.active_head, heads=[],
                   embedding=self.dev.info.model_embed_dim,
                   slots=self.dev.info.head_slots,
                   synthetic=self.dev.can("synthetic"))
        if self.dev.can("model_cadence"):
            # 1.3: what the device measured and holds. A device before 1.3
            # sends none of it, and a zero read from a message that ended
            # before these fields is not a measurement, so it is left out.
            out.update(pass_ms=info.pass_ms, interval_s=info.interval_s,
                       generator=info.generator)
        if self.dev.can("heads"):
            active, heads = await self.dev.heads()
            out["active_head"] = active
            out["heads"] = [dict(slot=h.slot, state=h.state, name=h.name,
                                 outputs=h.out_dim, head_id=h.head_id,
                                 usable=h.usable,
                                 # 1.3: a head trained beside another encoder
                                 # is said, and still offered.
                                 encoder_id=h.encoder_id,
                                 trained_beside_this_encoder=h.trained_beside(info.encoder_id))
                            for h in heads]
        return out

    async def select_head(self, slot: int) -> dict:
        await self.dev.select_head(int(slot))
        return await self.model()

    def _user_slot(self, slot: int) -> int:
        """A slot that is the person's. Slot 0 holds the device's own head,
        which the protocol keeps from being written or removed, and the
        person's are 1 to the number the device declares."""
        n = int(getattr(self.dev.info, "head_slots", 0) or 0)
        if not 1 <= int(slot) <= n:
            raise RuntimeError(f"slot {slot} is not one of yours: yours are 1 to {n}, "
                               "and slot 0 holds the device's own head")
        return int(slot)

    async def _between_streams(self, act):
        """Do something the device takes only between streams: the live
        view pauses for it and comes back after."""
        was_live = self.live
        if was_live:
            await self.set_live(False)
        try:
            return await act()
        finally:
            if was_live:
                await self.set_live(True)

    async def upload_head(self, blob: bytes, slot: int, select: bool) -> dict:
        """Put a head in one of the person's slots, through the library, and
        select it if asked. The head carries its own hash, which the device
        checks before it keeps it."""
        self._busy()
        slot = self._user_slot(slot)
        await self._between_streams(lambda: self.dev.upload_head(blob, slot, select=bool(select)))
        return await self.model()

    async def remove_head(self, slot: int) -> dict:
        """Erase the head in one of the person's slots, through the library."""
        self._busy()
        slot = self._user_slot(slot)
        await self._between_streams(lambda: self.dev.remove_head(slot))
        return await self.model()

    async def set_predictions(self, on: bool) -> dict:
        if on and self.actual_state().get("signal_source") == "synthetic":
            raise RuntimeError(f"{ONE_MODEL}. Switch the signal source back to the electrodes first")
        await self.dev.set_predictions(bool(on))
        if not on:
            self.prediction = None
        await self.hub.emit(self.hub.status())
        return await self.model()

    # --- what the model reads, on a device that carries one ------------------

    def _input_sources(self) -> list:
        """What a host may point the model at, by the protocol's names: the
        stream as it is, the natural signal, and on a device that runs a
        chain, a chain of the model's own, made of the kinds the device's
        catalog lists. A device generating its signal reports that as the
        model's input and is never asked for it."""
        return [s for s in P.INPUT_SOURCES
                if s != "synthetic" and (s != "own_chain" or self.dev.can("pipeline"))]

    async def prediction_input(self) -> dict:
        """What the model reads, from the device: its source, the chain in
        effect for it, in the device's stages and in words, and the sources a
        host may point it at."""
        pi = await self.dev.prediction_input()
        rate = (getattr(self.dev, "config", None) or {}).get("rate_sps")
        return dict(source=pi.source, stages=[s.as_dict() for s in pi.stages],
                    description=P.describe_chain(pi.stages, rate), sources=self._input_sources())

    async def set_prediction_input(self, source, chain=None) -> dict:
        """Point the model at a source, without touching the stream, and read
        back what the device says it reads. A chain of the model's own is
        described as the signal filters' chain is. The model's input is what
        its embeddings and outputs come from, so a run's device is refused."""
        self._busy()
        sources = self._input_sources()
        if source not in sources:
            raise RuntimeError(f"the model can read {_either(INPUT_WORDS.get(s, s) for s in sources)}, "
                               f"not \"{source}\"")
        if source == "own_chain" and chain is None:
            raise RuntimeError("a chain of the model's own is described by its stages: "
                               "a high-pass, notch bands and a low-pass")
        stages = _stages_from_spec(chain) if source == "own_chain" else []
        await self.dev.set_prediction_input(source, stages)
        got = await self.prediction_input()
        if got["source"] != source or (source == "own_chain" and _pairs(
                [P.Stage(s["kind"], tuple(s["params"])) for s in got["stages"]]) != _pairs(stages)):
            raise RuntimeError(f"asked for the model to read {INPUT_WORDS.get(source, source)}, and the device "
                               f"reports that it reads {INPUT_WORDS.get(got['source'], got['source'])}, "
                               f"{got['description']}")
        return got

    # --- the device panel: its battery, how it started, the computers it knows

    async def battery(self) -> dict:
        """What the battery is doing, on a device that measures it: the
        voltage in millivolts, the charge as the device estimates it or None,
        and the charger's state, in the device's words."""
        b = await self.dev.battery()
        return dict(millivolts=b.millivolts, percent=b.percent, charger=b.charger)

    async def boot_info(self) -> dict:
        """Which of its two firmware slots the device started from, why,
        whether the image there has confirmed itself, and how many times the
        device has started."""
        self._offers("boot_info")
        b = await self.dev.boot_info()
        return dict(slot=b.slot, slot_name={0: "A", 1: "B"}.get(b.slot, str(b.slot)),
                    reason=b.reason, confirmed=b.confirmed, boot_count=b.boot_count)

    async def clear_bonds(self) -> dict:
        """Forget every computer paired with the device but this one. The
        device forgets them when this computer next lets it go."""
        self._offers("clear_bonds")
        await self.dev.clear_bonds()
        return dict(cleared=True)

    # --- the Advanced lens: the device's own diagnostics ---------------------

    async def bias_diagnostic(self) -> dict:
        """The bias output measured over the device's own window, in
        millivolts, on a device that drives a bias electrode."""
        d = await self.dev.bias_diagnostic()
        return dict(mean_mv=d.mean_mv, sd_mv=d.sd_mv, min_mv=d.min_mv, max_mv=d.max_mv)

    async def pipeline_catalog(self) -> list:
        """The stage kinds the device runs, from its own catalog: each one's
        number, class, parameter count, how many a chain may hold, and its
        name."""
        return [{"kind": e.kind, "class": e.cls, "params": e.n_params,
                 "max_instances": e.max_instances, "name": e.name}
                for e in await self.dev.pipeline_catalog()]

    # --- the update -----------------------------------------------------------

    def hardware(self) -> str | None:
        """The hardware version the device reports, as the library gives
        it, "1.1.7", or None for one that reports none."""
        return profile_for(self.dev).get("hardware") if self.dev else None

    def offer(self) -> dict:
        """What the update site offers this device, by the rule the page
        alone keeps as well. `offered` is None until the site's list is
        read, and False for a device the list has no entry for and for one
        that reports no hardware version. With an entry, `product` is the
        name the entry gives the device's hardware, `folder` the folder it
        names, `latest` what that folder offers once read, and `error` why
        that, or the list, could not be read. `model` is the folder of the
        model the device runs where that is the model its folder offers,
        and `heads` the heads the site offers for it."""
        out = dict(offered=None, product=None, folder=None, latest=None, error=None, model=None, heads=[])
        if not UPDATE_SOURCE:
            return out
        hardware, devices = self.hardware(), self.hub.site_devices
        if hardware is None:
            return {**out, "offered": False}
        if devices is None:
            return {**out, "error": self.hub.latest_error}
        entry = device_entry(devices, hardware)
        if entry is None:
            return {**out, "offered": False}
        folder = entry["folder"]
        latest = self.hub.latest.get(folder)
        model = model_folder(latest["model"]["name"]) if latest and self.model_runs \
            and self.model_id == latest["model"]["id"] else None
        return dict(offered=True, product=entry["name"], folder=folder, latest=latest,
                    error=self.hub.folder_errors.get(folder), model=model,
                    heads=list(self.hub.heads.get(model, [])) if model else [])

    async def fetch_head(self, name) -> dict:
        """A head the site offers for the model this device runs, by its
        name, fetched on a person's press: its name, what it gives, its
        file, and its bytes as hex, which go in a slot exactly as a head
        file a person chose goes. One that cannot be fetched is refused in
        words, with the reason where the site answered with a status, could
        not be reached or gave no answer in time, and with none otherwise,
        as for a head the site does not offer this device."""
        offer, site = self.offer(), site_name(UPDATE_SOURCE)
        head = next((h for h in offer["heads"] if h["name"] == name), None)
        if head is None:
            raise RuntimeError(say("heads", "fetch.plain", name=name, site=site))
        try:
            data = await fetch_image(f"{UPDATE_SOURCE.rstrip('/')}/{head_path(offer['model'], head['file'])}")
        except SiteError as e:
            raise RuntimeError(say("heads", "fetch", name=name, site=site,
                                   reason=say("reasons", e.reason, **e.values))) from None
        except Exception:                                     # noqa: BLE001
            raise RuntimeError(say("heads", "fetch.plain", name=name, site=site)) from None
        return dict(name=head["name"], gives=head["gives"], file=head["file"], head=data.hex())

    def _update_status(self) -> dict | None:
        """The update on a device that takes one: where the files come from,
        None while no source is set, what the site offers and why it is not
        known when it is not, whether anything is offered for the device at
        all and the name the site's list gives its hardware, the firmware and
        the model the device runs, which line the Update section shows of
        each, the firmware a model's update waits on where the model's line
        offers one and the device runs older firmware, whether this
        program's note says the backup copy is unfinished, the update
        running or the last: what it updates, the sentence to show, its
        percent, and whether a head other than the built-in was selected
        before it, and the heads the site offers for the model the device
        runs."""
        if not (self.dev and self.dev.can("update")):
            return None
        offer = self.offer()
        latest = offer["latest"]
        flow = self.update
        firmware = self.firmware()
        unfinished = self.hub.notes.unfinished(self.id, firmware, keep=self.updating)
        room = int(getattr(getattr(self.dev, "info", None), "weights_image_bytes", 0) or 0) > 0
        model = model_line(self.model_runs, self.model_id, latest) if room else None
        return dict(source=UPDATE_SOURCE or None, latest=latest, latest_error=offer["error"],
                    offered=offer["offered"], product=offer["product"],
                    installed=dict(firmware=firmware, model=self.model_id, model_runs=self.model_runs),
                    firmware=firmware_line(firmware, latest, unfinished), model=model,
                    model_needs=MODEL_FIRMWARE if model in ("other", "broken") and model_waits(firmware) else None,
                    model_name=latest["model"]["name"] if latest else None, unfinished=unfinished,
                    running=bool(flow and flow.running), what=flow.what if flow else None,
                    said=flow.said if flow else None, percent=flow.percent if flow else None,
                    head_note=bool(flow and flow.head_note), heads=offer["heads"])

    async def read_model_id(self) -> None:
        """Read the model the device runs, on a device that takes one: its
        id, and whether it works. A device that claims no model, one that
        refuses the question, and one whose model reports any state but
        ready have no working model. A question that gets no answer, or
        fails with the link, leaves the model unknown, with nothing said of
        it, and Check again asks again."""
        self.model_id, self.model_runs = None, None
        if not self.dev.can("update") and not self.dev.can("model"):
            return
        if not self.dev.can("model"):
            self.model_runs = False
            return
        try:
            info = await self.dev.model_info()
        except Refused:
            self.model_runs = False
            return
        except Exception:                             # noqa: BLE001
            return
        self.model_runs = info.state == "ready"
        if self.model_runs:
            self.model_id = info.encoder_id

    async def prepare_run(self, spec: dict, params: dict, tier: str,
                          overrides: dict, placement: dict | None = None,
                          subject_id: str | None = None) -> dict:
        """What the recording captures about the instrument -- it changes
        nothing.

        An experiment NEVER sets instrument settings. The settings the user
        configured, within their control tier, are exactly what the recording
        uses. This reads the actual configuration from the device and stamps it
        into the manifest so the capture is self-describing. It does not apply,
        correct, or override anything.

        Who wears the device, when the run says, goes into the same record:
        the library writes it into this device's manifest over the site's.

        The enforced mechanism is for a genuinely unsafe precondition (it
        refuses the run), and it is not a setting the experiment imposes.
        """
        I.check_enforced(spec, params)

        await self.refresh_config()
        actual = self.actual_state()

        cfg = dict(actual)
        cfg.update(
            tier=tier,
            preregistered_analysis=spec.get("prereg") or None,
            effective_settings=I.effective_settings(spec, actual, {}, params),
            # What the instrument was set to when the run armed, named for what
            # it is. There is no register read behind this and the manifest
            # must not imply one.
            config_before=dict(actual),
        )
        cfg.update(self.placed(placement))
        if subject_id is not None:
            cfg["subject_id"] = subject_id
        return cfg

    def placed(self, placement: dict | None) -> dict:
        """Where the device sat, for the recording, when its wiring is known.

        A device whose profile carries a wiring preset goes on a head at one
        position, which a person chose: every recording from it carries the
        layout and that placement, which the recorder turns into the montage.
        A device without a preset records no layout or placement. The placement is
        the library's own, built from what the page sent: the position, the
        note, and any regions a person named in place of the measured ones.
        """
        wiring = profile_for(self.dev).get("wiring")
        if not wiring:
            return {}
        if not (isinstance(placement, dict) and placement.get("position")):
            raise RuntimeError("choose where the device sits first: every recording from it says where it was")
        lay = wiring["layout"]
        return dict(electrode_layout=lay,
                    placement=PL.placement(lay, position=str(placement["position"]),
                                           note=str(placement.get("note") or ""),
                                           over=placement.get("over") or None))


class Notes:
    """This program's note per device id, kept only while that device's
    backup copy is unfinished: the firmware it is to hold, and nothing
    about the person. It is kept in `NOTES`, so it outlasts the program,
    and read only for the device whose id it is under."""

    def _read(self) -> dict:
        try:
            d = json.loads(NOTES.read_text())
        except (OSError, ValueError):
            return {}
        return d if isinstance(d, dict) else {}

    def _write(self, d: dict) -> None:
        if not d:
            NOTES.unlink(missing_ok=True)
            return
        NOTES.parent.mkdir(parents=True, exist_ok=True)
        NOTES.write_text(json.dumps(d))

    def unfinished(self, device: str, firmware: str | None, keep: bool = False) -> bool:
        """Whether the note for `device` says its backup copy does not hold
        `firmware`, the firmware it runs, yet. A note for another firmware
        is ignored and removed, unless `keep`, while its update runs."""
        d = self._read()
        n = d.get(device)
        if n is None:
            return False
        if isinstance(n, dict) and n.get("firmware") == firmware and n.get("backup") == "unfinished":
            return True
        if not keep:
            del d[device]
            self._write(d)
        return False

    def write(self, device: str, firmware: str) -> None:
        d = self._read()
        d[device] = {"firmware": firmware, "backup": "unfinished"}
        self._write(d)

    def clear(self, device: str) -> None:
        d = self._read()
        if d.pop(device, None) is not None:
            self._write(d)


class Stopped(Exception):
    """An update that stopped, with the sentence a person reads of it."""


class Update:
    """One update of one device, from a person's press to its end: the
    firmware's two passes, the one that remains of them, or the model's.

    Before anything is sent it reads the battery and how the device
    started, and fetches what the site offers and every file it needs. A
    pass stops the stream, has the library carry the file and the device
    check it, sends ACTIVATE once, waits for the device to restart,
    connects it again, and judges the pass by which copy the device runs
    and whether that copy is confirmed. From the press to the end the
    device is the update's: every other request to it is refused, this
    program's own reads of it wait, and its link dropping is the update's.
    The library's clock resync passes it over while a file is carried to
    it. It follows the device by its id, across the connection each
    restart makes."""

    def __init__(self, hub, unit, what: str):
        self.hub, self.id, self.what, self.address = hub, unit.id, what, unit.address
        #: Whether it runs, and whether the device restarts for it now,
        #: which its state reads as "restarting".
        self.running, self.phase = True, "updating"
        #: The sentence to show, the percent sent, and whether a head other
        #: than the built-in was selected before a restart selected it.
        self.said, self.percent, self.head_note = None, None, False
        self.restarted, self.called_off = False, False
        self.streamed, self.head, self.boot = False, None, None
        #: Which stop it ended in, by its key in the words, or None.
        self.stop_key = None
        #: A person's press on Connect, while it waits for one.
        self.waiting = None
        self.task = None
        offer = unit.offer()
        #: The folder the site's list names for the device, whose files
        #: this update fetches.
        self.folder = offer["folder"]
        latest = offer["latest"] or {}
        self.to = latest.get("firmware")
        self.model_name = (latest.get("model") or {}).get("name")
        self.model_id = (latest.get("model") or {}).get("id")
        self.was = unit.firmware()
        #: Whether the model flow installs a model on a device with no
        #: working one, or changes a working one.
        self.install = what == "model" and not unit.model_runs
        self.prefix = ""
        #: Whether the pass under way is the first of two, or the one pass
        #: of Finish or of the model, for the stop of the step an error the
        #: flow does not expect ends it in.
        self.first = True

    @property
    def unit(self):
        return self.hub.units.get(self.id)

    @property
    def dev(self):
        u = self.unit
        return u.dev if u is not None else None

    @property
    def connected(self) -> bool:
        u = self.unit
        return bool(u is not None and u.connected)

    def start(self) -> None:
        self.task = asyncio.get_running_loop().create_task(self._go())

    def cancel(self) -> None:
        """Ended at once, by a person's Disconnect: nothing more is sent."""
        self.called_off = True
        if self.task is not None and not self.task.done():
            self.task.cancel()

    def back(self) -> None:
        """The device connected again, by a person's press or by this."""
        if self.waiting is not None and not self.waiting.done():
            self.waiting.set_result(None)

    async def _emit(self) -> None:
        await self.hub.emit(self.hub.status())

    async def _show(self, key: str, **values) -> None:
        """Show a step: after the pass's prefix, when there are two."""
        self.said = self.prefix + say("steps", key, **values)
        await self._emit()

    def _values(self, **more) -> dict:
        return dict(to=self.to, was=self.was, model=self.model_name, site=site_name(UPDATE_SOURCE), **more)

    def _stop(self, key: str, **values) -> None:
        self.stop_key = key
        raise Stopped(say("stops", key, **self._values(**values)))

    def _reason(self, key: str, **values) -> str:
        return say("reasons", key, **values)

    async def _go(self) -> None:
        stopped = False
        try:
            # Pressed while the steps after the device's connection still
            # run, it waits for them to end, the stream started among them,
            # before it sends anything.
            steps = getattr(self.unit, "readying", None)
            if steps is not None:
                await steps.wait()
            if self.what == "firmware":
                await self._firmware()
            else:
                await self._model()
        except Stopped as e:
            self.said, stopped = str(e), True
        except Exception as e:                                 # noqa: BLE001
            traceback.print_exc()
            self.said, stopped = self._sending_stop(*stop_reason(e, self.connected), first=self.first), True
        finally:
            self.running, self.phase, self.percent = False, "updating", None
            if not self.called_off:
                # A stop is an error, said once in the page's error notice
                # beside the Update section's own line. A stop asked for
                # with Disconnect is not.
                if stopped and self.said:
                    await self.hub.emit({"type": "error", "text": self.said, "device": self.id})
                await self._end()

    async def _end(self) -> None:
        """The stream starts again if it ran at the press, and a head other
        than the built-in selected at the press is said to be selected no
        more, once a restart has selected the built-in. After a model's
        update that stopped while the model was being sent, a stream that
        cannot start again is said as a stream that cannot start when a
        device connects is said: from firmware 1.4.7 the synthetic signal
        does not run without the model (protocol 1.4, section 32.3)."""
        u = self.unit
        if self.streamed and u is not None and u.connected:
            try:
                await u.set_live(True)
            except Exception as e:                            # noqa: BLE001
                if self.stop_key == "model.broken":
                    print(f"could not start the device's stream: {said(e)}")
                    await self.hub.emit({"type": "note", "device": self.id,
                                         "text": f"could not start the device's stream: {said(e)}"})
        self.head_note = self.restarted and self.head not in (None, 0)
        await self._emit()

    def _sending_stop(self, refused: bool, reason: str, first: bool = True) -> str:
        """What a stop says that came before a restart, by the flow and
        its pass."""
        why = self._reason(reason)
        if self.what == "model":
            self.stop_key = "model.broken" if self.install else "model.unchanged"
        elif not first:
            self.stop_key = "unfinished"
        else:
            self.stop_key = "refused.first" if refused else "send.first"
        return say("stops", self.stop_key, **self._values(reason=why))

    # --- before anything is sent ---------------------------------------------
    async def _checks(self, files) -> dict:
        """The battery, how the device started, what the site offers, and
        every file the update needs, each checked: a stop here leaves the
        device untouched. `files` gives, from the boot information and what
        the site offers, each file's path, kind and copy. A fetch that fails
        is said with its reason. What the site offers that cannot be read or
        is incomplete, and a file that is not the update asked for, are said
        with no reason, since the cause is not known here. Then the stream
        and the selected head are remembered."""
        unit, dev = self.unit, self.dev
        if dev.can("battery_voltage"):
            try:
                b = await dev.battery()
            except Exception:                                 # noqa: BLE001
                b = None
            if b is not None and b.percent is not None and b.percent < BATTERY_FLOOR and b.charger == "no input":
                self._stop("battery")
        try:
            self.boot = await dev.boot_info()
        except Exception as e:                                # noqa: BLE001
            streaming = bool(unit.live or getattr(dev, "streaming", False))
            raise Stopped(self._sending_stop(False, failure_reason(e, self.connected, streaming),
                                             first=not self._finish())) from None
        if not self.boot.confirmed:
            self._stop("starting")
        fetch = "fetch.firmware" if self.what == "firmware" else "fetch.model"
        self.prefix = say("steps", "prefix", n=1) if self._two_passes() else ""
        await self._show(fetch, **self._values())
        site = UPDATE_SOURCE.rstrip("/")
        try:
            latest = read_latest(await fetch_image(f"{site}/{self.folder}/{LATEST}"))
            if latest is None:
                self._stop(fetch + ".plain")
            self.hub.latest[self.folder], self.hub.folder_errors[self.folder] = latest, None
            self.to, self.model_name, self.model_id = latest["firmware"], latest["model"]["name"], latest["model"]["id"]
            # Nothing left to update, by what the site offers now: the flow
            # ends with nothing sent, and the section shows what is true.
            if self._nothing_left(latest):
                raise Stopped("")
            out = {}
            for path, target, copy in files(latest):
                image = await fetch_image(f"{site}/{path}")
                if wrong_file(image, target, copy):
                    self._stop(fetch + ".plain")
                out[copy] = image
        except SiteError as e:
            self._stop(fetch, reason=self._reason(e.reason, **e.values))
        self.streamed = bool(unit.live or getattr(dev, "streaming", False))
        if dev.can("model"):
            try:
                self.head = (await dev.model_info()).active_head
            except Exception:                                 # noqa: BLE001
                self.head = None
        return out

    def _two_passes(self) -> bool:
        return self.what == "firmware" and not self._finish()

    def _nothing_left(self, latest: dict) -> bool:
        """Whether what the site offers, read again at the press, leaves
        nothing to update on the device: for the firmware, it runs firmware
        not older than the one offered and its backup copy is not
        unfinished; for the model, it runs the model offered. A firmware
        the same as or older than the one the device runs is never sent,
        but the backup copy's own pass of Finish."""
        u = self.unit
        if u is None:
            return False
        if self.what == "model":
            return bool(u.model_runs and u.model_id == latest["model"]["id"])
        offered, runs = version_of(latest["firmware"]), version_of(u.firmware())
        return offered is not None and runs is not None and offered <= runs and not self._finish()

    def _finish(self) -> bool:
        """Whether the firmware's press runs the one pass that remains: the
        device runs the firmware offered, and the note says its backup copy
        does not hold it yet."""
        u = self.unit
        fw = u.firmware() if u is not None else None
        return fw == self.to and self.hub.notes.unfinished(self.id, fw, keep=True)

    async def _stop_stream(self) -> None:
        u = self.unit
        if u is not None and (u.live or getattr(u.dev, "streaming", False)):
            await u.set_live(False)

    async def _carry(self, image: bytes, target: str, send: str, check: str) -> str:
        """The library's transfer as it is, with each percent and the
        device's check said as they come. A device that is busy while it
        does not stream holds part of another file: the library's transfer
        ends that with its own abort as it stops, the link being up, and
        the transfer runs once more. A device whose checksum differs from
        the file's holds bytes that do not match it, as an older sender
        that lost a piece of the same file leaves them: the library's
        transfer starts the file again itself, at each smaller size, and a
        checksum that differs at the last size stops the transfer. Nothing
        is sent again here for it."""
        dev, loop = self.dev, asyncio.get_running_loop()

        def progress(sent, total):
            percent = int(100 * sent / total) if total else 100
            if percent == self.percent and sent < total:
                return
            self.percent = percent
            self.said = self.prefix + (say("steps", check, **self._values()) if sent >= total
                                       else say("steps", send, **self._values(percent=percent)))
            loop.create_task(self._emit())
        busy = False
        while True:
            try:
                return await dev.transfer(image, target=target, progress=progress)
            except RuntimeError as e:
                if str(e) != "the device refused to start the transfer: busy" \
                        or getattr(dev, "streaming", False) or busy:
                    raise
                busy = True

    async def _activate(self) -> str | None:
        """ACTIVATE, sent once and never again, since a device that acted on
        it refuses a second: the reason the device refused it; the reason
        of a link that dropped when its write failed, which the Bluetooth
        library raises, since the device never got it and nothing is set to
        start; or None when it answered yes or gave no answer, which the
        library raises as a TimeoutError."""
        try:
            await self.dev.activate()
        except RuntimeError as e:
            m = re.match(r"the device refused to activate the image: (.+)$", str(e))
            if m:
                return self._reason(STATUS_REASONS.get(m.group(1), "unknown"))
        except TimeoutError:
            pass
        except Exception:                                     # noqa: BLE001
            return self._reason("link")
        return None

    async def _restart(self, unanswered: str) -> None:
        """Wait for the restart and the device's return. A link that does
        not drop within `DROP_WAIT_S` is asked for the boot information,
        `BOOT_WAIT_S` at most: no answer, and the link is closed from this
        side; an answer showing the device did not restart, and it is said
        that the device starts the new copy when it is next switched on,
        and the update waits for that and a press on Connect. Then the
        device is connected again."""
        dev, loop = self.dev, asyncio.get_running_loop()
        until = loop.time() + DROP_WAIT_S
        while dev.connected and loop.time() < until:
            await asyncio.sleep(0.02)
        if dev.connected:
            try:
                boot = await asyncio.wait_for(dev.boot_info(), BOOT_WAIT_S)
            except Exception:                                 # noqa: BLE001
                boot = None
            if boot is not None and boot.boot_count == self.boot.boot_count:
                self.said = say("stops", unanswered, **self._values())
                await self._emit()
                while self.connected:
                    await asyncio.sleep(0.05)
                await self._person()
                return
            if boot is None:
                try:
                    await dev.disconnect()
                except Exception:                             # noqa: BLE001
                    pass
        await self._back()

    async def _back(self) -> None:
        """Connect the device again with no press, for `RECONNECT_S`'s
        limit, as a person's pick connects it. When the system refuses, or
        the limit passes, say so and wait for a press on Connect."""
        loop = asyncio.get_running_loop()
        until, wait = loop.time() + RECONNECT_S["limit"], RECONNECT_S["first"]
        while not self.connected and loop.time() < until:
            await asyncio.sleep(wait)
            wait = min(wait * 2, RECONNECT_S["longest"])
            if self.connected or self.hub.connecting:
                continue
            if not await self.hub._hear(self.address, RECONNECT_S["listen"]):
                continue
            try:
                await self.hub.connect(self.address)
            except (asyncio.TimeoutError, TimeoutError, ConnectionError):
                continue
            except Exception as e:                            # noqa: BLE001
                if self.hub.connecting or "not found" in str(e).lower():
                    continue
                break
        if not self.connected:
            self.said = say("steps", "wait")
            await self._emit()
            await self._person()

    async def _person(self) -> None:
        """Wait for a press on Connect that connects this device again."""
        while not self.connected:
            self.waiting = asyncio.get_running_loop().create_future()
            try:
                await self.waiting
            finally:
                self.waiting = None

    # --- the firmware -----------------------------------------------------------
    async def _firmware(self) -> None:
        def files(latest):
            self.to = latest["firmware"]
            mine = 1 - self.boot.slot
            copies = [mine] if self._finish() else [mine, self.boot.slot]
            return [(update_path("app", latest, c, self.folder), "app", c) for c in copies]
        images = await self._checks(files)
        passes = [(1 - self.boot.slot, "finish")] if len(images) == 1 else \
            [(1 - self.boot.slot, "first"), (self.boot.slot, "second")]
        for n, (copy, kind) in enumerate(passes, 1):
            self.prefix = say("steps", "prefix", n=n) if len(passes) == 2 else ""
            await self._pass(copy, kind, images[copy])
        self.hub.notes.clear(self.id)
        self.said = say("done", "firmware", **self._values())

    async def _pass(self, copy: int, kind: str, image: bytes) -> None:
        """One pass: the copy the device does not run, `copy`, written,
        checked, started and judged. The first of two leaves the note that
        the backup copy is unfinished as it reaches ACTIVATE."""
        first = self.first = kind == "first"
        send, check, restart = (("send.first", "check.first", "restart.first") if first
                                else ("send.backup", "check.backup", "restart.backup"))
        await self._stop_stream()
        self.phase, self.percent = "updating", 0
        await self._show(send, **self._values(percent=0))
        try:
            await self._carry(image, "app", send, check)
        except Exception as e:                                # noqa: BLE001
            raise Stopped(self._sending_stop(*stop_reason(e, self.connected), first=first)) from None
        if first:
            self.hub.notes.write(self.id, self.to)
        self.phase, self.percent = "restarting", None
        await self._show(restart, **self._values())
        refused = await self._activate()
        if refused is not None:
            self._stop("restart.first" if first else "unfinished", reason=refused)
        await self._restart("unanswered.firmware")
        self.restarted = True
        await self._judge(copy, first)
        self.phase = "updating"

    async def _judge(self, copy: int, first: bool) -> None:
        """The pass, judged by the copy the device runs and its state, never
        by the version alone, since the second pass installs the same
        version as the first."""
        unit, dev = self.unit, self.dev
        now = unit.firmware()
        # Boot information that cannot be read after the restart is judged
        # by the firmware the device reports: the new one, and the backup
        # copy is not finished; the old one, and the update stopped while
        # it was sent; any other, as when it is read. The reason is what
        # the failure was.
        try:
            self.boot = await dev.boot_info()
        except Exception as e:                                # noqa: BLE001
            if now not in (self.to, self.was):
                self._stop("other", now=now)
            self._stop("unfinished" if now == self.to else "send.first",
                       reason=self._reason(failure_reason(e, self.connected)))
        if self.boot.slot == copy:
            if now != self.to:
                self._stop("other", now=now)
            if not self.boot.confirmed:
                self._stop("starting.after")
            return
        if now != (self.was if first else self.to):
            self._stop("other", now=now)
        if first:
            self._stop("back.first" if self.boot.reason == "rollback" else "same.first")
        self._stop("unfinished", reason=self._reason("backup.start"))

    # --- the model ------------------------------------------------------------------
    async def _model(self) -> None:
        images = await self._checks(
            lambda latest: [(update_path("weights", latest, None, self.folder), "weights", None)])
        await self._stop_stream()
        self.phase, self.percent = "updating", 0
        await self._show("send.model", **self._values(percent=0))
        try:
            await self._carry(images[None], "weights", "send.model", "check.model")
        except Exception as e:                                # noqa: BLE001
            await self._model_stopped(e)
        self.phase, self.percent = "restarting", None
        await self._show("restart.model", **self._values())
        refused = await self._activate()
        if refused is not None:
            self._stop("model.broken", reason=refused)
        await self._restart("unanswered.model")
        self.restarted = True
        unit = self.unit
        await unit.read_model_id()
        if not (unit.model_runs and unit.model_id == self.model_id):
            self._stop("model.restart")
        # The device connected again running the model its folder offers,
        # so the heads the site offers for that model are read.
        await self.hub.check_heads()
        self.said = say("done", "model", **self._values())

    async def _model_stopped(self, e: Exception) -> None:
        """A model's transfer that stopped. The library's transfer ended it
        with its own abort where the link was up, and nothing more is sent
        for it here. Installing, the same press sends the same START: after
        a link that dropped nothing was aborted, and the device carries on
        from its count; after the library's abort the device is sent the
        file from the start. Changing a working model, a stop before the
        device took START leaves it as it was, and after it the model is
        asked whether it runs. A model it says does not run is what this
        program last read of it, which the Model tab and the update
        follow."""
        why = self._reason(stop_reason(e, self.connected)[1])
        if self.install:
            self._stop("model.broken", reason=why)
        if str(e).startswith("the device refused to start the transfer"):
            self._stop("model.unchanged", reason=why)
        runs = False
        if self.connected:
            try:
                runs = (await self.dev.model_info()).state == "ready"
            except Exception:                                 # noqa: BLE001
                runs = False
            else:
                unit = self.unit
                if not runs and unit is not None:
                    unit.model_runs, unit.model_id = False, None
        self._stop("model.unchanged" if runs else "model.broken", reason=why)


class Run:
    """One run going: its id, the experiment, its parameters, the devices it
    was handed, in order, each one's setup as it was read when the run began,
    the RunCtx that stops it and stamps its markers, and its task."""

    def __init__(self, hub, name: str, params: dict, units: list):
        self.hub = hub
        #: What the page names this run by, for Stop and for markers. Drawn
        #: at random, so a page left open across a restart of this program
        #: can never stop a later run that happens to share a count.
        self.id = secrets.token_hex(4)
        self.name = name
        self.params = params
        self.units = list(units)
        #: Each device's setup, one a device, in the order of `units`.
        self.cfgs: list = []
        self.ctx = hub.run_ctx(self.say)
        self.task = None

    @property
    def devices(self) -> list:
        """The id of each device the run was handed, in order."""
        return [u.id for u in self.units]

    def message(self, m: dict) -> dict:
        """`m`, said by this run: its id in `run`, and in `devices` the
        devices it concerns, the library's own word for that where it gave
        one, and the run's devices otherwise."""
        return {**m, "run": self.id, "devices": m.get("devices") or self.devices}

    async def say(self, m):
        """What the run says, passed on with the run's id: the `emit` the
        library is handed, which names the devices of every message itself.
        Why head training trained no head is said as `said` says a refusal,
        as a head trained from a file says it."""
        if isinstance(m, dict) and m.get("type") == "saved" and isinstance(m.get("no_head"), str):
            m = {**m, "no_head": in_words(m["no_head"])}
        await self.hub.emit(self.message(m) if isinstance(m, dict) else m)

    def describe(self) -> dict:
        return dict(run=self.id, name=self.name, devices=self.devices, params=self.params)


class Hub:
    """The program: one Session holding every device connected, the runs
    going on them, what the last scan heard, the pages listening."""

    def __init__(self):
        self.session = Session()
        #: Every device connected, by its id, in the order connected.
        self.units: dict = {}
        #: Every run going, by its id, in the order started.
        self.runs: dict = {}
        self.clients: set = set()
        # "Not connected" and "connecting" are different states, and offering
        # Connect for a connection that is already in flight is a lie.
        self.connecting = False
        #: The address being connected, while a connection is made.
        self.connecting_to = None
        # What the last scan heard, by address, in the order heard: the list
        # a person picks from. Nothing is connected that was not picked. With
        # two devices on the air, the first to answer is not the one meant.
        self.heard: dict = {}
        self.scan_errors: list = []
        self.scanning = False
        self._stop_scan: asyncio.Event | None = None
        self._scan_task = None
        self._resync = None
        #: The loop that reads each connected device's battery level.
        self._levels = None
        self._loop = None
        #: The files `--load` loaded, with what each registered, and those
        #: that failed, with why.
        self.loaded: list = []
        self.load_errors: list = []
        #: What the update site offers, once read: its list of devices, as
        #: `read_devices` gives it, and why it is not known when it could
        #: not be read; what each folder a device held is in offers, as
        #: `read_latest` gives it, and why not, by folder; and the heads
        #: the site offers for each model a device held runs, where it is
        #: the model its folder offers, by the model's folder.
        self.site_devices: list | None = None
        self.latest_error: str | None = None
        self.latest: dict = {}
        self.folder_errors: dict = {}
        self.heads: dict = {}
        #: Each device's update, the one running or the last, by its id, and
        #: the note kept per device while its backup copy is unfinished.
        self.updates: dict = {}
        self.notes = Notes()
        #: The Command Center's own update: the arguments the program was
        #: started with; what the site names, the program and the library it
        #: runs on, while that program is newer than this one; when the
        #: program last looked, by the monotonic clock; whether Later put
        #: the offer away; the version being installed, from the press on;
        #: what the note the program started with says; and the updater,
        #: once started, with the task that hands over to it.
        self.argv: list = []
        self.program_newest: dict | None = None
        self.program_looked: float | None = None
        self.program_later = False
        self.program_updating: str | None = None
        self.program_result: dict | None = None
        self.updater = None
        self._handing_over = None
        self._looking = None

    async def check_program(self) -> None:
        """Look at what the update site names as the newest program, and
        say it in the status: offered when it is newer than this one, and
        nothing when it is not or the site cannot be read, which is not
        said."""
        self.program_looked = time.monotonic()
        newest = None
        if UPDATE_SOURCE:
            try:
                newest = read_program_latest(await fetch_image(f"{UPDATE_SOURCE.rstrip('/')}/{PROGRAM_LATEST}"))
            except Exception:                         # noqa: BLE001
                newest = None
        self.program_newest = newer_program(newest)
        await self.emit(self.status())

    def program_look_due(self) -> bool:
        """Whether the program's last look at the site is more than
        `PROGRAM_LOOK_S` old, or it has not looked."""
        return self.program_looked is None or time.monotonic() - self.program_looked > PROGRAM_LOOK_S

    def look_if_due(self) -> None:
        """Look at the site again, as a page opened onto the program has it,
        when the last look is more than `PROGRAM_LOOK_S` old."""
        if self.program_look_due():
            self._looking = asyncio.get_running_loop().create_task(self.check_program())

    def program_offer(self) -> dict | None:
        """The newer program offered, with the library it runs on, or None
        when there is none, Later put it away, or it is being installed."""
        if self.program_later or self.program_updating:
            return None
        return self.program_newest

    def program_status(self) -> dict:
        """The Command Center's own update, as the status says it: this
        program's `version`, the newer one offered in `offer`, the one
        being installed in `updating`, and in `result` what the update
        before this start did, as its note says."""
        offer = self.program_offer()
        return dict(version=COMMAND_CENTER_VERSION, offer=offer["program"] if offer else None,
                    updating=self.program_updating, result=self.program_result)

    def program_held(self) -> str | None:
        """Why Update now is refused, in words: a run is recording, or a
        device is taking an update. None otherwise."""
        self._prune()
        if self.runs:
            return PROGRAM_SAY["held.run"]
        taking = next((u for u in self.units.values() if u.updating), None)
        return taking.held_back() if taking is not None else None

    async def hand_over(self, newest: dict) -> None:
        """Hand over to the updater: start it, let every device go, and
        end. Where the updater cannot be started, nothing is let go, and
        the status says the update failed, as nothing could be fetched."""
        request = dict(new=newest["program"], library=newest["library"], argv=list(self.argv))
        await self.emit(self.status())
        try:
            self.updater = start_updater(request)
        except Exception:                             # noqa: BLE001
            traceback.print_exc()
            self.program_updating = None
            self.program_result = dict(result="failed", reason="fetch")
            await self.emit(self.status())
            return
        for u in list(self.units.values()):
            try:
                await asyncio.wait_for(self._remove(u), 10)
            except Exception:                         # noqa: BLE001
                pass
        end_program()

    async def check_latest(self) -> dict:
        """Read what the update site offers, and say it in every device's
        status: its list of devices, then what the folder the list names
        for each device held that takes updates offers, then the heads of
        the model each such device runs where it is the model its folder
        offers. What cannot be read is said, and nothing is offered
        meanwhile: with the reason when the site answered with a status,
        could not be reached, or gave no answer in time, and with none
        otherwise, as when what it answered cannot be read or is
        incomplete. The answer is the list, what each folder read offers,
        and what is said of the list, or else of the first folder that
        could not be read."""
        if UPDATE_SOURCE:
            devices, error = await self._read_site(DEVICES, read_devices)
            latest, errors = {}, {}
            for folder in self._folders(devices):
                offer, errors[folder] = await self._read_site(f"{folder}/{LATEST}", read_latest)
                if offer is not None:
                    latest[folder] = offer
            self.site_devices, self.latest_error, self.latest, self.folder_errors = devices, error, latest, errors
            await self.check_heads()
            await self.emit(self.status())
        return dict(devices=self.site_devices, latest=dict(self.latest),
                    error=self.latest_error or next((e for e in self.folder_errors.values() if e), None))

    async def _read_site(self, path: str, read) -> tuple:
        """One of the site's lists, at `path`, read by `read`: what it
        gives, and None, or None and what is said of it."""
        site = site_name(UPDATE_SOURCE)
        try:
            got = read(await fetch_image(f"{UPDATE_SOURCE.rstrip('/')}/{path}"))
        except Exception as e:                    # noqa: BLE001
            return None, say("lines", "source.unreadable", site=site,
                             reason=say("reasons", e.reason, **e.values)) if isinstance(e, SiteError) \
                else say("lines", "source.unreadable.plain", site=site)
        return got, None if got is not None else say("lines", "source.unreadable.plain", site=site)

    def _folders(self, devices: list | None) -> list:
        """The folders the site's list names for the devices held that take
        updates, each once, in the order they are held."""
        out = []
        for u in list(self.units.values()):
            entry = device_entry(devices, u.hardware()) if u.dev and u.dev.can("update") else None
            if entry is not None and entry["folder"] not in out:
                out.append(entry["folder"])
        return out

    async def check_heads(self) -> None:
        """Read the heads the site offers for each model a device held runs
        where it is the model its folder offers, as the site was last read,
        each model's once. A model whose list cannot be had offers none,
        and nothing is said: a model with no heads has no list. The status
        that says them is sent by the caller."""
        heads = {}
        for u in list(self.units.values()):
            model = u.offer()["model"] if u.dev and u.dev.can("update") else None
            if model is None or model in heads:
                continue
            try:
                heads[model] = read_heads(await fetch_image(f"{UPDATE_SOURCE.rstrip('/')}/model/{model}/{HEADS}"))
            except Exception:                         # noqa: BLE001
                heads[model] = []
        self.heads = heads

    async def emit(self, msg: dict):
        """Send `msg` to every page listening, as JSON the page can read,
        whatever a person's own experiment or a device's prediction put in
        it."""
        text = json.dumps(page_json(msg))
        for ws in list(self.clients):
            try:
                await ws.send_str(text)
            except Exception:
                self.clients.discard(ws)

    def shown(self):
        """The device the page shows, which the top of the status describes:
        the first connected of those still held, or None."""
        return next(iter(self.units.values()), None)

    @property
    def connected(self) -> bool:
        """Whether the shown device's link is up."""
        u = self.shown()
        return bool(u and u.connected)

    @property
    def running(self):
        """The experiment of the run going, the first one's when several go,
        or None."""
        self._prune()
        first = next(iter(self.runs.values()), None)
        return first.name if first else None

    def _prune(self):
        """A run whose task has ended is not going, whatever its bookkeeping
        says: belt and suspenders on top of execute()'s finally, so a run that
        went wrong can never hold its devices for good."""
        for k, r in list(self.runs.items()):
            if r.task is not None and r.task.done():
                del self.runs[k]

    async def flusher(self):
        while True:
            await asyncio.sleep(0.08)
            await self.flush_once()

    async def flush_once(self):
        """Each device's news since the last flush: whether another program
        listens, and its samples."""
        for u in list(self.units.values()):
            await u._note_listener()
            await u.flush()

    def _end_runs_without_flow(self, unit) -> tuple:
        """Stop each run that was handed `unit` and has no other device still
        sending, as a person's Stop does, and give back the experiments
        stopped and those that carry on."""
        ended, going = [], []
        for run in list(self.runs.values()):
            if not any(u is unit for u in run.units):
                continue
            if any(u is not unit and u.flowing for u in run.units):
                going.append(run.name)
            else:
                run.ctx.stop.set()
                ended.append(run.name)
        return ended, going

    def run_ctx(self, emit):
        """A run's context: the library's own."""
        return X.RunCtx(emit, None)

    # --- the devices on the air, and the ones a person picks -------------

    def devices(self) -> list:
        """What the scan heard, for the page: each device's own name,
        numbered by this host when two share one, and its address."""
        found = list(self.heard.values())
        labels = display_names(found)
        out = [dict(address=d.address, name=d.name or "", label=labels[d.address]) for d in found]
        return out

    async def _emit_devices(self):
        await self.emit({"type": "devices", "scanning": self.scanning, "devices": self.devices(),
                         "scan_errors": list(self.scan_errors)})

    def start_scan(self, seconds: float = 15.0):
        """Listen for devices in the background, listing each as it answers.
        Connects nothing."""
        if not self.scanning:
            self._scan_task = asyncio.create_task(self.scan(seconds))

    async def scan(self, seconds: float = 15.0):
        if self.scanning:
            return
        self._loop = asyncio.get_running_loop()
        self.heard = {}
        self.scan_errors = []
        self.scanning = True
        self._stop_scan = stop = asyncio.Event()
        await self._emit_devices()

        def heard(d) -> None:
            self.heard[d.address] = d
            self._loop.call_soon_threadsafe(lambda: asyncio.create_task(self._emit_devices()))
        try:
            await ble_scan(seconds, on_device=heard, stop=stop)
        except Exception as e:                           # noqa: BLE001
            self.scan_errors.append(f"the Bluetooth radio could not scan: {said(e)}")
        finally:
            self.scanning = False
            self._stop_scan = None
            await self._emit_devices()

    def _at(self, address):
        """The device held that was connected by `address`, or None."""
        return next((u for u in self.units.values() if address and u.address == address), None)

    async def connect(self, address: str):
        """Connect the device a person picked from the scan, and only it,
        beside any already connected.

        A device already connected is not connected twice, and one whose link
        dropped is connected again in its place. Nothing refuses a second
        device, and connecting while a run goes is allowed: a run never
        touches a device it was not handed.
        """
        if self.connecting:
            raise RuntimeError("a connection is already being made")
        bd = self.heard.get(address)
        if bd is None:
            raise RuntimeError("that device was not heard by the last scan: scan again and pick it from the list")
        held = self._at(address)
        if held is not None and held.connected:
            raise RuntimeError(f"{held.named} is already connected")
        # The radio stops listening before it connects.
        await self._quiet_scan()
        self._loop = asyncio.get_running_loop()
        self.connecting, self.connecting_to = True, address
        await self.emit(self.status())
        try:
            return await self._connect(bd, address)
        finally:
            self.connecting, self.connecting_to = False, None
            await self.emit(self.status())

    async def _connect(self, bd, address=None):
        dropped = self._at(address)
        if dropped is not None and not dropped.updating:
            # Its link dropped. That connection goes, and this one takes its
            # place. One taking an update stays listed, with its update's
            # state, until the new connection is made.
            await self._remove(dropped)
        await self.session.connect(bd)
        dev = self.session.devices[-1]
        twin = self.units.get(getattr(dev.info, "device_id", None))
        if twin is not None:
            if twin.connected:
                await self.session.disconnect(dev)
                raise RuntimeError(f"{twin.named} is already connected")
            await self._remove(twin)
        unit = self._hold(dev, address)
        # Whether it connected again during its update, which carries on
        # from here. An update pressed while the steps after the connection
        # run waits for them to end before it sends anything, so they run as
        # they do with no press, and start the stream.
        during = unit.updating
        unit.readying = asyncio.Event()
        try:
            return await self._ready(unit, dev, during)
        finally:
            unit.readying.set()
            unit.readying = None

    async def _ready(self, unit, dev, during: bool):
        """The steps after a device connects: bring it to a known state,
        date its clock, read what it is set to and what it runs, and start
        its stream, but for a device connected again during its update,
        `during`, which is left for its update."""
        await unit.quiesce()
        # A single TIME_SYNC leaves skew pinned at 1.0 and no error bar, so
        # the clock is calibrated over several here, and the session's
        # `resync_loop` keeps it fresh after.
        q = await dev.calibrate_clock()
        print(f"clock: {q['n_syncs']} syncs, skew {q['skew']:.9f}, "
              f"residual {q['residual_ms']:.3f} ms, "
              f"half-RTT <= {q['max_half_rtt_ms']:.2f} ms")
        # One loop keeps every device's clock map fresh: the session's own.
        if self._resync is None or self._resync.done():
            self._resync = asyncio.create_task(self.session.resync_loop())
        if self._levels is None or self._levels.done():
            self._levels = asyncio.create_task(self.read_levels())
        # Read the instrument's actual configuration NOW. Without this the hub
        # connects knowing nothing and reports every setting as unknown.
        await unit.refresh_config()
        # The model it runs, and what the update site offers, read again.
        await unit.read_model_id()
        if during and unit.updating:
            # Connected again during its update, which carries on from here:
            # its stream is not started, and nothing else is asked of it.
            unit.update.back()
            await self.emit(self.status())
            return dev
        await self.drop_contradicted_note(unit)
        if UPDATE_SOURCE and dev.can("update"):
            asyncio.get_running_loop().create_task(self.check_latest())
        # Lead-off detection is NOT enabled here: it is off until a person
        # turns it on.
        #
        # It works by passing a small current through every electrode, and it
        # is the only way a device can *know* an electrode is attached. That
        # current may distort the signal the electrodes measure, and on a
        # marginal electrode it can drive the input to a rail and flatten the
        # channel, so the person decides, and the page says what it costs.
        #
        # Left on by default, it would change the instrument's behavior under a
        # baseline recording made to characterize the instrument. Off by
        # default; checked on demand, or turned on deliberately.
        #
        # A connected, awake device is streaming. There is no control to start a
        # live view: one would change nothing on the device, only hide the picture.
        try:
            await unit.set_live(True)
        except Exception as e:
            # Said, naming the device, as the page says it on its own. A
            # device plugged in is in its own state now, and its live view
            # starts when the cable comes out.
            print(f"could not start the device's stream: {said(e)}")
            await self.emit({"type": "note", "device": unit.id,
                             "text": f"could not start the device's stream: {said(e)}"})
        return dev

    async def drop_contradicted_note(self, unit) -> None:
        """The note that a device's backup copy is unfinished, dropped where
        the device says otherwise. A device that connects with no update of
        it running, with a note for the firmware it runs, is asked for its
        boot information once, and an answer that the copy it does not run
        ran and confirmed itself, state 3, holding that firmware removes the
        note (protocol 1.4, section 34). Any other answer, an answer of
        eight bytes, none, or a refusal leaves the note as it is. A device
        before `OTHER_COPY_FROM` says nothing of that copy and is not asked,
        nor is a device with no such note, and none is ever called
        unfinished from its boot information."""
        firmware, mine = unit.firmware(), version_of(unit.firmware())
        if unit.updating or mine is None or mine < version_of(OTHER_COPY_FROM) \
                or not self.notes.unfinished(unit.id, firmware, keep=True):
            return
        try:
            boot = await unit.dev.boot_info()
        except Exception:                                # noqa: BLE001
            return
        if boot.other_state == 3 and boot.other_version == firmware:
            self.notes.clear(unit.id)

    async def _quiet_scan(self):
        """The scan stops listening before anything connects."""
        if self._stop_scan is not None:
            self._stop_scan.set()
        if self._scan_task is not None:
            await asyncio.gather(self._scan_task, return_exceptions=True)

    async def _hear(self, address, seconds: float) -> bool:
        """Listen for the device at `address`, as the scan listens, for at
        most `seconds`, and keep it among what was heard once it answers, so
        it is connected by the scan's own entry. Whether it answered."""
        if not address:
            return False
        stop = asyncio.Event()

        def heard(d) -> None:
            if d.address == address:
                self.heard[address] = d
                stop.set()
        try:
            await ble_scan(seconds, on_device=heard, stop=stop)
        except Exception:                            # noqa: BLE001
            return False
        return stop.is_set()

    def _hold(self, dev, address=None) -> Unit:
        """Hold a device the session connected: what this program keeps
        about it, its callbacks, and its place among the devices held."""
        unit = Unit(self, dev, address)
        dev._on_disconnect = unit._on_disconnect
        dev.on_sample = unit.on_sample
        dev.on_packet = unit.on_packet
        dev.on_prediction = unit.on_prediction
        dev.on_usb_stop = unit._on_usb_stop
        self.units[unit.id] = unit
        return unit

    async def disconnect(self, unit):
        """Let one device go, deliberately, while the others carry on.

        The counterpart to connect(). One BLE client at a time is the
        instrument's contract, so this is how a user hands the device to another
        tool without stopping the program. The page asks before it lets go, and
        a run the device was handed refuses it.
        """
        if unit.running:
            raise RuntimeError(f"{unit.running} is running")
        # An update of it ends here, with nothing more sent and nothing said.
        flow = self.updates.pop(unit.id, None)
        if flow is not None and flow.running:
            flow.cancel()
        await self._remove(unit)
        await self.emit(self.status())

    async def _remove(self, unit):
        """Take a device out of the session, and out of what is held."""
        unit.released = True
        unit.live = False
        if self.units.get(unit.id) is unit:
            del self.units[unit.id]
        try:
            await self.session.disconnect(unit.dev)
        except Exception:
            pass
        if not self.units and self._resync is not None:
            self._resync.cancel()
            self._resync = None
        if not self.units and self._levels is not None:
            self._levels.cancel()
            self._levels = None

    async def read_levels(self) -> None:
        """Read the status of each connected device every `BATTERY_READ_S`,
        for the battery level it reports, and send the status when a level
        changed. A device taking an update, from the press to its end, is
        not read, so nothing but the update reaches it, and neither is a
        device that records, so nothing is added to a recording, nor one
        plugged in, whose status is read every second already."""
        while True:
            await asyncio.sleep(BATTERY_READ_S)
            changed = False
            for u in list(self.units.values()):
                read = getattr(u.dev, "read_status", None)
                if not callable(read) or not u.connected or u.updating or u.run is not None or u.plugged:
                    continue
                level = u.battery_percent()
                try:
                    await read()
                except Exception:                        # noqa: BLE001
                    continue
                changed = changed or u.battery_percent() != level
            if changed:
                await self.emit(self.status())

    # --- runs ---------------------------------------------------------------

    async def begin(self, name: str, params: dict, tier: str, overrides: dict,
                    placement: dict | None = None, units=None, setup=None) -> Run:
        """Read each device's setup *inside the request*, so a refusal reaches
        the browser.

        The devices are the run's from here on, so nothing changes their
        settings while they are read or recorded. If this raises, the run
        never started and holds nothing. `setup` is each device's own, by its
        id: who wears it, and where it sits, in place of `placement`.
        """
        spec = X.REGISTRY[name]
        units = list(units) if units is not None else [u for u in self.units.values() if u.connected]
        if not units:
            raise RuntimeError(f"The link to the device is down. Press {link_action(False)}.")
        # The stream is NOT stopped here. A connected device streams, the trace
        # draws whatever arrives, and a run only decides whether those samples
        # are also written to disk.
        run = Run(self, name, params, units)
        self.runs[run.id] = run
        try:
            for u in units:
                own = (setup or {}).get(u.id) or {}
                run.cfgs.append(await u.prepare_run(spec, params, tier, overrides,
                                                    own.get("placement", placement),
                                                    own.get("subject_id")))
        except Exception as e:
            if self.runs.get(run.id) is run:
                del self.runs[run.id]
            # The run never armed, so the stream is the live view's again. A refused run
            # must not leave the operator staring at a dead trace: the device is
            # still connected and still streaming, and the picture must say so.
            for u in units:
                try:
                    await u.set_live(True)
                except Exception:
                    pass
            await self.emit(run.message({"type": "error", "text": said(e)}))
            await self.emit(self.status())
            raise
        # What the run's context says the instrument was is the first
        # device's, as the library reads it.
        run.ctx.cfg = dict(run.cfgs[0])
        return run

    async def start_run(self, name: str, params: dict, tier: str = "basic",
                        overrides: dict | None = None, placement: dict | None = None,
                        units=None, setup=None) -> Run:
        """Begin a run, and set it going."""
        run = await self.begin(name, params, tier, overrides or {}, placement, units, setup)
        run.task = asyncio.create_task(self.execute(run))
        return run

    async def execute(self, run: Run):
        # EVERYTHING is inside the try, so the run is let go no matter where it
        # fails, including the first emit. A run not let go would keep its
        # devices, and each later run on them would be refused with
        # "<name> is running".
        try:
            await self.emit(run.message({
                "type": "started", "name": run.name, "params": run.params,
                "cfg": run.cfgs[0], "cfgs": {u.id: c for u, c in zip(run.units, run.cfgs)}}))
            labels = await self.session.run(run.name, run.params, run.say, cfgs=run.cfgs,
                                            ctx=run.ctx, devices=[u.dev for u in run.units])
            await self.emit(run.message({"type": "done", "name": run.name, "labels": labels}))
        except Exception as e:
            traceback.print_exc()
            await self.emit(run.message({"type": "error", "text": said(e)}))
        finally:
            if self.runs.get(run.id) is run:
                del self.runs[run.id]
            for u in run.units:
                if self.units.get(u.id) is not u:
                    continue                     # let go while the run went
                try:
                    await u.refresh_config()
                except Exception:
                    pass
                # The run is over. Hand the stream back to the live trace.
                try:
                    await u.set_live(True)
                except Exception:
                    pass
            await self.emit(self.status())

    def status(self) -> dict:
        """The program's state. At the top, the device the page shows, which
        is the first connected, and the run going. In
        `linked`, every device connected, each with its own state, in
        `runs` every run going with its devices, what `--load` loaded, and
        in `program` the Command Center's own update."""
        self._prune()
        u = self.shown()
        connected = bool(u and u.connected)
        return dict(type="status", connected=connected,
                    connecting=self.connecting,
                    scanning=self.scanning, devices=self.devices(),
                    scan_errors=list(self.scan_errors),
                    another_listener=bool(u and u.another_listener()),
                    link_action=link_action(connected),
                    device=u.dev.name if u else None,
                    fw=u.firmware() if connected else None,
                    running=self.running, live=bool(u and u.live),
                    state=(u.state_name() if u else
                           "connecting" if self.connecting else "disconnected"),
                    actual=u.actual_state() if u else Unit._reported({}),
                    caps=u.capabilities() if u else {},
                    contact_detection=u.contact_detection() if u else "unknown",
                    prediction=u.prediction if u else None,
                    embeddings=u._embeddings_status() if u else None,
                    config_err=u._cfg_err if u else None,
                    linked=[x.status() for x in self.units.values()],
                    runs=[r.describe() for r in self.runs.values()],
                    loaded=list(self.loaded), load_errors=list(self.load_errors),
                    program=self.program_status())


hub = Hub()


async def body_of(r) -> dict:
    """The request's JSON object, or a refusal.

    A missing field or a body that is not JSON is the caller's mistake and
    should read as one. Letting it raise out of a handler turns it into a
    server error and a stack trace in the log, which says the server broke
    when it did not.
    """
    try:
        body = await r.json()
    except web.HTTPException:
        raise
    except Exception:
        raise web.HTTPBadRequest(text="this route takes a JSON object")
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="this route takes a JSON object")
    return body


async def body_or_nothing(r) -> dict:
    """The request's JSON object, or an empty one for a request with no body,
    for the routes whose body is optional."""
    if not getattr(r, "body_exists", True):
        return {}
    return await body_of(r)


def field(body: dict, name: str):
    """One required field, refused by name when it is not there."""
    if name not in body:
        raise web.HTTPBadRequest(text=f"{name} is required")
    return body[name]


def _query(r) -> dict:
    """A GET request's query, where a device is named."""
    return getattr(r, "query", None) or {}


def _listing(units) -> str:
    """The devices held, as a message names them: each one's id and name."""
    return ", ".join(f"{u.id} ({u.dev.name}{'' if u.connected else ', its link down'})"
                     for u in units)


def unit_for(name, *, during_update=False):
    """The device a request names in `device`, by its id, or when it names
    none the one device connected, or None with none connected. Naming none
    while several are connected is refused, saying which are. A device
    taking an update refuses every request but Disconnect, which passes
    `during_update`."""
    held = list(hub.units.values())
    if name is not None:
        if not isinstance(name, str) or not name:
            raise web.HTTPBadRequest(text="device is the id of a connected device")
        u = hub.units.get(name)
        if u is None:
            raise web.HTTPConflict(text=f"{name} is not connected. " + (
                f"Connected: {_listing(held)}." if held else "No device is connected."))
    elif len(held) > 1:
        raise web.HTTPBadRequest(
            text=f"{len(held)} devices are connected, so name one in device: {_listing(held)}")
    else:
        u = held[0] if held else None
    if u is not None and u.updating and not during_update:
        raise web.HTTPConflict(text=u.held_back())
    return u


def _runs_listing(runs) -> str:
    return ", ".join(f"{r.id} ({r.name} on {', '.join(r.devices)})" for r in runs)


def run_for(name):
    """The run a request names in `run`, or when it names none the one run
    going, or None. Naming none while several go is refused, saying which
    do. A run named that is not going is None."""
    hub._prune()
    if name is not None:
        if not isinstance(name, str) or not name:
            raise web.HTTPBadRequest(text="run is the id of a run going")
        return hub.runs.get(name)
    runs = list(hub.runs.values())
    if len(runs) > 1:
        raise web.HTTPBadRequest(
            text=f"{len(runs)} runs are going, so name one in run: {_runs_listing(runs)}")
    return runs[0] if runs else None


async def api_experiments(_r):
    """Every experiment registered, as JSON the page can read, whatever
    limit a person's own declares."""
    return web.json_response(page_json([dict(name=v["name"], doc=v.get("doc", ""),
                                             params=v.get("params", []),
                                             enforced=v.get("enforced", {}),
                                             prereg=v.get("prereg", {}))
                                        for v in X.REGISTRY.values()]))


async def api_analyses(_r):
    """Every analysis registered, with `several` saying whether it takes the
    selected recordings together, once, rather than one at a time, as JSON
    the page can read, whatever limit a person's own declares."""
    return web.json_response(page_json([dict(name=k, doc=v.get("doc", ""),
                                             needs_events=v.get("needs_events", False),
                                             params=v.get("params", []),
                                             several=bool(v.get("several", False)))
                                        for k, v in A.ANALYSES.items()]))


async def api_captures(_r):
    """Every recording, its manifest as it was read, as JSON the page can
    read."""
    return web.json_response(page_json(await asyncio.to_thread(A.list_captures)))


async def api_status(_r):
    """The program's status, as JSON the page can read, whatever a device's
    prediction put in it."""
    return web.json_response(page_json(hub.status()))


async def api_positions(_r):
    """Where a device can sit, from the library: every position of the 10-10
    system in head order, then "other", and every region a person may name
    in place of what was measured under a position."""
    return web.json_response(dict(positions=PL.positions(),
                                  regions=list(PL.REGIONS.values())))


async def api_regions(r):
    """What is under one position, from the library, as measured."""
    try:
        return web.json_response(PL.regions_under(r.match_info["position"]))
    except PL.PlacementError as e:
        raise web.HTTPBadRequest(text=said(e))


def _run_units(names) -> list:
    """The devices a run records from: those `devices` names, by id, in its
    order, or every device whose link is up when it names none."""
    if names is None:
        units = [u for u in hub.units.values() if u.connected]
    else:
        if isinstance(names, str):
            names = [names]
        if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
            raise web.HTTPBadRequest(text="devices is a list of connected devices' ids")
        if not names:
            raise web.HTTPBadRequest(
                text="devices names no device: leave it out to record from every device connected")
        for i, n in enumerate(names):
            if n in names[:i]:
                raise web.HTTPBadRequest(text=f"devices names {n} twice")
        units = [unit_for(n) for n in names]
        if not any(u.connected for u in units):
            units = []
    if not units:
        raise web.HTTPConflict(
            text=f"The link to the device is down. Press {link_action(False)}.")
    return units


def _setup_of(setup, units) -> dict:
    """Each device's own setup, by its id, as the run takes it: who wears it
    and where it sits, refused by name when it is not so written."""
    if setup is None:
        return {}
    if not isinstance(setup, dict):
        raise web.HTTPBadRequest(text="setup maps a device's id to its own setup")
    ids = [u.id for u in units]
    for device, own in setup.items():
        if device not in ids:
            raise web.HTTPBadRequest(text=f"setup names {device}, which this run does not record from")
        if not isinstance(own, dict):
            raise web.HTTPBadRequest(text=f"the setup of {device} is an object of {' and '.join(SETUP_KEYS)}")
        other = sorted(k for k in own if k not in SETUP_KEYS)
        if other:
            raise web.HTTPBadRequest(
                text=f"a device's setup takes {' and '.join(SETUP_KEYS)}, not {', '.join(other)}")
        if own.get("subject_id") is not None and not isinstance(own["subject_id"], str):
            raise web.HTTPBadRequest(text=f"the subject_id of {device} is text")
        if own.get("placement") is not None and not isinstance(own["placement"], dict):
            raise web.HTTPBadRequest(
                text=f"the placement of {device} is an object of position, note and over")
    return setup


async def api_run(r):
    """Start a run, or explain in structured form why it may not start.

    A run records at the instrument's CURRENT settings and never changes them,
    so there is no "this protocol needs a different setting" negotiation. The
    only refusals are structural: the enforced mechanism (unsafe precondition),
    an unknown experiment, a device that is not connected, and the library's
    own refusal of a device another run is recording now.

    `devices` names the devices by id, every device connected when left out,
    and `setup` is each one's own: who wears it and where it sits. Several
    runs may go at once on different devices, each answered with its own id.
    """
    body = await body_of(r)
    name = field(body, "name")
    if name not in X.REGISTRY:
        raise web.HTTPBadRequest(text=f"unknown experiment {name}")
    units = _run_units(body.get("devices"))
    setup = _setup_of(body.get("setup"), units)
    # The library refuses a device another step or run is recording now,
    # since a second recording would restart its count in the middle of the
    # first. Asked here, in the library's own words, so the refusal reaches
    # the browser, with the run that has the device.
    for u in units:
        try:
            X._refuse([u.dev])
        except RuntimeError as e:
            raise web.HTTPConflict(text=f"{u.running} is running: {said(e)}" if u.running else said(e))
        # The Command Center sends a device taking an update nothing else
        # until the update ends.
        if u.updating:
            raise web.HTTPConflict(text=u.held_back())

    tier = body.get("tier", "basic")
    if tier not in I.TIERS:
        raise web.HTTPBadRequest(text=f"the level is {_either(I.TIERS)}, not \"{tier}\"")
    params = dict(body.get("params", {}))
    if body.get("consent"):
        params["consent"] = body["consent"]

    try:
        run = await hub.start_run(name, params, tier, body.get("overrides") or {},
                                  body.get("placement"), units, setup)
    except I.EnforcedViolation as e:
        return web.json_response({"error": "enforced", "text": said(e)},
                                 status=403)
    except Exception as e:
        raise web.HTTPConflict(text=said(e))
    return web.json_response({"ok": True, "cfg": _jsonable_cfg(run.cfgs[0]),
                              "run": run.id, "devices": run.devices,
                              "cfgs": {u.id: _jsonable_cfg(c) for u, c in zip(run.units, run.cfgs)}})


def _jsonable_cfg(cfg: dict) -> dict:
    return json.loads(json.dumps(cfg, default=str))


async def api_tone(r):
    body = await body_of(r)
    # The cue text is handed to the player as one argv element, so nothing
    # ever parses it as a command. What does still parse it is an option
    # reader: a value beginning with a hyphen is taken for a flag rather than
    # for words to say, and the cue silently does something other than cue.
    text = str(body.get("text", "Test cue"))
    if text.startswith("-"):
        raise web.HTTPBadRequest(text="a cue cannot start with a hyphen")
    audio.play(body.get("tone", "none"), text)
    return web.json_response(audio.available())


async def api_live(r):
    body = await body_of(r)
    u = unit_for(body.get("device"))
    try:
        if u is not None:
            await u.set_live(bool(body.get("on")))
    except Exception as e:
        raise web.HTTPConflict(text=said(e))
    await hub.emit(hub.status())
    return web.json_response({"live": bool(u and u.live)})


async def api_config(r):
    """Change settings the device declared.

    The body's keys are control names from `caps.controls`, and a name this
    application has no setter for is refused by name rather than accepted and
    dropped. `device` names the device, and is not a setting. The answer
    carries the program's status, as JSON the page can read, whatever a
    device's prediction put in it.
    """
    settings = dict(await body_of(r))
    u = unit_for(settings.pop("device", None))
    try:
        if u is None:
            raise RuntimeError("the link to the device is down")
        applied = await u.configure(settings)
    except Exception as e:
        raise web.HTTPConflict(text=said(e))
    return web.json_response(page_json({"applied": applied, "status": hub.status()}))


async def api_model(r):
    """The device's model and its head slots, or that it has none."""
    u = unit_for(_query(r).get("device"))
    if u is None:
        return web.json_response(dict(supported=False))
    try:
        return web.json_response(await u.model())
    except Exception as e:
        raise web.HTTPConflict(text=said(e))


async def api_select_head(r):
    body = await body_of(r)
    if body.get("slot") is None:
        raise web.HTTPBadRequest(text="no slot given")
    u = unit_for(body.get("device"))
    try:
        if u is None:
            raise RuntimeError("the link to the device is down")
        return web.json_response(await u.select_head(int(body["slot"])))
    except Exception as e:
        raise web.HTTPConflict(text=said(e))


async def api_predictions(r):
    body = await body_of(r)
    u = unit_for(body.get("device"))
    try:
        if u is None:
            raise RuntimeError("the link to the device is down")
        return web.json_response(await u.set_predictions(bool(body.get("on"))))
    except Exception as e:
        raise web.HTTPConflict(text=said(e))


def _linked(u):
    """`u`, or the refusal every route gives a link that is down."""
    if u is None or not u.connected:
        raise web.HTTPConflict(text="The link to the device is down.")
    return u


async def api_identify(r):
    """Blink the light on a connected device for a few seconds."""
    body = await body_of(r)
    u = _linked(unit_for(body.get("device")))
    seconds = body.get("seconds", 5)
    try:
        seconds = int(seconds)
        if not 0 <= seconds <= P.IDENTIFY_MAX_SECONDS:
            raise ValueError
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(text=f"seconds is a whole number from 0 to {P.IDENTIFY_MAX_SECONDS}")
    try:
        return web.json_response(await u.identify(seconds))
    except Exception as e:
        raise web.HTTPConflict(text=said(e))


async def api_registers(r):
    """The converter's registers, raw and in words, for debugging."""
    u = _linked(unit_for(_query(r).get("device")))
    try:
        u._busy()
    except RuntimeError as e:
        raise web.HTTPConflict(text=said(e))
    try:
        return web.json_response(await u.registers())
    except Exception as e:
        raise web.HTTPConflict(text=said(e))


async def api_embeddings(r):
    """Collect whole windows of the encoder's output from the device's stream."""
    body = await body_of(r)
    u = _linked(unit_for(body.get("device")))
    try:
        return web.json_response(await u.collect_embeddings(body.get("windows", 1), str(body.get("form", "window"))))
    except Exception as e:
        raise web.HTTPConflict(text=said(e))


async def answered(act):
    """What a device answered, or why not, in the library's words. A device
    that does not claim what was asked is refused before anything is sent."""
    try:
        return web.json_response(await act)
    except web.HTTPException:
        raise
    except Exception as e:
        raise web.HTTPConflict(text=said(e))


async def api_battery(r):
    """What a device's battery is doing, on a device that measures it."""
    u = _linked(unit_for(_query(r).get("device")))
    return await answered(u.battery())


async def api_boot_info(r):
    """Which firmware slot a device started from, why, and whether the image
    there has confirmed itself."""
    u = _linked(unit_for(_query(r).get("device")))
    return await answered(u.boot_info())


async def api_clear_bonds(r):
    """Have a device forget every computer paired with it but this one."""
    body = await body_or_nothing(r)
    u = _linked(unit_for(body.get("device")))
    return await answered(u.clear_bonds())


async def api_prediction_input(r):
    """What a device's model reads, and the sources a host may point it at."""
    u = _linked(unit_for(_query(r).get("device")))
    return await answered(u.prediction_input())


async def api_set_prediction_input(r):
    """Point a device's model at the stream, the natural signal, or a chain
    of its own, without touching the stream."""
    body = await body_of(r)
    u = _linked(unit_for(body.get("device")))
    return await answered(u.set_prediction_input(field(body, "source"), body.get("chain")))


async def api_bias_diagnostic(r):
    """The bias output a device measured, for the Advanced lens."""
    u = _linked(unit_for(_query(r).get("device")))
    return await answered(u.bias_diagnostic())


async def api_pipeline_catalog(r):
    """The stage kinds a device runs, from its own catalog, for the Advanced
    lens."""
    u = _linked(unit_for(_query(r).get("device")))
    return await answered(u.pipeline_catalog())


async def api_update_start(r):
    """One press: `what` is "firmware", which runs what remains of the
    firmware's update, both of the device's copies or the one whose
    update is unfinished, or "model", which changes or installs the model,
    and is refused on a device that runs firmware older than
    `MODEL_FIRMWARE`, in the words its Update section shows: the firmware
    to update to where the site offers it, and that no update is offered
    where it does not. A device the update site offers nothing is refused
    in the words its Update section shows. It runs to its end without
    another press, and the device's status says each step."""
    body = await body_of(r)
    what = field(body, "what")
    u = _linked(unit_for(body.get("device")))
    try:
        if not u.dev.can("update"):
            raise RuntimeError("this device does not accept updates: it does not claim the update capability")
        if what not in ("firmware", "model"):
            raise web.HTTPBadRequest(text=f"an update is of the firmware or the model's weights, not \"{what}\"")
        if not UPDATE_SOURCE:
            raise RuntimeError(NO_UPDATE_SOURCE)
        if u.running:
            raise RuntimeError(f"{u.running} is running")
        offer = u.offer()
        if offer["offered"] is False:
            raise RuntimeError(say("lines", "none.offered"))
        latest = offer["latest"]
        if latest is None:
            # As the Update section says it: being read until a read ends,
            # and could not be read once the last read did not succeed.
            raise RuntimeError(say("lines", "source.unreadable.plain" if offer["error"] else "source.reading",
                                   site=site_name(UPDATE_SOURCE)))
        status = u._update_status()
        if what == "firmware" and status["firmware"] not in ("available", "unfinished"):
            raise RuntimeError(f"the device already runs firmware {u.firmware()}, and the newest "
                               f"{site_name(UPDATE_SOURCE)} offers is {latest['firmware']}")
        if what == "model" and status["model"] is None:
            raise RuntimeError("this device does not run a model: it does not claim the model capability")
        if what == "model" and model_waits(u.firmware()):
            # As the Update section says it: the firmware the model waits on
            # is named only where the site offers the device a firmware of
            # at least that version.
            offered = version_of(latest["firmware"])
            raise RuntimeError(say("lines", "model.firmware", needs=MODEL_FIRMWARE)
                               if offered is not None and offered >= version_of(MODEL_FIRMWARE)
                               else say("lines", "none.offered"))
    except web.HTTPException:
        raise
    except Exception as e:
        raise web.HTTPConflict(text=said(e))
    flow = Update(hub, u, what)
    hub.updates[u.id] = flow
    flow.start()
    await hub.emit(hub.status())
    return web.json_response(u._update_status())


async def api_update_check(r):
    """Read again what the update site offers, and ask each device whose
    model is not known which model it runs."""
    for u in list(hub.units.values()):
        if u.connected and u.model_runs is None and not u.updating:
            await u.read_model_id()
    return web.json_response(await hub.check_latest())


async def api_program_update(_r):
    """Update now: install the newer Command Center offered. Refused while a
    run is recording or a device is taking an update, in words, and with
    no words when none is offered. Otherwise the status says from here on
    that it is being installed, and the program hands over to its updater
    and ends. Answers the program's part of the status."""
    newest = hub.program_offer()
    if newest is None:
        raise web.HTTPConflict(text="")
    held = hub.program_held()
    if held:
        raise web.HTTPConflict(text=held)
    hub.program_updating = newest["program"]
    hub._handing_over = asyncio.get_running_loop().create_task(hub.hand_over(newest))
    return web.json_response(hub.program_status())


async def api_program_later(_r):
    """Later: put the offer of a newer Command Center away until the
    program is next started. Answers the program's part of the status."""
    hub.program_later = True
    await hub.emit(hub.status())
    return web.json_response(hub.program_status())


HEX16 = re.compile(r"[0-9a-fA-F]{16}")

#: The words every refusal of the library's `train_head` holds where the
#: embeddings it is given do not determine one head.
UNDETERMINED = "do not determine one head"
#: Why no head was trained where the windows do not vary enough to
#: determine one: all of them, or those left once a block of them is held
#: out to score the head, in the words the library's head_training gives.
NOT_DETERMINED = "the windows kept do not vary enough to determine a head, so no head was trained"
NOT_DETERMINED_HELD_OUT = ("the windows kept determine a head, but with a block of them held out to score it, the "
                           "rest do not vary enough to determine one, so no head was trained")


def train_from(training) -> dict:
    """A head trained on a labeled embeddings file, in the layout the
    library's head_training writes beside a recording, with its held-out
    score, or why there is none, as head_training trains and scores one:
    the head from `model.train_head` first, then its score from
    `model.blocked_folds`. Windows too few for an embedding's values, or
    that do not vary enough to determine a head, all of them or those left
    once a block is held out, are said so in plain words, and any other
    refusal in the library's, said plainly."""
    def bad(what):
        return ValueError(f"this is not training data: {what}")
    if not isinstance(training, dict) or not isinstance(training.get("windows"), list):
        raise bad("it has no list of windows")
    windows = training["windows"]
    if not all(isinstance(w, dict) and "label" in w and "embedding" in w for w in windows):
        raise bad("every window has a label and an embedding")
    rows = [w["embedding"] for w in windows]
    labels = [w["label"] for w in windows]
    number = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
    if not all(isinstance(e, list) and e and all(map(number, e)) for e in rows) \
            or len({len(e) for e in rows}) > 1:
        raise bad("every window's embedding is a list of numbers, as many in each")
    encoder = training.get("encoderId") or None
    if encoder is not None and not (isinstance(encoder, str) and HEX16.fullmatch(encoder)):
        raise bad("an encoder id is eight bytes, sixteen hex digits")
    name = training["name"] if isinstance(training.get("name"), str) else ""
    out = dict(head=None, score=None, no_head=None, name=name, windows=len(rows), encoder_id=encoder)
    if not rows:
        out["no_head"] = "the file holds no windows, so no head was trained"
    elif any(isinstance(y, bool) or y not in (0, 1) for y in labels):
        out["no_head"] = "a window's label is 0 or 1, and some in this file are neither"
    elif 0 not in labels or 1 not in labels:
        out["no_head"] = (f"every window in the file is labeled {int(labels[0])}, and a head that tells "
                          "two states apart needs both")
    elif len(rows) <= len(rows[0]):
        out["no_head"] = (f"the file holds {len(rows)} windows, and a head for an embedding of {len(rows[0])} "
                          f"values needs more than {len(rows[0])}")
    else:
        try:
            head = M.train_head(rows, labels, name=name, encoder_id=encoder)
        except ValueError as e:
            out["no_head"] = NOT_DETERMINED if UNDETERMINED in str(e) else f"no head was trained: {said(e)}"
            return out
        try:
            score = M.blocked_folds(rows, labels, encoder_id=encoder)
        except ValueError as e:
            out["no_head"] = NOT_DETERMINED_HELD_OUT if UNDETERMINED in str(e) else f"no head was trained: {said(e)}"
            return out
        out.update(head=head.hex(), score=score)
    return out


async def api_head_upload(r):
    """Put a head on the device: one trained here, or a file trained
    elsewhere, as hex, in a slot that is the person's."""
    body = await body_of(r)
    u = _linked(unit_for(body.get("device")))
    try:
        blob = bytes.fromhex(str(field(body, "head")))
    except ValueError:
        blob = b""
    if not blob:
        raise web.HTTPBadRequest(text="the head is a head file's bytes, as hex")
    try:
        slot = int(field(body, "slot"))
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(text="the slot is a whole number")
    try:
        return web.json_response(await u.upload_head(blob, slot, bool(body.get("select"))))
    except Exception as e:
        raise web.HTTPConflict(text=said(e))


async def api_head_fetch(r):
    """Fetch a head the update site offers for the model a device runs, by
    its `name`, and answer its name, what it gives, its file and its bytes
    as hex, which go in a slot through `/api/heads/upload` exactly as a
    head file a person chose goes. Nothing reaches the device."""
    body = await body_of(r)
    name = field(body, "name")
    u = _linked(unit_for(body.get("device")))
    return await answered(u.fetch_head(name))


async def api_head_remove(r):
    """Erase the head in one of the person's slots."""
    body = await body_of(r)
    u = _linked(unit_for(body.get("device")))
    try:
        slot = int(field(body, "slot"))
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(text="the slot is a whole number")
    try:
        return web.json_response(await u.remove_head(slot))
    except Exception as e:
        raise web.HTTPConflict(text=said(e))


async def api_head_train(r):
    """Train a head from a labeled embeddings file, and score it on windows
    it never trained on. Nothing reaches the device: uploading is its own
    step, in a slot the person chooses."""
    body = await body_of(r)
    try:
        return web.json_response(await asyncio.to_thread(train_from, field(body, "training")))
    except ValueError as e:
        raise web.HTTPBadRequest(text=said(e))


async def api_training(r):
    """A recording's training data, the file head_training wrote beside it,
    sent to the browser to keep or to train from again."""
    label = r.match_info["label"]
    if not _safe_label(label):
        raise web.HTTPBadRequest(text="a label is one name, not a path")
    path = pathlib.Path(A.CAPTURES) / f"{label}.training.json"
    if not path.exists():
        raise web.HTTPNotFound(text=f"{label} has no training data")
    return web.FileResponse(path, headers={
        "Content-Disposition": f'attachment; filename="{label}.training.json"'})


async def api_disconnect(r):
    """Let one device go: the one `device` names, or the one connected. The
    answer is the program's status, as JSON the page can read, whatever a
    device's prediction put in it."""
    body = await body_or_nothing(r)
    u = unit_for(body.get("device"), during_update=True)
    try:
        if u is None:
            await hub.emit(hub.status())
        else:
            await hub.disconnect(u)
    except Exception as e:
        raise web.HTTPConflict(text=said(e))
    return web.json_response(page_json(hub.status()))


#: Every file of a recording: its samples, its manifest, its events, its
#: checksum, a controller's input, which the library keeps in a file of its
#: own beside the recording, and a head's training data, which head training
#: writes beside it. Delete removes each one there is.
RECORDING_FILES = (".npz", ".meta.json", ".events.json", ".sha256", ".inputs.npz", ".training.json")


async def api_delete(r):
    """Delete a recording and everything that belongs to it.

    Delete means delete. Captures are written read-only so nothing edits them
    in place, but that is tamper-evidence, not a reason to keep a spoiled run
    forever: a botched recording left in the corpus reads as valid to every
    later analysis.
    """
    body = await body_of(r)
    labels = body.get("labels") or []
    removed, errors = [], []
    for label in labels:
        if not _safe_label(label):
            errors.append(f"{label}: refused")
            continue
        gone = []
        for ext in RECORDING_FILES:
            p = A.CAPTURES / f"{label}{ext}"
            try:
                if p.exists():
                    p.unlink()
                    gone.append(ext)
            except Exception as e:
                errors.append(f"{label}{ext}: {said(e)}")
        if gone:
            removed.append(dict(label=label, files=gone))
        else:
            errors.append(f"{label}: nothing to delete")
    if removed:
        await hub.emit({"type": "note",
                        "text": "deleted " + ", ".join(r["label"] for r in removed)})
    return web.json_response({"deleted": removed, "errors": errors})


# Every export goes through the library's exporter. This application writes no
# file format of its own: a second writer is a second set of rules about what a
# capture means, and the two would drift.
EXPORTS = HERE / "exports"


async def api_formats(_r):
    """The formats the library writes. The page offers these and no others, so
    a format added there appears here without an edit."""
    return web.json_response([dict(name=f, suffix=EXPORT.SUFFIX[f])
                              for f in EXPORT.FORMATS])


async def api_export(r):
    """Write selected captures out, and report what each one cost.

    The exporter measures whether a format returned this capture's samples to
    the count they were recorded at, per file, so the summary states a fact
    about this export rather than a claim about the format.
    """
    body = await body_of(r)
    labels = body.get("labels") or []
    fmt = str(body.get("format") or "").strip().lower()
    if not labels:
        raise web.HTTPBadRequest(text="no recordings selected")
    if fmt not in EXPORT.FORMATS:
        raise web.HTTPBadRequest(
            text=f"unknown format \"{fmt}\". The formats are {_either(EXPORT.FORMATS)}")
    EXPORTS.mkdir(exist_ok=True)
    out, errs = [], []
    for label in labels:
        if not _safe_label(label):
            errs.append(f"{label}: refused")
            continue
        try:
            out.append(await asyncio.to_thread(
                EXPORT.export, label, fmt, EXPORTS))
        except Exception as e:
            errs.append(f"{label}: {said(e)}")
    if not out:
        raise web.HTTPBadRequest(text="; ".join(errs))
    return web.json_response({"exported": out, "errors": errs})


def _safe_label(label: str) -> bool:
    """A label names one capture, so it is one path component and never a
    path. This is the only thing standing between a label and the filesystem."""
    return isinstance(label, str) and bool(label) and "/" not in label \
        and "\\" not in label and not label.startswith(".")


async def api_contact_check(r):
    """Check electrode contact once, on demand. The current is on only for the
    duration of the check. A device whose profile says it cannot check
    contact is answered with the profile's sentence, and nothing is sent."""
    body = await body_or_nothing(r)
    u = _linked(unit_for(body.get("device")))
    if not u.dev.can("leadoff"):
        raise web.HTTPConflict(
            text="this device does not detect lead-off, so contact cannot be "
                 "checked")
    refused = u.cannot_check_contact()
    if refused is not None:
        raise web.HTTPConflict(text=refused)
    try:
        u._busy()
    except RuntimeError as e:
        raise web.HTTPConflict(text=said(e))
    try:
        return web.json_response(await u.check_contact())
    except Exception as e:
        raise web.HTTPConflict(text=said(e))


async def api_download(r):
    """Send an exported file to the browser.

    A file written only into a folder on the server reaches a person only when
    the server is the person's own computer. Hosted, the person has no
    filesystem there, so the file is sent to the browser to download.
    """
    label, fmt = r.match_info["label"], r.match_info["fmt"]
    if fmt not in EXPORT.FORMATS:
        raise web.HTTPBadRequest(text=f"unknown format \"{fmt}\"")
    if not _safe_label(label):
        raise web.HTTPBadRequest(text="a label is one name, not a path")
    name = f"{label}{EXPORT.SUFFIX[fmt]}"
    path = EXPORTS / name
    if not path.exists():
        raise web.HTTPNotFound(text=f"{name} has not been produced")
    return web.FileResponse(path, headers={
        "Content-Disposition": f'attachment; filename="{name}"'})


async def api_scan(_r):
    """Start listening for devices. They reach the page as they answer."""
    hub.start_scan()
    return web.json_response(dict(scanning=True, devices=hub.devices()))


async def api_connect(r):
    """Connect the one device the person picked, beside any connected. The
    answer is the program's status, as JSON the page can read, whatever a
    device's prediction put in it."""
    body = await body_of(r)
    try:
        await hub.connect(str(body.get("address", "")))
    except Exception as e:
        raise web.HTTPConflict(text=said(e))
    return web.json_response(page_json(hub.status()))


async def api_stop(r):
    """Stop the run `run` names, or the one going. Every step of it ends, and
    what it recorded is kept."""
    body = await body_or_nothing(r)
    name = body.get("run")
    run = run_for(name)
    if run is None:
        return web.json_response({"ok": False, "reason": f"no run {name} is going"
                                  if name is not None else "nothing running"})
    run.ctx.stop.set()
    return web.json_response({"ok": True, "run": run.id})


async def api_marker(r):
    """Stamp a marker into the run `run` names, or the one going. A person
    stamps it outside any step, so it lands in every recording the run
    makes."""
    body = await body_of(r)
    name = body.get("run")
    run = run_for(name)
    if run is None:
        raise web.HTTPConflict(text=f"no run {name} is going" if name is not None
                               else "no experiment running")
    e = run.ctx.marker(body.get("name", "mark"))
    await hub.emit(run.message({"type": "marker", "event": e, "count": len(run.ctx.events)}))
    return web.json_response(e)


# Analyses are pure: the same capture, analysis and parameters always give the
# same answer, and a capture is immutable once written. So a result computed
# once need never be computed again, which is what lets the page analyze on
# selection instead of on a button press. Keyed by mtime too, so the one case
# where a label is reused (a deleted recording's name) cannot serve a stale hit.
_ANA_CACHE: dict = {}
_ANA_CACHE_MAX = 64


def _ana_key(which, labels, kw):
    stamp = []
    for lb in labels:
        p = A.CAPTURES / f"{lb}.npz"
        stamp.append((lb, p.stat().st_mtime_ns if p.exists() else 0))
    return json.dumps([which, stamp, sorted(kw.items())], default=str)


def _analyzed(spec, which, labels, kw) -> dict:
    """What an analysis answers for the recordings selected.

    One registered with `several` is handed them all and run once. The
    spectrum of several is their overlay. Any other runs on each recording
    separately: one selected answers with its own result alone, and several
    answer the first one's result with `results` beside it, every
    recording's own in the order given, each named in `_label`, so a reader
    of one result still reads the first. A recording whose analysis fails
    says why in its `_error`, and the request fails only when all of them do.
    """
    def tagged(out):
        out["_analysis"] = which
        out["_params"] = kw
        return out
    if spec.get("several"):
        return tagged(spec["fn"](list(labels), **kw))
    if which == "psd" and len(labels) > 1:
        return tagged(A.compare(labels, **kw))
    if len(labels) == 1:
        return tagged(spec["fn"](labels[0], **kw))
    each, failed = [], []
    for label in labels:
        try:
            one = tagged(spec["fn"](label, **kw))
        except Exception as e:
            traceback.print_exc()
            failed.append(f"{label}: {said(e)}")
            one = tagged(dict(_error=said(e)))
        one["_label"] = label
        each.append(one)
    if len(failed) == len(labels):
        raise web.HTTPBadRequest(text="; ".join(failed))
    return {**each[0], "results": each}


def _analysis_words(name: str) -> str:
    return ANALYSIS_WORDS.get(name, str(name).replace("_", " "))


def _real(v) -> bool:
    """Whether `v` is a number, true and false not counted."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _range_said(p: dict) -> str | None:
    """The range a registry entry `p` gives a number, as a sentence says it
    after "is", or None where it gives none: its `min`, `above`, `max` and
    a `below` that is a number, and the `off` value that turns a filter's
    stage off."""
    low = (f"{p['min']:g} or more" if _real(p.get("min")) else
           f"more than {p['above']:g}" if _real(p.get("above")) else None)
    high = (f"at most {p['max']:g}" if _real(p.get("max")) else
            f"less than {p['below']:g}" if _real(p.get("below")) else None)
    if _real(p.get("min")) and _real(p.get("max")):
        said_ = f"from {p['min']:g} to {p['max']:g}"
    else:
        said_ = " and ".join(x for x in (low, high) if x) or None
    if said_ and _real(p.get("off")):
        said_ += f", or {p['off']:g} to turn it off"
    return said_


def _in_range(p: dict, v) -> bool:
    """Whether the number `v` is within the range a registry entry `p`
    gives it, or is its `off` value."""
    if _real(p.get("off")) and v == p["off"]:
        return True
    return ((not _real(p.get("min")) or v >= p["min"]) and (not _real(p.get("above")) or v > p["above"])
            and (not _real(p.get("max")) or v <= p["max"]) and (not _real(p.get("below")) or v < p["below"]))


def _value_said(v) -> str:
    """A value given for a setting, as a sentence says it: text in double
    quotes, a number as it is, a whole one without a decimal point, true or
    false, a list or an object, as the page's `valueSaid` says it."""
    if isinstance(v, float) and v.is_integer() and abs(v) < 2 ** 53:
        return str(int(v))
    if isinstance(v, (str, bool, int, float)):
        return json.dumps(v, ensure_ascii=False)
    return "a list" if isinstance(v, list) else "an object"


def _one_of(v, choices) -> bool:
    """Whether `v` is one of the choices a registry entry offers, as the
    library takes a select: equal to one of them, so the same number or the
    same text, true where a choice is 1 and false where one is 0, and text
    never a number."""
    if isinstance(v, (list, dict)):
        return False
    return any(c == v for c in choices)


def analysis_refusal(which: str, spec: dict, kw: dict) -> str | None:
    """Why the settings given to an analysis cannot run it, said in words
    naming each setting, or None. A setting its registry entry types as a
    number is a finite number within the range the entry gives it, and one
    it offers choices for is one of them, a number or text. Then each
    band's low edge, a setting whose `below` names another, is below that
    one, as given or by default. A range that depends on a recording's
    sample rate, its `rate` or `samples`, is left to the analysis, whose
    refusal names the setting in code, which `said` puts in words. Checked
    before the analysis runs, so a setting typed as text is refused in
    words rather than failing inside it."""
    params = {p["name"]: p for p in spec.get("params", [])}
    said_ = []
    for name, p in params.items():
        if name not in kw:
            continue
        v, w = kw[name], _analysis_words(name)
        number = _real(v) and math.isfinite(v)
        if p.get("type") == "select" and isinstance(p.get("choices"), list):
            if not _one_of(v, p["choices"]):
                said_.append(f'{w} is {_either(_value_said(c) for c in p["choices"])}, '
                             + ("and none was given" if v is None else f"not {_value_said(v)}"))
            continue
        if p.get("type") != "number":
            continue
        if not number:
            said_.append(f'{w} needs a number, not "{v}"' if isinstance(v, str) else f"{w} needs a number")
        elif not _in_range(p, v):
            said_.append(f"{w} is {_range_said(p)}")
    if not said_:
        for name, p in params.items():
            high = p.get("below")
            if isinstance(high, str) and high in params:
                a, b = kw.get(name, p.get("default")), kw.get(high, params[high].get("default"))
                if _real(a) and _real(b) and not a < b:
                    said_.append(f"{_analysis_words(name)} must be below {_analysis_words(high)}")
    return "; ".join(said_) or None


def page_json(value):
    """`value` as JSON the page can read: a number of numpy's as a number,
    and a number that is not a number, or is infinite, as null, since JSON
    has no way to write either and the page could not read an answer that
    held one."""
    return json.loads(json.dumps(value, default=float), parse_constant=lambda _: None)


async def api_analyze(r):
    body = await body_of(r)
    which, labels = field(body, "analysis"), field(body, "labels")
    if which not in A.ANALYSES:
        raise web.HTTPBadRequest(text=f"unknown analysis {which}")
    if not isinstance(labels, list) or not labels:
        raise web.HTTPBadRequest(text="labels is a list of one recording or more")
    # An analysis reaches a capture by joining its label to a path, exactly as
    # delete, export and download do, so it gets the same rule they get.
    if not all(_safe_label(label) for label in labels):
        raise web.HTTPBadRequest(text="a label is one name, not a path")
    spec = A.ANALYSES[which]
    allowed = {p["name"] for p in spec.get("params", [])}
    kw = {k: v for k, v in (body.get("params") or {}).items() if k in allowed}
    refused = analysis_refusal(which, spec, kw)
    if refused:
        raise web.HTTPBadRequest(text=refused)
    # 0 turns a stage of an analysis filter off, so it is kept rather than
    # taken back to the default.
    key = _ana_key(which, labels, kw)
    hit = _ANA_CACHE.get(key)
    if hit is not None:
        return web.json_response({**hit, "_cached": True})
    try:
        out = await asyncio.to_thread(_analyzed, spec, which, labels, kw)
    except web.HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise web.HTTPBadRequest(text=said(e))
    payload = page_json(out)
    if len(_ANA_CACHE) >= _ANA_CACHE_MAX:
        _ANA_CACHE.pop(next(iter(_ANA_CACHE)))
    _ANA_CACHE[key] = payload
    return web.json_response(payload)


async def ws_handler(r):
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(r)
    hub.clients.add(ws)
    await ws.send_str(json.dumps(page_json(hub.status())))
    # A page opened onto the program has it look for a newer Command Center
    # when its last look is more than six hours old.
    hub.look_if_due()
    try:
        async for m in ws:
            if m.type == WSMsgType.ERROR:
                break
    finally:
        hub.clients.discard(ws)
    return ws


async def index(_r):
    """The one page. The same file GitHub Pages serves, which reaches a device
    through this program when this program serves it."""
    return web.Response(text=(HERE / "web" / "index.html").read_text(),
                        content_type="text/html")


async def api_docs(r):
    """The Command Center's own documentation, served by the Command Center.

    Two audiences, kept apart because they share almost nothing: operating the
    app, and extending it. Documentation for the device itself and for the
    device API is published separately -- neither is this application's to
    serve.
    """
    name = r.match_info["page"]
    if name not in ("user", "dev", "_style.css"):
        raise web.HTTPNotFound(text=f"no such documentation page: {name}")
    if name.endswith(".css"):
        return web.Response(text=(HERE / "docs" / name).read_text(),
                            content_type="text/css")
    return web.Response(text=(HERE / "docs" / f"{name}.html").read_text(),
                        content_type="text/html")


# The program answers only its own machine. A browser carries a POST or a
# WebSocket from any open web page to 127.0.0.1, and WebSockets are not
# subject to the same-origin policy at all, so without this guard a foreign
# page could start runs, delete captures, read the live view. Host names who the browser thinks it is talking
# to, so a rebound DNS name fails it. Origin names which page asked, so a
# foreign page fails it. curl and the tools send a bare local Host and no
# Origin, and keep working.
LOCAL = {"localhost:8080", "127.0.0.1:8080", "[::1]:8080"}


@web.middleware
async def same_machine_only(request, handler):
    if request.headers.get("Host") not in LOCAL:
        raise web.HTTPForbidden(text="this program answers only its own machine")
    origin = request.headers.get("Origin")
    if origin is not None and urlsplit(origin).netloc not in LOCAL:
        raise web.HTTPForbidden(text="this program answers only its own pages")
    return await handler(request)


# ---------------------------------------------------------------------------
# A person's own experiments and analyses, from files of their own.
#
# The registries are the library's: `experiments.REGISTRY`, which the
# `experiment` decorator fills, and `analysis.ANALYSES`. A file named with
# --load is run once at start, after both exist, so whatever it registers is
# offered by the page like the library's own, and this program is never
# edited for it. Only the command line names a file: no route loads or runs
# anything sent to it.

#: A module name for each file loaded, its own, so that none can stand in
#: for a module of the library's or of Python's.
_LOADS = itertools.count(1)


def _python_files(path: pathlib.Path) -> list:
    """The files a path names: itself, or every Python file directly in a
    folder, in name order."""
    if path.is_dir():
        return sorted(p for p in path.glob("*.py") if p.is_file())
    return [path]


def _where(e: BaseException, path: pathlib.Path) -> str:
    """The line of `path` an error was raised at, in words, or nothing."""
    line = None
    for frame, lineno in traceback.walk_tb(e.__traceback__):
        if pathlib.Path(frame.f_code.co_filename) == path:
            line = lineno
    return f" (line {line})" if line is not None else ""


def load_own(paths) -> tuple:
    """Load each Python file named, or each in a folder named, and give back
    what loaded, with the experiments and analyses each registered, and what
    failed, with why.

    A file that fails is reported and leaves nothing registered, and the
    rest still load: one broken file never keeps the program from starting.
    A file's own folder is on the import path while the program runs, so a
    file can import the files beside it.
    """
    loaded, failed = [], []
    for given in paths or []:
        path = pathlib.Path(given).expanduser()
        if not path.exists():
            failed.append(dict(path=str(path), error="there is no file or folder by that name"))
            continue
        files = _python_files(path)
        if not files:
            failed.append(dict(path=str(path), error="the folder holds no Python file"))
            continue
        for f in files:
            f = f.resolve()
            experiments, analyses = dict(X.REGISTRY), dict(A.ANALYSES)
            name = f"commandcenter_load_{next(_LOADS)}"
            if str(f.parent) not in sys.path:
                sys.path.append(str(f.parent))
            try:
                spec = importlib.util.spec_from_file_location(name, f)
                if spec is None or spec.loader is None:
                    raise ImportError("this is not a Python file")
                module = importlib.util.module_from_spec(spec)
                sys.modules[name] = module
                spec.loader.exec_module(module)
            except (Exception, SystemExit) as e:
                traceback.print_exc()
                sys.modules.pop(name, None)
                # What the file registered before it failed goes with it.
                X.REGISTRY.clear()
                X.REGISTRY.update(experiments)
                A.ANALYSES.clear()
                A.ANALYSES.update(analyses)
                failed.append(dict(path=str(f), error=f"{said(e)}{_where(e, f)}"))
                continue
            loaded.append(dict(
                path=str(f),
                experiments=[k for k, v in X.REGISTRY.items() if experiments.get(k) is not v],
                analyses=[k for k, v in A.ANALYSES.items() if analyses.get(k) is not v]))
    return loaded, failed


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="hub.py",
        description="Command Center, made by IntoMind. It serves http://localhost:8080 to this "
                    "machine only, and connects only the devices picked on its page.")
    p.add_argument("--load", action="append", default=[], metavar="PATH",
                   help="a Python file of your own experiments or analyses, or a folder of them, "
                        "loaded at start so that what they register is offered beside the "
                        "library's own. Give it again to load more.")
    return p.parse_args(argv)


def make_app() -> web.Application:
    """Every route, behind the guard that answers only this machine."""
    # A file of training windows from many sessions runs to megabytes, past
    # aiohttp's default of one.
    app = web.Application(middlewares=[same_machine_only], client_max_size=64 * 1024 ** 2)
    app.add_routes([
        web.get("/", index),
        web.get("/docs/{page}", api_docs),
        web.get("/ws", ws_handler),
        web.get("/api/experiments", api_experiments),
        web.get("/api/analyses", api_analyses),
        web.get("/api/captures", api_captures),
        web.get("/api/status", api_status),
        web.get("/api/positions", api_positions),
        web.get("/api/regions/{position}", api_regions),
        web.get("/api/model", api_model),
        web.get("/api/formats", api_formats),
        web.post("/api/run", api_run),
        web.post("/api/live", api_live),
        web.post("/api/scan", api_scan),
        web.post("/api/connect", api_connect),
        web.post("/api/disconnect", api_disconnect),
        web.post("/api/delete", api_delete),
        web.post("/api/contact_check", api_contact_check),
        web.post("/api/config", api_config),
        web.post("/api/head", api_select_head),
        web.post("/api/heads/upload", api_head_upload),
        web.post("/api/heads/remove", api_head_remove),
        web.post("/api/heads/fetch", api_head_fetch),
        web.post("/api/heads/train", api_head_train),
        web.get("/api/training/{label}", api_training),
        web.post("/api/predictions", api_predictions),
        web.post("/api/identify", api_identify),
        web.get("/api/registers", api_registers),
        web.post("/api/embeddings", api_embeddings),
        web.get("/api/battery", api_battery),
        web.get("/api/boot_info", api_boot_info),
        web.post("/api/clear_bonds", api_clear_bonds),
        web.get("/api/prediction_input", api_prediction_input),
        web.post("/api/prediction_input", api_set_prediction_input),
        web.get("/api/bias_diagnostic", api_bias_diagnostic),
        web.get("/api/pipeline_catalog", api_pipeline_catalog),
        web.post("/api/update/start", api_update_start),
        web.post("/api/update/check", api_update_check),
        web.post("/api/program/update", api_program_update),
        web.post("/api/program/later", api_program_later),
        web.post("/api/export", api_export),
        web.get("/api/download/{fmt}/{label}", api_download),
        web.post("/api/tone", api_tone),
        web.post("/api/stop", api_stop),
        web.post("/api/marker", api_marker),
        web.post("/api/analyze", api_analyze),
        # The JavaScript package the page carries beside it, which it loads
        # only when no program is behind it. Served here so the page is the
        # same file wherever it is served from.
        web.static("/vendor", HERE / "web" / "vendor"),
    ])
    return app


#: Where the program serves its page, on this machine alone.
PAGE_PORT = 8080


def page_port_words(e: OSError, port: int = PAGE_PORT) -> str:
    """Why the program cannot serve its page at `port`, in words: what is
    wrong and what to do. The page's port is fixed, so another program on
    it has to let it go."""
    if e.errno in _IN_USE:
        return (f"another program is already using port {port}, where the Command Center serves its page. "
                "Close that program, or the Command Center already running, and start it again")
    words = os_words(e.errno, binding=True)
    return f"the Command Center cannot serve its page at port {port}: {words or said(e)}"


async def serve_page(runner: web.AppRunner, port: int = PAGE_PORT) -> None:
    """Serve the page at `port` on this machine, or stop the program with a
    sentence saying why it cannot, in place of the operating system's
    error."""
    try:
        await web.TCPSite(runner, "127.0.0.1", port).start()
    except OSError as e:
        await runner.cleanup()
        raise SystemExit(page_port_words(e, port)) from None


async def main(note: dict | None = None):
    runner = web.AppRunner(make_app())
    await runner.setup()
    await serve_page(runner)
    # The page is served, so the start succeeded: the note of the update
    # that started it is deleted. Then the program looks for a newer
    # Command Center.
    program_started(note, HERE)
    hub._looking = asyncio.create_task(hub.check_program())
    asyncio.create_task(hub.flusher())
    # Nothing connects by itself. The page lists the devices on the air and
    # connects the ones picked. Until then it serves captures and analyses.
    print(f"the Command Center is at http://localhost:{PAGE_PORT}: open it and pick your device")
    await hub.emit(hub.status())
    await asyncio.Event().wait()


def start(argv=None):
    """Read the command line, load a person's own files, read the note an
    update left, and serve."""
    args = parse_args(argv)
    hub.argv = list(sys.argv[1:] if argv is None else argv)
    hub.loaded, hub.load_errors = load_own(args.load)
    for f in hub.loaded:
        print(f"loaded {f['path']}: experiments {f['experiments'] or 'none'}, "
              f"analyses {f['analyses'] or 'none'}")
    for f in hub.load_errors:
        print(f"could not load {f['path']}: {f['error']}")
    note = read_program_note(HERE)
    hub.program_result = note_result(note)
    try:
        asyncio.run(main(note))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    start()
