"""The deferred RC ring's merge of requests for one instance, and its retry of a request
(kernel-open/nvidia/rmapi_node.c).

An Xid 31 request is one Pascal MMU fault record (VA_HI:VA_LO in ex_mask:detail, INFO in
warp_esr), so merging keeps the first record whole: OR-ing the address words of two faults would
report an address neither had. The other Xids keep their merge rules.
"""

from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
_VM_TESTS = str(ROOT / "tests/vm")
if _VM_TESTS not in sys.path:
    sys.path.insert(0, _VM_TESTS)
from cc_helper import run_probe  # noqa: E402
SOURCE = ROOT / "kernel-open/nvidia/rmapi_node.c"

HARNESS = r"""
#include <stdint.h>
#include <stdio.h>
typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;
/* REQ */
/* MERGE */
static int check(const char *what, struct nv_rs_pgraph_rc_req s, u32 ex, u32 det, u32 esr)
{
    if (s.ex_mask == ex && s.detail == det && s.warp_esr == esr)
        return 0;
    printf("%s: got %x %x %x want %x %x %x\n", what, s.ex_mask, s.detail, s.warp_esr, ex, det, esr);
    return 1;
}
int main(void)
{
    int bad = 0;
    struct nv_rs_pgraph_rc_req mmu = { .xid_code = 31, .ex_mask = 1, .detail = 0x4000, .warp_esr = 0x80 };
    nv_rs_pgraph_rc_merge_slot(&mmu, 2, 0x8000, 0x10100);
    bad |= check("xid31 keeps the first fault", mmu, 1, 0x4000, 0x80);
    struct nv_rs_pgraph_rc_req gr = { .xid_code = 13, .ex_mask = 1, .detail = 0, .warp_esr = 0 };
    nv_rs_pgraph_rc_merge_slot(&gr, 2, 0x55, 0x66);
    bad |= check("xid13 ORs the mask, fills empty words", gr, 3, 0x55, 0x66);
    /* { first, second, kept }: MMU_NACK (0x20) gives way to any other error, also to one without a warp ESR (0). */
    static const u32 esr[][3] = {
        { 0x20, 0x20, 0x20 }, { 0x20, 0xe, 0xe }, { 0xe, 0x20, 0xe }, { 0x20, 0, 0 }, { 0, 0x20, 0 },
    };
    for (u32 i = 0; i < sizeof(esr) / sizeof(esr[0]); i++) {
        struct nv_rs_pgraph_rc_req sm = { .xid_code = 13, .warp_esr = esr[i][0] };
        nv_rs_pgraph_rc_merge_slot(&sm, 0, 0, esr[i][1]);
        bad |= check("an MMU_NACK hides no other error", sm, 0, 0, esr[i][2]);
    }
    struct nv_rs_pgraph_rc_req ecc = { .xid_code = 32, .ex_mask = 1, .detail = 1, .warp_esr = 1 };
    nv_rs_pgraph_rc_merge_slot(&ecc, 2, 2, 2);
    bad |= check("xid32 ORs every word", ecc, 3, 3, 3);
    return bad;
}
"""

RETRY_HARNESS = r"""
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;
#define NV_RS_PGRAPH_RC_GPU_RING_CAP 64u
#define NV_RS_RMAPI_MAX_GPUS 2
#define spin_lock_irqsave(lock, flags) ((void)(flags = 0))
#define spin_unlock_irqrestore(lock, flags) ((void)(flags))
#define queue_work(queue, work) ((void)0)
/* CODE */
static struct nv_rs_pgraph_rc_gpu_queue nv_rs_pgraph_rc_gpus[NV_RS_RMAPI_MAX_GPUS];
static bool nv_rs_pgraph_rc_stopping, nv_rs_pgraph_rc_inflight_stale;
static u32 lines;
static void nv_rs_pgraph_rc_log_gone(u32 gpu_id, u32 xid_code, u64 inst_ptr, u64 fault_info, u32 warp_esr)
{
    lines += gpu_id == 7 && xid_code == 13 && inst_ptr == 0x1000 && fault_info == 0x100000002ull && warp_esr == 3;
}
/* RETRY */
/* The queue has 2 reservations. Returns whether the request got the right result. */
static int check(const char *what, u64 epoch, bool stale, u32 logged, u32 reserved, u32 count)
{
    struct nv_rs_pgraph_rc_req req = { .gpu_id = 7, .inst_ptr = 0x1000, .xid_code = 13,
                                       .ex_mask = 1, .detail = 2, .warp_esr = 3 };
    struct nv_rs_pgraph_rc_gpu_queue *q = &nv_rs_pgraph_rc_gpus[1];
    *q = (struct nv_rs_pgraph_rc_gpu_queue){ .gpu_id = 7, .epoch = 5, .reserved = 2 };
    nv_rs_pgraph_rc_inflight_stale = stale;
    lines = 0;
    if (nv_rs_pgraph_rc_requeue_retry(&req, epoch) && lines == logged &&
        q->reserved == reserved && q->count == count)
        return 0;
    printf("%s: %u lines, %u reserved, %u queued\n", what, lines, q->reserved, q->count);
    return 1;
}
int main(void)
{
    int bad = check("queued again", 5, false, 0, 1, 1);
    bad |= check("channel gone", 5, true, 1, 1, 0);
    bad |= check("queue purged", 4, false, 1, 2, 0);
    bad |= check("channel gone and queue purged", 4, true, 1, 2, 0);
    return bad;
}
"""


class RcMergeTests(unittest.TestCase):
    def run_harness(self, harness, name):
        cc = shutil.which("cc") or shutil.which("gcc")
        if cc is None:
            self.skipTest("no C compiler")
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "rc.c"
            binary = Path(directory) / "rc"
            source.write_text(harness)
            subprocess.run([cc, "-std=c11", "-Wall", "-Werror", source, "-o", binary], check=True)
            run_probe(binary, name)

    def test_retry_of_a_dropped_request_leaves_a_line(self):
        text = SOURCE.read_text()

        def part(start):
            found = re.search("^" + re.escape(start) + r".*?^\}(?:;|$)", text, re.M | re.S)
            self.assertIsNotNone(found, start)
            return found.group()

        code = [
            "struct nv_rs_pgraph_rc_req {",
            "struct nv_rs_pgraph_rc_gpu_queue {",
            "static void nv_rs_pgraph_rc_merge_slot(",
            "static bool nv_rs_pgraph_rc_gpu_idle_locked(",
        ]
        harness = RETRY_HARNESS.replace("/* CODE */", "\n".join(part(start) for start in code))
        retry = part("static bool nv_rs_pgraph_rc_requeue_retry(")
        self.run_harness(harness.replace("/* RETRY */", retry), "rmapi_rc_retry")

    def test_merge_rules(self):
        text = SOURCE.read_text()
        req = re.search(r"^struct nv_rs_pgraph_rc_req \{.*?^\};", text, re.M | re.S)
        merge = re.search(r"^static void nv_rs_pgraph_rc_merge_slot\(.*?^\}", text, re.M | re.S)
        self.assertIsNotNone(req)
        self.assertIsNotNone(merge)
        harness = HARNESS.replace("/* REQ */", req.group()).replace("/* MERGE */", merge.group())
        self.run_harness(harness, "rmapi_rc_merge")


if __name__ == "__main__":
    unittest.main()
