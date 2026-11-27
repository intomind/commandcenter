"""Training a head through the program: the library's head_training run, the
held-out score, uploading to one of the person's slots, removing one, and
training from the file a run saves.

    python3 tests/test_training.py

The device here describes a window every few milliseconds while its
embeddings are on, each bout's windows around a value of its own, so a run
trains a head that tells the two states apart. It refuses a head, or its
removal, while it streams, as a device does, so the program has to pause the
live view around both. Cues are silent here. The browser's side is held to a
stand-in device in tests/browser_link.mjs, and to the program's answers here:
the same files, trained by both, give the same heads, scores and refusals.
"""
from __future__ import annotations
import asyncio, json, os, pathlib, random, shutil, subprocess, sys, tempfile, traceback

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import hub                                        # noqa: E402
from intomind import experiments as X             # noqa: E402
from intomind import protocol as P                # noqa: E402
from intomind import provenance as prov           # noqa: E402
from tests_support import FakeDev, device_info    # noqa: E402
from test_hub import Req, attach, body_of, make_program, refused, run  # noqa: E402

PARAMS = dict(pair="eyes", rep_length=3, reps=4, note="")


class Trainee(FakeDev):
    """A device whose model describes windows while its embeddings are on:
    bout by bout, as head_training asks for them, each bout's windows near a
    value of its own state."""

    def __init__(self):
        super().__init__(info=device_info(embed=4, slots=4))
        self.windows_asked = 0
        self._feeding = None
        self.rng = random.Random(20261102)
        self._heads = [P.Head(0, "valid", 3, "aabbccdd11223344", "focus")] + \
                      [P.Head(k, "empty", 0, "0" * 16, "") for k in range(1, 5)]

    # What the library's recorder reads of a device, a recording with no samples.
    def fs_effective(self, packets):
        return 0.0

    def clock_quality(self):
        return {}

    async def reset_epoch(self):
        self.commands.append((P.OPCODES["reset_epoch"], None))

    async def set_embeddings(self, form, on_window=None):
        self.embeddings_form = form
        if on_window is not None:
            self.on_embedding = on_window
        if form == "window":
            label = self.windows_asked % 2
            self.windows_asked += 1
            self._feeding = asyncio.get_running_loop().create_task(self._feed(label))
        elif self._feeding is not None:
            self._feeding.cancel()
            self._feeding = None

    async def _feed(self, label):
        index = 1000 * self.windows_asked
        while self.embeddings_form == "window":
            center = (40, -40, 20, 0) if label == 0 else (-40, 40, 0, 20)
            w = P.EmbeddingWindow(index=index, device_time=index * 1000, window_samples=2000,
                                  encoder_id="1122334455667788", input_source="stream",
                                  embed_dim=4, gap_in_window=False, duty_reduced=False,
                                  leadoff_in_window=False, tokens=None,
                                  embedding=[c + self.rng.randint(-6, 6) for c in center])
            index += 1
            self._window(w)
            await asyncio.sleep(0.002)

    async def upload_head(self, blob, slot, *, select=False):
        if self.streaming:
            raise RuntimeError("op 0x04 -> status 3 (busy)")
        h = P.decode_head(blob)
        self._heads[slot] = P.Head(slot, "valid", h.out_dim, h.head_id, h.name, encoder_id=h.encoder_id)
        if select:
            self.active_head = slot
        return h.head_id

    async def remove_head(self, slot):
        if self.streaming:
            raise RuntimeError("op 0x83 -> status 3 (busy)")
        self._heads[slot] = P.Head(slot, "empty", 0, "0" * 16, "")
        if self.active_head == slot:
            self.active_head = None


def trainee_hub():
    """The program holding one Trainee, given back as its Unit, whose `hub`
    is the program, with every message it sends in `emitted`."""
    h = make_program()
    dev = Trainee()
    dev.config = dict(gain=12, rate_sps=500, mode="normal", leadoff=False)
    u = attach(h, dev)
    u.emitted = h.emitted
    return u


def _run(h, params=PARAMS):
    """A head_training run as the program starts one, through Session.run,
    with silent cues, and what it said."""
    quiet, X.cue_sound = X.cue_sound, lambda *a, **k: None

    async def go():
        started = await h.hub.start_run("head_training", dict(params), "basic", {}, None, [h])
        await started.task
    try:
        run(go())
    finally:
        X.cue_sound = quiet
    return h.emitted


class _Captures:
    def __enter__(self):
        self.before = prov.CAPTURES
        prov.use_captures_dir(pathlib.Path(tempfile.mkdtemp(prefix="cc_training_")) / "captures")
        return pathlib.Path(prov.CAPTURES)

    def __exit__(self, *exc):
        prov.use_captures_dir(self.before)


def test_a_head_training_run_trains_a_head_and_scores_it_on_windows_it_never_saw():
    with _Captures() as here:
        h = trainee_hub()
        said = _run(h)
        saved = [m for m in said if m.get("type") == "saved"]
        assert not [m for m in said if m.get("type") == "error"], [m for m in said if m.get("type") == "error"]
        assert len(saved) == 1 and saved[0]["no_head"] is None, saved
        s = saved[0]
        head = P.decode_head(bytes.fromhex(s["head"]))
        assert head.in_dim == 4 and head.name == "Eyes closed" and head.encoder_id == "1122334455667788"
        assert s["score"]["total"] > 0 and s["score"]["correct"] == s["score"]["total"], s["score"]
        training = json.loads((here / f"{s['label']}.training.json").read_text())
        assert len(training["windows"]) == PARAMS["rep_length"] * PARAMS["reps"]
        assert (here / f"{s['label']}.meta.json").exists(), "the recording was not saved"


def test_a_run_refuses_while_the_device_describes_fewer_than_every_window():
    with _Captures():
        h = trainee_hub()
        h.dev.interval_s = 4
        said = _run(h)
        errors = [m["text"] for m in said if m.get("type") == "error"]
        assert errors == ["the device describes one window every 4 seconds, and a head is "
                          "trained on every window: set the model's interval to 0 first"], errors
        assert not [m for m in said if m.get("type") == "saved"]


def test_a_head_goes_into_a_slot_of_the_persons_and_out_again_with_the_stream_paused():
    with _Captures():
        h = trainee_hub()
        s = [m for m in _run(h) if m.get("type") == "saved"][0]
        before, hub.hub = hub.hub, h.hub
        h.live, h.dev.streaming = True, True
        try:
            _upload_and_remove(h, s)
        finally:
            hub.hub = before


def _upload_and_remove(h, s):
    if True:
        model = body_of(run(hub.api_head_upload(Req(dict(head=s["head"], slot=2, select=True)))))
        two = [x for x in model["heads"] if x["slot"] == 2][0]
        assert two["state"] == "valid" and two["name"] == "Eyes closed" and model["active_head"] == 2
        assert h.dev.streaming and h.live, "the live view did not come back after the upload"
        assert refused(hub.api_head_upload, Req(dict(head=s["head"], slot=0))) == 409, "the device's own slot was offered"
        assert refused(hub.api_head_upload, Req(dict(head=s["head"], slot=5))) == 409
        assert refused(hub.api_head_upload, Req(dict(head="not hex", slot=1))) == 400
        assert refused(hub.api_head_upload, Req(dict(head="", slot=1))) == 400
        model = body_of(run(hub.api_head_remove(Req(dict(slot=2)))))
        assert [x for x in model["heads"] if x["slot"] == 2][0]["state"] == "empty"
        assert model["active_head"] is None and h.dev.streaming
        assert refused(hub.api_head_remove, Req(dict(slot=0))) == 409


def test_a_head_trained_from_the_saved_file_is_the_runs_own():
    with _Captures() as here:
        h = trainee_hub()
        s = [m for m in _run(h) if m.get("type") == "saved"][0]
        training = json.loads((here / f"{s['label']}.training.json").read_text())
        out = body_of(run(hub.api_head_train(Req(dict(training=training)))))
        assert out["head"] == s["head"], "the file did not train the head the run trained"
        assert out["score"] == s["score"] and out["no_head"] is None and out["windows"] == 12
        one = dict(training, windows=[w for w in training["windows"] if w["label"] == 1])
        out = body_of(run(hub.api_head_train(Req(dict(training=one)))))
        assert out["head"] is None and out["no_head"] == (
            "every window in the file is labeled 1, and a head that tells two states apart needs both"), out
        few = dict(training, windows=training["windows"][:4])
        width = len(training["windows"][0]["embedding"])
        out = body_of(run(hub.api_head_train(Req(dict(training=few)))))
        assert out["head"] is None and out["no_head"] == (
            f"the file holds 4 windows, and a head for an embedding of {width} values needs more than {width}"), out
        assert refused(hub.api_head_train, Req(dict(training=dict(nothing=1)))) == 400
        for bad in _not_training(training):
            assert refused(hub.api_head_train, Req(dict(training=bad))) == 400, bad


def _not_training(training):
    """Files that are not training data, each in its own way."""
    w = training["windows"]
    return [dict(nothing=1), dict(training, windows=None),
            dict(training, windows=[{"label": 0}] + w),
            dict(training, windows=[dict(w[0], embedding=w[0]["embedding"][:-1])] + w[1:]),
            dict(training, windows=[dict(w[0], embedding=[True] * len(w[0]["embedding"]))] + w[1:]),
            dict(training, windows=[dict(w[0], embedding=[])] + w[1:]),
            dict(training, encoderId="not an encoder")]


def _undetermined(training):
    """Training files whose windows do not vary enough to determine a head:
    every window, with two values of each embedding the same in every
    window, and the windows left once the first block is held out to score
    the head, the only block in which two of the values vary."""
    n = 20
    label = [i % 2 for i in range(n)]
    every = [dict(label=label[i], embedding=[3 * label[i] + i % 3, 0, 0, 7]) for i in range(n)]
    held = [dict(label=label[i], embedding=[3 * label[i] + i % 3, *([[1, 4], [2, 1], [3, 3], [4, 2]][i] if i < 4
                                                                     else [0, 0])]) for i in range(n)]
    return dict(training, windows=every), dict(training, windows=held)


def _one_value(training):
    """A training file whose embeddings hold one value each."""
    return dict(training, windows=[dict(label=i % 2, embedding=[3 * (i % 2) + i % 3]) for i in range(10)])


def test_a_file_whose_windows_do_not_determine_a_head_says_so_in_plain_words():
    """A head is trained from the file's windows before it is scored. Where
    the windows do not vary enough to determine a head, every one of them
    or those left once a block is held out to score it, no head is trained
    and the reason is said in plain words, the words the library's head
    training gives. Embeddings of one value each train no head either, in
    a plain sentence that gives no advice a person cannot act on."""
    with _Captures() as here:
        h = trainee_hub()
        s = [m for m in _run(h) if m.get("type") == "saved"][0]
        training = json.loads((here / f"{s['label']}.training.json").read_text())
    every, held = _undetermined(training)
    said = [body_of(run(hub.api_head_train(Req(dict(training=f)))))
            for f in (every, held, _one_value(training))]
    assert [x["head"] for x in said] == [None, None, None] and [x["score"] for x in said] == [None, None, None], said
    assert said[0]["no_head"] == "the windows kept do not vary enough to determine a head, so no head was trained"
    assert said[1]["no_head"] == ("the windows kept determine a head, but with a block of them held out to score it, "
                                  "the rest do not vary enough to determine one, so no head was trained"), said[1]
    assert said[2]["no_head"] == ("no head was trained: every embedding holds 1 value, and the Command Center trains "
                                  "a head only from embeddings of at least two values"), said[2]
    # The library's head training gives the same two reasons.
    from intomind import model as LM
    assert hub.UNDETERMINED == LM._UNDETERMINED
    try:
        LM.train_head([w["embedding"] for w in every["windows"]], [w["label"] for w in every["windows"]])
    except ValueError as e:
        assert hub.UNDETERMINED in str(e), e
    else:
        raise AssertionError("the library trained a head from windows that do not determine one")


def test_a_runs_reason_for_training_no_head_is_said_as_a_head_trained_from_a_file_says_it():
    """Why head training trained no head reaches the page in the words a
    head trained from a file is refused in: a refusal of the head's fit
    that the library words with a ridge and advice a person cannot act on
    is said plainly."""
    library = ("no head was trained: every row of embeddings holds 1 value, and a ridge is chosen from rows of at "
               "least two values; give a ridge to fit a head to rows of one value")
    taught = X._taught
    X._taught = lambda *a, **k: (None, None, library)
    try:
        with _Captures():
            saved = [m for m in _run(trainee_hub()) if m.get("type") == "saved"]
    finally:
        X._taught = taught
    assert [m["no_head"] for m in saved] == [
        "no head was trained: every embedding holds 1 value, and the Command Center trains a head only from "
        "embeddings of at least two values"], saved


def _program_trains(training) -> dict:
    """What the program answers a training file, as status and body."""
    try:
        return dict(status=200, body=json.loads(run(hub.api_head_train(Req(dict(training=training)))).body))
    except hub.web.HTTPException as e:
        return dict(status=e.status, body=e.text)


def test_the_program_and_the_browser_answer_the_same_training_file_the_same_way():
    """Heads, scores, the reasons there is none, and the refusals, for the
    same files, from the library through the program and from the package
    through the page's browser link."""
    node = shutil.which("node") or shutil.which("nodejs")
    assert node, "node is not on PATH, so the browser link cannot be run"
    with _Captures() as here:
        h = trainee_hub()
        s = [m for m in _run(h) if m.get("type") == "saved"][0]
        training = json.loads((here / f"{s['label']}.training.json").read_text())
    w = training["windows"]
    files = [training,
             dict(training, windows=[x for x in w if x["label"] == 1]),
             dict(training, windows=w[:4]),
             dict(training, windows=[]),
             dict(training, windows=[dict(w[0], label=2)] + w[1:]),
             # The encoder's floats, which a head is given quantized.
             dict(training, windows=[dict(x, embedding=[v / 100 for v in x["embedding"]]) for x in w]),
             dict(training, encoderId=None, name=None),
             *_undetermined(training), _one_value(training),
             *_not_training(training)]
    path = pathlib.Path(tempfile.mkdtemp(prefix="cc_training_")) / "files.json"
    path.write_text(json.dumps(files))
    r = subprocess.run([node, str(pathlib.Path(__file__).resolve().parent / "browser_link.mjs")],
                       capture_output=True, text=True, timeout=120, env=dict(os.environ, TRAIN_FROM=str(path)))
    out = pathlib.Path(str(path) + ".out")
    assert out.exists(), f"the browser link trained nothing: {r.stdout[-400:]}{r.stderr[-400:]}"
    theirs = json.loads(out.read_text())
    assert len(theirs) == len(files)
    for i, (f, browser) in enumerate(zip(files, theirs)):
        mine = _program_trains(f)
        assert mine == browser, f"file {i}:\n  program: {json.dumps(mine)[:400]}\n  browser: {json.dumps(browser)[:400]}"
    assert theirs[0]["body"]["head"] == s["head"], "the browser did not train the run's head"
    floats = theirs[5]["body"]
    assert floats["head"] and floats["score"]["total"] > 0, f"the floats trained no head: {floats}"


def test_a_runs_training_data_can_be_fetched_to_keep():
    with _Captures() as here:
        h = trainee_hub()
        s = [m for m in _run(h) if m.get("type") == "saved"][0]
        sent = run(hub.api_training(Req(label=s["label"])))
        assert pathlib.Path(sent._path) == here / f"{s['label']}.training.json"
        assert refused(hub.api_training, Req(label="../x")) == 400
        assert refused(hub.api_training, Req(label="no_such")) == 404


def test_a_recordings_training_data_is_deleted_with_it():
    with _Captures() as here:
        h = trainee_hub()
        s = [m for m in _run(h) if m.get("type") == "saved"][0]
        out = body_of(run(hub.api_delete(Req(dict(labels=[s["label"]])))))
        assert ".training.json" in out["deleted"][0]["files"]
        assert not (here / f"{s['label']}.training.json").exists()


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
