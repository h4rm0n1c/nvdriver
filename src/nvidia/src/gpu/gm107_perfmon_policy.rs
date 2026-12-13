//! Pure oracle of stock 580.178.04's host-side perfmon fallback on GM107 (no register access,
//! no clock source, no actuation). Scratch prototype: not wired to any runtime path.
//!
//! Stock runs this policy when PMU perfmon is not available (`_nv050816rm` clears the
//! `RmPmuPerfmonSampling` mode bits when `_nv052305rm` fails), which is the situation of
//! nvidia_rs on GM107 (no PMU firmware). Functions ported, by stock address:
//! - `_nv050960rm` `0x06a5c670`: counter sample -> utilisation % (`Sampler::sample`).
//! - `_nv015099rm` `0x06a5ad70`: per-controller maximum (`Sampler::sample`).
//! - `_nv050334rm` `0x06a5fbd0`: host decision per sample (`HostPolicy::sample`).
//! - `_nv049931rm` `0x069d5980`: lower threshold (`lower_threshold`).
//! - `_nv049930rm` `0x06a5f4c0` + `_nv050978rm` `0x06a5f410`: target and clamp (`target`).
//! - `_nv014846rm` `0x069d4af0` tail + `_nv050332rm` `0x069e36e0`: the 1 Hz tick
//!   (`HostPolicy::second_tick`).
//! - `_nv058095rm` `0x069e2ec0`: PERF_BOOST CUDA slots (`HostPolicy::perf_boost`).
//! - `_nv050910rm` `0x069ed7c0` (`PStateTime`): `Profile::from_pstate_time`.
//! - `_nv050987rm`/`_nv050996rm`/`_nv050398rm` (two timers, one dispatch): `TimerDispatch` and
//!   `Cadence` with `Rearm::FromCallback`. `Rearm::PhaseLocked` is an nvdriver choice.
//! - `_nv015096rm` `0x06a06590` (arbiter A, the one GM107 runs: `perf+0x35f` clear, see
//!   `Arbitration::apply`) and the selection at `0x06a0700c` (perf-limit arbitration of one
//!   domain): `Arbitration`, `arbitrate`, `utilisation_mode`. Arbiter B (`_nv049921rm`
//!   `0x06a10390`) is not modelled.
//! - `_nv014904rm` `0x06a09210` (controller range from the arbitration, re-clamp of the stored
//!   targets): `HostPolicy::arbitrated`.
//!
//! Not in this module (owned elsewhere): reading and validating the counters (telemetry),
//! clock quantisation to CSTEP entries and the step ladder (VBIOS table owner), the evaluation
//! of each limit's range (thermal, power, voltage and client limits), and actuation. The
//! oracle takes evaluated limit ranges as inputs and only combines them as stock does.

use super::ga10x_gsp::{PERF_BOOST_DURATION_INFINITE, PERF_BOOST_DURATION_MAX};
use super::pmu_pmgr::PMU_IDLE_COUNT_MASK;

/// Hardware idle counters (`_nv050440rm` returns 8).
pub const COUNTERS: usize = 8;
/// Controllers on GM107: 0 = P-state, 1 = GPC clock inside the P-state.
pub const CONTROLLERS: usize = 2;

/// Threshold rows of `_nv050363rm` (A = GPC2CLK, B = SYS/NVD, C = MCLK, D = HOSTCLK).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Row {
    A = 0,
    B = 1,
    C = 2,
    D = 3,
}

/// GM107 upper thresholds, column 0 of `_nv050471rm` (`perf+0x8e110`, row stride 0x14).
pub const GM107_UPPER_PCT: [u32; 4] = [60, 58, 58, 100];

/// One `perf+0x8e188` entry as far as the host policy uses it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct CounterSpec {
    /// `None`: not a policy counter (clock-domain type 0: the total counter or an unused slot).
    pub row: Option<Row>,
    /// Owning controller (`+0x08`).
    pub ctrl: u8,
    /// Config bit 0: the total (base) counter.
    pub total: bool,
}

const fn policy(row: Row, ctrl: u8) -> CounterSpec {
    CounterSpec {
        row: Some(row),
        ctrl,
        total: false,
    }
}
const UNUSED: CounterSpec = CounterSpec {
    row: None,
    ctrl: 0,
    total: false,
};

/// GM107 table built by `_nv050822rm` (see idle-counter-contract.md section 1): 0/1/6 video
/// (row B, smoothed), 3 GR|CE (row A), 4 FB (row C, controller 0), 7 total; 2 and 5 unused.
pub const GM107_COUNTERS: [CounterSpec; COUNTERS] = [
    policy(Row::B, 1),
    policy(Row::B, 1),
    UNUSED,
    policy(Row::A, 1),
    policy(Row::C, 0),
    UNUSED,
    policy(Row::B, 1),
    CounterSpec {
        row: None,
        ctrl: 0,
        total: true,
    },
];

/// Utilisation scale `+0x14 / +0x18`. 100/100 except the FB counter, which `_nv049903rm` sets to
/// `100 * f(LTC2CLK) / (40 * f(MCLK))` on every clock change.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Scale {
    pub num: u32,
    pub den: u32,
}

impl Scale {
    pub const UNITY: Scale = Scale { num: 100, den: 100 };
    /// `_nv049903rm`: the FB counter scale from the commanded LTC2CLK and MCLK (kHz).
    pub const fn fb(ltc2clk_khz: u32, mclk_khz: u32) -> Scale {
        Scale {
            num: 100u32.wrapping_mul(ltc2clk_khz),
            den: 40u32.wrapping_mul(mclk_khz),
        }
    }
}

/// `_nv050960rm` per-counter arithmetic: `count * num / den / (total / 100)` in 64 bits,
/// truncated to 32 bits as in stock; `None` when `total / 100` is 0 (stock returns `0xffff` and
/// takes no decision). Not clamped.
pub fn busy_pct(count: u32, total: u32, scale: Scale) -> Option<u32> {
    let base = u64::from(total / 100);
    if base == 0 {
        return None;
    }
    if scale.den == 0 {
        return Some(0);
    }
    let v = u64::from(count) * u64::from(scale.num) / u64::from(scale.den) / base;
    Some(v as u32)
}

/// Host sampler state: the last utilisation of each counter (`+0x1c`).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Sampler {
    pub util: [u32; COUNTERS],
}

impl Sampler {
    /// `_nv050960rm` + `_nv015099rm`. `counts` are the 31-bit counts since the previous reset
    /// (stock masks bit 31 and resets every counter after the read). Returns the per-controller
    /// maximum utilisation, or `None` for a zero total. As in stock, a zero-total sample still
    /// updates the stored values (0, smoothed for row B).
    pub fn sample(
        &mut self,
        spec: &[CounterSpec; COUNTERS],
        counts: &[u32; COUNTERS],
        scale: &[Scale; COUNTERS],
    ) -> Option<[u32; CONTROLLERS]> {
        let mut total = 0;
        for i in 0..COUNTERS {
            if spec[i].total {
                total = counts[i] & PMU_IDLE_COUNT_MASK;
            }
        }
        let valid = total / 100 != 0;
        let mut max = [0u32; CONTROLLERS];
        for i in 0..COUNTERS {
            let mut u = busy_pct(counts[i] & PMU_IDLE_COUNT_MASK, total, scale[i]).unwrap_or(0);
            if spec[i].row == Some(Row::B) {
                u = u.wrapping_add(self.util[i] * 2) / 3;
            }
            self.util[i] = u.min(100);
            if spec[i].row.is_some() {
                let c = usize::from(spec[i].ctrl).min(CONTROLLERS - 1);
                max[c] = max[c].max(self.util[i]);
            }
        }
        valid.then_some(max)
    }
}

/// `_nv049931rm(upper, f_lo, f, margin)` `0x069d5980`, bit for bit: the product `f_lo * span`
/// is 32-bit (`IMUL EAX, R8D` at `0x069d59b0`), `upper / 2` is a signed halving, and both
/// comparisons after the division are signed (`JL` at `0x069d59bb`, `CMOVGE` at `0x069d59c6`).
pub fn lower_threshold(upper: u32, f_lo: u32, f: u32, margin: u32) -> u32 {
    let span = upper.wrapping_sub(margin);
    if f == 0 || span < 6 {
        return ((upper as i32) / 2) as u32;
    }
    let v = f_lo.wrapping_mul(span) / f;
    if (span as i32) < (v as i32) {
        span
    } else {
        (v as i32).max(5) as u32
    }
}

/// Inputs of controller 1 (GPC clock, kHz) for one sample, supplied by the clock-selection and
/// board-limit owners. All are commanded/table values; none is a live read.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct GpcContext {
    /// Current GPC2CLK (`_nv050424rm`): the applied step.
    pub cur: u32,
    /// Controller range `+0x1bd4` / `+0x1bd0`.
    pub min: u32,
    pub max: u32,
    /// `_nv050414rm(cur - 1000 kHz)`: the next lower step, raised to the P-state's lowest clock.
    /// `None` when there is none (stock's error path).
    pub step_below: Option<u32>,
    /// Lowest clock of P-state index 0 for this domain (`+0x1bec`): the decrease floor.
    pub floor: u32,
    /// Highest clock of the current P-state (H) and of the top P-state.
    pub pstate_high: u32,
    pub top_high: u32,
    /// Top P-state's nominal clock (X, `_nv050903rm`).
    pub nominal: u32,
}

/// Inputs of controller 0 (P-state index; 0 = lowest) for one sample.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PstateContext {
    pub cur: u32,
    pub min: u32,
    pub max: u32,
    /// Top P-state index (`*(perf+0x380)+0x190`).
    pub top: u32,
    /// Per-level lower threshold of each row at the current level (P-state object
    /// `+0x504 + 16*row`): `_nv050771rm` / `_nv050999rm`.
    pub lower: [u32; 4],
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Context {
    pub pstate: PstateContext,
    pub gpc: GpcContext,
    pub scale: [Scale; COUNTERS],
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Dir {
    Up,
    Down,
}

/// The clamp of `_nv050978rm` `0x06a5f410`: the maximum first, then the minimum, so the
/// minimum wins when the range is inverted.
fn clamp_target(t: u32, min: u32, max: u32) -> u32 {
    let t = if max <= t { max } else { t };
    if t <= min {
        min
    } else {
        t
    }
}

/// `_nv049930rm` followed by the clamp of `_nv050978rm`, for controller 1. `upper` is the
/// controller's own row (GPC2CLK: row A). `wide_band` is `perf+0x36e && column == 1` (false on
/// GM107 column 0). The optional `perf+0x1ff8` policy object is not modelled.
/// The arithmetic is 32-bit as in stock (`IMUL`/`DIV` at `0x06a5f7df` and `0x06a5f8b5`; no
/// difference below ~4 GHz). `upper == 0` asserts in stock and returns 0 (`0x06a5f5d1`).
pub fn gpc_target(ctx: &GpcContext, dir: Dir, util: u32, upper: u32, wide_band: bool) -> u32 {
    if upper == 0 {
        return clamp_target(0, ctx.min, ctx.max);
    }
    let f = ctx.cur;
    let u = util & 0xff;
    let t = match dir {
        Dir::Down => {
            let t =
                upper.wrapping_add(4).wrapping_add(4 * u).wrapping_mul(f) / upper.wrapping_mul(5);
            t.min(f).max(ctx.floor)
        }
        Dir::Up => {
            let h = ctx.pstate_high;
            let band: u32 = if wide_band { 20 } else { 10 };
            let t = if u < band.wrapping_add(upper) {
                let p = (u + 1).wrapping_mul(f) / upper;
                if f < h && h < p {
                    h
                } else {
                    p
                }
            } else {
                let x = ctx.nominal;
                let m = x.min(h);
                if m > f {
                    m
                } else if f < x {
                    x
                } else {
                    f.wrapping_mul(11) / 10
                }
            };
            t.max(f).min(ctx.top_high)
        }
    };
    clamp_target(t, ctx.min, ctx.max)
}

/// `_nv049930rm` controller-0 branch followed by the clamp.
pub fn pstate_target(ctx: &PstateContext, dir: Dir) -> u32 {
    let t = match dir {
        Dir::Up => ctx.top,
        Dir::Down => ctx.cur.saturating_sub(1),
    };
    clamp_target(t, ctx.min, ctx.max)
}

/// What happens to a decrease that the suppression flag blocks.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SuppressedDecrease {
    /// Host fallback (`_nv050334rm`): nothing; the run keeps counting and the decrease fires on
    /// the first sample after the 1 Hz tick clears the flag.
    Pending,
    /// PMU mode (`_nv015013rm` -> `_nv050965rm` re-arm): the run restarts.
    RestartRun,
}

/// Cadence and counts. Only the sampler period, the decrease count and the suppressed-decrease
/// rule differ between stock's two modes; every decision function above is shared.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Profile {
    pub sample_period_ns: u64,
    /// `perf+0x881e4` (host, `PStateTime[23:16]`, default 15).
    pub decrease_samples: u32,
    /// Decrease-suppression countdown in 1 Hz ticks (host: hard-coded 0x2d at `0x06a5ffcd`).
    pub countdown_ticks: u32,
    pub suppressed: SuppressedDecrease,
}

impl Profile {
    /// Stock's host fallback with no `PStateTime` key: 1 s, 15 samples, 45 ticks.
    pub const HOST_FALLBACK: Profile = Profile {
        sample_period_ns: 1_000_000_000,
        decrease_samples: 15,
        countdown_ticks: 45,
        suppressed: SuppressedDecrease::Pending,
    };

    /// `_nv050910rm`: `PStateTime` = {[15:0] period ms, [23:16] decrease count, [31:24] hold};
    /// a zero field takes the default. Returns the profile and the activity-hold reload
    /// (`perf+0x881e8`, ticks).
    ///
    /// Stock's arithmetic, reproduced for fidelity: `ms * 1_000_000` is a 32-bit product
    /// (`IMUL EDX, EDX, 0xf4240` at `0x069ed930`), zero-extended and tested for zero
    /// (`CMOVZ` 1 s at `0x069ed93c`) before the 64-bit store at `perf+0x881d8`. Periods above
    /// 4294 ms therefore wrap (5000 ms -> 705.03 ms); the product is never 0 for a non-zero
    /// field. The timers then add this period to the callback time in 64 bits with a carry
    /// check (`_nv059565rm` `0x06c02950`: carry -> status 0x1f, no re-arm).
    /// The wrap is a stock defect that this oracle documents; it is a non-goal for nvdriver,
    /// whose own cadence must not adopt it (reject or saturate such a period instead).
    pub fn from_pstate_time(reg: u32) -> (Profile, u32) {
        let ns = u64::from((reg & 0xffff).wrapping_mul(1_000_000));
        let count = (reg >> 16) & 0xff;
        let hold = reg >> 24;
        let p = Profile {
            sample_period_ns: if ns == 0 { 1_000_000_000 } else { ns },
            decrease_samples: if count == 0 { 15 } else { count },
            ..Profile::HOST_FALLBACK
        };
        (p, if hold == 0 { 30 } else { hold })
    }
}

/// Per-controller state, `perf + 0x1bc0 + 0x168*ctrl`.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Controller {
    /// `+0x1be0`: consecutive samples at or below the lower threshold.
    pub run: u32,
    /// `+0x1bd8`: 1 Hz ticks left before decreases stop being suppressible.
    pub countdown: u32,
    /// `+0x1bdc`.
    pub suppress: bool,
    /// `+0x1bdd`: payload changed (FB scale change); the next sample restarts the run at 1.
    pub changed: bool,
    /// `perf+0x8e1a0[ctrl]`: last stored target. Stock writes it only through `_nv050978rm`
    /// (byte search for `a0 e1 08 00` / `a4 e1 08 00` / `68 38 02 00`: the clamp itself, the
    /// re-clamp in `_nv014904rm` `0x06a093f8`, the publish read in `_nv051006rm`); nothing
    /// resets it on perfmon enable or on a P-state change. Its value before the first write is
    /// 0: the perf object (0x8f228 bytes, so it holds `+0x8e1a0`) is zeroed when it is created
    /// (`_nv006712rm`: `_nv052705rm(obj, 0, 0x8f228)` at `0x06ddd0e3`, a memset) and no
    /// other code writes it. The first utilisation-mode arbitration re-clamps it into the
    /// controller range (`arbitrated`).
    pub target: u32,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Decision {
    pub ctrl: u8,
    pub dir: Dir,
    pub target: u32,
    /// The stored target changed (`_nv050978rm` then publishes it through `_nv051006rm`).
    pub changed: bool,
}

/// PERF_BOOST slots kept by the oracle: the two CUDA slots and two client slots (stock has
/// 0x200 in total; client lookup by handle, first free slot from index 2).
pub const BOOST_SLOTS: usize = 4;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct BoostSlot {
    pub client: u32,
    /// `+0x8822c`: remaining 1 Hz ticks + 1.
    pub count: u32,
    /// `+0x88230`: P-state floor.
    pub pstate: u32,
    /// `+0x88238`: an infinite request is sticky.
    pub sticky: bool,
}

/// P-state floor change emitted by `perf_boost` and `second_tick` (limit 0xd/0x13).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Floor {
    Unchanged,
    Set(u32),
    Cleared,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum BoostError {
    /// 0x1f: flags other than BOOST_TO_MAX, or a duration out of range.
    InvalidArgument,
    /// 0x40: no free client slot.
    NoSlot,
    /// Flags 0 (`_nv000124rm`): not traced, not modelled.
    NotModelled,
}

pub const BOOST_CUDA: u32 = 1 << 4;
pub const BOOST_ASYNC: u32 = 1 << 5;
pub const BOOST_CUDA_PRIORITY: u32 = 1 << 6;
pub const BOOST_TO_MAX: u32 = 2;

/// How a [`Cadence`] picks its next deadline after it fires.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Rearm {
    /// Stock: each callback re-arms its timer one period after the callback ran
    /// (`_nv050996rm` `0x069d51a0` -> `_nv059565rm` `0x06c02950`: a relative re-arm on both of
    /// its branches, now + period with a 64-bit carry check, or `_nv059564rm` with the
    /// period). Callback latency accumulates, so the mean period is the period plus the mean
    /// latency and there is no fixed phase. Stock stops re-arming when now + period overflows
    /// (status 0x1f); the oracle saturates, which also never fires again.
    FromCallback,
    /// nvdriver choice, not stock: one period after the previous deadline, or one period
    /// after `now` when more than a period was missed (no burst catch-up). Keeps the mean
    /// period under a jittery clock source such as the 5 Hz park tick.
    PhaseLocked,
}

/// Deadline scheduler on a monotonic clock. Fires once when `now >= next`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Cadence {
    pub period_ns: u64,
    pub next_ns: u64,
    pub rearm: Rearm,
}

impl Cadence {
    pub const fn start(now_ns: u64, period_ns: u64, rearm: Rearm) -> Cadence {
        Cadence {
            period_ns,
            next_ns: now_ns.saturating_add(period_ns),
            rearm,
        }
    }
    pub fn due(&mut self, now_ns: u64) -> bool {
        if now_ns < self.next_ns {
            return false;
        }
        let next = match self.rearm {
            Rearm::FromCallback => now_ns,
            Rearm::PhaseLocked => self.next_ns,
        }
        .saturating_add(self.period_ns);
        self.next_ns = if next <= now_ns {
            now_ns.saturating_add(self.period_ns)
        } else {
            next
        };
        true
    }
}

/// What one `_nv050398rm` dispatch does.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TimerWork {
    /// The 1 Hz tick (`HostPolicy::second_tick`).
    Tick,
    /// One host sample (`HostPolicy::sample`).
    Sample,
}

/// `_nv050398rm` `0x069d50a0` dispatch of the two timers. Timer A's callback sets
/// `perf+0x33d` and then dispatches; timer B's callback only dispatches. A dispatch with the flag
/// set runs the 1 Hz tick and clears the flag, otherwise it runs one sample: never both. So when
/// A's dispatch is deferred to a work item (`perf+0x345`) or skipped (`_nv050950rm` fails), the
/// next dispatch, normally B's, runs the tick instead of that period's sample.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct TimerDispatch {
    /// `perf+0x33d`.
    pub tick_pending: bool,
}

impl TimerDispatch {
    /// Timer A's callback, before its dispatch.
    pub fn timer_a(&mut self) {
        self.tick_pending = true;
    }
    /// One dispatch.
    pub fn run(&mut self) -> TimerWork {
        if core::mem::take(&mut self.tick_pending) {
            TimerWork::Tick
        } else {
            TimerWork::Sample
        }
    }
}

/// One stock perf limit as the arbiter combines it: its index (the iteration order) and the
/// flag byte at limit `+0x60`. From stock's static limit table: 0x20-byte entries at
/// `0x05e5ca80..0x05e5e200`, walked by `_nv050545rm` (`0x06a0a855`); `_nv050501rm`
/// `0x069df980` copies entry byte 0 to `+0x58` (index) and byte 8 to `+0x60` (flags).
/// Names are the table's own strings.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Limit {
    pub index: u8,
    pub flags: u8,
}

impl Limit {
    /// Flag bit 0: a floor (`_nv015096rm` raises the low end).
    pub const FLOOR: u8 = 1;
    /// Flag bit 1: a cap (`_nv015096rm` lowers the high end).
    pub const CAP: u8 = 2;
    /// Controller 0's stored target (`_nv051006rm` publishes `perf+0x8e1a0` on limit 1).
    pub const UTIL_DOMAIN_GROUP0: Limit = Limit {
        index: 0x01,
        flags: 0x11,
    };
    /// Controller 1's stored target (`_nv051006rm`: controller c >= 1 on limit c + 1).
    pub const UTIL_DOMAIN_GROUP1: Limit = Limit {
        index: 0x02,
        flags: 0x11,
    };
    pub const PERFORMANCE_CAP0: Limit = Limit {
        index: 0x0b,
        flags: 0x12,
    };
    /// The PERF_BOOST floor (`_nv058095rm` uses 0x13 when the limit group has no entry 0xd;
    /// the static table has none).
    pub const BOOST: Limit = Limit {
        index: 0x13,
        flags: 0x11,
    };
    pub const THERM_POLICY_DOM_GRP_0: Limit = Limit {
        index: 0x98,
        flags: 0x22,
    };
    pub const THERM_POLICY_DOM_GRP_1: Limit = Limit {
        index: 0x99,
        flags: 0x22,
    };
    /// The header voltage limits of `step-voltage-combination.md` section 2.3 (0xa0/0xa4/0xa8).
    pub const OVERVOLTAGE_LOGIC: Limit = Limit {
        index: 0xa0,
        flags: 0x12,
    };
    pub const RELIABILITY_LOGIC: Limit = Limit {
        index: 0xa8,
        flags: 0x12,
    };
    pub const THERMAL: Limit = Limit {
        index: 0xae,
        flags: 0x12,
    };
}

/// A limit's evaluated range in the arbitrated unit (P-state index, or kHz for a clock
/// domain): limit `+0x294`/`+0x298` (per domain `+8*d`). A P-state limit has `lo == hi`.
/// Stock's evaluator in `_nv050523rm` can give `lo > hi`: for a voltage limit (`+0x1a4 == 4`,
/// P-state domain) `hi` is the highest P-state whose voltage is at most the limit's
/// (`0x06a077d0`) and `lo` the lowest whose voltage is at least the limit's (`0x06a07b57`),
/// so a limit voltage strictly between two P-state voltages gives `lo == hi + 1`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct LimitRange {
    pub lo: u32,
    pub hi: u32,
}

impl LimitRange {
    pub const fn at(v: u32) -> LimitRange {
        LimitRange { lo: v, hi: v }
    }
}

/// The arbiter's accumulator for one domain (`out+0x334` for the P-state, `out+0x30+0x24*d`
/// for clock domain d): `lo` (`+4`), `hi` (`+8`) and `ctrl_lo` (`+0x14`), which only limits
/// above index 8 move. Stock starts each arbitration from a template (`limits+0xc14`, copied
/// in `_nv050523rm`/`_nv050524rm`) whose values are not traced: the caller supplies them.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Arbitration {
    pub lo: u32,
    pub hi: u32,
    pub ctrl_lo: u32,
}

impl Arbitration {
    /// `_nv015096rm` `0x06a06590` for one limit: the floor first (`0x06a065ef`), then the cap
    /// (`0x06a06635`). A floor above the high end lifts it; a cap below the low end lowers it,
    /// so the later limit wins. For an ordered range (`r.lo <= r.hi`) the order inside one
    /// limit does not matter (both orders clamp into `[r.lo, r.hi]`). For an inverted range
    /// of a limit with both bits, the cap applied last wins: `lo == hi == r.hi`.
    /// The P-state branch of `_nv049921rm` `0x06a10390` (the other arbiter) gives the same
    /// values for ordered ranges (it differs only in `<` against `<=`, which changes the
    /// recorded source index). It rejects an inverted range (`hi < lo`: return 0x1f before any
    /// fold, ignored by `_nv050524rm`), so there the limit has no effect. GM107 runs this
    /// arbiter (A): `_nv014901rm` `0x06a0862e` takes B only when `perf+0x35f` is set, and on
    /// GM107 nothing sets it. The perf object is created zeroed (`0x06ddd0e3`); the only
    /// non-zero store, `_nv050986rm` `0x069d2710`, needs `perf+0x358` (`0x069d26e6`), which
    /// the chip property initialiser `_nv005850rm` sets to `(0xe0000000 >> chip) & 1`
    /// (`0x06ddcbed`): 0 for GM107 (chip index 0x18). GM107 takes `perf+0x357` instead
    /// (`(0x1f000000 >> chip) & 1` at `0x06ddcbdc`) and `_nv050986rm` `0x069d196b` sets
    /// `+0x35d`/`+0x35e`.
    pub fn apply(&mut self, limit: Limit, r: LimitRange) {
        let tracked = limit.index > 8;
        if limit.flags & Limit::FLOOR != 0 {
            if self.lo <= r.lo {
                self.lo = r.lo;
                if self.hi < r.lo {
                    self.hi = r.lo;
                }
            }
            if tracked && self.ctrl_lo <= r.lo {
                self.ctrl_lo = r.lo;
            }
        }
        if limit.flags & Limit::CAP != 0 {
            if r.hi <= self.hi {
                self.hi = r.hi;
                if r.hi < self.lo {
                    self.lo = r.hi;
                }
            }
            if tracked && r.hi < self.ctrl_lo {
                self.ctrl_lo = r.hi;
            }
        }
    }

    /// The arbitrated value: the low end in utilisation mode, else the high end (`CMOVNZ` at
    /// `0x06a0700c` in `_nv050523rm`; the same choice in `_nv050524rm`, and per clock domain
    /// `+0x50 = +0x34 or +0x38`).
    pub const fn chosen(&self, utilisation: bool) -> u32 {
        if utilisation {
            self.lo
        } else {
            self.hi
        }
    }
}

/// One arbitration of a domain: every limit in ascending index order (the limit group's
/// iterator `_nv012206rm` `0x06aac9b0`, called forward), whatever the order of `limits`.
/// Limits that stock skips (inactive, or in the exclusion mask) must not be passed.
pub fn arbitrate(start: Arbitration, limits: &[(Limit, LimitRange)]) -> Arbitration {
    let mut a = start;
    for index in 0..=u8::MAX {
        for &(l, r) in limits {
            if l.index == index {
                a.apply(l, r);
            }
        }
    }
    a
}

/// `_nv014972rm` `0x06a086c0` (limit-group slot `+0xb78`): perfmon enabled and not paused
/// (`(perf+0x8e100 & 5) == 1`). It selects the low end of each arbitrated range and the
/// re-clamp of the stored targets. Not modelled: its `perf+0x33b` branch, which excludes
/// limits 0..0x19 from the arbitration and returns false (meaning not traced).
pub const fn utilisation_mode(perfmon: u32) -> bool {
    perfmon & 5 == 1
}

/// The host-fallback state machine. Pure: every input is an argument.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct HostPolicy {
    pub profile: Profile,
    pub spec: [CounterSpec; COUNTERS],
    pub upper: [u32; 4],
    pub sampler: Sampler,
    pub ctrl: [Controller; CONTROLLERS],
    pub slots: [BoostSlot; BOOST_SLOTS],
    /// `perf+0x881e0`: activity hold (ticks); set by the active-clocking refcount path.
    pub hold: u32,
    /// Current P-state floor limit.
    pub floor: Option<u32>,
}

impl HostPolicy {
    pub const fn gm107(profile: Profile) -> HostPolicy {
        HostPolicy {
            profile,
            spec: GM107_COUNTERS,
            upper: GM107_UPPER_PCT,
            sampler: Sampler {
                util: [0; COUNTERS],
            },
            ctrl: [Controller {
                run: 0,
                countdown: 0,
                suppress: false,
                changed: false,
                target: 0,
            }; CONTROLLERS],
            slots: [BoostSlot {
                client: 0,
                count: 0,
                pstate: 0,
                sticky: false,
            }; BOOST_SLOTS],
            hold: 0,
            floor: None,
        }
    }

    /// One policy sample (`_nv050334rm`). Returns up to one decision per controller, controller 0
    /// first. A zero total returns no decision and leaves the runs unchanged.
    pub fn sample(
        &mut self,
        counts: &[u32; COUNTERS],
        ctx: &Context,
    ) -> [Option<Decision>; CONTROLLERS] {
        let mut out = [None; CONTROLLERS];
        let Some(util) = self.sampler.sample(&self.spec, counts, &ctx.scale) else {
            return out;
        };
        for c in self.ctrl.iter_mut() {
            c.run = if c.changed {
                1
            } else {
                c.run.saturating_add(1)
            };
            c.changed = false;
        }
        let mut raise = [false; CONTROLLERS];
        for i in 0..COUNTERS {
            let Some(row) = self.spec[i].row else {
                continue;
            };
            let c = usize::from(self.spec[i].ctrl).min(CONTROLLERS - 1);
            let upper = self.upper[row as usize];
            let lower = if c == 0 {
                ctx.pstate.lower[row as usize]
            } else {
                let g = &ctx.gpc;
                let (f_lo, reset) = match g.step_below {
                    Some(lo) if lo >= g.min && lo < g.cur => (lo, false),
                    Some(_) => (g.min, true),
                    None => (g.min, g.cur <= g.min),
                };
                if reset {
                    self.ctrl[c].run = 0;
                }
                lower_threshold(upper, f_lo, g.cur, 5)
            };
            let u = self.sampler.util[i];
            if u > lower {
                self.ctrl[c].run = 0;
            }
            if u > upper {
                raise[c] = true;
            }
        }
        for c in 0..CONTROLLERS {
            let (cur, min, max) = if c == 0 {
                (ctx.pstate.cur, ctx.pstate.min, ctx.pstate.max)
            } else {
                (ctx.gpc.cur, ctx.gpc.min, ctx.gpc.max)
            };
            let dir = if raise[c] && cur < max {
                if self.ctrl[c].countdown != 0 {
                    self.ctrl[c].suppress = true;
                }
                Dir::Up
            } else if self.ctrl[c].run >= self.profile.decrease_samples && min < cur {
                if self.ctrl[c].suppress {
                    if self.profile.suppressed == SuppressedDecrease::RestartRun {
                        self.ctrl[c].run = 0;
                    }
                    continue;
                }
                self.ctrl[c].countdown = self.profile.countdown_ticks;
                Dir::Down
            } else {
                continue;
            };
            let target = if c == 0 {
                pstate_target(&ctx.pstate, dir)
            } else {
                let row = self.gpc_row();
                gpc_target(&ctx.gpc, dir, util[c], self.upper[row as usize], false)
            };
            let changed = self.ctrl[c].target != target;
            self.ctrl[c].target = target;
            out[c] = Some(Decision {
                ctrl: c as u8,
                dir,
                target,
                changed,
            });
        }
        out
    }

    /// A host sample while perfmon is disabled or paused (`(perf+0x8e100 & 5) != 1`,
    /// `_nv050334rm` `0x06a5fc05..`): no counter read and no decision; every controller's run
    /// restarts at 0. Countdowns, suppression, the payload-changed flag and the stored
    /// utilisation are unchanged.
    pub fn sample_inactive(&mut self) {
        for c in self.ctrl.iter_mut() {
            c.run = 0;
        }
    }

    /// Controller 1's own row: its primary clock domain is GPC2CLK (`_nv050980rm`, `+0x1bc4`).
    const fn gpc_row(&self) -> Row {
        Row::A
    }

    /// The FB scale changed for controller `c` (`_nv049903rm` sets `+0x1bdd`).
    pub fn scale_changed(&mut self, c: usize) {
        if let Some(ctrl) = self.ctrl.get_mut(c) {
            ctrl.changed = true;
        }
    }

    /// After an arbitration (`_nv014904rm` `0x06a09210`), for controller `c` and the
    /// arbitration of its domain: the controller range becomes max `+0x1bd0` = `a.hi`
    /// (`0x06a093bb`) and min `+0x1bd4` = `a.ctrl_lo` (`0x06a093be`), so the controller's own
    /// target (limit 1 or 2, index <= 8) never raises its minimum while a floor above index 8
    /// (PERF_BOOST) does. Then, in utilisation mode only (`TEST R13B` at `0x06a093e8`), the
    /// stored target is re-clamped by `_nv050978rm` (`0x06a09407` controller 0, then
    /// controller 1), which publishes it when it changed. Returns `(min, max, republished)`.
    /// From the constructed value 0 (see `Controller::target`) the first utilisation-mode
    /// arbitration therefore moves the target to the controller minimum and publishes it
    /// when that minimum is not 0.
    pub fn arbitrated(
        &mut self,
        c: usize,
        a: &Arbitration,
        utilisation: bool,
    ) -> (u32, u32, Option<u32>) {
        let (min, max) = (a.ctrl_lo, a.hi);
        let mut republished = None;
        if let Some(ctrl) = self.ctrl.get_mut(c) {
            if utilisation {
                let t = ctrl.target;
                let t2 = clamp_target(t, min, max);
                ctrl.target = t2;
                if t2 != t {
                    republished = Some(t2);
                }
            }
        }
        (min, max, republished)
    }

    /// The 1 Hz RM tick (`_nv014846rm`): boost slots, activity hold, floor, countdowns. `top` is
    /// the top P-state index.
    pub fn second_tick(&mut self, top: u32) -> Floor {
        let mut active = false;
        let mut floor = 0;
        for s in self.slots.iter_mut() {
            if s.count != 0 {
                floor = floor.max(s.pstate);
                s.count -= 1;
                active = true;
            }
        }
        if self.hold != 0 {
            self.hold -= 1;
            floor = top;
            active = true;
        }
        let change = match (active, self.floor) {
            (false, None) => Floor::Unchanged,
            (false, Some(_)) => Floor::Cleared,
            (true, Some(f)) if f == floor => Floor::Unchanged,
            (true, _) => Floor::Set(floor),
        };
        self.floor = active.then_some(floor);
        for c in self.ctrl.iter_mut() {
            if c.countdown != 0 {
                c.countdown -= 1;
            }
            if c.countdown == 0 {
                c.suppress = false;
            }
        }
        change
    }

    /// `_nv058095rm` (INTERNAL_PERF_BOOST_SET_2X), BOOST_TO_MAX only. The floor is set to the
    /// top P-state at once.
    pub fn perf_boost(
        &mut self,
        flags: u32,
        duration_s: u32,
        client: u32,
        top: u32,
        pstate_is_0x13: bool,
    ) -> Result<Floor, BoostError> {
        let slot = if flags & BOOST_CUDA != 0 {
            usize::from(flags & BOOST_CUDA_PRIORITY == 0 && !pstate_is_0x13)
        } else {
            let mut free = None;
            let mut found = None;
            // Stock matches the handle whatever the count, else takes the first zero count.
            for (i, s) in self.slots.iter().enumerate().skip(2) {
                if s.client == client {
                    found = Some(i);
                    break;
                }
                if s.count == 0 && free.is_none() {
                    free = Some(i);
                }
            }
            found.or(free).ok_or(BoostError::NoSlot)?
        };
        match flags & 3 {
            0 => return Err(BoostError::NotModelled),
            BOOST_TO_MAX => {}
            _ => return Err(BoostError::InvalidArgument),
        }
        if duration_s > PERF_BOOST_DURATION_MAX && duration_s != PERF_BOOST_DURATION_INFINITE {
            return Err(BoostError::InvalidArgument);
        }
        let s = &mut self.slots[slot];
        s.client = client;
        if duration_s == PERF_BOOST_DURATION_INFINITE {
            s.count = u32::MAX;
            s.sticky = true;
        } else if !s.sticky {
            s.count = duration_s + 1;
        }
        s.pstate = top;
        let change = if self.floor == Some(top) {
            Floor::Unchanged
        } else {
            Floor::Set(top)
        };
        self.floor = Some(top);
        Ok(change)
    }
}

#[cfg(test)]
#[path = "gm107_perfmon_policy_tests.rs"]
mod tests;
