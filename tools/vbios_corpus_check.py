#!/usr/bin/env python3
"""Check the VBIOS parsers of nv-rs-core on a corpus of VBIOS images that you supply.

    python3 tools/vbios_corpus_check.py DIR_OR_FILE... --envytools-dir DIR --json report.json
    python3 tools/vbios_corpus_check.py DIR... --checks isbn --no-parser        # bytes only, no cargo

The repository contains no VBIOS image, and this tool writes none: views of an image exist only in
a private temporary directory while cargo runs. The report holds hashes, offsets, counts and
decoded fields, never image bytes. Do not commit images or the views.

Steps:
1. Inventory. Every file up to 64 MiB under the arguments is read. A file is a VBIOS image when it
   holds a PCI expansion ROM image (55 AA + PCIR) with vendor 10de. Identity is the SHA-256 of the
   file; the manifest hash is the SHA-256 of the sorted "sha256 size" lines, so it does not depend
   on paths or on the order of the arguments. Copies of one file count once (all paths are kept).
2. Representations. A file is "image-at-0" (e.g. a ROM shadow read through BAR0) or has a
   prefix before the PCI image: "raw-ifr" for an nvflash dump with an IFR ("NVGI") at 0, else
   "other-prefix". The parsers read a PROM window from offset 0. Views given to them:
   - "image": the PCI image at 0 (the file itself, or the file with the prefix removed; the
     latter is synthetic: no board is known to show exactly that).
   - "raw-file": a prefixed file as stored, IFR first (seen in PROM 0 by nouveau on some later
     boards, not on GM107).
   - "prom-rotated": the file padded with FF to 256 KiB, rotated so that the image is at 0, and
     repeated to 512 KiB, so that the IFR appears at 0x40000 - prefix. Observed on one GM107
     board (GTX 750 Ti, 3842:3751: PROM 0 = 55 AA, NVGI at 0x3fa00, 0x40000.. repeats 0x0..).
     Marked "observed" for GM107 images and "synthetic" for every other family; files over
     256 KiB get no rotated view. The FF padding is an assumption.
3. Parsers. src/nvidia/tests/vbios_corpus.rs runs, on each view at offset 0: the PROM DCB
   reader (display_outputs::read_prom_dcb_board_info_checked_into), BoardOutputs::enumerate,
   rom_bit::locate_validated and the BIT token directory, and parse_bit_perf_ptrs.
   --tree selects the source tree (default: this repository).
4. References, which do not use nv-rs-core:
   - dcb:  envytools nvbios text (DCB entries and connector table), DIR/<sha256[:16]>.txt,
           made with `nvbios FILE > DIR/<sha256[:16]>.txt`. SOR links are not compared on
           CRT and WFD entries (envytools prints none there).
   - ccb:  this file's decode of the CCB per the public DCB 4.x specification, primary port
           field only (CCB 4.0 access 5: I2C port 3:0; access 6: AUX port 3:0; CCB 4.1: I2C 4:0,
           AUX 9:5, 0x1f = none). The hybrid partner port (4.0 bits 12:9) is not compared.
   - bit:  envytools "BIT table" lines (offset, token id, version, pointer, length).
   - perf: envytools BIT 'P' pointer lines, at the offsets that parse_bit_perf_ptrs reads.
   - isbn: observation only, no nv-rs-core parser: the 0x70 PCI image and its ISBN record
           type, found by walking the image chain of the "image" view (PCIR/NPDS, NPDE length
           override).
5. Each (check, image, view) gets one category: agree, semantic-discrepancy, parse-failure,
   unsupported-format (no such structure, or a version the check does not compare), or
   no-reference (no envytools text). Different views of one image are reported separately.
6. Malformed inputs (--fuzz N, default 3000 per image and region, --seed, default 0x1426): the
   harness changes 1-4 bytes or truncates after the DCB pointer and after the BIT header of
   each "image" view, calls every parser and accessor, and counts panics. A run repeats
   exactly for the same corpus, seed and count.

Exit status: 0 done (whatever the findings), 2 bad arguments or the harness failed.
"""
import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_FILE = 64 << 20
FLASH = 0x40000          # the GM107 PROM window wraps here
WINDOW = 0x80000         # GM107 PROM window size
CATEGORIES = ("agree", "semantic-discrepancy", "parse-failure", "unsupported-format", "no-reference")
CHECKS = ("dcb", "ccb", "bit", "perf", "isbn")
PARSER_CHECKS = ("dcb", "ccb", "bit", "perf")
# envytools prints no SOR links for CRT (0) and WFD (8) entries; the parser decodes the
# reserved bits there, and no consumer reads links for these types. Not compared.
NO_LINKS = (0, 8)
CCB_SLOTS = 16           # BoardDisplayInfo::i2c_ports
# PCI device id ranges by public id lists; an inference, reported as such.
FAMILIES = ((0x0090, 0x009f, "G70"), (0x0290, 0x029f, "G71"), (0x0400, 0x042f, "G84/G86"),
            (0x0600, 0x062f, "G92"), (0x0640, 0x065f, "G96"), (0x05e0, 0x05ff, "GT200"),
            (0x06c0, 0x06df, "GF100"), (0x0dc0, 0x0dff, "GF106/GF108"), (0x0e20, 0x0e3f, "GF104"),
            (0x1080, 0x109f, "GF110"), (0x1200, 0x121f, "GF114"), (0x1240, 0x125f, "GF116"),
            (0x0fc0, 0x0fff, "GK107"), (0x11c0, 0x11ff, "GK106"), (0x1180, 0x11bf, "GK104"),
            (0x1000, 0x103f, "GK110"), (0x1280, 0x12bf, "GK208"), (0x1340, 0x134f, "GM108"),
            (0x1380, 0x13bf, "GM107"), (0x13c0, 0x13ff, "GM204"), (0x1400, 0x143f, "GM206"),
            (0x17c0, 0x17ff, "GM200"), (0x1b00, 0x1bff, "GP102/GP104"), (0x1c00, 0x1cff, "GP106/GP107"),
            (0x1d00, 0x1d7f, "GP108"), (0x15f0, 0x15ff, "GP100"), (0x1db0, 0x1dbf, "GV100"))
# parse_bit_perf_ptrs field -> BIT 'P' dword offset, per data version (rom_bit.rs)
PERF_FIELDS = {2: {"perf": 0x00, "memory_clock": 0x04, "voltage": 0x0c, "thermal": 0x10,
                   "power_sensors": 0x24, "power_capping": 0x28},
               1: {"perf": 0x00, "memory_clock": 0x04, "voltage": 0x10, "thermal": 0x0c}}


def u16(b, o):
    return struct.unpack_from("<H", b, o)[0] if 0 <= o and o + 2 <= len(b) else None


def u32(b, o):
    return struct.unpack_from("<I", b, o)[0] if 0 <= o and o + 4 <= len(b) else None


# ---------------------------------------------------------------- inventory

def nvidia_image_offset(b):
    """Offset of the first PCI ROM image with vendor 10de, or None."""
    o = 0
    while True:
        o = b.find(b"\x55\xaa", o)
        if o < 0:
            return None
        p = u16(b, o + 0x18)
        if p is not None and b[o + p:o + p + 4] == b"PCIR" and u16(b, o + p + 4) == 0x10de:
            return o
        o += 1


def family(device):
    return next((f for lo, hi, f in FAMILIES if lo <= device <= hi), "unknown")


def inventory(args):
    """{sha256: record} for the VBIOS images found under `args`; and the skipped files."""
    paths = []
    for a in args:
        if os.path.isdir(a):
            for top, dirs, files in os.walk(a):
                dirs.sort()
                paths += [os.path.join(top, f) for f in sorted(files)]
        else:
            paths.append(a)
    images, skipped = {}, Counter()
    for p in paths:
        if not os.path.isfile(p) or os.path.getsize(p) > MAX_FILE:
            skipped["not a file or over 64 MiB"] += 1
            continue
        b = Path(p).read_bytes()
        base = nvidia_image_offset(b)
        if base is None:
            skipped["no PCI ROM image with vendor 10de"] += 1
            continue
        sha = hashlib.sha256(b).hexdigest()
        if sha in images:
            images[sha]["paths"].append(p)
            continue
        pcir = base + u16(b, base + 0x18)
        device = u16(b, pcir + 6)
        kind = "image-at-0" if base == 0 else ("raw-ifr" if b[:4] == b"NVGI" else "other-prefix")
        images[sha] = {"sha256": sha, "size": len(b), "paths": [p], "prefix": base, "file_kind": kind,
                       "device": f"10de:{device:04x}", "family_inferred": family(device)}
    return images, skipped


def manifest_hash(images):
    lines = "".join(f"{s} {images[s]['size']}\n" for s in sorted(images))
    return hashlib.sha256(lines.encode()).hexdigest()


# ---------------------------------------------------------------- representations

def views(rec, b):
    """[(name, image_base_in_view, provenance, bytes)] for one file."""
    pre = rec["prefix"]
    if not pre:
        return [("image", 0, "as stored", b)]
    out = [("image", 0, "synthetic (prefix removed)", b[pre:]),
           ("raw-file", pre, f"as stored ({rec['file_kind']})", b)]
    if len(b) <= FLASH:
        flash = b + b"\xff" * (FLASH - len(b))
        prov = "observed (GM107)" if rec["family_inferred"] == "GM107" else "synthetic"
        out.append(("prom-rotated", 0, prov, (flash[pre:] + flash[:pre]) * (WINDOW // FLASH)))
    return out


# ---------------------------------------------------------------- references

def spec_ccb(img):
    """(dcb_version, ccb_version, {index: (i2c, aux, raw)}) from the image bytes, or a reason string."""
    dcb = u16(img, 0x36)
    if not dcb or u32(img, dcb + 6) != 0x4edcbdcb:
        return "no DCB 4.x header"
    dver, ccb = img[dcb], u16(img, dcb + 4)
    if not ccb or ccb + 4 > len(img):
        return "no CCB"
    ver, hl, cnt, sz = img[ccb:ccb + 4]
    if ver not in (0x40, 0x41):
        return f"CCB version 0x{ver:02x}"
    out = {}
    for i in range(cnt):
        raw = u32(img, ccb + hl + i * sz)
        if raw is None:
            return "CCB beyond the image"
        if ver == 0x41:
            i2c, aux = raw & 0x1f, (raw >> 5) & 0x1f
            out[i] = (None if i2c == 0x1f else i2c, None if aux == 0x1f else aux, raw)
        else:
            acc = raw >> 24
            out[i] = (raw & 0xf if acc == 5 else None, raw & 0xf if acc == 6 else None, raw)
    return dver, ver, out


def envy_dcb(t):
    """envytools DCB entries (up to the end-of-list type 14) and connector hotplug masks."""
    m = re.search(r"DCB table at 0x[0-9a-f]+ version ([\d.]+)", t)
    if not m:
        return None
    ev = []
    for idx, rest in re.findall(r"^DCB (\d+): (.*)$", t, re.MULTILINE):
        ty = int(re.match(r"type (\d+)", rest).group(1))
        if ty == 14:
            break
        e = {"type": ty}
        mm = re.search(r"I2C (\d+)", rest)
        e["i2c"] = int(mm.group(1)) if mm else 15
        mm = re.search(r"heads ((?:\d )+)", rest)
        e["heads"] = sum(1 << int(x) for x in mm.group(1).split()) if mm else 0
        mm = re.search(r"CONN (\d+) \[0x([0-9a-f]+)\] conntag (\d+)", rest)
        e["conn"], e["ctype"], e["bus"] = (int(mm.group(1)), int(mm.group(2), 16), int(mm.group(3))) if mm else (None,) * 3
        e["loc"] = 0 if " LOCAL" in rest else 1
        mm = re.search(r" OR (\d+)", rest)
        e["or"] = 1 << int(mm.group(1)) if mm else 0
        mm = re.search(r"links ((?:\d ?)+)", rest)
        e["links"] = sum(1 << int(x) for x in mm.group(1).split()) if mm else 0
        ev.append(e)
    hpd = {int(a): sum(1 << int(x) for x in re.findall(r"HPD_(\d)", c))
           for a, c in re.findall(r"^CONN (\d+): type 0x[0-9a-f]+ \[[^\]]*\] tag \d+((?: HPD_\d)*)", t, re.MULTILINE)}
    return {"version": m.group(1), "entries": ev, "hpd": hpd}


def envy_bit(t):
    m = re.search(r"^BIT table at 0x([0-9a-f]+) version", t, re.MULTILINE)
    if not m:
        return None
    toks = [(ord(i), int(v), int(p, 16), int(n, 16))
            for i, v, p, n in re.findall(r"^BIT table '(.)' version (\d+) at 0x([0-9a-f]+) length 0x([0-9a-f]+)$", t, re.MULTILINE)]
    perf = None
    mp = re.search(r"^BIT table 'P' at 0x[0-9a-f]+, version (\d+)\n((?:0x[0-9a-f]+: 0x[0-9a-f]+ => .*\n?)*)", t, re.MULTILINE)
    if mp:
        perf = {"version": int(mp.group(1)),
                "ptrs": {int(o, 16): int(p, 16) for o, p in re.findall(r"^0x([0-9a-f]+): 0x([0-9a-f]+) =>", mp.group(2), re.MULTILINE)}}
    return {"offset": int(m.group(1), 16), "tokens": toks, "perf": perf}


def isbn(img):
    """Type of the ISBN record of the 0x70 image (stock locate, see #1454), or why there is none."""
    off = 0
    for _ in range(16):
        if u16(img, off) not in (0xaa55, 0x4e56, 0xbb77):
            return "no 0x70 image"
        hr = u16(img, off + 0x18)
        h = off + (hr or 0)
        if hr is None or img[h:h + 4] not in (b"PCIR", b"NPDS", b"RGIS") or h + 0x18 > len(img):
            return "no 0x70 image"
        blocks, last, code = u16(img, h + 0x10), img[h + 0x15] >> 7, img[h + 0x14]
        pl = u16(img, h + 0xa)
        npde = h + ((pl + 0xf) & ~0xf)
        if img[npde:npde + 4] == b"NPDE":
            blocks = u16(img, npde + 8)
            if u16(img, npde + 4) >= 0x101 and img[npde + 6] >= 0x0b:
                last = img[npde + 0xa] >> 7
        if code == 0x70:
            for r in (h + pl, off + (u16(img, off + 0x16) or 0)):
                if img[r:r + 4] == b"ISBN":
                    return "ISBN " + img[r + 10:r + 12].decode("latin-1")
            return "0x70 image without ISBN"
        if last or not blocks:
            return "no 0x70 image"
        off += blocks * 512
    return "no 0x70 image"


# ---------------------------------------------------------------- comparison

def cmp_dcb(p, envy):
    if envy is None:
        return "unsupported-format", ["envytools found no DCB table"]
    if not envy["version"].startswith("4."):
        return "unsupported-format", ["DCB version " + envy["version"]]
    d = p["dcb"]
    if d.get("ok") is not True:
        return "parse-failure", [f"PROM DCB reader returned {d.get('ok')}"]
    iss = []
    if p["enum"] in ("PANIC", None) or not p["enum"].get("same", False):
        iss.append(f"enumerate() differs from the PROM reader: {p['enum']}")
    ev, outs = envy["entries"], d["outputs"]
    if len(ev) != d["count"]:
        iss.append(f"entry count envytools {len(ev)}, parser {d['count']}")
    for i, (e, o) in enumerate(zip(ev, outs)):
        for k in ("type", "i2c", "heads", "conn", "ctype", "bus", "loc", "links"):
            if e[k] != o[k] and not (k == "links" and e["type"] in NO_LINKS):
                iss.append(f"out{i} {k}: envytools {e[k]}, parser {o[k]}")
        if e["type"] != 8 and e["or"] != o["or"]:      # envytools prints OR 0 for WFD
            iss.append(f"out{i} or: envytools {e['or']}, parser {o['or']}")
        h = envy["hpd"].get(e["conn"])
        if h is not None and h != o["chp"]:
            iss.append(f"out{i} hotplug: envytools {h:#x}, parser {o['chp']:#x}")
    return ("semantic-discrepancy" if iss else "agree"), iss


def cmp_ccb(p, spec):
    if isinstance(spec, str):
        return "unsupported-format", [spec]
    d = p["dcb"]
    if d.get("ok") is not True:
        return "parse-failure", [f"PROM DCB reader returned {d.get('ok')}"]
    got = {c["idx"]: c for c in d["ccb"]}
    iss = []
    for i, (i2c, aux, raw) in sorted(spec[2].items()):
        if i >= CCB_SLOTS:
            if i2c is not None or aux is not None:
                iss.append(f"ccb{i}: ports beyond the parser's {CCB_SLOTS} slots")
            continue
        c = got.get(i)
        pi = None if c is None or c["pmgr"] < 0 else c["pmgr"]
        pa = None if c is None or c["aux"] < 0 else c["aux"]
        if (pi, pa) != (i2c, aux):
            iss.append(f"ccb{i} raw {raw:#010x}: spec i2c={i2c} aux={aux}, parser i2c={pi} aux={pa}")
    return ("semantic-discrepancy" if iss else "agree"), iss


def cmp_bit(p, envy, base):
    if envy is None:
        return "unsupported-format", ["envytools found no BIT"]
    b = p["bit"]
    if b.get("offset") in (None, "PANIC"):
        return "parse-failure", [f"locate_validated returned {b.get('offset')}"]
    iss = []
    if b["offset"] != base + envy["offset"]:
        iss.append(f"BIT offset: envytools {envy['offset']:#x} (+{base:#x} in this view), parser {b['offset']:#x}")
    got = [tuple(t) for t in b["tokens"]]
    want = [(i, v, sz, ptr) for i, v, ptr, sz in envy["tokens"]]
    if got != want:
        first = next((k for k, (x, y) in enumerate(zip(want, got)) if x != y), min(len(want), len(got)))
        iss.append(f"tokens differ: {len(want)} from envytools, {len(got)} from parser, first difference at {first}")
    return ("semantic-discrepancy" if iss else "agree"), iss


def cmp_perf(p, envy):
    if envy is None or envy["perf"] is None:
        return "unsupported-format", ["envytools printed no BIT 'P' pointers"]
    fields = PERF_FIELDS.get(envy["perf"]["version"])
    if fields is None:
        return "unsupported-format", [f"BIT 'P' version {envy['perf']['version']}"]
    got = p["bit"].get("perf")
    if not got or "err" in got:
        return "parse-failure", [f"parse_bit_perf_ptrs: {got}"]
    want = envy["perf"]["ptrs"]
    iss = [f"{k} (P+{o:#04x}): envytools {want.get(o, 0):#x}, parser {got[k]:#x}"
           for k, o in fields.items() if want.get(o, 0) != got[k]]
    return ("semantic-discrepancy" if iss else "agree"), iss


# ---------------------------------------------------------------- harness

def run_harness(tree, listfile, outfile, fuzzlist, fuzzout, fuzz, seed):
    """cargo test of the two ignored tests in src/nvidia/tests/vbios_corpus.rs; its output goes to stderr."""
    env = dict(os.environ, NV_RS_VBIOS_CORPUS_LIST=str(listfile), NV_RS_VBIOS_CORPUS_OUT=str(outfile))
    cmd = ["cargo", "test", "-q", "-p", "nv-rs-core", "--test", "vbios_corpus", "--", "--ignored", "--test-threads=1"]
    if fuzz:
        env.update(NV_RS_VBIOS_CORPUS_FUZZ_OUT=str(fuzzout), NV_RS_VBIOS_CORPUS_SEED=str(seed),
                   NV_RS_VBIOS_CORPUS_MUTATIONS=str(fuzz))
        subprocess.run(cmd + ["--exact", "vbios_corpus_mutations"], cwd=tree, check=True, stdout=sys.stderr,
                       env=dict(env, NV_RS_VBIOS_CORPUS_LIST=str(fuzzlist)))
    subprocess.run(cmd + ["--exact", "vbios_corpus"], cwd=tree, check=True, stdout=sys.stderr, env=env)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("inputs", nargs="+", help="VBIOS files or directories (searched recursively)")
    ap.add_argument("--envytools-dir", help="envytools nvbios text per image, <sha256[:16]>.txt")
    ap.add_argument("--checks", default=",".join(CHECKS), help=f"comma list of {','.join(CHECKS)}")
    ap.add_argument("--tree", default=str(ROOT), help="source tree whose parsers are run (default: this one)")
    ap.add_argument("--parser-jsonl", help="use this harness output instead of running cargo")
    ap.add_argument("--no-parser", action="store_true", help="run no parser (only inventory and isbn)")
    ap.add_argument("--fuzz", type=int, default=3000, help="mutations per image and region; 0 = none")
    ap.add_argument("--seed", type=lambda s: int(s, 0), default=0x1426)
    ap.add_argument("--json", help="write the full report here")
    ap.add_argument("--no-paths", action="store_true", help="leave file paths out of the report")
    a = ap.parse_args(argv)
    checks = [c for c in a.checks.split(",") if c]
    if set(checks) - set(CHECKS):
        ap.error(f"unknown check: {','.join(sorted(set(checks) - set(CHECKS)))}")
    if a.no_parser:
        checks = [c for c in checks if c not in PARSER_CHECKS]
    images, skipped = inventory(a.inputs)
    if not images:
        ap.error("no VBIOS image found")
    order = sorted(images)
    parser, fuzz = {}, None
    want_parser = any(c in PARSER_CHECKS for c in checks)
    with tempfile.TemporaryDirectory(prefix="vbios-views-") as tmp:
        os.chmod(tmp, 0o700)
        vlist, flist = [], []
        for sha in order:
            rec = images[sha]
            b = Path(rec["paths"][0]).read_bytes()
            rec["views"] = []
            for name, base, prov, data in views(rec, b):
                key = f"{sha[:16]}.{name}"
                rec["views"].append({"view": name, "image_base": base, "provenance": prov, "bytes": len(data), "key": key})
                if want_parser and not a.parser_jsonl:
                    vp = Path(tmp) / key
                    vp.write_bytes(data)
                    vlist.append(f"{key} {vp}\n")
                    if name == "image":
                        flist.append(f"{key} {vp}\n")
            img = b[rec["prefix"]:]
            rec["_img"] = img
        if want_parser:
            if a.parser_jsonl:
                src = Path(a.parser_jsonl).read_text()
            else:
                (Path(tmp) / "list").write_text("".join(vlist))
                (Path(tmp) / "fuzzlist").write_text("".join(flist))
                try:
                    run_harness(a.tree, Path(tmp) / "list", Path(tmp) / "out.jsonl", Path(tmp) / "fuzzlist",
                                Path(tmp) / "fuzz.json", a.fuzz, a.seed)
                except (OSError, subprocess.CalledProcessError) as e:
                    print(f"harness failed: {e}", file=sys.stderr)
                    return 2
                src = (Path(tmp) / "out.jsonl").read_text()
                if a.fuzz:
                    fz = json.loads((Path(tmp) / "fuzz.json").read_text())
                    fuzz = {"seed": f"{a.seed:#x}", "per_image_and_region": a.fuzz, "images": len(flist),
                            "runs_dcb": fz["runs"][0], "runs_bit": fz["runs"][1], "panics": fz["panics"]}
            for line in src.splitlines():
                if line.strip():
                    r = json.loads(line)
                    parser[r.pop("key")] = r
    # ---- compare
    summary = {c: {} for c in checks}
    for sha in order:
        rec = images[sha]
        img = rec.pop("_img")
        t = None
        if a.envytools_dir:
            ep = Path(a.envytools_dir) / (f"{sha[:16]}.txt")
            t = ep.read_text(errors="replace") if ep.exists() else None
        ed, eb = (envy_dcb(t), envy_bit(t)) if t is not None else (None, None)
        spec = spec_ccb(img) if "ccb" in checks else None
        if isinstance(spec, tuple):
            rec["dcb_version"], rec["ccb_version"] = f"{spec[0] >> 4}.{spec[0] & 0xf}", f"{spec[1]:#x}"
        rec["results"] = {}
        if "isbn" in checks:
            obs = isbn(img)
            rec["results"]["isbn"] = obs
            summary["isbn"][obs] = summary["isbn"].get(obs, 0) + 1
        for v in rec["views"]:
            p = parser.get(v["key"])
            for c in (c for c in checks if c in PARSER_CHECKS):
                if p is None:
                    cat, iss = "no-reference", ["no parser output for this view"]
                elif c != "ccb" and t is None:
                    cat, iss = "no-reference", ["no envytools text"]
                elif c == "dcb":
                    cat, iss = cmp_dcb(p, ed)
                elif c == "ccb":
                    cat, iss = cmp_ccb(p, spec)
                elif c == "bit":
                    cat, iss = cmp_bit(p, eb, v["image_base"])
                else:
                    cat, iss = cmp_perf(p, eb)
                v.setdefault("results", {})[c] = {"category": cat, "issues": iss}
                key = f"{v['view']}/{v['provenance']}"
                if c == "ccb" and isinstance(spec, tuple):
                    key += f" CCB {spec[1]:#x}"
                row = summary[c].setdefault(key, dict.fromkeys(CATEGORIES, 0))
                row[cat] += 1
            if p is not None and "PANIC" in json.dumps(p):
                v["panic"] = True
        if a.no_paths:
            rec.pop("paths")
    # ---- report
    kinds = Counter(images[s]["file_kind"] for s in order)
    fams = Counter(images[s]["family_inferred"] for s in order)
    report = {"tool": "vbios_corpus_check", "format": 1, "checks": checks,
              "corpus": {"images": len(order), "manifest_sha256": manifest_hash(images),
                         "file_kinds": dict(sorted(kinds.items())), "families_inferred": dict(sorted(fams.items())),
                         "skipped_files": dict(sorted(skipped.items()))},
              "summary": summary, "fuzz": fuzz, "images": [images[s] for s in order]}
    if a.json:
        Path(a.json).write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    def counts(pairs):
        return ", ".join(f"{k} {n}" for k, n in pairs if n)

    print(f"corpus: {len(order)} images, manifest {report['corpus']['manifest_sha256'][:16]}")
    print(f"  files: {counts(sorted(kinds.items()))}; families (from device id): {counts(fams.most_common())}")
    if skipped:
        print(f"  skipped: {counts(sorted(skipped.items()))}")
    for c in checks:
        for view, row in sorted(summary[c].items()):
            print(f"{c:<5} {view:<43} {row if c == 'isbn' else counts(row.items())}")
    if fuzz:
        print(f"fuzz: seed {fuzz['seed']}, {fuzz['runs_dcb']}+{fuzz['runs_bit']} mutated inputs (DCB, BIT) "
              f"over {fuzz['images']} images, {len(fuzz['panics'])} panics")
    return 0


if __name__ == "__main__":
    sys.exit(main())
