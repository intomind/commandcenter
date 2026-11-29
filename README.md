# Command Center

Neuroscientific Command Center, made by IntoMind. A local server that holds
the connections to several biopotential devices at once, plus a
browser page that runs them, records sessions, and analyzes them.

Everything runs on the machine in front of you. Recordings are written to disk
locally and are not sent anywhere.

## Running it

    python3 hub.py

Then open http://localhost:8080. If another program already uses port 8080,
the program stops at once and says so. Nothing connects by itself: the page
lists every device it hears, and connects the one you pick. The page serves whether
or not a device is connected, so recorded sessions can be reviewed with no
hardware present.

Experiments and analyses of your own load from a Python file of yours, or a
folder of them, without editing the program:

    python3 hub.py --load my_experiments.py

The developer guide says how to write one.

Needs Python 3.11 or newer, the instrument API, and:

| package | what it is for |
|---|---|
| `intomind` | the instrument API: the link, the protocol, recordings, exports, analyses |
| `aiohttp` | the local server and its websocket |
| `numpy` | the analyses |
| `scipy` | the analyses |
| `h5py` | optional, and only for the MATLAB export |

The API is its own package, installed rather than found on a path, with its
analyses, and the server needs aiohttp:

    pip install 'intomind[analysis]>=1.4.5' aiohttp

The program needs the intomind library 1.4.5 or later.

## Without the program

The page is `web/index.html`, and it is the same file whether this program
serves it or anything else does. Served from anywhere else, it reaches the
devices itself over Web Bluetooth, which needs Chrome or Edge on a computer,
or Chrome on Android, through the JavaScript package that sits beside it in
`web/vendor/`. The package does what the Python library does, and its tests
compare it with the library's results on the same inputs. Recordings are
then kept in that browser's own storage for the page, on that computer, and
leave it only as files you download. A link that drops is tried again for a
minute, as the same connection, so the device is used again as it was if it
comes back in that time, and a device plugged in during a recording is saved
whole, its recording saying its stream ended on USB power.

Experiments and analyses of your own load there from a JavaScript file you
choose at the top of the Experiment panel: an ES module that imports the
package by its name, `@intomind/sdk`, and registers with
`experiments.experiment` and `analysis.ANALYSES`, as the developer guide
shows. What it registered appears in the lists at once and runs like the
package's own, on one device or several, the page says what was loaded or
why a file failed, and nothing is loaded from anywhere but that file.

## Several devices

The page holds several devices at once, whether the program serves it or it
is opened on its own, and it uses the same routes and messages with the
program and with the package: a route about one device names it, a run
names its devices and each one's setup, and the status lists every device
connected and every run going. Every device is listed at the top of
the window, each with its own settings, contact, model and position, and
every one is drawn live, each trace labeled with its device. Between each
device's light and its name is its battery, a cell filled to the charge and
the number, such as 61%, from the level the device's own status last
reported. The program reads each device's status for it once a minute,
never while the device takes an update or records. A device that reports
none shows none. A run records
from the devices you tick, each saved as its own recording with the same
events, named by the run and by the device, with who wears it, which the
page asks for each device, and with the names of the others made with it. A
device whose link drops is saved as a dropped link while the others carry
on.

Several runs may go at once on different devices, each in its own panel with
its own Stop, markers, cue and progress. A run is refused a device another
run is recording, which the library refuses in its own words, and a device
taking an update. More than two devices connected, or two
streaming above 250 samples per second, is a note, never a refusal. The
Command Center was tested with two devices streaming 250 samples per second
each on one computer. Recordings made
together are listed as one group, an analysis that takes several recordings
runs once on all of them, and any other runs on each selected recording,
every result shown.

The program holds the devices in one session of the library's, each device
picked from the scan connected beside the others, and its routes name a
device by its id, which the developer guide at `/docs/dev` lists. Without
the program the package holds every device together itself, in one
`DaisyChain`, so every device, run and recording works without the program
as it does with it, an experiment of your own across several devices among
them.

## The device decides what appears

There is no list of gains, sample rates or modes in this application or in the
page it serves. A device declares what it is over the protocol, the library
composes that into `device.profile()`, and the page renders exactly that. A
device with fewer capabilities shows fewer controls. A control this
application cannot apply, including one it has never heard of, still shows
the value the device reports, read-only.

The same rule decides whole panels. Electrode contact appears only on a device
that reports lead-off detection, and the Model tab of BCI settings appears only on a device
that reports a model and, on a device that takes updates, only while that
model runs. A panel for something the device cannot do is worse than
no panel, because it reads as a fault in the device.

A control a device claims and cannot use on its firmware is marked not
supported in the profile, with a sentence that says why, and the page shows
that sentence in the control's place. The IntoMind One cannot check electrode
contact on firmware older than 1.4.6. On such a device the page offers no
contact check and no contact detection, and in place of each it says, with
the device's own version: "This device's firmware (1.4.5) cannot check
electrode contact. Update it to 1.4.6 or later." Served by the program or
opened on its own, the page refuses a contact check there, and contact
detection turned on, in the same words, before anything is sent to the
device.

## Every operation the device declares

Every user operation a device declares appears, with the program or without
it, and nothing it does not declare. An operation the profile has no control
for is offered by the capability bit behind it, which the status lists for
each device. Boot information and Forget other computers have no capability
bit, and the status lists them among each device's operations.

- The Device tab of BCI settings says the device's state, what its battery is doing on a
  device that measures one, and which firmware slot it started from and why.
  It offers Forget other computers, which asks first and says what it does:
  the device forgets every computer paired with it but this one, when this
  one next lets it go. Every IntoMind device answers both.
- The bias is a setting on a device that drives a bias electrode, changed in
  Advanced as the device's profile says. The device cannot report it, so the
  page shows what this computer last set, and unknown before it sets one.
- The Model tab of BCI settings says what the model reads and lets it be pointed at the
  stream, the natural signal, or a chain of its own, as the device offers
  them.
- The Advanced lens holds the device's own diagnostics, each on a device that
  claims it: the converter's registers, the bias output, and the stage kinds
  its chains are built from.
- Every device state is shown, in the Device tab of BCI settings, in its tab and on its
  trace: connected, streaming, recording, taking an update, plugged in, and a
  signal that is not the electrodes. A device plugged in stops recording, since
  it does not record on USB power, and its live view starts again by itself
  when the cable comes out.

Sweeps of a converter's settings, writes to the converter and the functions
kept for developing a device are never offered here. Every
operation names its device, so with several connected each goes to the one
shown.

## The update

On a device that takes one, the Update section shows the firmware the device
runs, and the model on a device with room for one, each beside what IntoMind
offers or "Up to date". The model is shown by its name, Mu 171K, never by its
id. Each button runs its whole update with no second press:

- **Update the firmware to 1.4.7** writes the new firmware to both of the
  device's copies, the one it runs and its backup. The device restarts
  after each and is connected again by itself.
- **Finish the update** shows when the backup copy does not hold the firmware
  the device runs yet, as after an update that stopped in its second step,
  and writes that copy alone. The section then reads "The update is not
  finished".
- **Change the model to Mu 171K** replaces a working model, after naming the
  heads in your slots that were not trained with it.
- **Install model Mu 171K** shows when the model on the device does not run,
  and installs it.

A model is changed or installed only on a device that runs firmware 1.4.7 or
later. On older firmware the model's line shows as usual, and in place of
its button the section reads "Update the firmware to 1.4.7 or later first."
where the site offers the device a firmware of at least 1.4.7.

Before anything is sent, the battery is read: under 5% an update is refused
unless the device is plugged in. Every file the update needs is fetched and
checked first, so a fetch that fails leaves the device untouched. Each step is
said as it goes, the device's state reads "Taking an update", or "Restarting
for an update" while it restarts, and the update ends with a sentence saying
what the device runs. A stop says why where that is known, what the device
runs, and what to press: the same button sends the file again, and when the
device has not come back within a minute, Connect carries the update on.
After a stop while the device was still connected, the device has dropped
what it had received, so the file is sent from the start; after a link that
dropped, a device that still holds part of the same file carries on from
where it stopped. Every stop is also an error notice, said once, which can
be reported as an issue. When what the site offers, read again at the
press, leaves nothing to update, the update ends with nothing sent, and the
section shows what is true. A device that gives no answer about its model shows no model line
until Check again has asked it again, and the firmware a model's update
waits on is named only where the site offers it.

While an update runs, every other request to that device is refused, its
controls are disabled, and the page and the program read nothing of it of
their own. The library's clock check passes it over while a file is sent to
it. Disconnect asks first.
Opened on its own, the page asks before it is closed or reloaded, and another
tab cannot take the device meanwhile. Other devices work as before. While a
backup copy is unfinished, the program keeps a note under the device's id in
`~/.local/share/intomind/updates.json`, and the page alone keeps it in the
browser's storage, so Finish the update is offered after either is started
again.

The files are IntoMind's, signed and encrypted, and this program carries them
without being able to read or forge them. It never builds or signs one. The
address they come from is `UPDATE_SOURCE`, in `hub.py` and in the page:
`https://download.intomind.com`. What it offers is read when a device that
takes updates connects and on Check again: `devices.json` lists each device
it serves, with the folder its files are in and the hardware versions that
folder's firmware is built for, and that folder's `latest.json`, such as
`one/latest.json`, names the newest firmware and the model. The firmware is
in `one/fw/1-4-7/` and the model in `model/mu-171k/`, each fetched only on a
press. With no address set, the section says that no update source is set.

Firmware is offered only to the device it is built for. A device whose
hardware version the list does not hold, and one that reports none, shows
the firmware it runs and "No update is offered for this device.", with Check
again to read the list once more and no button that updates, and an update of
it is refused in the same words.

## The Command Center's own update

The program looks at the update site for a newer Command Center when it
starts, and again when a page is opened onto it and its last look is more
than six hours old. There, `commandcenter/latest.json` names the newest
program and the version of the library it runs on, `{"program": "1.4.6",
"library": "1.4.6"}`, each three numbers. Only a program newer than the one
running, whose version is `COMMAND_CENTER_VERSION` in `hub.py` and in the
page, is offered. When the site cannot be read, nothing is said and nothing
is offered.

The offer is a notice that stays, with Update now and Later. Later, or the
notice's close mark, puts it away until the program is next started. Update
now is refused while a recording runs or a device takes an update. Otherwise
the page says the Command Center is updating, the program lets its devices
go, hands over to `update.py` and stops, and the page finds the program again
by itself. Once it is back, the page says the version it runs now, or why the
update failed and that the version before runs, as before. A page whose
program comes back with another version loads that program's page.

`update.py` runs as its own process, with the program's Python, and changes
nothing until the program has ended. Before anything changes, it refuses a
folder it cannot write to, a clone with changes of its own to the program's
files or not on `main`, and a version that is not newer than the folder's. A
clone, whose `origin` is `https://github.com/intomind/commandcenter`, fetches
the tag `v<version>` and fast-forwards to it. A plain copy fetches the
archive of that tag from the same repository and copies every file in it
over the folder, each file it replaces saved first to a backup folder beside
the folder. Files the archive does not have, recordings, exports and your
own files among them, are left alone. Before the files, the library is
installed from PyPI, with the same Python, as `pip install
"intomind[analysis]==<library>"`, unless it is already at that version or
newer, when it is left alone. Then the new program starts on trial, with the
arguments the program was started with, and has 30 seconds to answer at
`http://127.0.0.1:8080` as the version asked for. Once it has, the backup
folder is removed and it runs on. If it has not, it is stopped. A step that
fails puts back what the steps before it changed, the files and the library
where it was changed, and the program that ran before starts again, with
its arguments. The program reads the note `update.py` leaves it in
`~/.local/share/intomind/commandcenter-update.json`, which it deletes once
it serves its page.

From before it changes anything until it starts a program, `update.py`
marks the folder as being updated, with the file `.update-under-way`, which
it holds locked, and takes the mark away whichever way the update ends. The
program, started on a marked folder from a terminal, says "The Command
Center is being updated. It starts by itself when the update is done." and
ends at once, before it reads anything of its own: the updater starts the
program itself when it is done. A mark whose updater is no longer running
counts as gone, and the program that finds it removes it and starts.

It fetches only from the public repository and from PyPI, over HTTPS with
certificates checked, and installs nothing without the press. The site names
a version and nothing more: a wrong one there can make an update fail, and
cannot make the program fetch from anywhere else or install an older
version.

## The screen

The page keeps the screen on while its window is in front, visible and
focused, and lets it sleep otherwise. Everything carries on either way.

## Reporting an issue or requesting a feature

Report an issue or request a feature, in the footer, opens a card that asks
what went wrong, or what should be added, in up to 300 characters, with two
boxes, both ticked: one includes the operating system and the browser, and
one, while a device is shown, the device's
product name, hardware version, firmware and model. Every error notice carries
Report this as an issue, which sends the notice's own words in place of a
person's. Nothing is sent until Send is pressed, and the report then goes to
IntoMind at `https://feedback.intomind.com`, with no cookie and no referrer:
an id made for it, the words, whether the program serves the page, this
Command Center's version, and what the ticked boxes include. Once a report is
taken, a person may add an email, a name, and whether they want updates on
IntoMind products, or press No thanks. That address is the only one the page
reaches beyond its own and the update site, and only when a report is sent.

## Where the device sits

For a device whose wiring the library knows, the page asks where the device
sits before it records, in a list beside Run: every position of the 10-10
system, front to back, and other for anywhere else. Run waits until one is
chosen, and for other until you say where in your own words. Under the chosen
position the page shows what was measured beneath it, from the library, and you
can change that: regions you choose are recorded as yours, never as measured. A
notes field takes anything else. Every recording then carries the device's
layout and where it sat, and its montage is built from them. The choice stays
for the next recording. A device whose wiring the library does not know shows
no list, and its recordings say nothing of where it sat.

## The model

A device can carry an encoder and a set of heads, which are small sets of
weights, each trained for one question. When the device has one, the Model
tab of BCI settings lists its head slots, lets one be selected, and turns predictions on and
off. Each output appears with the head that produced it. When the window
behind an output had a gap or an electrode off, or the device skipped
windows to keep up or, from firmware 1.4.7, made an output the host never
got, the device flags the output and the page says so beside
it.

A device that claims the model cadence capability also reports how long one
pass of its encoder takes, and how often the model works on a window. The
interval is set in the same panel. A longer one leaves the processor idle
between passes, and the device keeps it across power cycles. A head trained
on a different encoder's output is still offered, marked, because its
outputs may not mean what its name says.

Heads are trained on the embeddings the device sends. The head training
experiment does it in one run: it cues two states in turn, eyes open and eyes
closed for example, labels the model's output for each window by the state
cued, and trains a head on them. Its parameters are the pair of states, the
number of reps and the length of each, and with the pair set to own, the
states you write yourself, one to a line as a name, a bar and the words that
cue it. It needs the model to work on every window, and the page offers
that setting before the run. After it, the page
says how the head did on windows it never trained on, against what always
guessing would score, or why no head was trained. The head goes on the device
only when you put it in one of your slots, selected if you ask. Slot 0 holds
the device's own head and is never written or removed. The labeled windows
are kept beside the recording, to download or to train from again.

Custom training stays open. A file of labeled embeddings in the same layout
trains a head from the Model tab of BCI settings, scored the same way, and a head trained
anywhere else, with `intomind.model` or your own code, uploads as it is. A
head this page trains is computed by the library, or in the browser by the
JavaScript package, which is held to the library, so what it does on the
device is what it does on the host. When the device refuses a head, the page
says why in a plain sentence, such as that the head's dimensions do not fit
this device.

Beside a head file of your own, the Model tab lists IntoMind's heads for the
model the device runs, under "Heads from IntoMind", each by its name and what
it gives. They are on the update site under the model's folder:
`model/mu-171k/heads.json` lists them, and each file is under
`model/mu-171k/head/`. The list is read when the device connects. Choosing a
head fetches its file on that press, and it then goes in exactly as a head
file you chose: the same check that it fits the device's model, the same
choice among your slots, empty or replacing, and the same upload. A device
that runs another model is offered none of them.

## The device's name

A device that claims the device name capability keeps a name and an
adjective and advertises them composed with the product's name: Ada's Blue
IntoMind One. The Device tab of BCI settings sets both and shows the composed name as it
is typed, counted in bytes, because the device's advertisement carries at
most 29 bytes of name. When two devices in a host's list share a name, the
host numbers the later ones. The number belongs to the host, and the device
never holds it.

## A synthetic signal

A device that holds a generator can stream a synthetic signal in place of its
electrodes, for demonstrations and development. The page says so above the
trace for as long as it lasts, and a recording made meanwhile says so in its
manifest.

## Exports

Six formats, all of them the library's: `npz`, `edf`, `bdf`, `csv`, `tsv` and
MATLAB v7.3. This application writes no file format of its own, because a
second writer is a second set of rules about what a recording means and the two
would drift.

Pick a recording, pick a format, and the file comes back through the browser. The
page then reports what that export cost, measured on the file that was just
written rather than claimed about the format: how many samples it holds,
whether every sample came back at the value it was recorded at, and the largest
error if not, in microvolts. A recording that fails its own
checksum is not exported at all.

In BDF and EDF every sample stays at the time it was recorded. Where samples
were lost, the file fills the hole with a placeholder that repeats the last
recorded value and labels it `BAD_ACQ_SKIP`, the label MNE gives such a hole,
and the page says how many samples it filled. A program that does not know
the label shows a hole as a flat line. These files are made of whole blocks
of about a second, and the last block is completed after the last sample the
same way, so no recorded sample is cut, and the page says how many
placeholders that took. If a file leaves out recorded samples at its end,
the page says how many. What
every file holds and promises is on the documentation site's Recordings and
files page. A recording whose sample count starts again within its first
second begins with samples from before the count was reset. It is exported
from the reset, and the page says how many samples it left out.

Every format carries electrode contact where detection was on during the
recording, and only there, because a reading of "attached" means nothing
when nothing was checking. CSV and TSV add a column for each channel the
recording's lead-off covers, every channel of an IntoMind One: 1 where the
electrode was off, 0 where it was attached, and empty where detection was
off or the device had not yet judged contact. BDF and EDF label each stretch
an electrode was off `BAD_LEADOFF`, which MNE treats as bad. The page says
whether contact was checked, and says it is not known for a recording whose
manifest does not say. A recording made on an IntoMind One whose firmware is
older than 1.4.6 has no contact column in CSV or TSV and no lead-off label in
BDF or EDF, and the page says its contact was not checked.

## It answers only this machine

A page anywhere on the internet can make a browser send a request to
`localhost`, and a WebSocket handshake is not subject to the same-origin policy
at all. Every request is checked for a local `Host` and, when it carries one, a
local `Origin`. Without that check a foreign page could start runs, delete
recordings, or read the live view.

## From a desktop icon

On Linux, `./install-launcher.sh` puts the Command Center in the application
list so it can be launched from an icon and pinned to the dock. It generates a
`.desktop` entry pointing at `hub.sh` and installs the icon. Nothing it writes
is inside this directory, and `python3 hub.py` works the same either way.
`./install-launcher.sh --uninstall` takes it back out.

The icon starts a server if none is running, then opens a window onto it. **The
server is the instrument and the window is only a view of it**, so:

- Clicking the icon again opens another window onto the same server. It never
  starts a second one, which would fail on the port anyway.
- Closing the window does not stop the server, drop the link, or end a
  recording. A run holds its samples in memory until it ends, so a stray click
  on a window's X must not be able to discard one.
- To actually stop it, right-click the icon and choose **Release device**. It
  refuses while a run is going.
- Clicking the icon while the Command Center updates itself starts no server:
  the updater starts one when it is done, and the icon waits for that one, up
  to five minutes, then opens its window onto it. Its 15 seconds for a server
  it starts itself stay as they are.

`hub.sh` chooses the Python interpreter itself instead of trusting `PATH`: a
desktop session's `PATH` is not a terminal's, and the two resolving to
different interpreters is the usual reason an icon bounces once and gives up.
It passes over an interpreter that lacks a module the Command Center needs or
whose `intomind` library is too old for it. Set `COMMAND_CENTER_PYTHON` to
override the choice. Everything a launch prints goes to
`~/.cache/command-center.log`. A failure is shown in a dialog, with the end of
that log below it, or, where the system can show only a notification, in a
notification that names the log's file. Where it can show neither, the failure
is in the log alone.

## What is in here

| | |
|---|---|
| `hub.py` | the local server: routes, recording lifecycle, device ownership |
| `update.py` | the Command Center's own update, run on a press of Update now |
| `web/index.html` | the page. One file, no build step. It reaches its own address, the update site and, only when a report is sent, the feedback address |
| `web/vendor/` | the JavaScript package the page uses when no program serves it |
| `hub.sh` | the desktop launcher: interpreter choice, one server, the window |
| `install-launcher.sh` | generates and installs the `.desktop` entry and icon |
| `context.py` | where this installation's recordings are, stated once |
| `tools/` | the recording CLIs: analyze, export, metrics, montage backfill |
| `captures/` | the recordings this application made and reads |
| `exports/` | files written out of those recordings, regenerable |
| `docs/` | the user and developer documentation, served at `/docs/` |
| `assets/` | the launcher's icon, and the logo the page carries inline |
| `tests/run_all.py` | the suite. No device, no BLE, no network |

## Three modes

The page has Basic, Intermediate and Advanced. The mode changes what the
page shows, and never what the device does, and whatever a mode shows of a
setting may be changed in it, where the device lets it be changed. Basic
shows what a first-time user needs: the device's name, state, battery and
firmware, its name to change, Identify, the contact check, the mains region,
the head and predictions, the update, and an experiment's main settings
alone. Intermediate adds what a person who records changes: the device's
hardware, channels, resolution, link and battery voltage, Read again and
Forget other computers, the Configuration list, the filter chain, the
model's interval, what the model reads, your slots, Embeddings and your own
training, every setting of an experiment, and the window and scale of the
traces. Advanced adds what an engineer reads: the device's vendor, protocol
and how it started, the settings a device marks for Advanced, such as the
signal source and the bias, what the model is made of, a chain of the
model's own, an analysis's filters and parameters, and the lens of
diagnostics a device declares. In every mode the traces say when the signal
is not the electrodes and when contact detection is on.

## Tests

    python3 tests/run_all.py

That is the command, and there is no other. No device, no BLE, no network, no
pytest.

## License

Free software under the GNU Affero General Public License, version 3. We
also license it commercially, on fair terms shaped by your use case: write
to contact@intomind.com. See `LICENSING.md`, and `CONTRIBUTING.md` before a
first pull request.

IntoMind is a trademark of IntoMind, Inc. The license covers the code, not the
name.
