//! Tests of the host-fallback oracle. Sources per test: [D] stock 580.178.04 static REA,
//! [O] observed under stock (sealed session `policy-qual.20261213T083434`, PMU mode, and the
//! HCQ/SB traces), [A] analysis. The sealed session ran in PMU mode: it can check the shared
//! target and threshold arithmetic and the shared 1 Hz tick (boost floor), not the host-mode
//! cadence (1 s samples, 15-sample decrease, pending suppression), which no capture exercised.

use super::*;

/// P0 CSTEP entries of the EVGA GTX 750 Ti ROM (kHz) [O ROM]. Test fixture only: the step table
/// and its quantiser belong to the VBIOS-table owner.
const LADDER: [u32; 11] = [
    2_039_000, 2_065_000, 2_091_000, 2_117_000, 2_143_000, 2_169_000, 2_195_000, 2_221_000,
    2_248_000, 2_274_000, 2_300_000,
];

/// Stand-in for the arbiter's quantiser (`_nv051013rm`): first entry >= target - 500 kHz.
fn quantise(t: u32) -> u32 {
    let f = t.saturating_sub(500);
    *LADDER
        .iter()
        .find(|&&e| e >= f)
        .unwrap_or(&LADDER[LADDER.len() - 1])
}

/// Stand-in for `_nv050414rm(cur - 1000 kHz)` with discrete entries (`_nv051016rm` /
/// `_nv051015rm`, round-down flag set): raise to the lowest entry; an exact entry stays,
/// otherwise the entry below the first one above.
fn step_below(cur: u32) -> Option<u32> {
    let f = cur.saturating_sub(1000).max(LADDER[0]);
    let j = LADDER.iter().position(|&e| e >= f)?;
    if LADDER[j] == f {
        Some(f)
    } else {
        j.checked_sub(1).map(|i| LADDER[i])
    }
}

fn gpc(cur: u32) -> GpcContext {
    GpcContext {
        cur,
        min: 2_039_000,
        max: 2_300_000,
        step_below: step_below(cur),
        floor: 810_000,
        pstate_high: 2_587_000,
        top_high: 2_587_000,
        nominal: 2_039_000,
    }
}

fn ctx(cur_khz: u32, pstate: u32) -> Context {
    Context {
        pstate: PstateContext {
            cur: pstate,
            min: 0,
            max: 1,
            top: 1,
            // P8 = upper/2 (`_nv050771rm`); P0 = 8 for row C (`_nv050999rm`), as armed [O].
            lower: if pstate == 0 {
                [30, 29, 29, 50]
            } else {
                [30, 29, 8, 50]
            },
        },
        gpc: gpc(cur_khz),
        scale: [Scale::UNITY; COUNTERS],
    }
}

/// Counts for one sample: counter 3 (GR|CE) busy at `gr` %, FB at `fb` %, total 1e6.
fn counts(gr: u32, fb: u32) -> [u32; COUNTERS] {
    let mut c = [0; COUNTERS];
    c[3] = gr * 10_000;
    c[4] = fb * 10_000;
    c[7] = 1_000_000;
    c
}

#[test]
fn lower_threshold_matches_armed_payloads() {
    // [O] payload lowers at 2039 (f - 25 MHz below min -> min) and boosted; [D] formula.
    assert_eq!(lower_threshold(60, 2_039_000, 2_039_000, 5), 55);
    assert_eq!(lower_threshold(58, 2_039_000, 2_039_000, 5), 53);
    assert_eq!(lower_threshold(60, 2_223_000, 2_248_000, 5), 54);
    assert_eq!(lower_threshold(58, 2_275_000, 2_300_000, 5), 52);
    // Host: next lower step instead of f - 25 MHz; same values on this ladder [A].
    assert_eq!(lower_threshold(60, 2_221_000, 2_248_000, 5), 54);
    assert_eq!(lower_threshold(60, 2_039_000, 2_065_000, 5), 54);
    // Degenerate inputs: upper / 2 [D]; floor of 5 [D].
    assert_eq!(lower_threshold(10, 1, 2, 5), 5);
    assert_eq!(lower_threshold(60, 1, 0, 5), 30);
    assert_eq!(lower_threshold(60, 10, 2_000_000, 5), 5);
}

#[test]
fn sampler_scale_smoothing_clamp_and_zero_total() {
    let mut s = Sampler::default();
    let mut c = counts(40, 40);
    let mut scale = [Scale::UNITY; COUNTERS];
    // FB at P0: 2.5 x LTC2CLK (92 % of 2039 MHz) / MCLK 2700 MHz = 1.737 [O]+[D].
    scale[4] = Scale::fb(1_875_880, 2_700_000);
    let m = s.sample(&GM107_COUNTERS, &c, &scale).unwrap();
    assert_eq!(s.util[3], 40);
    assert_eq!(s.util[4], 69);
    assert_eq!(m, [69, 40]);
    // Row B (video, counter 0): (u + 2 prev) / 3.
    c[0] = 900_000;
    s.sample(&GM107_COUNTERS, &c, &scale);
    assert_eq!(s.util[0], 30);
    s.sample(&GM107_COUNTERS, &c, &scale);
    assert_eq!(s.util[0], 50);
    // Busy above total clamps to 100.
    c[3] = 2_000_000;
    s.sample(&GM107_COUNTERS, &c, &scale);
    assert_eq!(s.util[3], 100);
    // Total / 100 == 0: no decision, stored values still decay (row B) [D].
    c[7] = 99;
    assert_eq!(s.sample(&GM107_COUNTERS, &c, &scale), None);
    assert_eq!(s.util[3], 0);
    // 50 -> (90 + 100) / 3 = 63 at the clamp sample -> (0 + 126) / 3 = 42 [D `0x06a5c670`]; was a
    // range check (reviewer tightened).
    assert_eq!(s.util[0], 42);
}

#[test]
fn up_steps_reproduce_sealed_session_clocks() {
    let up = |f: u32, u: u32| quantise(gpc_target(&gpc(f), Dir::Up, u, 60, false));
    // >= U + 10: 1.1 f, then the ceiling: 1019 -> 1124 -> 1150 SM MHz in 11 runs [O].
    assert_eq!(up(2_039_000, 70), 2_248_000);
    assert_eq!(up(2_248_000, 94), 2_300_000);
    // #27: one first step to 1097 [O]; event util 63 inferred [A].
    assert_eq!(up(2_039_000, 63), 2_195_000);
    // d62: 1019 -> 1058 -> 1084 -> 1110 -> 1137 -> 1150 [O] with event u = 61, 60, 60, 60, 60.
    // PMU events carried u = 60 = U; the host rule `u > U` would not raise at 60 [D]+[A].
    let mut f = 2_039_000;
    for (u, want) in [
        (61, 2_117_000),
        (60, 2_169_000),
        (60, 2_221_000),
        (60, 2_274_000),
        (60, 2_300_000),
    ] {
        f = up(f, u);
        assert_eq!(f, want);
    }
}

#[test]
fn down_steps_reproduce_sealed_session_clocks() {
    let down = |f: u32, u: u32| quantise(gpc_target(&gpc(f), Dir::Down, u, 60, false));
    // Rest: straight to base [O HCQ/SB, sealed session].
    assert_eq!(down(2_300_000, 0), 2_039_000);
    // #17 d54: 1150 -> 1058 -> 1019 [O]. With U = 60 the event util is 53, then <= 53 [A]
    // (correction: 51 was the U = 58 fit).
    assert_eq!(down(2_300_000, 53), 2_117_000);
    assert_eq!(down(2_117_000, 52), 2_039_000);
}

#[test]
fn pstate_time_decode() {
    assert_eq!(Profile::from_pstate_time(0), (Profile::HOST_FALLBACK, 30));
    let (p, hold) = Profile::from_pstate_time(0x0a0f_01f4);
    assert_eq!(
        (p.sample_period_ns, p.decrease_samples, hold),
        (500_000_000, 15, 10)
    );
}

/// Closed loop: 5 Hz park ticks, two 1 s cadences (1 Hz RM tick, host sample), arbiter stand-in.
struct Sim {
    pol: HostPolicy,
    second: Cadence,
    sample: Cadence,
    f: u32,
    pstate: u32,
    log: [(u64, u8, u32); 64],
    n: usize,
}

impl Sim {
    fn new(profile: Profile, f: u32) -> Sim {
        Sim {
            pol: HostPolicy::gm107(profile),
            // Stock creates the 1 Hz timer first, then the sample timer [D `_nv050987rm`].
            second: Cadence::start(0, 1_000_000_000, Rearm::FromCallback),
            sample: Cadence::start(0, profile.sample_period_ns, Rearm::FromCallback),
            f,
            pstate: 1,
            log: [(0, 0, 0); 64],
            n: 0,
        }
    }
    fn record(&mut self, t: u64, c: u8, v: u32) {
        self.log[self.n] = (t, c, v);
        self.n += 1;
    }
    /// Runs park ticks every 200 ms from `t0` to `t1` (ms) with GR / FB load `gr`, `fb` %.
    fn run(&mut self, t0: u64, t1: u64, gr: u32, fb: u32) {
        let mut t = t0;
        while t < t1 {
            let now = t * 1_000_000;
            if self.second.due(now) {
                if let Floor::Cleared = self.pol.second_tick(1) {
                    self.record(t, 9, 0);
                }
            }
            if self.sample.due(now) {
                let d = self.pol.sample(&counts(gr, fb), &ctx(self.f, self.pstate));
                if let Some(x) = d[1] {
                    self.f = quantise(x.target);
                    self.record(t, 1, self.f);
                }
                if let Some(x) = d[0] {
                    if x.changed {
                        self.record(t, 0, x.target);
                    }
                }
            }
            t += 200;
        }
    }
    fn events(&self, c: u8) -> impl Iterator<Item = (u64, u32)> + '_ {
        self.log[..self.n]
            .iter()
            .filter(move |e| e.1 == c)
            .map(|e| (e.0, e.2))
    }
}

#[test]
fn host_fallback_climbs_once_per_second_and_drops_after_15_samples() {
    let mut s = Sim::new(Profile::HOST_FALLBACK, 2_039_000);
    s.run(0, 5_000, 95, 0);
    s.run(5_000, 30_000, 0, 0);
    let mut e = s.events(1);
    assert_eq!(e.next(), Some((1_000, 2_248_000)));
    assert_eq!(e.next(), Some((2_000, 2_300_000)));
    // Samples at 1..4 s are loaded; 5..19 s are 15 idle samples -> decrease at 19 s [D].
    assert_eq!(e.next(), Some((19_000, 2_039_000)));
    assert_eq!(e.next(), None);
}

#[test]
fn host_decrease_steps_down_every_sample_without_a_run_reset() {
    // An intermediate decrease does not reset the run [D `_nv050334rm`, `_nv051006rm`]: the next
    // sample decreases again while above min.
    let mut s = Sim::new(Profile::HOST_FALLBACK, 2_300_000);
    s.run(0, 20_000, 53, 0);
    let mut e = s.events(1);
    // u = 53 <= lower 54 at 2300 and at 2117: 2300 -> 2117 at the 15th sample, then 2039.
    assert_eq!(e.next(), Some((15_000, 2_117_000)));
    assert_eq!(e.next(), Some((16_000, 2_039_000)));
    assert_eq!(e.next(), None);
}

#[test]
fn suppressed_decrease_is_pending_in_host_mode_and_restarts_in_pmu_mode() {
    for (profile, want) in [
        (Profile::HOST_FALLBACK, 61_000),
        (
            Profile {
                suppressed: SuppressedDecrease::RestartRun,
                ..Profile::HOST_FALLBACK
            },
            64_000,
        ),
    ] {
        let mut s = Sim::new(profile, 2_039_000);
        s.run(0, 2_000, 95, 0); // up at 1 s
        s.run(2_000, 18_000, 0, 0); // 15 idle samples: decrease at 16 s, countdown 45
        s.run(18_000, 20_000, 95, 0); // increase during the countdown: suppress
        s.run(20_000, 80_000, 0, 0);
        let downs: [(u64, u32); 2] = {
            let mut d = s.events(1).filter(|e| e.1 == 2_039_000);
            [d.next().unwrap(), d.next().unwrap()]
        };
        assert_eq!(downs[0].0, 16_000);
        // The 45th tick after the decrease (61 s) clears the flag. Host: the run kept counting
        // from 20 s and fires at the 61 s sample. PMU-like: each blocked decrease (34 s, 49 s)
        // restarted the run, so the next one fires at 64 s [D]+[A].
        assert_eq!(downs[1].0, want, "{profile:?}");
    }
}

#[test]
fn zero_total_takes_no_decision_and_does_not_advance_the_run() {
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    let mut c = counts(0, 0);
    c[7] = 0;
    for _ in 0..20 {
        assert_eq!(p.sample(&c, &ctx(2_300_000, 1)), [None, None]);
    }
    assert_eq!(p.ctrl[1].run, 0);
}

#[test]
fn run_is_reset_at_min_so_no_decrease_from_base() {
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    for _ in 0..30 {
        let d = p.sample(&counts(0, 50), &ctx(2_039_000, 1));
        assert_eq!(d[1], None);
    }
    assert_eq!(p.ctrl[1].run, 0);
}

#[test]
fn pstate_controller_targets_p8_after_15_idle_fb_samples() {
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    for i in 1..=15 {
        let d = p.sample(&counts(0, 0), &ctx(2_039_000, 1));
        assert_eq!(d[0].is_some(), i == 15);
    }
    assert_eq!(p.ctrl[0].target, 0);
    assert_eq!(p.ctrl[0].countdown, 45);
    // FB above 8 % at P0 restarts the run [D]; above 58 % at P8 raises to P0.
    p.sample(&counts(0, 9), &ctx(2_039_000, 1));
    assert_eq!(p.ctrl[0].run, 0);
    let d = p.sample(&counts(0, 59), &ctx(810_000, 0));
    assert_eq!(d[0].map(|x| (x.dir, x.target)), Some((Dir::Up, 1)));
    assert!(p.ctrl[0].suppress);
}

#[test]
fn boost_floor_lifts_d_plus_1_to_d_plus_2_after_the_last_call() {
    // [D] `_nv058095rm` count = D + 1, `_nv050332rm` decrement, `_nv014846rm` clear. With
    // D = 15 [A] and the tick phase 0.9 s: 16.9 s, as the observed 16.8-17.0 s [O].
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    let r = p.perf_boost(BOOST_CUDA | BOOST_TO_MAX, 15, 7, 1, false);
    assert_eq!(r, Ok(Floor::Set(1)));
    let mut cleared = None;
    for k in 0..20u64 {
        if p.second_tick(1) == Floor::Cleared {
            cleared = Some(900 + 1000 * k);
            break;
        }
    }
    assert_eq!(cleared, Some(16_900));
}

#[test]
fn perf_boost_arguments_and_slots() {
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    assert_eq!(
        p.perf_boost(BOOST_CUDA | 1, 5, 1, 1, false),
        Err(BoostError::InvalidArgument)
    );
    assert_eq!(
        p.perf_boost(BOOST_CUDA | 2, 3601, 1, 1, false),
        Err(BoostError::InvalidArgument)
    );
    assert_eq!(
        p.perf_boost(BOOST_CUDA, 5, 1, 1, false),
        Err(BoostError::NotModelled)
    );
    assert!(p.perf_boost(BOOST_CUDA | 2, 3600, 1, 1, false).is_ok());
    assert_eq!(p.slots[1].count, 3601);
    assert!(p
        .perf_boost(BOOST_CUDA | BOOST_CUDA_PRIORITY | 2, u32::MAX, 1, 1, false)
        .is_ok());
    assert!(p.slots[0].sticky);
    assert!(p
        .perf_boost(BOOST_CUDA | BOOST_CUDA_PRIORITY | 2, 5, 1, 1, false)
        .is_ok());
    assert_eq!(p.slots[0].count, u32::MAX);
    assert!(p.perf_boost(2, 5, 0x10, 1, false).is_ok());
    assert!(p.perf_boost(2, 5, 0x11, 1, false).is_ok());
    assert_eq!(p.perf_boost(2, 5, 0x12, 1, false), Err(BoostError::NoSlot));
    assert!(p.perf_boost(2, 9, 0x10, 1, false).is_ok());
    assert_eq!(p.slots[2].count, 10);
}

#[test]
fn countdown_clears_suppression_on_the_45th_tick() {
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    p.ctrl[1].countdown = 45;
    p.ctrl[1].suppress = true;
    for _ in 0..44 {
        p.second_tick(1);
        assert!(p.ctrl[1].suppress);
    }
    p.second_tick(1);
    assert!(!p.ctrl[1].suppress);
}

#[test]
fn cadence_keeps_the_mean_period_under_irregular_ticks() {
    // ROBUSTNESS (nvdriver choice): stock re-arms from the callback and drifts instead.
    let mut c = Cadence::start(0, 1_000_000_000, Rearm::PhaseLocked);
    let mut fired = 0;
    let mut t = 0u64;
    let mut k = 0u64;
    while t < 60_000_000_000 {
        if c.due(t) {
            fired += 1;
        }
        k += 1;
        // 200 ms ticks with up to 150 ms of extra delay on every third wake.
        t += 200_000_000 + if k.is_multiple_of(3) { 150_000_000 } else { 0 };
    }
    assert!((59..=60).contains(&fired), "{fired}");
    // A long stall fires once, then restarts one period later.
    let mut c = Cadence::start(0, 1_000_000_000, Rearm::PhaseLocked);
    assert!(c.due(10_000_000_000));
    assert!(!c.due(10_500_000_000));
    assert!(c.due(11_000_000_000));
}

#[test]
fn thresholds_are_strict_comparisons() {
    // u == U does not raise; u == lower does not end the run [D `0x06a5fd10` JBE,
    // `0x06a5fd2d` JNC].
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    assert_eq!(p.sample(&counts(60, 0), &ctx(2_039_000, 1))[1], None);
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    for _ in 0..3 {
        p.sample(&counts(54, 0), &ctx(2_248_000, 1));
    }
    assert_eq!(p.ctrl[1].run, 3);
}

#[test]
fn proportional_step_stops_at_the_current_pstate_high() {
    // f < H < (u + 1) f / U -> H [D `_nv049930rm`].
    let g = GpcContext {
        pstate_high: 2_100_000,
        ..gpc(2_039_000)
    };
    assert_eq!(gpc_target(&g, Dir::Up, 63, 60, false), 2_100_000);
}

// Reviewer additions (2026-12-13). Each test is labelled STOCK (stock 580.178.04 behaviour,
// re-read in Ghidra at the cited address) or ROBUSTNESS (an nvdriver requirement that stock does
// not define).

/// Full-range GPC context for arithmetic-width vectors (no clamp effect).
fn wide(cur: u32) -> GpcContext {
    GpcContext {
        cur,
        min: 0,
        max: u32::MAX,
        step_below: None,
        floor: 0,
        pstate_high: 0,
        top_high: u32::MAX,
        nominal: 0,
    }
}

#[test]
fn stock_lower_threshold_is_32_bit_with_signed_compares() {
    // STOCK `_nv049931rm` `0x069d59b0` IMUL EAX, R8D (32-bit): 80e6 * 55 wraps to 105032704.
    assert_eq!(lower_threshold(60, 80_000_000, 80_000_001, 5), 5);
    // `0x069d59bb` JL is signed: v = 2.2e9 reads as negative, so not "above span" -> floor 5.
    assert_eq!(lower_threshold(60, 40_000_000, 1, 5), 5);
    // span 5 (< 6) -> U / 2 = 8, not the floor of 5 (the old vector (10, 1, 2, 5) gave 5 both ways).
    assert_eq!(lower_threshold(16, 2, 2, 11), 8);
    // `0x069d599b..` signed halving: U = -1 -> 0.
    assert_eq!(lower_threshold(u32::MAX, 0, 0, 5), 0);
}

#[test]
fn stock_gpc_target_is_32_bit_and_zero_upper_returns_min() {
    // STOCK `_nv049930rm` `0x06a5f7df` IMUL EAX, [RSP+0x30]: (64 + 400) * 1e7 wraps.
    assert_eq!(
        gpc_target(&wide(10_000_000), Dir::Down, 100, 60, false),
        1_150_109
    );
    // `0x06a5f5d1`: U == 0 asserts and returns 0, which the clamp raises to min (was a divide
    // by zero in the oracle).
    assert_eq!(
        gpc_target(&gpc(2_300_000), Dir::Down, 50, 0, false),
        2_039_000
    );
    assert_eq!(
        gpc_target(&gpc(2_300_000), Dir::Up, 50, 0, false),
        2_039_000
    );
}

#[test]
fn stock_raw_targets_before_quantisation() {
    // STOCK `_nv049930rm`: the quantiser stand-in of the sealed-session tests absorbs +-26 MHz;
    // these pin the unquantised values.
    // u >= U + 10, X = f: 11 f / 10.
    assert_eq!(
        gpc_target(&gpc(2_039_000), Dir::Up, 70, 60, false),
        2_242_900
    );
    // u < U + 10: (u + 1) f / U.
    assert_eq!(
        gpc_target(&gpc(2_039_000), Dir::Up, 63, 60, false),
        2_174_933
    );
    // Down: (U + 4 + 4u) f / 5U.
    assert_eq!(
        gpc_target(&gpc(2_300_000), Dir::Down, 53, 60, false),
        2_116_000
    );
    // Down at u = 0: 490666, raised to the P-state-0 floor (`0x06a5f802` CMOVNC).
    let g = GpcContext {
        min: 0,
        ..gpc(2_300_000)
    };
    assert_eq!(gpc_target(&g, Dir::Down, 0, 60, false), 810_000);
}

#[test]
fn stock_pstate_time_period_is_a_32_bit_product() {
    // STOCK `_nv050910rm` `0x069ed930` IMUL EDX, EDX, 0xf4240.
    assert_eq!(
        Profile::from_pstate_time(4294).0.sample_period_ns,
        4_294_000_000
    );
    assert_eq!(
        Profile::from_pstate_time(5000).0.sample_period_ns,
        705_032_704
    );
    // A non-default decrease count (the original vector used 15 = the default).
    let (p, hold) = Profile::from_pstate_time(0x0503_00fa);
    assert_eq!(
        (p.sample_period_ns, p.decrease_samples, hold),
        (250_000_000, 3, 5)
    );
    // The countdown (0x2d immediate) and the pending rule do not come from the key.
    assert_eq!(p.countdown_ticks, 45);
    assert_eq!(p.suppressed, SuppressedDecrease::Pending);
}

#[test]
fn stock_dispatch_runs_tick_or_sample_never_both() {
    // STOCK `_nv050398rm` `0x069d50a0` + `_nv050996rm` `0x069d51a0`.
    let mut d = TimerDispatch::default();
    d.timer_a();
    assert_eq!(d.run(), TimerWork::Tick);
    assert_eq!(d.run(), TimerWork::Sample);
    // A's dispatch deferred: B's dispatch runs the tick, the deferred work item samples.
    d.timer_a();
    assert_eq!(d.run(), TimerWork::Tick);
    assert_eq!(d.run(), TimerWork::Sample);
    // Two A callbacks with no dispatch between them give one tick (the flag is a bool).
    d.timer_a();
    d.timer_a();
    assert_eq!(d.run(), TimerWork::Tick);
    assert_eq!(d.run(), TimerWork::Sample);
}

#[test]
fn stock_inactive_perfmon_restarts_the_runs_only() {
    // STOCK `_nv050334rm` `0x06a5fc05..`: (perf+0x8e100 & 5) != 1 zeroes every run.
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    for _ in 0..14 {
        p.sample(&counts(0, 0), &ctx(2_300_000, 1));
    }
    assert_eq!((p.ctrl[0].run, p.ctrl[1].run), (14, 14));
    p.ctrl[1].countdown = 7;
    p.ctrl[1].suppress = true;
    let util = p.sampler.util;
    p.sample_inactive();
    assert_eq!((p.ctrl[0].run, p.ctrl[1].run), (0, 0));
    assert_eq!((p.ctrl[1].countdown, p.ctrl[1].suppress), (7, true));
    assert_eq!(p.sampler.util, util);
    p.ctrl[1].countdown = 0;
    p.ctrl[1].suppress = false;
    for i in 1..=15 {
        let d = p.sample(&counts(0, 0), &ctx(2_300_000, 1));
        assert_eq!(d[1].is_some(), i == 15, "{i}");
    }
}

#[test]
fn stock_pri_error_counts_read_as_full_load() {
    // STOCK `_nv050960rm` `0x06a5c670`: no validity check; a PRI error word is masked and used.
    // Eight equal words give 100 % everywhere, so both controllers raise.
    let c = [0xbadf_1100; COUNTERS];
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    let d = p.sample(&c, &ctx(2_039_000, 0));
    assert_eq!(p.sampler.util[3], 100);
    assert_eq!(p.sampler.util[4], 100);
    // Row B is smoothed from 0: 100 / 3.
    assert_eq!(p.sampler.util[0], 33);
    assert_eq!(d[0].map(|x| (x.dir, x.target)), Some((Dir::Up, 1)));
    assert_eq!(d[1].map(|x| x.dir), Some(Dir::Up));
}

#[test]
fn stock_bit_31_is_masked_without_wrap_detection() {
    // STOCK `_nv050960rm`: `& 0x7fffffff` on every count, total included.
    let mut s = Sampler::default();
    let mut c = counts(0, 0);
    c[3] = 0x8000_0000 | 500_000;
    c[7] = 0x8000_0000 | 1_000_000;
    s.sample(&GM107_COUNTERS, &c, &[Scale::UNITY; COUNTERS]);
    assert_eq!(s.util[3], 50);
}

#[test]
fn stock_raise_at_max_takes_no_decision_and_does_not_suppress() {
    // STOCK `_nv050334rm` `0x06a5ff69` CMP [max], cur; JBE: a raise at max falls through to the
    // decrease test, which fails (run 0); suppress is set only on the raise path.
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    p.ctrl[0].countdown = 10;
    p.ctrl[1].countdown = 10;
    let d = p.sample(&counts(95, 95), &ctx(2_300_000, 1));
    assert_eq!(d, [None, None]);
    assert!(!p.ctrl[0].suppress && !p.ctrl[1].suppress);
}

#[test]
fn stock_invalid_sample_does_not_count_toward_the_decrease() {
    // STOCK `_nv050334rm`: sampler status != 0 skips everything (run neither advanced nor reset);
    // the decrease needs 15 valid samples, not 15 timer periods.
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    for _ in 0..14 {
        assert_eq!(p.sample(&counts(0, 0), &ctx(2_300_000, 1))[1], None);
    }
    let mut z = counts(0, 0);
    z[7] = 99;
    assert_eq!(p.sample(&z, &ctx(2_300_000, 1)), [None, None]);
    assert_eq!(p.ctrl[1].run, 14);
    let d = p.sample(&counts(0, 0), &ctx(2_300_000, 1));
    assert_eq!(d[1].map(|x| x.dir), Some(Dir::Down));
}

#[test]
fn stock_scale_change_restarts_the_run_at_one() {
    // STOCK `_nv050334rm` `0x06a5fc5x`: +0x1bdd set -> clear it, run = 1 (not run + 1); the
    // per-counter reset still applies afterwards in the same sample.
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    for _ in 0..10 {
        p.sample(&counts(0, 0), &ctx(2_300_000, 1));
    }
    p.scale_changed(1);
    p.sample(&counts(0, 0), &ctx(2_300_000, 1));
    assert_eq!((p.ctrl[0].run, p.ctrl[1].run), (11, 1));
    assert!(!p.ctrl[1].changed);
    for i in 2..=15 {
        let d = p.sample(&counts(0, 0), &ctx(2_300_000, 1));
        assert_eq!(d[1].is_some(), i == 15, "{i}");
    }
    p.scale_changed(1);
    p.sample(&counts(95, 0), &ctx(2_039_000, 1));
    assert_eq!(p.ctrl[1].run, 0);
}

#[test]
fn stock_step_query_paths_of_the_gpc_lower_threshold() {
    // STOCK `_nv050334rm` `0x06a5fdec..0x06a5fe29`.
    let run_after_3 = |step: Option<u32>, gr: u32| {
        let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
        let mut c = ctx(2_300_000, 1);
        c.gpc.step_below = step;
        for _ in 0..3 {
            p.sample(&counts(gr, 0), &c);
        }
        p.ctrl[1].run
    };
    // Query ok, min <= f_lo < cur: lower 54, u = 50 keeps the run.
    assert_eq!(run_after_3(Some(2_274_000), 50), 3);
    // Query failed, cur > min: lower from min = 48, u = 50 ends the run; no forced reset at idle.
    assert_eq!(run_after_3(None, 50), 0);
    assert_eq!(run_after_3(None, 0), 3);
    // Query ok but f_lo < min: the run is reset even at idle.
    assert_eq!(run_after_3(Some(2_000_000), 0), 0);
}

#[test]
fn stock_activity_hold_sets_the_top_floor_then_clears() {
    // STOCK `_nv014846rm` `0x069d4af0`: hold != 0 -> hold - 1, floor = top, active.
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    p.hold = 2;
    assert_eq!(p.second_tick(1), Floor::Set(1));
    assert_eq!(p.second_tick(1), Floor::Unchanged);
    assert_eq!(p.second_tick(1), Floor::Cleared);
    assert_eq!(p.second_tick(1), Floor::Unchanged);
    assert_eq!((p.hold, p.floor), (0, None));
}

#[test]
fn stock_clamp_min_wins_over_an_inverted_range() {
    // STOCK `_nv050978rm` `0x06a5f410`: max first, then min.
    let ps = PstateContext {
        cur: 3,
        min: 2,
        max: 1,
        top: 5,
        lower: [0; 4],
    };
    assert_eq!(pstate_target(&ps, Dir::Down), 2);
    assert_eq!(pstate_target(&ps, Dir::Up), 2);
    let g = GpcContext {
        min: 2_200_000,
        max: 2_100_000,
        ..gpc(2_150_000)
    };
    assert_eq!(gpc_target(&g, Dir::Down, 0, 60, false), 2_200_000);
    assert_eq!(gpc_target(&g, Dir::Up, 95, 60, false), 2_200_000);
}

#[test]
fn stock_rearm_from_callback_carries_latency_forward() {
    // STOCK `_nv050996rm` `0x069d51a0` -> `_nv059565rm` `0x06c02950`: next = callback + period.
    let mut c = Cadence::start(0, 1_000_000_000, Rearm::FromCallback);
    assert!(c.due(1_300_000_000));
    assert!(!c.due(2_000_000_000));
    assert!(c.due(2_300_000_000));
    // The phase-locked nvdriver variant returns to the grid.
    let mut c = Cadence::start(0, 1_000_000_000, Rearm::PhaseLocked);
    assert!(c.due(1_300_000_000));
    assert!(c.due(2_000_000_000));
    // Under the same jittery 200 ms clock, stock-style re-arm fires less often.
    let fired = |rearm| {
        let mut c = Cadence::start(0, 1_000_000_000, rearm);
        let (mut n, mut t, mut k) = (0, 0u64, 0u64);
        while t < 60_000_000_000 {
            n += u32::from(c.due(t));
            k += 1;
            t += 200_000_000 + if k.is_multiple_of(3) { 150_000_000 } else { 0 };
        }
        n
    };
    assert!(fired(Rearm::FromCallback) < fired(Rearm::PhaseLocked));
}

#[test]
fn stock_controllers_decide_independently_in_one_sample() {
    // STOCK `_nv050334rm` `0x06a5ff4d..`: per-controller loop, controller 0 first; the countdown
    // and suppress flag are per controller.
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    let mut d = [None; CONTROLLERS];
    for _ in 0..15 {
        d = p.sample(&counts(95, 0), &ctx(2_039_000, 1));
    }
    assert_eq!(d[0].map(|x| (x.dir, x.target)), Some((Dir::Down, 0)));
    assert_eq!(d[1].map(|x| x.dir), Some(Dir::Up));
    assert_eq!((p.ctrl[0].countdown, p.ctrl[1].countdown), (45, 0));
    let d = p.sample(&counts(95, 0), &ctx(2_039_000, 1));
    assert_eq!(d[1].map(|x| x.dir), Some(Dir::Up));
    assert!(!p.ctrl[1].suppress);
    // Controller 0 repeats the same target: a decision, but no publication.
    assert_eq!(d[0].map(|x| x.changed), Some(false));
}

#[test]
fn robustness_cadence_survives_clock_end_and_backwards_time() {
    // ROBUSTNESS: overflow checks are on in the kernel object, so no add may panic. Stock stops
    // re-arming on overflow (`0x06c02950`, 0x1f); the oracle saturates to the clock end.
    for rearm in [Rearm::FromCallback, Rearm::PhaseLocked] {
        let mut c = Cadence::start(u64::MAX - 500_000_000, 1_000_000_000, rearm);
        assert!(!c.due(u64::MAX - 1));
        assert!(c.due(u64::MAX));
        // A clock that steps backwards does not fire.
        let mut c = Cadence::start(10_000_000_000, 1_000_000_000, rearm);
        assert!(!c.due(5_000_000_000));
        assert!(c.due(11_000_000_000));
    }
}

#[test]
fn robustness_park_tick_quantises_a_short_pstate_time() {
    // ROBUSTNESS: stock runs PStateTime on its own timer; on the 200 ms park tick a 100 ms
    // period fires once per tick, so 15 samples take 3 s, not 1.5 s.
    let mut s = Sim::new(Profile::from_pstate_time(100).0, 2_300_000);
    s.run(0, 10_000, 0, 0);
    assert_eq!(s.events(1).next(), Some((3_000, 2_039_000)));
}

#[test]
fn robustness_a_stalled_scheduler_delays_the_decrease_in_wall_time() {
    // ROBUSTNESS: utilisation is a ratio, so a longer window gives the same value (below the
    // 2^31 mask); but the run counts samples, so a 5 s stall moves the decrease 5 s later.
    let mut a = Sampler::default();
    let mut b = Sampler::default();
    let one = counts(40, 20);
    let three = one.map(|x| x * 3);
    let scale = [Scale::UNITY; COUNTERS];
    assert_eq!(
        a.sample(&GM107_COUNTERS, &one, &scale),
        b.sample(&GM107_COUNTERS, &three, &scale)
    );
    let mut s = Sim::new(Profile::HOST_FALLBACK, 2_300_000);
    s.run(0, 5_000, 0, 0);
    s.run(10_000, 30_000, 0, 0);
    assert_eq!(s.events(1).next(), Some((20_000, 2_039_000)));
}

// Cycle 13 (2026-12-13): the perf-limit arbiter and the controller range. Labels as above.

/// The P-state template of the tests: indices 0 (P8) and 1 (P0), as in `ctx`. Stock's
/// template values (`limits+0xc14`) are not traced; this is the full range.
const PSTATES: Arbitration = Arbitration {
    lo: 0,
    hi: 1,
    ctrl_lo: 0,
};

#[test]
fn stock_arbiter_takes_the_low_end_in_utilisation_mode_and_the_high_end_otherwise() {
    // STOCK `_nv050523rm` `0x06a0700c` CMOVNZ (+0x338 low / +0x33c high), `_nv014972rm`
    // `0x06a086c0` (`(perf+0x8e100 & 5) == 1`).
    let a = arbitrate(PSTATES, &[]);
    assert_eq!((a.chosen(true), a.chosen(false)), (0, 1));
    assert!(utilisation_mode(1) && utilisation_mode(3));
    assert!(!utilisation_mode(0) && !utilisation_mode(5) && !utilisation_mode(4));
    // Controller 0's stored target is a floor on limit 1: P0 raises the low end only.
    let a = arbitrate(PSTATES, &[(Limit::UTIL_DOMAIN_GROUP0, LimitRange::at(1))]);
    assert_eq!((a.lo, a.hi), (1, 1));
    assert_eq!(a.chosen(true), 1);
}

#[test]
fn stock_arbiter_applies_limits_in_index_order_and_the_later_one_wins() {
    // STOCK `_nv015096rm` `0x06a06590` per limit, in the forward order of `_nv012206rm`
    // `0x06aac9b0`; the slice order does not matter.
    let boost = (Limit::BOOST, LimitRange::at(1));
    let perf_cap = (Limit::PERFORMANCE_CAP0, LimitRange::at(0));
    let therm = (Limit::THERM_POLICY_DOM_GRP_0, LimitRange::at(0));
    // A cap below the BOOST index (0x0b) loses to the floor (0x13).
    for l in [[perf_cap, boost], [boost, perf_cap]] {
        let a = arbitrate(PSTATES, &l);
        assert_eq!((a.lo, a.hi, a.chosen(true)), (1, 1, 1));
    }
    // A thermal-policy cap (0x98) wins over the utilisation and BOOST floors.
    let util = (Limit::UTIL_DOMAIN_GROUP0, LimitRange::at(1));
    for l in [[util, boost, therm], [therm, boost, util]] {
        let a = arbitrate(PSTATES, &l);
        assert_eq!((a.lo, a.hi, a.chosen(true), a.chosen(false)), (0, 0, 0, 0));
    }
}

#[test]
fn stock_arbiter_floor_and_cap_move_the_far_end() {
    // STOCK `_nv015096rm`: a floor above the high end lifts it; a cap below the low end lowers
    // it. kHz on a clock domain (the GPC2CLK accumulator).
    let gpc = Arbitration {
        lo: 810_000,
        hi: 2_300_000,
        ctrl_lo: 810_000,
    };
    let floor = Limit {
        index: 0x50,
        flags: Limit::FLOOR,
    };
    let cap = Limit {
        index: 0x60,
        flags: Limit::CAP,
    };
    let a = arbitrate(gpc, &[(floor, LimitRange::at(2_400_000))]);
    assert_eq!((a.lo, a.hi), (2_400_000, 2_400_000));
    let a = arbitrate(gpc, &[(cap, LimitRange::at(500_000))]);
    assert_eq!((a.lo, a.hi), (500_000, 500_000));
    // A floor below the low end and a cap above the high end change nothing.
    let a = arbitrate(
        gpc,
        &[
            (floor, LimitRange::at(700_000)),
            (cap, LimitRange::at(2_587_000)),
        ],
    );
    assert_eq!(a, gpc);
    // One limit with both bits (FORCED-style, flags 0x1f): floor first, then cap.
    let both = Limit {
        index: 0x81,
        flags: Limit::FLOOR | Limit::CAP,
    };
    let a = arbitrate(
        gpc,
        &[(
            both,
            LimitRange {
                lo: 2_100_000,
                hi: 2_200_000,
            },
        )],
    );
    assert_eq!((a.lo, a.hi), (2_100_000, 2_200_000));
}

#[test]
fn stock_inverted_range_of_a_floor_and_cap_limit_gives_its_high_end() {
    // STOCK (cycle 15; was ASSUMPTION in cycle 14). GM107 runs arbiter A: `_nv014901rm`
    // `0x06a0862e` takes `_nv050523rm` while `perf+0x35f` is clear. The perf object is zeroed
    // at creation (`_nv006712rm`, memset of 0x8f228 bytes at `0x06ddd0e3`); the only non-zero
    // store to `+0x35f` is `_nv050986rm` `0x069d2710`, reached only when `perf+0x358` is set
    // (`0x069d26e6`); `_nv005850rm` stores `perf+0x358 = (0xe0000000 >> chip) & 1`
    // (`0x06ddcbed`), 0 for GM107 (chip index 0x18). Under A:
    // - Input: `_nv050523rm` evaluates a voltage limit (`+0x1a4 == 4`) on the P-state domain
    //   to `hi` = highest P-state with voltage <= V (`0x06a077b6`..`0x06a077d0`) and `lo` =
    //   lowest with voltage >= V (`0x06a07b46`..`0x06a07b57`). V between P-state 0 and 1
    //   gives `{lo 1, hi 0}`; only `max(lo, hi)` is range-checked (`0x06a06fa8`).
    // - Fold: `_nv015096rm` floor (`0x06a065f4`..`0x06a0662a`) then cap (`0x06a06635`..
    //   `0x06a06671`), so the cap wins: lo == hi == ctrl_lo == r.hi.
    // Rows with both bits exist in the static table (FORCED 0x81 flags 0x1f,
    // UNLOAD_DRIVER_VOLTAGE_RAIL_0 0x93 flags 0x13, and 13 more). Arbiter B (`_nv049921rm`
    // `0x06a10390`, not run on GM107) would reject the same input (0x1f); not modelled.
    let rail = Limit {
        index: 0x93,
        flags: Limit::FLOOR | Limit::CAP,
    };
    let inverted = LimitRange { lo: 1, hi: 0 };
    let a = arbitrate(PSTATES, &[(rail, inverted)]);
    assert_eq!((a.lo, a.hi, a.ctrl_lo), (0, 0, 0));
    // Also when a lower-index floor has already lifted the low end (BOOST 0x13 < 0x93).
    let a = arbitrate(
        PSTATES,
        &[(rail, inverted), (Limit::BOOST, LimitRange::at(1))],
    );
    assert_eq!((a.lo, a.hi, a.ctrl_lo), (0, 0, 0));
}

#[test]
fn stock_controller_min_ignores_limits_up_to_index_8() {
    // STOCK `_nv015096rm` (`8 < index` for `+0x14`) and `_nv014904rm` `0x06a093be`
    // (`+0x1bd4` = `+0x14`), `0x06a093bb` (`+0x1bd0` = `+8`).
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    let a = arbitrate(PSTATES, &[(Limit::UTIL_DOMAIN_GROUP0, LimitRange::at(1))]);
    assert_eq!(p.arbitrated(0, &a, true), (0, 1, None));
    let a = arbitrate(
        PSTATES,
        &[
            (Limit::UTIL_DOMAIN_GROUP0, LimitRange::at(0)),
            (Limit::BOOST, LimitRange::at(1)),
        ],
    );
    // The constructed target 0 is re-clamped to the new minimum and republished.
    assert_eq!(p.arbitrated(0, &a, true), (1, 1, Some(1)));
    // A later cap lowers the controller minimum too.
    let a = arbitrate(
        PSTATES,
        &[
            (Limit::BOOST, LimitRange::at(1)),
            (Limit::THERMAL, LimitRange::at(0)),
        ],
    );
    assert_eq!((a.ctrl_lo, a.hi), (0, 0));
}

#[test]
fn stock_boost_floor_blocks_the_controller_0_decrease() {
    // STOCK composite: PERF_BOOST (0x13 > 8) raises controller 0's minimum to the top P-state
    // [`_nv014904rm` `0x06a093be`], and the decrease needs `min < cur` [`_nv050334rm`]. So
    // controller 0 takes no decision while the floor holds, and P0 -> P8 needs the 15 FB
    // samples after the floor has gone. Corrects policy-architecture.md section 2 item 10.
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    let held = arbitrate(PSTATES, &[(Limit::BOOST, LimitRange::at(1))]);
    let (min, max, _) = p.arbitrated(0, &held, true);
    let mut c = ctx(2_039_000, 1);
    c.pstate.min = min;
    c.pstate.max = max;
    for _ in 0..30 {
        assert_eq!(p.sample(&counts(0, 0), &c)[0], None);
    }
    // The run kept counting; once the floor is gone the next sample decreases.
    let free = arbitrate(PSTATES, &[]);
    let (min, max, _) = p.arbitrated(0, &free, true);
    c.pstate.min = min;
    c.pstate.max = max;
    let d = p.sample(&counts(0, 0), &c)[0];
    assert_eq!(d.map(|x| (x.dir, x.target)), Some((Dir::Down, 0)));
}

#[test]
fn stock_arbitration_reclamps_the_stored_target_in_utilisation_mode_only() {
    // STOCK `_nv014904rm` `0x06a093e8` (gate) -> `_nv050978rm` `0x06a09407` (controller 0),
    // then controller 1; `_nv050978rm` publishes a changed value (`_nv051006rm`).
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    p.ctrl[0].target = 0;
    p.ctrl[1].target = 2_039_000;
    let boost = arbitrate(PSTATES, &[(Limit::BOOST, LimitRange::at(1))]);
    assert_eq!(p.arbitrated(0, &boost, false), (1, 1, None));
    assert_eq!(p.ctrl[0].target, 0);
    assert_eq!(p.arbitrated(0, &boost, true), (1, 1, Some(1)));
    assert_eq!(p.ctrl[0].target, 1);
    // In range: re-clamped to itself, nothing published.
    assert_eq!(p.arbitrated(0, &boost, true), (1, 1, None));
    // Controller 1 against a GPC cap (kHz domain), independent of controller 0.
    let gpc = Arbitration {
        lo: 810_000,
        hi: 2_300_000,
        ctrl_lo: 2_100_000,
    };
    assert_eq!(
        p.arbitrated(1, &gpc, true),
        (2_100_000, 2_300_000, Some(2_100_000))
    );
    assert_eq!(p.ctrl[0].target, 1);
    // A fresh policy holds the constructed value 0 (the perf object is zeroed at creation,
    // memset at `0x06ddd0e3`): the first utilisation-mode arbitration moves it to the
    // minimum and publishes it; outside utilisation mode it stays 0.
    let mut q = HostPolicy::gm107(Profile::HOST_FALLBACK);
    assert_eq!((q.ctrl[0].target, q.ctrl[1].target), (0, 0));
    assert_eq!(q.arbitrated(0, &boost, false), (1, 1, None));
    assert_eq!(q.ctrl[0].target, 0);
    assert_eq!(q.arbitrated(0, &boost, true), (1, 1, Some(1)));
    assert_eq!(q.ctrl[0].target, 1);
}

#[test]
fn stock_first_decision_to_the_constructed_target_is_not_published() {
    // STOCK composite: the stored target starts at 0 (memset `0x06ddd0e3`) and `_nv050978rm`
    // publishes only a changed value. Without an earlier utilisation-mode arbitration, the
    // first controller-0 decision down to P-state index 0 changes nothing and is not
    // published. Whether such an arbitration always comes first is not traced [A].
    let mut p = HostPolicy::gm107(Profile::HOST_FALLBACK);
    let mut last = None;
    for _ in 0..15 {
        last = p.sample(&counts(0, 0), &ctx(2_039_000, 1))[0];
    }
    assert_eq!(
        last.map(|x| (x.dir, x.target, x.changed)),
        Some((Dir::Down, 0, false))
    );
}

#[test]
fn stock_pstate_time_wrap_is_never_zero() {
    // STOCK `_nv050910rm` `0x069ed930` IMUL then `0x069ed93c` CMOVZ on the product: the 1 s
    // default needs a zero field; a wrapped product is small but non-zero (non-goal for
    // nvdriver: documented, not adopted).
    assert_eq!(Profile::from_pstate_time(4295).0.sample_period_ns, 32_704);
    assert_eq!(
        Profile::from_pstate_time(0xffff).0.sample_period_ns,
        u64::from(65_535u32.wrapping_mul(1_000_000))
    );
}
