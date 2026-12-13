"""tools/vbios_corpus_check.py on invented VBIOS images (no third-party bytes, no cargo run)."""
import contextlib
import hashlib
import io
import json
import struct
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import vbios_corpus_check as vcc

CCB40 = (0x05000080, 0x06000d01)          # I2C port 0 (speed nibble 8); DP AUX port 1


def image(device=0x1380, ccb=CCB40, isbn=b"BV"):
    """A PCI image with a BIT 'P' token, a DCB 4.0 header and CCB, and optionally a 0x70 image."""
    b = bytearray(0x800)
    b[0:3] = b"\x55\xaa\x04"
    struct.pack_into("<HH", b, 0x18, 0x40, 0)
    struct.pack_into("<H", b, 0x36, 0x300)
    struct.pack_into("<4sHHHH", b, 0x40, b"PCIR", 0x10de, device, 0, 0x18)
    struct.pack_into("<HHBB", b, 0x50, 4, 0, 0, 0x00 if isbn else 0x80)
    hdr = bytearray(b"\xff\xb8BIT\x00\x00\x01\x0c\x06\x01\x00")
    hdr[11] = (-sum(hdr)) & 0xff
    b[0x100:0x10c] = hdr
    b[0x10c:0x112] = struct.pack("<BBHH", ord("P"), 2, 0x68, 0x200)
    for off, ptr in ((0x00, 0x400), (0x04, 0x410), (0x0c, 0x420), (0x10, 0x430), (0x24, 0x440), (0x28, 0x450)):
        struct.pack_into("<I", b, 0x200 + off, ptr)
    struct.pack_into("<BBBBHI", b, 0x300, 0x40, 0x17, 1, 8, 0x380, 0x4edcbdcb)
    b[0x380:0x384] = bytes((0x40, 4, len(ccb), 4))
    for i, raw in enumerate(ccb):
        struct.pack_into("<I", b, 0x384 + 4 * i, raw)
    if isbn:
        x = bytearray(0x200)
        x[0:2] = b"\x55\xaa"
        struct.pack_into("<H", x, 0x18, 0x40)
        struct.pack_into("<4sHHHH", x, 0x40, b"PCIR", 0x10de, device, 0, 0x18)
        struct.pack_into("<HHBB", x, 0x50, 1, 0, 0x70, 0x80)
        x[0x58:0x64] = b"ISBN\x00\x00\x00\x00\x00\x00" + isbn
        b += x
    return bytes(b)


def nvflash(img, prefix=0x600):
    return b"NVGI" + bytes(prefix - 4) + img


ENVY = """BIT table at 0x0100 version 1.0
BIT table 'P' version 2 at 0x0200 length 0x0068

BIT table 'P' at 0x10c, version 2
0x00: 0x0400 => PERFORMANCE TABLE
0x04: 0x0410 => MEMORY TIMINGS MAPPING TABLE
0x0c: 0x0420 => VOLTAGE TABLE
0x10: 0x0430 => THERMAL TABLE
0x24: 0x0440 => VENTURA TABLE
0x28: 0x0450 => POWER SENSE TABLE

DCB table at 0x0300 version 4.0 unk16 0x01
DCB 0: type 2 [TMDS] I2C 0 heads 0 1 CONN 0 [0x30] conntag 0 LOCAL OR 0 links 0 1 HDMI
DCB 1: type 0 [ANALOG] I2C 0 heads 0 1 CONN 0 [0x30] conntag 0 LOCAL OR 1
DCB 2: type 14 [EOL]
CONN 0: type 0x30 [DVI_I] tag 0 HPD_0
"""


def parsed(base=0, ok=True, pmgr0=0, links_crt=0):
    """What the harness prints for `image()` seen with its image at `base`."""
    out = [{"type": 2, "i2c": 0, "heads": 3, "conn": 0, "bus": 0, "loc": 0, "or": 1, "links": 3,
            "ctype": 0x30, "cloc": 0, "chp": 1, "pmgr": 0, "aux": -1},
           {"type": 0, "i2c": 0, "heads": 3, "conn": 0, "bus": 0, "loc": 0, "or": 2, "links": links_crt,
            "ctype": 0x30, "cloc": 0, "chp": 1, "pmgr": 0, "aux": -1}]
    dcb = {"ok": ok, "count": 2, "conns": 1, "ccb_present": True, "supported_mask": 3, "ddc_mask": 3,
           "boot_mask": 0, "outputs": out,
           "ccb": [{"idx": 0, "raw": CCB40[0], "pmgr": pmgr0, "aux": -1, "khz": 300},
                   {"idx": 1, "raw": CCB40[1], "pmgr": -1, "aux": 1, "khz": 100}]}
    perf = {"perf": 0x400, "memory_clock": 0x410, "voltage": 0x420, "thermal": 0x430,
            "power_sensors": 0x440, "power_capping": 0x450}
    return {"dcb": dcb if ok else {"ok": False}, "enum": {"count": 2, "same": True},
            "bit": {"offset": base + 0x100, "tokens": [[80, 2, 0x68, 0x200]], "perf": perf}}


class CorpusCheckTests(unittest.TestCase):
    def corpus(self, tmp, files):
        d = Path(tmp) / "roms"
        d.mkdir()
        for name, data in files.items():
            (d / name).write_bytes(data)
        envy = Path(tmp) / "envy"
        envy.mkdir()
        for data in files.values():
            (envy / (hashlib.sha256(data).hexdigest()[:16] + ".txt")).write_text(ENVY)
        return d, envy

    def run_tool(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = vcc.main([str(a) for a in args])
        return rc, out.getvalue()

    def test_inventory_identity_and_manifest(self):
        a, b = image(), nvflash(image(device=0x1401))
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "a.rom").write_bytes(a)
            (d / "copy.rom").write_bytes(a)
            (d / "b.rom").write_bytes(b)
            (d / "notes.txt").write_text("not a ROM")
            imgs, skipped = vcc.inventory([str(d)])
            again, _ = vcc.inventory([str(d / "b.rom"), str(d / "a.rom")])
        self.assertEqual(len(imgs), 2)
        self.assertEqual(skipped, {"no PCI ROM image with vendor 10de": 1})
        ra, rb = imgs[hashlib.sha256(a).hexdigest()], imgs[hashlib.sha256(b).hexdigest()]
        self.assertEqual(len(ra["paths"]), 2)
        self.assertEqual((ra["prefix"], ra["file_kind"], ra["family_inferred"]), (0, "image-at-0", "GM107"))
        self.assertEqual((rb["prefix"], rb["file_kind"], rb["family_inferred"]), (0x600, "raw-ifr", "GM206"))
        self.assertEqual(vcc.manifest_hash(imgs), vcc.manifest_hash(again))
        lines = "".join(f"{s} {len(x)}\n" for s, x in sorted((hashlib.sha256(x).hexdigest(), x) for x in (a, b)))
        self.assertEqual(vcc.manifest_hash(imgs), hashlib.sha256(lines.encode()).hexdigest())

    def test_representations(self):
        img = image()
        raw = nvflash(img)
        rec = {"prefix": 0x600, "family_inferred": "GM107", "file_kind": "raw-ifr"}
        v = {n: (base, prov, data) for n, base, prov, data in vcc.views(rec, raw)}
        self.assertEqual(set(v), {"image", "raw-file", "prom-rotated"})
        self.assertEqual(v["image"][2], img)
        self.assertEqual(v["raw-file"][:2], (0x600, "as stored (raw-ifr)"))
        base, prov, rot = v["prom-rotated"]
        self.assertEqual((base, prov, len(rot)), (0, "observed (GM107)", 0x80000))
        self.assertEqual(rot[:len(img)], img)
        self.assertEqual(rot[0x3fa00:0x3fa04], b"NVGI")           # the GM107 observation
        self.assertEqual(rot[0x40000:0x80000], rot[:0x40000])
        rec["family_inferred"] = "GM206"
        self.assertEqual({n: p for n, _, p, _ in vcc.views(rec, raw)}["prom-rotated"], "synthetic")
        self.assertNotIn("prom-rotated", [n for n, *_ in vcc.views(rec, raw + bytes(0x40000))])
        self.assertEqual([n for n, *_ in vcc.views({"prefix": 0}, img)], ["image"])

    def test_references(self):
        dver, ver, ent = vcc.spec_ccb(image())
        self.assertEqual((dver, ver), (0x40, 0x40))
        self.assertEqual({i: e[:2] for i, e in ent.items()}, {0: (0, None), 1: (None, 1)})
        v41 = bytearray(image())
        v41[0x380] = 0x41
        struct.pack_into("<I", v41, 0x384, (0x1f << 5) | 3)
        self.assertEqual(vcc.spec_ccb(bytes(v41))[2][0][:2], (3, None))
        self.assertEqual(vcc.spec_ccb(bytes(0x400)), "no DCB 4.x header")
        self.assertEqual(vcc.isbn(image()), "ISBN BV")
        self.assertEqual(vcc.isbn(image(isbn=None)), "no 0x70 image")
        self.assertEqual(vcc.isbn(image(isbn=b"RI")), "ISBN RI")
        e = vcc.envy_bit(ENVY)
        self.assertEqual((e["offset"], e["tokens"], e["perf"]["ptrs"][0x28]), (0x100, [(80, 2, 0x200, 0x68)], 0x450))
        d = vcc.envy_dcb(ENVY)
        self.assertEqual((d["version"], len(d["entries"]), d["hpd"]), ("4.0", 2, {0: 1}))

    def test_categories(self):
        img = image()
        d, b, spec = vcc.envy_dcb(ENVY), vcc.envy_bit(ENVY), vcc.spec_ccb(img)
        good = parsed()
        self.assertEqual(vcc.cmp_dcb(good, d)[0], "agree")
        self.assertEqual(vcc.cmp_dcb(parsed(links_crt=3), d)[0], "agree")       # CRT links not compared
        wrong = parsed()
        wrong["dcb"]["outputs"][0]["heads"] = 1
        self.assertEqual(vcc.cmp_dcb(wrong, d), ("semantic-discrepancy", ["out0 heads: envytools 3, parser 1"]))
        self.assertEqual(vcc.cmp_dcb(parsed(ok=False), d)[0], "parse-failure")
        self.assertEqual(vcc.cmp_dcb(good, {"version": "3.0", "entries": [], "hpd": {}})[0], "unsupported-format")
        self.assertEqual(vcc.cmp_ccb(good, spec)[0], "agree")
        self.assertEqual(vcc.cmp_ccb(parsed(pmgr0=-1), spec)[0], "semantic-discrepancy")
        self.assertEqual(vcc.cmp_ccb(good, "no CCB")[0], "unsupported-format")
        self.assertEqual(vcc.cmp_bit(good, b, 0)[0], "agree")
        self.assertEqual(vcc.cmp_bit(parsed(base=0x600), b, 0x600)[0], "agree")
        self.assertEqual(vcc.cmp_bit(parsed(base=0x600), b, 0)[0], "semantic-discrepancy")
        self.assertEqual(vcc.cmp_perf(good, b)[0], "agree")
        bad = parsed()
        bad["bit"]["perf"]["thermal"] = 0x420
        self.assertEqual(vcc.cmp_perf(bad, b)[0], "semantic-discrepancy")
        bad["bit"]["perf"] = {"err": 55}
        self.assertEqual(vcc.cmp_perf(bad, b)[0], "parse-failure")

    def test_end_to_end_with_recorded_parser_output(self):
        files = {"lab.rom": image(), "flash.rom": nvflash(image(device=0x1381, isbn=None))}
        with TemporaryDirectory() as tmp:
            roms, envy = self.corpus(tmp, files)
            (envy / (hashlib.sha256(files["flash.rom"]).hexdigest()[:16] + ".txt")).unlink()
            lines = []
            for data in files.values():
                sha = hashlib.sha256(data).hexdigest()[:16]
                lines.append({"key": sha + ".image", **parsed()})
                lines.append({"key": sha + ".prom-rotated", **parsed()})
                lines.append({"key": sha + ".raw-file", **parsed(base=0x600, ok=False)})
            jl = Path(tmp) / "parser.jsonl"
            jl.write_text("".join(json.dumps(x) + "\n" for x in lines))
            outs = []
            for _ in range(2):
                rep = Path(tmp) / "report.json"
                rc, text = self.run_tool(roms, "--envytools-dir", envy, "--parser-jsonl", jl, "--json", rep, "--no-paths")
                self.assertEqual(rc, 0)
                outs.append(rep.read_text())
        self.assertEqual(outs[0], outs[1])
        r = json.loads(outs[0])
        self.assertNotIn(files["lab.rom"][:64].hex(), outs[0])
        self.assertEqual(r["corpus"]["images"], 2)
        self.assertEqual(r["corpus"]["file_kinds"], {"image-at-0": 1, "raw-ifr": 1})
        s = r["summary"]
        self.assertEqual(s["dcb"]["image/as stored"]["agree"], 1)
        self.assertEqual(s["dcb"]["image/synthetic (prefix removed)"]["no-reference"], 1)
        self.assertEqual(s["ccb"]["raw-file/as stored (raw-ifr) CCB 0x40"]["parse-failure"], 1)
        self.assertEqual(s["ccb"]["prom-rotated/observed (GM107) CCB 0x40"]["agree"], 1)
        self.assertEqual(s["isbn"], {"ISBN BV": 1, "no 0x70 image": 1})
        self.assertNotIn("paths", r["images"][0])
        self.assertIn("ccb   prom-rotated/observed (GM107) CCB 0x40", text)

    def test_bytes_only_run_needs_no_cargo(self):
        with TemporaryDirectory() as tmp:
            roms, _ = self.corpus(tmp, {"a.rom": image()})
            rc, text = self.run_tool(roms, "--no-parser")
        self.assertEqual(rc, 0)
        self.assertIn("isbn  ISBN BV", text)


if __name__ == "__main__":
    unittest.main()
