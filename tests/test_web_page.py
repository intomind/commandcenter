"""The web page's policy, and the JavaScript package beside it.

    python3 tests/test_web_page.py

The page reaches its own origin, IntoMind's update site and the address
reports of an issue go to, and nothing else: its Content-Security-Policy
says so, and its update reads that same site. The JavaScript package beside
it holds only scripts and its license, each the file `npm pack` put in the
SDK's package, and its entry offers the namespaces the page uses.
"""
from __future__ import annotations

import os
import pathlib
import re
import sys
import tarfile

WEB = pathlib.Path(__file__).resolve().parent.parent / "web"
PAGE = (WEB / "index.html").read_text()
VENDOR = WEB / "vendor" / "intomind-sdk-1.4.5"
UPDATE_SITE = "https://download.intomind.com"
FEEDBACK_SITE = "https://feedback.intomind.com"


def policy() -> dict[str, list[str]]:
    """The page's one Content-Security-Policy, by directive."""
    found = re.findall(r'<meta http-equiv="Content-Security-Policy" content="([^"]*)">', PAGE)
    assert len(found) == 1, f"the page states {len(found)} policies"
    out: dict[str, list[str]] = {}
    for part in found[0].split(";"):
        words = part.split()
        if words:
            out[words[0]] = words[1:]
    return out


def test_the_page_connects_to_its_own_origin_the_update_site_and_the_address_of_reports_and_nothing_else():
    got = policy().get("connect-src")
    assert got == ["'self'", UPDATE_SITE, FEEDBACK_SITE], f"connect-src is {got}"


def test_the_update_reads_the_site_the_policy_allows():
    found = re.findall(r"^const UPDATE_SOURCE='([^']*)';$", PAGE, re.M)
    assert found == [UPDATE_SITE], f"UPDATE_SOURCE is {found}"


#: The license is the GNU Affero General Public License's own text, pinned by
#: tests/test_vendor.py.
NOT_A_SCRIPT = {"LICENSE"}


def test_the_package_holds_only_scripts_and_its_license():
    others = [p.relative_to(VENDOR).as_posix() for p in VENDOR.rglob("*")
              if p.is_file() and p.suffix != ".js" and p.name not in NOT_A_SCRIPT]
    assert not others, f"files that are neither a script nor the license: {others}"


#: The package as `npm pack` made it from the JavaScript SDK: the file
#: INTOMIND_SDK_TARBALL names.
TARBALL = os.environ.get("INTOMIND_SDK_TARBALL", "")
#: What the package holds that no browser loads: the folder store for Node.
NOT_VENDORED = {"capture/node.js"}


def test_every_vendored_file_is_the_file_npm_pack_put_in_the_package():
    tarball = pathlib.Path(TARBALL).expanduser()
    assert TARBALL and tarball.is_file(), ("the package is not on this machine, so the files the page carries cannot "
                                           "be held to it. Set INTOMIND_SDK_TARBALL to the file `npm pack` makes of it.")
    with tarfile.open(tarball) as t:
        packed = {m.name[len("package/"):]: t.extractfile(m).read() for m in t.getmembers() if m.isfile()}
    want = {name[len("dist/"):]: b for name, b in packed.items()
            if name.startswith("dist/") and name.endswith(".js") and name[len("dist/"):] not in NOT_VENDORED}
    want["LICENSE"] = packed["LICENSE"]
    held = {p.relative_to(VENDOR).as_posix(): p.read_bytes() for p in VENDOR.rglob("*") if p.is_file()}
    assert set(held) == set(want), (f"the page carries {sorted(set(held) - set(want))} the package does not, "
                                    f"and lacks {sorted(set(want) - set(held))}")
    changed = [name for name in sorted(want) if held[name] != want[name]]
    assert not changed, f"not the package's own bytes: {changed}"


#: What the package's entry offers the page and a file of a person's own.
NAMESPACES = {"protocol", "capture", "instrument", "experiments", "audio", "analysis", "model", "placement"}


def test_the_package_entry_offers_the_namespaces_the_page_uses():
    got = set(re.findall(r'^export \* as (\w+) from "\./', (VENDOR / "index.js").read_text(), re.M))
    assert got == NAMESPACES, f"the entry offers {sorted(got)}"


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {t.__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
