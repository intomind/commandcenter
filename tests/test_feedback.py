"""Reporting an issue or requesting a feature from the page, against a
stand-in for the address.

    python3 tests/test_feedback.py

The page's own script runs here, in tests/page_render.js, and every request
it makes outside its own origin goes to a stand-in there that keeps what it
is sent and answers as each test tells it, so nothing reaches the real
address. Every sentence a person reads on the way is one of the words
held in tests/feedback-words.json.
The device shown is the program's own status of a stand-in device, its
update site served from the tests' own files.
"""
from __future__ import annotations
import json, pathlib, re, sys, traceback

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from test_hub import HUB_HTML, PAGE_ROUTES, ROOT, _hub_1_3, render_page, run, site, update_source   # noqa: E402

#: WORDS holds the sentences, as tests/feedback-words.json holds them,
#: byte for byte, and SAY holds them without the file's note.
WORDS = json.loads((ROOT / "tests" / "feedback-words.json").read_text())
SAY = {k: v for k, v in WORDS.items() if k != "about"}
#: SOURCE is where reports go, as the page names it.
SOURCE = "https://feedback.intomind.com"
#: CHROME is what Chrome on Windows says of itself.
CHROME = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/142.0.0.0 Safari/537.36")
#: EMAIL is the email the contact notes here give, at a domain kept for
#: examples.
EMAIL = "a@example.com"
#: ID matches a report's id: three groups of four of the 32 letters and digits.
ID = re.compile(r"[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{4}(?:-[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{4}){2}")
#: REPORT_KEYS and CONTACT_KEYS name everything a report and a contact note may hold.
REPORT_KEYS = {"id", "kind", "text", "error", "app", "version", "system", "device"}
CONTACT_KEYS = {"id", "email", "name", "updates"}
#: OPTIONS names the options every request carries: no cookie, no referrer,
#: JSON, and a way to give up on it.
OPTIONS = ["body", "credentials", "headers", "method", "referrerPolicy", "signal"]
#: TAKEN is the answer of a report or a note that is taken.
TAKEN = {"status": 200, "body": {"ok": True}}


def program_status(listed: bool = True, product: str = "Example Device") -> dict:
    """program_status() gives the program's status with one stand-in device
    held, on hardware 1.2.0, firmware 1.4.6, running the model the site
    names, Mu 171K, and named Ada's Blue IntoMind One by the person who
    keeps it. The site's list names its hardware as `product`, or names
    other hardware only."""
    files = site()
    files["devices.json"] = json.dumps({"devices": [dict(name=product, folder="one",
                                                         hardware=["1.2.0" if listed else "1.1.7"])]}).encode()
    with update_source(files):
        u = _hub_1_3()
        u.live = True
        run(u.configure(dict(name="Ada", adjective="Blue")))

        async def read():
            await u.read_model_id()
            await u.hub.check_latest()
        run(read())
        return json.loads(json.dumps(u.hub.status(), default=str))


def feedback(steps, answers=(), ua=CHROME, **more) -> dict:
    """feedback() runs the page through `steps`, the stand-in answering
    `answers` in turn, and gives what it showed and sent."""
    return render_page({"scenario": "feedback", "routes": PAGE_ROUTES, "steps": list(steps),
                        "feedback_answers": list(answers), "user_agent": ua, **more})


def bodies(out) -> list:
    """bodies() gives every request the stand-in was sent, as its address
    and its JSON."""
    return [(c["url"], json.loads(c["body"])) for c in out["all_sent"]]


def shown(step) -> list:
    """shown() gives the parts of a step a person sees, by name, in order."""
    return [n for n in step["order"] if step["parts"][n]["shown"]] if not step["hidden"] else []


def issue(text="The trace froze after a minute.") -> list:
    """issue() gives the steps that open the card, type `text` and press Send."""
    return [{"open": True}, {"type": text}, {"press": "send"}]


def test_every_sentence_is_the_file_s_word_for_word():
    """The words are in tests/feedback-words.json, the page's own table is that
    file's sentences, and every sentence the footer's link, the card, its
    two steps, an error notice and its two steps show is one of them, the
    count with the characters typed in it, and each of them is shown."""
    assert set(WORDS) == {"about", *SAY}
    block = re.search(r"\nconst FEEDBACK_SAY=(\{.*\});\n", HUB_HTML)
    assert block, "the page has no FEEDBACK_SAY"
    assert json.loads(block.group(1)) == SAY
    status = program_status()
    out = feedback([{"status": status}, *issue("abc"), {"email": EMAIL}, {"press": "send"},
                    {"anywhere": True}, {"toast": ["Something went wrong", "The device stopped answering.", "err"]},
                    {"press": "report", "in": "notice"}, {"press": "send", "in": "notice"}],
                   answers=[{"status": 500}, TAKEN, TAKEN])
    seen = set()
    for st in out["steps"]:
        seen |= {st["link"], st["title"]}
        for n in st["notices"]:
            if n["report"]:
                seen.add(n["report"])
        for form in [st["card"]] + [n["form"] for n in st["notices"]]:
            for step in (form or {}).values():
                for p in step["parts"].values():
                    if p["shown"] and p["text"].strip():
                        seen.add(p["text"].strip())
                    if p["shown"] and p["placeholder"]:
                        seen.add(p["placeholder"])
    counts = {t for t in seen if re.fullmatch(r"\d+ / 300", t)}
    assert counts == {"0 / 300", "3 / 300"}, counts
    assert seen - counts <= set(SAY.values()), sorted(seen - counts - set(SAY.values()))
    assert seen - counts == set(SAY.values()) - {SAY["count"]}, sorted(set(SAY.values()) - seen)
    assert SAY["link"] == out["steps"][0]["link"] and out["steps"][1]["title"] == SAY["title"]


def test_an_issue_with_both_boxes_ticked_with_each_unticked_and_with_no_device():
    """Both boxes ticked, the report carries the operating system and the
    browser and the device shown: the name the site's list gives its
    hardware, its hardware, its firmware and its model's name. Each box
    unticked leaves its part out, and with no device shown the device's box
    does not show and nothing of a device is sent. Served by the program the
    report says `program`, and opened alone `page`. The device's own name is
    never sent, and with the list naming other hardware the product is the
    one the device gives."""
    status = program_status()
    assert status["linked"][0]["update"]["product"] == "Example Device"
    system = {"os": "Windows", "browser": "Chrome 142"}
    device = {"product": "Example Device", "hardware": "1.2.0", "firmware": "1.4.6", "model": "Mu 171K"}
    words = "The trace froze after a minute."

    def sent(*steps, link=None, before=({"status": status},)):
        out = feedback([*before, *issue(words)[:2], *steps, {"press": "send"}], **({"link": link} if link else {}))
        [(url, body)] = bodies(out)
        assert url == SOURCE + "/report", url
        assert ID.fullmatch(body.pop("id")), body
        return out, body

    out, both = sent()
    assert both == dict(kind="issue", text=words, app="program", version="1.4.5", system=system, device=device), both
    assert list(both) == ["kind", "text", "app", "version", "system", "device"], list(both)
    assert shown(out["steps"][-2]["card"]["step1"]) == ["text", "count", "system", "device", "send", "cancel"]
    assert status["linked"][0]["actual"]["composed_name"] == "Ada's Blue IntoMind One"
    assert "Ada" not in json.dumps(both) and status["linked"][0]["name"] not in json.dumps(both)
    _, no_system = sent({"untick": "system"})
    assert no_system == dict(kind="issue", text=words, app="program", version="1.4.5", device=device), no_system
    _, no_device = sent({"untick": "device"})
    assert no_device == dict(kind="issue", text=words, app="program", version="1.4.5", system=system), no_device
    _, neither = sent({"untick": "system"}, {"untick": "device"})
    assert neither == dict(kind="issue", text=words, app="program", version="1.4.5"), neither
    out, none = sent(before=())
    assert none == dict(kind="issue", text=words, app="program", version="1.4.5", system=system), none
    assert shown(out["steps"][0]["card"]["step1"]) == ["text", "count", "system", "send", "cancel"]
    _, alone = sent(link="browser")
    assert alone["app"] == "page" and alone["device"] == device, alone
    _, unlisted = sent(before=({"status": program_status(listed=False)},))
    assert unlisted["device"] == {"product": "IntoMind One", "hardware": "1.2.0", "firmware": "1.4.6"}, unlisted
    # The device's box follows the page: it shows once a device joins, its
    # link up, mid-report, and goes once none is shown. The card stays open
    # with what was typed, and the connected card, which opens by itself,
    # does not open over it, then or later.
    out = feedback([{"open": True}, {"type": words}, {"status": status}, {"status": {**status, "linked": []}},
                    {"status": status}])
    assert status["linked"][0]["connected"] is True
    assert [shown(s["card"]["step1"]) for s in out["steps"]] == [
        ["text", "count", "system", "send", "cancel"], ["text", "count", "system", "send", "cancel"],
        ["text", "count", "system", "device", "send", "cancel"], ["text", "count", "system", "send", "cancel"],
        ["text", "count", "system", "device", "send", "cancel"]]
    assert all(s["open"] and not s["connect"] for s in out["steps"]), [(s["open"], s["connect"]) for s in out["steps"]]
    assert all(s["card"]["step1"]["parts"]["text"]["value"] == words for s in out["steps"][1:])


def test_the_300_character_limit_the_count_and_send_not_working_on_an_empty_box():
    """The box takes at most 300 characters, its faint hint is the file's,
    and the count beside it says how many are typed. Send does not work on
    an empty box or one of spaces alone, and a press on it then sends
    nothing. What is sent is at most 300 characters."""
    out = feedback([{"open": True}, {"press": "send"}, {"type": "   \n\t "}, {"press": "send"},
                    {"type": "a" * 300}, {"type": "b" * 301}, {"press": "send"}])
    box, first, spaces, _, full = (s["card"]["step1"]["parts"] for s in out["steps"][:5])
    assert box["text"]["max"] == 300 and box["text"]["placeholder"] == SAY["ask"] and box["text"]["tag"] == "TEXTAREA"
    assert box["count"]["text"] == "0 / 300" and box["send"]["disabled"], box
    assert first["send"]["disabled"] and spaces["send"]["disabled"] and spaces["count"]["text"] == "6 / 300"
    assert full["count"]["text"] == "300 / 300" and not full["send"]["disabled"]
    assert [s["sent"] for s in out["steps"][:6]] == [[]] * 6
    [(_, body)] = bodies(out)
    assert body["text"] == "b" * 300, len(body["text"])


def test_a_report_that_is_not_taken_and_one_that_never_answers():
    """A report answered with any status but 200, with 200 and anything but
    {"ok": true}, with what is not JSON, or not reached says it could not
    be sent and keeps what was typed, with Send working again. While a
    report is on its way Send does not work, and one with no answer in 20
    seconds is given up and said the same way. The report sent again is the
    same report, with the same id, and once taken the card goes to step 2."""
    words = "Recording stopped by itself."
    answers = [{"status": 500, "body": {"ok": True}}, {"status": 200, "body": {"ok": False}},
               {"status": 200, "text": "ok"}, {"status": 201, "body": {"ok": True}}, "unreachable", "never", TAKEN]
    steps = issue(words) + [{"press": "send"}] * 4 + [{"press": "send"}, {"elapse": 20000}, {"press": "send"}]
    out = feedback(steps, answers=answers)
    tries = out["steps"][2:]
    for st in tries[:5]:
        one = st["card"]["step1"]
        assert shown(one) == ["text", "count", "system", "failed", "send", "cancel"], shown(one)
        assert one["parts"]["text"]["value"] == words and not one["parts"]["send"]["disabled"]
        assert one["parts"]["failed"]["text"] == SAY["failed"] and st["card"]["step2"]["hidden"]
    waiting, given_up, taken = tries[5:]
    assert waiting["waiting"] == 1 and waiting["card"]["step1"]["parts"]["send"]["disabled"], waiting["waiting"]
    assert not waiting["card"]["step1"]["parts"]["failed"]["shown"] and not waiting["sent"][0]["aborted"]
    assert given_up["waiting"] == 0 and given_up["card"]["step1"]["parts"]["failed"]["shown"]
    assert out["all_sent"][5]["aborted"] is True
    assert given_up["card"]["step1"]["parts"]["text"]["value"] == words
    assert taken["card"]["step1"]["hidden"] and shown(taken["card"]["step2"]) == \
        ["sent", "contact", "email", "name", "updates", "send", "skip"], shown(taken["card"]["step2"])
    ids = {body["id"] for _, body in bodies(out)}
    assert len(out["all_sent"]) == 7 and len(ids) == 1 and all(body["text"] == words for _, body in bodies(out))


def test_the_contact_step():
    """Step 2: the name can be typed in only while the email is a valid one,
    and Send works only with one. A valid email is at most 254 characters
    and matches the rule a contact note is held to where it is received,
    which the page holds as EMAIL_RULE. The note carries the report's id, the
    email, the name, left out when empty, and whether updates are wanted,
    ticked unless unticked. One not taken says so and keeps what was typed,
    and one taken says it was sent and closes on the next press. No thanks
    closes the card and sends nothing more, and so does Cancel."""
    support = "support@intomind.com"
    user, domain = support.split("@")
    invalid = ["", user, user + "@", "@" + domain, user + "@intomind", user + "@intomind.c", user + " @" + domain,
               user + "@@" + domain, "a@" + support, support + " ", "a@.co", "a@b", "a b@c.de", "a@b.c", "<a@b.co>",
               "a@b.co,", "s" * (255 - len(domain) - 1) + "@" + domain]
    valid = ["a@example.com", "first.last+tag@sub.example.org", "s" * (254 - len("@example.com")) + "@example.com"]
    out = feedback(issue() + [{"email": e} for e in invalid + valid])
    assert "const EMAIL_RULE=/^[^\\s@<>\"',;:\\\\]+@[^\\s@<>\"',;:\\\\]+\\.[^\\s@<>\"',;:\\\\]{2,}$/;" in HUB_HTML
    for e, st in zip(invalid + valid, out["steps"][3:]):
        parts = st["card"]["step2"]["parts"]
        assert parts["name"]["disabled"] == parts["send"]["disabled"] == (e not in valid), (e, parts["name"])
    assert len(valid[-1]) == 254 and len(invalid[-1]) == 255
    parts = out["steps"][2]["card"]["step2"]["parts"]
    assert parts["email"]["max"] == 254 and parts["name"]["max"] == 80 and parts["updates"]["checked"] is True
    assert parts["email"]["type"] == "email"

    out = feedback(issue() + [{"email": EMAIL}, {"name": "  Ada  "}, {"press": "send"},
                              {"press": "send"}, {"anywhere": True}],
                   answers=[TAKEN, {"status": 503}, TAKEN])
    (_, report), (_, failed), (_, note) = bodies(out)
    assert failed == note == {"id": report["id"], "email": EMAIL, "name": "Ada", "updates": True}
    assert list(note) == ["id", "email", "name", "updates"]
    not_taken, taken, closed = out["steps"][-3:]
    assert shown(not_taken["card"]["step2"]) == ["sent", "contact", "email", "name", "updates", "failed", "send", "skip"]
    assert not_taken["card"]["step2"]["parts"]["email"]["value"] == EMAIL \
        and not_taken["card"]["step2"]["parts"]["name"]["value"] == "  Ada  "
    assert taken["open"] and shown(taken["card"]["step2"]) == ["sent"] and taken["card"]["step2"]["parts"]["sent"]["text"] == SAY["sent"]
    assert not closed["open"] and closed["card"] is None and closed["sent"] == []

    out = feedback(issue() + [{"email": EMAIL}, {"untick": "updates"}, {"press": "send"}])
    [_, (url, note)] = bodies(out)
    assert url == SOURCE + "/contact" and note == {"id": note["id"], "email": EMAIL, "updates": False}, note

    out = feedback(issue() + [{"email": EMAIL}, {"press": "skip"}, {"anywhere": True}])
    assert len(out["all_sent"]) == 1 and not out["steps"][-2]["open"] and out["steps"][-2]["card"] is None
    out = feedback([{"open": True}, {"type": "x"}, {"press": "cancel"}])
    assert out["all_sent"] == [] and not out["steps"][-1]["open"]
    # Each opening of the card is a new report, with an id of its own.
    out = feedback(issue() + [{"press": "skip"}] + issue())
    assert len({body["id"] for _, body in bodies(out)}) == 2


def test_what_is_typed_is_kept_until_the_report_is_sent_or_canceled():
    """What a person typed is kept until it is sent or they press Cancel.
    The card closed by another card opening, the device list, opens again
    with the same text, count and boxes, and the report then sent has the
    id of the one tried before it.
    Once a report is taken, the contact step's email, name and box are kept
    the same way until the note is taken or No thanks is pressed. Cancel, No
    thanks and a note taken each end the report, and the next opening is a
    new report, with an empty box and an id of its own."""
    words = "The trace froze after a minute."
    out = feedback([{"open": True}, {"type": words}, {"untick": "system"}, {"press": "send"},
                    {"card": "picker"}, {"open": True}, {"press": "send"}],
                   answers=[{"status": 500}, TAKEN])
    left = out["steps"][3]["card"]["step1"]
    assert shown(left) == ["text", "count", "system", "failed", "send", "cancel"], shown(left)
    for closed, opened in ((4, 5),):
        assert not out["steps"][closed]["open"] and out["steps"][closed]["card"] is None
        again = out["steps"][opened]["card"]["step1"]
        assert out["steps"][opened]["open"] and again == left, (opened, again)
    assert left["parts"]["text"]["value"] == words and left["parts"]["count"]["text"] == "31 / 300" \
        and left["parts"]["system"]["checked"] is False and left["parts"]["device"]["checked"] is True
    (_, tried), (_, taken) = bodies(out)
    assert tried == taken and tried["text"] == words and "system" not in tried, (tried, taken)
    assert shown(out["steps"][-1]["card"]["step2"]) == ["sent", "contact", "email", "name", "updates", "send", "skip"]

    out = feedback(issue(words) + [{"email": EMAIL}, {"name": "Ada"}, {"untick": "updates"}, {"card": "picker"},
                                   {"open": True}, {"press": "send"}, {"anywhere": True}, {"open": True}])
    kept = out["steps"][-4]["card"]
    assert kept["step1"]["hidden"] and shown(kept["step2"]) == ["sent", "contact", "email", "name", "updates", "send", "skip"]
    assert kept["step2"]["parts"]["email"]["value"] == EMAIL and kept["step2"]["parts"]["name"]["value"] == "Ada" \
        and kept["step2"]["parts"]["updates"]["checked"] is False, kept["step2"]["parts"]
    (_, report), (_, note) = bodies(out)
    assert note == {"id": report["id"], "email": EMAIL, "name": "Ada", "updates": False}, note
    fresh = out["steps"][-1]["card"]["step1"]
    assert out["steps"][-2]["card"] is None and shown(fresh) == ["text", "count", "system", "send", "cancel"]
    assert fresh["parts"]["text"]["value"] == "" and fresh["parts"]["count"]["text"] == "0 / 300"

    # Cancel and No thanks end the report, and what comes after is new.
    out = feedback(issue(words) + [{"press": "cancel"}, {"open": True}, {"type": "Another."}, {"press": "send"},
                                   {"email": EMAIL}, {"press": "skip"}, {"open": True}],
                   answers=[{"status": 500}, TAKEN])
    after_cancel = out["steps"][4]["card"]["step1"]["parts"]
    assert after_cancel["text"]["value"] == "" and after_cancel["count"]["text"] == "0 / 300", after_cancel
    after_skip = out["steps"][-1]["card"]
    assert not after_skip["step1"]["hidden"] and after_skip["step2"]["hidden"]
    assert after_skip["step1"]["parts"]["text"]["value"] == "" and after_skip["step2"]["parts"]["email"]["value"] == ""
    (_, first), (_, second) = bodies(out)
    assert first["id"] != second["id"] and second["text"] == "Another.", (first, second)


def test_an_error_notice():
    """Every error notice carries Report this as an issue, and a warning and
    a plain note do not. Its press shows step 1 in the notice, the two
    boxes and Send with no text box and no Cancel, under the error's own
    words, which stay. Sent, the report is of the kind `error` and carries
    the title, a colon and a space, and the body, at most 500 characters,
    in place of a person's words. Then step 2, in the notice, whose No
    thanks closes the notice, and whose note taken closes it on the next
    press."""
    status = program_status()
    out = feedback([{"status": status}, {"toast": ["Saved", "A note.", ""]},
                    {"toast": ["Careful", "A warning.", "warn"]},
                    {"toast": ["Could not connect", "The device did not answer.", "err"]},
                    {"press": "report", "in": "notice"}, {"press": "send", "in": "notice"}])
    after = out["steps"][3]["notices"]
    assert [n["report"] for n in after] == [None, None, SAY["error.button"]], after
    error = out["steps"][4]["notices"][-1]
    assert error["texts"][1:3] == ["Could not connect", "The device did not answer."] and error["report"] is None, error
    assert shown(error["form"]["step1"]) == ["system", "device", "send"] and error["form"]["step2"]["hidden"]
    assert out["steps"][4]["sent"] == []
    [(url, body)] = bodies(out)
    assert url == SOURCE + "/report" and ID.fullmatch(body["id"])
    assert {k: v for k, v in body.items() if k != "id"} == dict(
        kind="error", error="Could not connect: The device did not answer.", app="program", version="1.4.5",
        system={"os": "Windows", "browser": "Chrome 142"},
        device={"product": "Example Device", "hardware": "1.2.0", "firmware": "1.4.6", "model": "Mu 171K"}), body
    sent = out["steps"][5]["notices"][-1]
    assert sent["texts"][1:3] == ["Could not connect", "The device did not answer."]
    assert sent["form"]["step1"]["hidden"] and shown(sent["form"]["step2"]) == \
        ["sent", "contact", "email", "name", "updates", "send", "skip"]
    assert not out["steps"][5]["open"], "the card opened for a notice"

    long = "x" * 600
    out = feedback([{"toast": ["Run failed", long, "err"]}, {"press": "report", "in": "notice"},
                    {"untick": "system", "in": "notice"}, {"press": "send", "in": "notice"},
                    {"press": "skip", "in": "notice"}])
    [(_, body)] = bodies(out)
    assert body["error"] == ("Run failed: " + long)[:500] and "text" not in body and "system" not in body, body
    assert "device" not in body and out["steps"][-1]["notices"] == []
    out = feedback([{"toast": ["Something went wrong", "", "err"]}, {"press": "report", "in": "notice"},
                    {"press": "send", "in": "notice"}, {"email": EMAIL, "in": "notice"},
                    {"press": "send", "in": "notice"}, {"anywhere": True}])
    (_, report), (_, note) = bodies(out)
    assert report["error"] == "Something went wrong" and note["id"] == report["id"], (report, note)
    assert shown(out["steps"][-2]["notices"][0]["form"]["step2"]) == ["sent"] and out["steps"][-1]["notices"] == []


def test_nothing_is_sent_before_send_and_nothing_but_the_fields_above():
    """Opening the card, typing, ticking and unticking, an error notice and
    its button send nothing. Each request is a POST of JSON to the address,
    with no cookie and no referrer, of a report or a contact note holding
    only the fields the design names, the system's each at most 80
    characters and the device's each at most 40, and the page asks its own
    routes nothing about it."""
    status = program_status()
    update = status["linked"][0]["update"]
    update["product"], update["installed"]["firmware"] = "P" * 60, "9" * 60
    odd = "Mozilla/5.0 (" + "Q" * 90 + ") Unknown/1.0"
    out = feedback([{"status": status}, {"open": True}, {"type": "x"}, {"untick": "system"},
                    {"toast": ["Run failed", "No.", "err"]}, {"press": "report", "in": "notice"},
                    {"press": "send"}, {"email": EMAIL}, {"name": "Ada"}, {"press": "send"},
                    {"press": "send", "in": "notice"}], ua=odd, platform="Linux x86_64")
    assert all(st["sent"] == [] for st in out["steps"][:6]), [st["sent"] for st in out["steps"][:6]]
    requests = [r for st in out["steps"] for r in st["sent"]]
    assert [r["url"] for r in requests] == [SOURCE + "/report", SOURCE + "/contact", SOURCE + "/report"]
    for r in requests:
        assert r["method"] == "POST" and r["headers"] == {"content-type": "application/json"} \
            and r["credentials"] == "omit" and r["referrerPolicy"] == "no-referrer" and r["options"] == OPTIONS, r
    (_, report), (_, note), (_, error) = bodies(out)
    assert set(report) <= REPORT_KEYS and set(error) <= REPORT_KEYS and set(note) == CONTACT_KEYS
    assert not ({"text", "error"} <= set(report) or {"text", "error"} <= set(error))
    assert set(error["system"]) == {"os", "browser"} and error["system"]["os"] == "Linux x86_64" \
        and error["system"]["browser"] == odd[:80], error["system"]
    assert report["device"] == {"product": "P" * 40, "hardware": "1.2.0", "firmware": "9" * 40, "model": "Mu 171K"}
    asked = [c["url"] for c in out["fetches"]]
    assert not [u for u in asked if "feedback" in u or "report" in u or "contact" in u], asked
    # The page sends to the address in one place, and names it once.
    assert HUB_HTML.count("FEEDBACK_SOURCE+") == 1 and HUB_HTML.count(SOURCE) == 3, HUB_HTML.count(SOURCE)
    assert "const FEEDBACK_SOURCE='https://feedback.intomind.com';" in HUB_HTML


def test_the_operating_system_and_the_browser_are_what_the_browser_says():
    """The platform the browser names where it names one, or the system and
    the browser its user agent names, with the browser's major version."""
    cases = [
        (CHROME, None, ("Windows", "Chrome 142")),
        (CHROME, "macOS", ("macOS", "Chrome 142")),
        ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
         "Version/18.1 Safari/605.1.15", None, ("macOS", "Safari 18")),
        ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
         "Version/18.1 Mobile/15E148 Safari/604.1", None, ("iOS", "Safari 18")),
        ("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Mobile "
         "Safari/537.36", None, ("Android", "Chrome 142")),
        ("Mozilla/5.0 (X11; Linux x86_64; rv:145.0) Gecko/20100101 Firefox/145.0", None, ("Linux", "Firefox 145")),
        ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 "
         "Safari/537.36 Edg/142.0.0.0", "Windows", ("Windows", "Edge 142")),
        ("Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 "
         "Safari/537.36", None, ("ChromeOS", "Chrome 142")),
    ]
    for ua, platform, (os, browser) in cases:
        out = feedback(issue(), ua=ua, **({"ua_platform": platform} if platform else {}))
        [(_, body)] = bodies(out)
        assert body["system"] == {"os": os, "browser": browser}, (ua, body["system"])


def test_the_report_carries_this_command_center_s_version_and_an_id_of_the_browser_s_random_numbers():
    """The version is one named constant, this release's, which the package
    the page vendors shares, and each id is three groups of four of the 32
    letters and digits, made from the browser's secure random numbers."""
    assert HUB_HTML.count("const COMMAND_CENTER_VERSION='1.4.5';") == 1
    assert "const VENDOR='./vendor/intomind-sdk-1.4.5/index.js';" in HUB_HTML
    assert "crypto.getRandomValues(" in HUB_HTML and "Math.random" not in HUB_HTML
    out = feedback([step for _ in range(6) for step in issue() + [{"press": "skip"}]])
    ids = [body["id"] for _, body in bodies(out)]
    assert out["version"] == "1.4.5" and out["source"] == SOURCE
    assert len(ids) == 6 and len(set(ids)) == 6 and all(ID.fullmatch(i) for i in ids), ids


def test_one_card_at_a_time():
    """The card opens from the footer's link, whether or not the program
    serves the page. A card a person opens, the device list or Report an
    issue or request a feature, closes whichever other card is open, the
    connected card too, so one shows at a time. The connected card opens by
    itself when a device joins, and never closes a card a person opened:
    while one is open it does not open, and it counts as shown, so it does
    not open once that card is closed either."""
    for link in ("server", "browser"):
        out = feedback([{"open": True}], link=link)
        assert out["steps"][0]["open"], link
        assert out["steps"][0]["link"] == SAY["link"]
    status = program_status()
    gone = {**status, "linked": []}
    person = ["picker", "feedback"]
    steps, want = [], []
    for first in person:
        for then in person:
            if first != then:
                steps += [{"open": first}, {"open": then}]
                want += [[first], [then]]
    then = steps[-1]["open"]
    for card in person:
        # The connected card, open with nothing else, closed by the card a
        # person opens, then the device gone, so it may join again.
        steps += [{"close": then}, {"status": status}, {"open": card}, {"status": gone}]
        want += [[], ["connect"], [card], [card]]
        then = card
    for card in ["feedback"]:
        # A device that joins while a person's card is open, the card closed,
        # and the device's status again: the connected card never opens.
        steps += [{"close": then}, {"status": gone}, {"open": card}, {"status": status}, {"close": card},
                  {"status": status}]
        want += [[], [], [card], [card], [], []]
        then = card
    cards = render_page({"scenario": "cards", "routes": PAGE_ROUTES, "steps": steps})["steps"]
    wrong = [(i, steps[i], c["shown"], w) for i, (c, w) in enumerate(zip(cards, want)) if c["shown"] != w]
    assert len(cards) == len(want) == 4 + 8 + 6 and not wrong, wrong
    assert '<a href="#" id=fbLink></a>' in HUB_HTML.split("<footer>")[1].split("</footer>")[0]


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
