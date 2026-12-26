"""The deferred RC ring's merge of requests for one instance, its insert and its retry of a request
(kernel-open/nvidia/rmapi_node.c).

An Xid 31 request is one Pascal MMU fault record (VA_HI:VA_LO in ex_mask:detail, INFO in
warp_esr), so merging keeps the first record whole: OR-ing the address words of two faults would
report an address neither had. Xid 13 and 48 of one instance are one request, Xid 48. The other
Xids keep their merge rules.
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
#include <stdbool.h>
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
static bool merge(struct nv_rs_pgraph_rc_req *slot, u32 xid, u32 ex, u32 det, u32 esr)
{
    return nv_rs_pgraph_rc_merge_slot(slot, slot->runtime_gen, slot->inst_ptr, xid, ex, det, esr);
}
int main(void)
{
    int bad = 0;
    struct nv_rs_pgraph_rc_req mmu = { .xid_code = 31, .ex_mask = 1, .detail = 0x4000, .warp_esr = 0x80 };
    bad |= !merge(&mmu, 31, 2, 0x8000, 0x10100);
    bad |= check("xid31 keeps the first fault", mmu, 1, 0x4000, 0x80);
    struct nv_rs_pgraph_rc_req gr = { .xid_code = 13, .ex_mask = 1, .detail = 0, .warp_esr = 0 };
    bad |= !merge(&gr, 13, 2, 0x55, 0x66);
    bad |= check("xid13 ORs the mask, fills empty words", gr, 3, 0x55, 0x66);
    /* { first, second, kept, detail }: MMU_NACK (0x20) gives way to any other error, also to one without a
     * warp ESR (0). The place goes with it. */
    static const u32 esr[][4] = {
        { 0x20, 0x20, 0x20, 1 }, { 0x20, 0xe, 0xe, 2 }, { 0xe, 0x20, 0xe, 1 }, { 0x20, 0, 0, 2 },
        { 0, 0x20, 0, 1 }, { 0xe, 0xd, 0xe, 1 },
    };
    for (u32 i = 0; i < sizeof(esr) / sizeof(esr[0]); i++) {
        struct nv_rs_pgraph_rc_req sm = { .xid_code = 13, .detail = 1, .warp_esr = esr[i][0] };
        bad |= !merge(&sm, 13, 0, 2, esr[i][1]);
        bad |= check("an MMU_NACK hides no other error", sm, 0, esr[i][3], esr[i][2]);
    }
    /* Xid 48 (ECC) has no MMU_NACK. Its place 0 is GPC 0, TPC 0. { ESR of the Xid 13, kept }. */
    static const u32 ecc_esr[][2] = { { 0xe, 0xe }, { 0, 0 }, { 0x20, 0 } };
    for (u32 i = 0; i < sizeof(ecc_esr) / sizeof(ecc_esr[0]); i++) {
        for (u32 place = 0; place < 2; place++) {
            struct nv_rs_pgraph_rc_req a = { .xid_code = 48, .ex_mask = 1, .detail = place };
            struct nv_rs_pgraph_rc_req b = { .xid_code = 13, .ex_mask = 2, .detail = 7, .warp_esr = ecc_esr[i][0] };
            bad |= !merge(&a, 13, 2, 7, ecc_esr[i][0]) || a.xid_code != 48;
            bad |= check("xid48 stays", a, 3, place, ecc_esr[i][1]);
            bad |= !merge(&b, 48, 1, place, 0) || b.xid_code != 48;
            bad |= check("xid48 takes the place of xid13", b, 3, place, ecc_esr[i][1]);
        }
    }
    struct nv_rs_pgraph_rc_req pbdma = { .xid_code = 32, .ex_mask = 1, .detail = 1, .warp_esr = 0x20 };
    bad |= !merge(&pbdma, 32, 2, 2, 2);
    bad |= check("xid32 ORs every word", pbdma, 3, 3, 0x22);
    /* Another instance, runtime or Xid is another request. */
    static const u32 xids[] = { 8, 13, 31, 32, 48 };
    for (u32 i = 0; i < 5; i++) {
        struct nv_rs_pgraph_rc_req one = { .runtime_gen = 1, .inst_ptr = 1, .xid_code = xids[i] };
        bad |= nv_rs_pgraph_rc_merge_slot(&one, 2, 1, xids[i], 1, 1, 1);
        bad |= nv_rs_pgraph_rc_merge_slot(&one, 1, 2, xids[i], 1, 1, 1);
        for (u32 j = 0; j < 5; j++)
            if (i != j && xids[i] + xids[j] != 13 + 48)
                bad |= merge(&one, xids[j], 1, 1, 1);
        bad |= one.xid_code != xids[i];
        bad |= check("other requests stay apart", one, 0, 0, 0);
    }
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
static u64 nv_rs_pgraph_rc_next_epoch;
static u32 lines;
static void nv_rs_pgraph_rc_log_gone(u32 gpu_id, u32 xid_code, u64 inst_ptr, u64 fault_info, u32 warp_esr)
{
    lines += gpu_id == 7 && xid_code == 13 && inst_ptr == 0x1000 && fault_info == 0x100000002ull && warp_esr == 3;
}
/* RETRY */
/* SCHEDULE */
/* An Xid 13 and an Xid 48 of one instance (or of none) in the queue: one request with the ECC error, and
 * each gives back one reservation. `retry`: the second one comes from the worker. */
static int check_ecc(u32 first, u64 inst, bool retry)
{
    struct nv_rs_pgraph_rc_gpu_queue *q = &nv_rs_pgraph_rc_gpus[1];
    const struct nv_rs_pgraph_rc_req *got = inst ? &q->ring[63] : &q->diag_req;
    *q = (struct nv_rs_pgraph_rc_gpu_queue){ .gpu_id = 7, .epoch = 5, .reserved = 3, .head = 63 };
    nv_rs_pgraph_rc_inflight_stale = false;
    for (u32 i = 0; i < 2; i++) {
        bool ecc = (first == 48) == !i;
        struct nv_rs_pgraph_rc_req req = { .gpu_id = 7, .runtime_gen = 9, .inst_ptr = inst,
            .xid_code = ecc ? 48 : 13, .ex_mask = ecc ? 1 : 2, .detail = ecc ? 0 : 7, .warp_esr = ecc ? 0 : 0xe };
        if (i && retry)
            nv_rs_pgraph_rc_requeue_retry(&req, 5);
        else
            nv_rs_rmapi_schedule_pgraph_rc_fault(7, 9, inst, req.xid_code, req.ex_mask, req.detail, req.warp_esr, 5);
    }
    if (q->count == !!inst && q->diag_valid == !inst && q->reserved == 1 && !q->dropped_count &&
        got->xid_code == 48 && got->ex_mask == 3 && !got->detail && got->warp_esr == 0xe)
        return 0;
    printf("xid %u first, instance %x, retry %d: %u queued, %u reserved, xid %u, detail %x, warp %x\n", first,
           (u32)inst, retry, q->count, q->reserved, got->xid_code, got->detail, got->warp_esr);
    return 1;
}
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
    for (u32 first = 13; first <= 48; first += 35) {
        bad |= check_ecc(first, 0x1000, false);
        bad |= check_ecc(first, 0x1000, true);
        bad |= check_ecc(first, 0, false);
    }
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

    def test_queue_and_retry(self):
        text = SOURCE.read_text()

        def part(start):
            found = re.search("^" + re.escape(start) + r".*?^\}(?:;|$)", text, re.M | re.S)
            self.assertIsNotNone(found, start)
            return found.group()

        code = [
            "struct nv_rs_pgraph_rc_req {",
            "struct nv_rs_pgraph_rc_gpu_queue {",
            "static bool nv_rs_pgraph_rc_merge_slot(",
            "static void nv_rs_pgraph_rc_fill_req(",
            "static bool nv_rs_pgraph_rc_gpu_idle_locked(",
        ]
        harness = RETRY_HARNESS.replace("/* CODE */", "\n".join(part(start) for start in code))
        retry = part("static bool nv_rs_pgraph_rc_requeue_retry(")
        harness = harness.replace("/* RETRY */", retry)
        schedule = [
            "static struct nv_rs_pgraph_rc_gpu_queue *nv_rs_pgraph_rc_find_or_alloc_gpu_locked(",
            "void nv_rs_rmapi_schedule_pgraph_rc_fault(",
        ]
        harness = harness.replace("/* SCHEDULE */", "\n".join(part(start) for start in schedule))
        self.run_harness(harness, "rmapi_rc_retry")

    def test_merge_rules(self):
        text = SOURCE.read_text()
        req = re.search(r"^struct nv_rs_pgraph_rc_req \{.*?^\};", text, re.M | re.S)
        merge = re.search(r"^static bool nv_rs_pgraph_rc_merge_slot\(.*?^\}", text, re.M | re.S)
        self.assertIsNotNone(req)
        self.assertIsNotNone(merge)
        harness = HARNESS.replace("/* REQ */", req.group()).replace("/* MERGE */", merge.group())
        self.run_harness(harness, "rmapi_rc_merge")


if __name__ == "__main__":
    unittest.main()
