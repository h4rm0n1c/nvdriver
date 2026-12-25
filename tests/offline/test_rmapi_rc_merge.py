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
struct delayed_work { int pending; };
/* CODE */
static struct nv_rs_pgraph_rc_gpu_queue nv_rs_pgraph_rc_gpus[NV_RS_RMAPI_MAX_GPUS];
static bool nv_rs_pgraph_rc_stopping, nv_rs_pgraph_rc_inflight_stale;
static u32 lines;
static void nv_rs_pgraph_rc_log_gone(u32 gpu_id, u32 xid_code, u64 fault_info, u32 warp_esr)
{
    lines += gpu_id == 7 && xid_code == 13 && fault_info == 0x100000002ull && warp_esr == 3;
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

POLL_HARNESS = r"""
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#pragma GCC diagnostic ignored "-Wunused-function"
#pragma GCC diagnostic ignored "-Wunused-variable"
#pragma GCC diagnostic ignored "-Wunused-but-set-variable"
typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;
#define NV_RS_RMAPI_MAX_GPUS 4
#define DEFINE_SPINLOCK(name) int name
#define DECLARE_WAIT_QUEUE_HEAD(name) int name
#define DECLARE_WORK(name, fn) int name
#define spin_lock_irqsave(lock, flags) (flags = 0, bad |= *(lock) != 0, *(lock) = 1)
#define spin_unlock_irqrestore(lock, flags) ((void)(flags), *(lock) = 0)
/* A wait that is not over at once would hang the removal of a GPU. */
#define wait_event(wq, over) (bad |= !(over))
#define wake_up_all(wq) ((void)0)
#define msecs_to_jiffies(ms) (ms)
#define msleep(ms) (bad = 1)
#define pr_err(...) (lines++)
#define pr_err_ratelimited(...) (drops++)
#define mutex_unlock(lock) (*(lock) = 0)
struct work_struct;
struct delayed_work { bool pending; unsigned long at; };
/* The clock wraps in the first wait. */
#define START ((unsigned long)-50)
static unsigned long jiffies;
static bool bad, work_queued, nv_rs_rmapi_state = true;
static int nv_rs_rmapi_lock, lines, drops;
#define queue_work(wq, work) (work_queued = true)
#define queue_delayed_work(wq, work, delay) \
    ((work)->pending ? (void)0 : (void)((work)->pending = true, (work)->at = jiffies + (delay)))
#define delayed_work_pending(work) ((work)->pending)
#define cancel_delayed_work(work) ((work)->pending = false)
/* What the worker did: the time and the GPU, negative for a recovery. */
static struct { long at; int gpu; } did[80];
static int count, fails[16];
static void (*during_poll)(void);
static void note(int gpu)
{
    did[count].at = (long)(jiffies - START);
    did[count++].gpu = gpu;
}
static void nv_rs_rmapi_lock_acquire(void) { nv_rs_rmapi_lock = 1; }
static bool nv_rs_rmapi_service_interrupts_for_gpu(u32 gpu_id)
{
    bad |= !nv_rs_rmapi_lock;
    note((int)gpu_id);
    if (during_poll)
        during_poll();
    return fails[gpu_id]-- <= 0;
}
static void nv_rs_rmapi_handle_rc_fault_ex(u32 gpu_id, bool deferred, u64 gen, u64 inst, u64 info,
                                           u32 xid, u32 esr, bool *retry)
{
    note(-(int)gpu_id);
}
static void nv_rs_pgraph_rc_log_gone(u32 gpu_id, u32 xid_code, u64 fault_info, u32 warp_esr) {}
/* CODE */
/* The delayed work that is due first. */
static struct delayed_work *next_due(void)
{
    struct delayed_work *next = NULL;

    for (int i = 0; i < NV_RS_RMAPI_MAX_GPUS; i++) {
        struct delayed_work *work = &nv_rs_pgraph_rc_gpus[i].poll_due;
        if (work->pending && (!next || (long)(work->at - next->at) < 0))
            next = work;
    }
    return next;
}
static void run_until(long end)
{
    for (;;) {
        struct delayed_work *due = next_due();

        if (work_queued) {
            work_queued = false;
            nv_rs_pgraph_rc_work_fn(NULL);
        } else if (due && (long)(due->at - START) <= end) {
            jiffies = due->at;
            due->pending = false;
            nv_rs_pgraph_rc_poll_due_fn(NULL);
        } else {
            break;
        }
    }
    jiffies = START + (unsigned long)end;
}
static void start(int failures)
{
    nv_rs_pgraph_rc_stopping = false;
    nv_rs_pgraph_rc_reset_all_locked();
    jiffies = START;
    work_queued = false;
    during_poll = NULL;
    count = lines = drops = 0;
    fails[7] = failures;
    fails[8] = 0;
    nv_rs_rmapi_pgraph_rc_request_poll(7);
}
static void fault(u32 gpu_id, u64 inst)
{
    nv_rs_rmapi_schedule_pgraph_rc_fault(gpu_id, 1, inst, 13, 1, 2, 3, 0);
}
/* What nv_rs_rmapi_node_exit does before it cancels both works. */
static void stop(void)
{
    nv_rs_pgraph_rc_stopping = true;
    nv_rs_pgraph_rc_reset_all_locked();
}
/* The GPU stops, and another one gets its queue. */
static void replace(void)
{
    during_poll = NULL;
    nv_rs_rmapi_purge_pgraph_rc_gpu(7);
    nv_rs_rmapi_pgraph_rc_request_poll(8);
}
static void ask(void) { nv_rs_rmapi_pgraph_rc_request_poll(7); }
/* `want` has the times and GPUs up to a 0. All is done, and no queue is left in use. */
static int check(const char *what, const int (*want)[2], int want_lines)
{
    int n = 0, i;
    bool ok = !bad && lines == want_lines && !next_due() && !work_queued;

    for (i = 0; i < NV_RS_RMAPI_MAX_GPUS; i++)
        ok &= nv_rs_pgraph_rc_gpus[i].gpu_id == 0;
    for (; want[n][1]; n++)
        ok &= n < count && did[n].at == want[n][0] && did[n].gpu == want[n][1];
    if (ok && n == count)
        return 0;
    printf("%s: bad %d, %d lines, timer %d:", what, bad, lines, next_due() != NULL);
    for (i = 0; i < count; i++)
        printf(" %ld:%d", did[i].at, did[i].gpu);
    printf("\n");
    bad = false;
    return 1;
}
#define WANT(...) (const int[][2]){ __VA_ARGS__, { 0, 0 } }
#define FIVE(at) { at, 7 }, { at + 100, 7 }, { at + 200, 7 }, { at + 300, 7 }, { at + 400, 7 }
int main(void)
{
    int wrong = 0;

    start(0);
    run_until(1000);
    wrong |= check("rearmed at once", WANT({ 0, 7 }), 0);

    start(2);
    run_until(1000);
    fails[7] = 100;
    ask();
    run_until(3000);
    wrong |= check("rearmed at the third poll, then never", WANT({ 0, 7 }, { 100, 7 }, { 200, 7 }, FIVE(1000)), 1);

    start(100);
    run_until(30);
    fails[8] = 1;
    fault(8, 0x1000);
    run_until(50);
    nv_rs_rmapi_pgraph_rc_request_poll(8);
    run_until(1000);
    wrong |= check("another GPU in between", WANT({ 0, 7 }, { 30, -8 }, { 50, 8 }, { 100, 7 }, { 150, 8 },
                   { 200, 7 }, { 300, 7 }, { 400, 7 }), 1);

    start(100);
    run_until(150);
    ask();
    run_until(1000);
    wrong |= check("a new request in the wait", WANT({ 0, 7 }, { 100, 7 }, FIVE(200)), 1);

    start(100);
    during_poll = replace;
    run_until(1000);
    wrong |= check("the GPU stops during a poll", WANT({ 0, 7 }, { 0, 8 }), 0);

    start(100);
    run_until(150);
    nv_rs_pgraph_rc_drain_gpu(7, true);
    fault(8, 0x1000);
    run_until(170);
    ask();
    run_until(1000);
    wrong |= check("the GPU goes in the wait and comes back",
                   WANT({ 0, 7 }, { 100, 7 }, { 150, -8 }, FIVE(170)), 1);

    start(100);
    run_until(150);
    stop();
    run_until(1000);
    ask();
    run_until(2000);
    wrong |= check("the module unloads in the wait", WANT({ 0, 7 }, { 100, 7 }), 0);

    start(100);
    during_poll = stop;
    run_until(1000);
    wrong |= check("the module unloads during a poll", WANT({ 0, 7 }), 0);

    /* A fault without a reserved slot that finds the ring full leaves a line. */
    start(0);
    for (u64 inst = 1; inst <= NV_RS_PGRAPH_RC_GPU_RING_CAP + 1; inst++)
        fault(8, inst << 12);
    run_until(0);
    if (drops != 1 || count != NV_RS_PGRAPH_RC_GPU_RING_CAP + 1) {
        printf("full ring: %d lines, %d done\n", drops, count);
        wrong = 1;
    }
    return wrong | bad;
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

    def test_a_poll_that_cannot_rearm_runs_again(self):
        text = SOURCE.read_text()
        code = re.search(
            r"^#define NV_RS_PGRAPH_RC_GPU_RING_CAP .*?"
            r"^void nv_rs_rmapi_schedule_pgraph_rc_fault\(.*?^\}",
            text,
            re.M | re.S,
        )
        self.assertIsNotNone(code)
        self.run_harness(POLL_HARNESS.replace("/* CODE */", code.group()), "rmapi_rc_poll")

    def test_the_unload_cancels_the_waiting_poll_before_the_worker(self):
        body = SOURCE.read_text().split("\nvoid nv_rs_rmapi_node_exit(void)\n", 1)[1]
        steps = [
            "nv_rs_pgraph_rc_stopping = true;",
            "cancel_delayed_work_sync(&nv_rs_pgraph_rc_gpus[i].poll_due);",
            "cancel_work_sync(&nv_rs_pgraph_rc_work);",
        ]
        places = [body.index(step) for step in steps]
        self.assertEqual(places, sorted(places))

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
