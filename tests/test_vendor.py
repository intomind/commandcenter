"""The JavaScript package the page carries, file for file.

    python3 tests/test_vendor.py

web/vendor/intomind-sdk-1.4.5 holds the files of the package a browser
loads for the page, and its license, and nothing else. They are the
files `npm pack` puts in the package, byte for byte, less
`capture/node.js`, which reads a folder on disk in Node and which no
browser loads. Each is pinned here
by its SHA-256, so a file edited in place, added, or left out fails here
rather than in somebody's browser, and every import in it reaches a file
it holds.
"""
from __future__ import annotations

import hashlib
import pathlib
import re
import sys

VENDOR = pathlib.Path(__file__).resolve().parent.parent / "web" / "vendor" / "intomind-sdk-1.4.5"

SHA256 = {
    "LICENSE": "8d56b405468aad11f87ab5763f901e276e08d9646ff5c8481b1762b6b789e9ed",
    "analysis.js": "1627eac0deab270d49f5583a431211f5381337ebeab64297750e265e25affeb5",
    "audio.js": "5f55d543e73aba13258d1aa4380d9c78fdc9d8d9a133ed0faded48b3d600aa53",
    "boundary.js": "3139bd73a625ce2f3ff06532d6f5f4cc90304c295af76b32c9b253cd93d92ca4",
    "capture/clock.js": "e3d68bd58d3fa7c191723161ae28c89d2b0e581a4216810049c884ccb3b71058",
    "capture/edf.js": "4e7e9c68fed74f07877e6d2039fba98ddf08601f87ce91d569340b4ab514b6ff",
    "capture/errors.js": "f6ff93d9899bf507ffba12de1281b0e85a08a3b5f3020d98e6e995d30bd32f89",
    "capture/export.js": "c0678740e7158bc1b6378226f4d56d20bc52403790f53e61920d4258d48861ac",
    "capture/hdf5.js": "eacc8614b8cc79b9efac189a68a85faecfbc7ac0e3b376c2f999b799569624ed",
    "capture/index.js": "c427c37862186e57dc818e337388fd3282c86eca507786edcd8555b9bb2813d2",
    "capture/kinds.js": "54b89c1dfb1bc678dc735c2309af1509d962033cd9deb3522f33b4c348a3d5bb",
    "capture/montage.js": "0f864273eb227a4f8b740614a8d8ce81e7b3c5ba2a41d55254b77a3567d02e6b",
    "capture/npy.js": "7e21cf08a9f4fe8a17786bfe848182a59ccea5e1328d82a335ef6f701486b20f",
    "capture/placement.js": "98d07298c9cfb331b6531644028fcddd8767caa6d64419e26fc206e12fd05aa1",
    "capture/pyfmt.js": "e2e7bb9c66b1b25b50bf068a3bf3e1a97617c92c337393f1aacbc964ed7ba863",
    "capture/pyjson.js": "bc8bba517a76c270c306f545ad6e4b80f1c2332d03c9fa9ede9d502d18e4225a",
    "capture/record.js": "137962e73af0de6171babff8af4c67cd8d678a1c227821a8bd9203ab771982c7",
    "capture/recording.js": "f89f16dd80d66b1c9d81c574302b9fd6128e2debe612503ef992e7ed16fb1a4c",
    "capture/unprintable.js": "fc6d2da92cfd479b084df36377b45a7a505940968d4496678853ed586e795a53",
    "capture/version.js": "4c8ed3caadd7dd5fe542bf1abbe7465374bdd079b3d056d3e630662d56f1ef90",
    "capture/zip.js": "34c049a494aff388e8fb37bb0cb85d70170ae2efa1d741ce933af042dcd2c149",
    "daisy-chain.js": "65985405128c39cb8d9db9ec20ae6100727de510babcea1a95918d7274174499",
    "digest.js": "8e357d10ea895040331d94e4327a611d58ac3fde22c3b2fee2f74a9fdb38bf47",
    "experiments.js": "37d9a2b4c6862275e49c7fd56d7bb52874b092bf174b95df704413d703354d26",
    "firmware.js": "3493969874175d5307e3a13aa96ef5abdae18b26838ba395d724105e92807601",
    "index.js": "9b76b53a02e690ae8e2e6434cbe13bc38d5cb0879bf2c7c2eced8b8267a293a1",
    "instrument.js": "1b1833cb3964d09780260ef9da6fbcebb313c9bf1c7c4ef8602d0a63a99905f9",
    "model.js": "57c55353a87003446b83214d0002408313ad5da85f7052df4a3af8d5d185ca64",
    "numeric.js": "02811abdf4fd632c60305a0e3648292564745b13e99d6ca235d4ca239c367cea",
    "placement.js": "6a6c569650e803703d6ce011efd3cced9e48799e27a845ef119a05560812a2db",
    "protocol.js": "d2601a53e980fc91b9f2d7e91965d38b0dbda01f5826f1b80ab3e51ccbb06469",
    "py.js": "b15d1dfc9b027d67bbbf13bef6816695f8ad39372d81257babaaa71c167cb405",
    "pyrandom.js": "df638d998f492a5f757338e679cae13edd7293eba61ed07bd921582c5529efa3",
    "refusal.js": "e544df2749f3dd2df5e64d7329c94f4a8ac948a9139253c2f04a257142b0d0da",
    "run.js": "4d6cd6fcde244932286297e9d9f82669fe43631a9cd4602283fbf33c5f33da47",
    "runtime.js": "fa89e680d0107ffac9c4416afdf7134eddda4549e33dab4cf72d887d0900fb8c",
    "session.js": "bbca747c58c90b2d9014d1c9d5311427c260b937dec320cc954ea5b62122e7cb",
    "settings.js": "90e2af87e0ddc1b831c0326883bbb89ab46a3a2190906a127c6a2304023526b4",
    "slot.js": "35e521dcb3eed3e903856cb5639d46d0734dc5e01d7b6da66cc615a372e29f57",
    "stats.js": "e36567a5b79d3183eae66d32f2bee0ebd674f4fb3e5d8aaffee227cfefa791b3",
    "taps.js": "0b2cac1bd6ccd597a0ce1f121dbcfbff7185b224f06bf3b78c8f2045af0820fc",
    "timebase.js": "308d5b6af89e23b59c94a367300f041cf4e98bbe80ac82fad7eab804802da478",
    "timers.js": "10d932c62fc1a3ca58910dc16baf8668540e344555311daf534cb53d20d3fe7f",
    "tones.js": "cfcbdcbaeabe7208224c577d4b6617f25f9f098c6bdd3d1ca79e2347956efd9b",
    "training.js": "2f0bc33e63a9b717f35dba8dc6440d61136785620fb80813741781e8b9098b90",
    "transfer.js": "ee5ac4b87a17e523c6b7d252b1e5bacb5e353fe551561b7c73a7ccb0d7461161",
    "web-bluetooth.js": "2fd2071c64c2a627f0d7d19026e7a0f13c7305a6c340618b3fa6f2f4a65c3709",
}


def test_the_vendored_files_are_these_and_nothing_else():
    found = {p.relative_to(VENDOR).as_posix() for p in VENDOR.rglob("*") if p.is_file()}
    assert found == set(SHA256), (f"the vendored package holds {sorted(found - set(SHA256))} it should not, "
                                  f"and lacks {sorted(set(SHA256) - found)}")


def test_every_vendored_file_is_the_file_pinned_here():
    changed = [name for name, want in SHA256.items()
               if (VENDOR / name).exists() and hashlib.sha256((VENDOR / name).read_bytes()).hexdigest() != want]
    assert not changed, f"not the file pinned here: {changed}"


def test_the_page_loads_the_package_it_carries():
    page = (VENDOR.parent.parent / "index.html").read_text()
    assert "const VENDOR='./vendor/intomind-sdk-1.4.5/index.js';" in page, "the page loads another copy"
    for line in (VENDOR / "index.js").read_text().splitlines():
        if line.startswith("import ") or " from " in line and line.startswith("export "):
            spec = line.split(" from ")[-1].strip().strip(";").strip("'\"")
            assert spec.startswith("./"), f"the package reaches outside itself: {line}"


def test_the_page_alone_reports_the_analysis_version_the_program_does():
    """An analysis through the page alone carries the package's analysis
    version, and through the program the library's: both are 16, so a result
    names the same version through either link."""
    from intomind import analysis as A
    m = re.search(r"^const ANALYSIS_VERSION = (\d+);$", (VENDOR / "analysis.js").read_text(), re.M)
    assert m and int(m.group(1)) == A.ANALYSIS_VERSION == 16, (m and m.group(1), A.ANALYSIS_VERSION)


#: Every module a file of the package names, statically, as `from "./x.js"`.
FROM = re.compile(r"""^\s*(?:import|export)\b[^;]*?\bfrom\s+["'](\.{1,2}/[^"']+)["']""", re.M | re.S)


def test_every_import_in_the_package_reaches_a_file_it_holds():
    missing = []
    for path in sorted(VENDOR.rglob("*.js")):
        for spec in FROM.findall(path.read_text()):
            if not (path.parent / spec).resolve().is_file():
                missing.append(f"{path.relative_to(VENDOR).as_posix()} -> {spec}")
    assert not missing, f"imports of files the package does not hold: {missing}"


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
