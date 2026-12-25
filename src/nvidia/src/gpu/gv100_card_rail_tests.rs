extern crate std;
use super::*;
use crate::gpu::pmu_clk_groups::tests as clocks;
use std::vec::Vec;

// Made-up tables in the shape of a GV100 VBIOS: a guard, clock limits, and a sum of quadratics over the speed
// fuse, the temperature, the voltage and their products. The numbers of this file are not from a card.
const VFE: usize = 0x700;
const EQUATIONS: usize = VFE + 7 + 10 * 25;

fn put(rom: &mut [u8], at: usize, floats: &[f32]) {
    for (i, value) in floats.iter().enumerate() {
        rom[at + 4 * i..at + 4 * i + 4].copy_from_slice(&value.to_le_bytes());
    }
}

fn rom() -> Vec<u8> {
    const ANY: [f32; 2] = [f32::MIN, f32::MAX];
    // The clock tables, whose GPC program is number 0: it gets equation 3. Then a BIT 'P' token.
    let mut rom = clocks::rom();
    rom.resize(0x1000, 0);
    rom[clocks::PROG + 8 + 25] = 3;
    rom[10] = 2;
    rom[11] = rom[..11].iter().fold(0u8, |sum, b| sum.wrapping_sub(*b));
    rom[18..24].copy_from_slice(&[b'P', 2, 0x74, 0, 0x60, 6]);
    // VFE variables. Fuse 14 with one possible value stands for a correction that is not used.
    rom[0x660 + 0x20..0x660 + 0x22].copy_from_slice(&(VFE as u16).to_le_bytes());
    rom[VFE..VFE + 7].copy_from_slice(&[0x30, 7, 25, 10, 24, 18, 200]);
    let mut variable = |index: usize, kind: u8, range: [f32; 2], args: [u8; 3]| {
        let at = VFE + 7 + index * 25;
        rom[at] = kind;
        put(&mut rom, at + 1, &range);
        rom[at + 9..at + 12].copy_from_slice(&args);
        if kind == 4 {
            rom[at + 13..at + 17].copy_from_slice(&1700u32.to_le_bytes());
            rom[at + 17..at + 21].copy_from_slice(&4096u32.to_le_bytes());
        }
    };
    variable(0, 4, [1700.0, 2200.0], [7, 8, 1]);
    variable(1, 4, [60.0, 60.0], [14, 15, 0]);
    variable(2, 4, [0.0, 0.0], [14, 15, 0]);
    variable(3, 5, ANY, [1, 2, 0]);
    variable(4, 6, ANY, [0, 3, 0]);
    variable(5, 3, [0.0, 105.0], [0; 3]);
    variable(6, 2, [450_000.0, 1_175_000.0], [0; 3]);
    variable(7, 5, ANY, [4, 5, 0]);
    variable(8, 5, ANY, [5, 6, 0]);
    variable(9, 5, ANY, [4, 6, 0]);
    let mut equation =
        |index: usize, head: [u8; 3], range: [f32; 2], floats: &[f32], tail: &[u8]| {
            let at = EQUATIONS + index * 24;
            rom[at..at + 3].copy_from_slice(&head);
            put(&mut rom, at + 3, &range);
            put(&mut rom, at + 11, floats);
            let tail_at = at + 11 + 4 * floats.len();
            rom[tail_at..tail_at + tail.len()].copy_from_slice(tail);
        };
    let end = 0xff;
    for unused in 0..3 {
        equation(unused, [1, 0, end], ANY, &[1.0, 0.0, 0.0], &[]);
    }
    equation(3, [3, 6, end], ANY, &[500_000.0], &[5, 4, 1]);
    equation(4, [1, 6, end], ANY, &[405.0, 0.0, 0.0], &[]);
    equation(5, [2, 0, end], ANY, &[], &[6, 7, 1]);
    equation(6, [1, 0, end], ANY, &[405.0, 0.0, 0.0], &[]);
    equation(7, [2, 0, end], ANY, &[], &[8, 9, 0]);
    equation(8, [1, 0, end], ANY, &[1900.0, 0.0, 0.0], &[]);
    equation(9, [1, 4, 10], ANY, &[-9250.0, 5.0, -0.0009], &[]);
    equation(10, [1, 5, 11], ANY, &[0.0, 6.0, -0.005], &[]);
    equation(11, [1, 6, 12], ANY, &[0.0, 0.0105, -4e-9], &[]);
    equation(12, [1, 7, 13], ANY, &[0.0, -0.001, 0.0], &[]);
    equation(13, [1, 8, 14], ANY, &[0.0, -5e-6, 0.0], &[]);
    equation(14, [1, 9, 15], ANY, &[0.0, -1e-6, 0.0], &[]);
    equation(15, [3, 6, end], ANY, &[700_000.0], &[16, 17, 2]);
    equation(16, [1, 5, end], [0.0, 0.0], &[0.0, 0.0, 0.0], &[]);
    equation(17, [1, 6, end], [-200.0, 0.0], &[-630.0, 0.0009, 0.0], &[]);
    rom
}

fn card_of(rom: &[u8], speed: Option<u32>, version: Option<u32>) -> Option<CardRail> {
    let vb = Vbios::new(rom, 0, rom.len() as u32, 0).unwrap();
    let mut card = CardRail::BLANK;
    card.read(&vb, |register| match register {
        0x214a8 => speed,
        0x214a0 => version,
        other => panic!("unexpected register {other:#x}"),
    })?;
    Some(card)
}

fn card(speed: u32) -> CardRail {
    card_of(&rom(), Some(speed), Some(1)).unwrap()
}

/// From the Python evaluator of vbios-lab 0.9.5 with the same tables: the highest first step in uV over each
/// degree from 0 to 81 C. That evaluator reproduces the 14 points of stock in #534 with a fitted fuse value for each card.
#[test]
fn curve_follows_the_speed_fuse_and_the_worst_temperature() {
    for (speed, expected) in [
        (1700, [718_750, 843_750, 912_500, 0, 0, 0]),
        (1800, [687_500, 793_750, 843_750, 918_750, 975_000, 0]),
        (1949, [656_250, 737_500, 781_250, 837_500, 868_750, 0]),
        (2100, [650_000, 700_000, 743_750, 793_750, 818_750, 918_750]),
        (2200, [650_000, 693_750, 725_000, 775_000, 806_250, 900_000]),
    ] {
        let card = card(speed);
        assert_eq!(u32::from(card.speed), speed);
        let curve = [120, 160, 172, 184, 190, 204].map(|ndiv| card.curve_uv(ndiv).unwrap_or(0));
        assert_eq!(curve, expected, "{speed}");
    }
}

#[test]
fn a_fuse_that_can_not_be_used_counts_as_the_slowest_die() {
    let slow = card(1700);
    for (speed, version) in [
        (None, Some(1)),
        (Some(0), Some(1)),
        (Some(0xffff_ffff), Some(1)),
        (Some(0x0fff), Some(1)),
        (Some(0xbadf_1100), Some(1)),
        (Some(2100), None),
        (Some(2100), Some(0)),
        (Some(2100), Some(0xbadf_1100)),
        // The two registers swapped.
        (Some(1), Some(2100)),
        // Below the range of the VBIOS.
        (Some(1500), Some(1)),
    ] {
        assert_eq!(
            card_of(&rom(), speed, version),
            Some(slow),
            "{speed:x?} {version:x?}"
        );
    }
    // The fuse field is 12 bits wide: 2100 needs the highest one.
    assert_eq!(
        card_of(&rom(), Some(0xabcd_e000 | 2100), Some(0xf9)),
        Some(card(2100))
    );
}

#[test]
fn swapped_or_unknown_tables_are_noticed() {
    let changed = |at: usize, value: u8| {
        let mut rom = rom();
        assert_ne!(rom[at], value);
        rom[at] = value;
        card_of(&rom, Some(1949), Some(1))
    };
    let equation = |index: usize| EQUATIONS + index * 24;
    let variable = |index: usize| VFE + 7 + index * 25;
    let good = Some(card(1949));
    // Voltage x temperature in the place of voltage x speed, a constant in the place of the temperature, min for max.
    for (at, value) in [
        (equation(14) + 1, 8),
        (equation(10) + 1, 1),
        (equation(5) + 13, 0),
    ] {
        let other = changed(at, value);
        assert!(other.is_some() && other != good, "{at:#x}");
    }
    // A fuse that is not known is one that can't be read.
    assert_eq!(changed(variable(0) + 9, 0x55), Some(card(1700)));
    for (at, value) in [
        (equation(17) + 2, 9),         // the chain never ends
        (equation(9) + 2, 18),         // an equation after the last one
        (equation(9), 4),              // an equation type that is not known
        (equation(3) + 17, 3),         // a compare that is not known
        (variable(0) + 12, 2),         // a signed fuse
        (variable(3) + 9, 3),          // a variable of itself
        (variable(5) + 8, 0xc2),       // a temperature range from 0 to -105
        (clocks::PROG + 8 + 25, 0xff), // the GPC program names no equation
        (clocks::DOMAIN + 7, 2),       // a GPC domain without its own programs
        (equation(17) + 6, 0x43),      // an equation range from 200 to 0
        (VFE + 2, 22),                 // variables without a fuse scale
    ] {
        assert_eq!(changed(at, value), None, "{at:#x}");
    }
}

/// Limits above the largest number of the calculation have the same value there. Their order still counts.
#[test]
fn an_upside_down_range_of_large_or_equal_limits_is_noticed() {
    // The ranges of the temperature x voltage variable and of the equation of the guard.
    for at in [VFE + 7 + 8 * 25 + 1, EQUATIONS + 3 * 24 + 3] {
        for (range, good) in [
            ([f32::MIN, 3e10], true),
            ([-3e10, 2e10], true),
            ([3e10, 2e10], false),
            ([-2e10, -3e10], false),
            ([f32::MAX, f32::MIN], false),
            ([3e10, 3e10], true),
            ([0.0, -0.0], true),
            ([-0.0, 0.0], true),
            ([1e-9, 0.0], false),
        ] {
            let mut rom = rom();
            put(&mut rom, at, &range);
            let card = card_of(&rom, Some(1949), Some(1));
            assert_eq!(card.is_some(), good, "{at:#x} {range:?}");
        }
    }
}

/// Two programs use the same clock source. The one of the GPC domain counts, not the first one.
#[test]
fn the_curve_is_the_one_of_the_gpc_domain() {
    use clocks::{DOMAIN, PROG};
    let mut rom = rom();
    let good = card(1949);
    rom.copy_within(PROG + 8..PROG + 8 + 5 * 27, PROG + 8 + 27);
    rom[PROG + 8 + 25] = 4;
    for domain in [0, 2, 7] {
        let row = DOMAIN + 7 + 9 * domain;
        rom[row + 1] += 1;
        rom[row + 2] += 1;
    }
    assert_eq!(card_of(&rom, Some(1949), Some(1)), Some(good));
}

/// A curve that is low at one temperature only, 40 C.
#[test]
fn each_degree_counts() {
    let mut rom = rom();
    let at = EQUATIONS + 8 * 24;
    rom.copy_within(at..at + 24, EQUATIONS + 2 * 24);
    rom[at..at + 2].copy_from_slice(&[3, 5]);
    put(&mut rom, at + 11, &[40.0]);
    rom[at + 15..at + 18].copy_from_slice(&[4, 2, 0]);
    let low = card_of(&rom, Some(1949), Some(1)).unwrap();
    assert_eq!((low.curve_uv(54), low.curve_uv(120)), (Some(650_000), None));
    put(&mut rom, at + 11, &[82.0]);
    assert_eq!(card_of(&rom, Some(1949), Some(1)), Some(card(1949)));
}

/// Each equation asks for the next one two times.
#[test]
fn tables_with_too_much_work_are_refused() {
    let mut rom = rom();
    for index in 10..18 {
        let at = EQUATIONS + index * 24;
        let next = if index < 17 { index as u8 + 1 } else { 0 };
        rom[at] = 2;
        rom[at + 2] = 0xff;
        rom[at + 11..at + 14].copy_from_slice(&[next, next, 1]);
        put(&mut rom, at + 3, &[f32::MIN, f32::MAX]);
    }
    for (first, used) in [(17, true), (12, true), (11, false)] {
        rom[clocks::PROG + 8 + 25] = first;
        assert_eq!(
            card_of(&rom, Some(1949), Some(1)).is_some(),
            used,
            "{first}"
        );
    }
}

const AUTO: u32 = AUTO_VBIOS_GPC_NDIV as u32;

fn request(speed: u32) -> CardRequest {
    CardRequest {
        card: Some(card(speed)),
        ..CardRequest::NONE
    }
}

fn lock(min_ndiv: u16, max_ndiv: u16) -> GpcClockLock {
    GpcClockLock { min_ndiv, max_ndiv }
}

#[test]
fn a_card_runs_what_its_curve_and_the_margin_allow() {
    for (speed, highest) in [
        (1700, 181),
        (1800, 191),
        (1949, 202),
        (2100, 204),
        (2200, 204),
    ] {
        assert_eq!(card(speed).max_ndiv(MAX_SAFE_VOLT_UV), highest, "{speed}");
    }
    // A lower limit of the VBIOS lowers the clock further: 1949 needs 868.75 + 43.75 mV for NDIV 190.
    assert_eq!(card(1949).max_ndiv(912_500), 190);
    assert_eq!(card(1949).max_ndiv(912_499), 189);
    let mut unusable = CardRequest::NONE;
    let rom = rom();
    let vb = Vbios::new(&rom, 0, rom.len() as u32, 0).unwrap();
    assert_eq!(unusable.read_card(&vb, |_| Some(1949)).unwrap().speed, 1700); // no valid version
    let broken = rom[..VFE + 2].to_vec();
    let vb = Vbios::new(&broken, 0, broken.len() as u32, 0).unwrap();
    assert!(unusable.read_card(&vb, |_| Some(1949)).is_none() && unusable.card.is_none());
}

#[test]
fn without_a_request_no_clock_and_no_voltage_changes() {
    for speed in [1700, 1949, 2200] {
        for max_uv in [800_000, 950_000, MAX_SAFE_VOLT_UV] {
            // Automatic with no lock, an upper limit only, or a minimum that the boot clock meets; a parameter
            // of 0, with a lock too; one that the driver does not take.
            for (parameter, lock) in [
                (AUTO, lock(0, 0)),
                (AUTO, lock(0, 160)),
                (AUTO, lock(40, 204)),
                (AUTO, lock(74, 204)),
                (0, lock(0, 0)),
                (0, lock(190, 190)),
                (205, lock(0, 0)),
            ] {
                let mut request = self::request(speed);
                // Also after a request that ended.
                request.update(204, GpcClockLock::UNLOCKED, max_uv);
                assert_eq!(request.update(parameter, lock, max_uv), lock);
                assert_eq!(request.take_lowered(), None);
                for ndiv in 0..=MAX_SAFE_GPC_NDIV {
                    assert_eq!(request.volt_uv(ndiv), 0);
                    for uv in [0, 750_000, 900_000] {
                        assert_eq!(request.startup((ndiv, uv), lock, 825_000), (ndiv, uv));
                    }
                }
            }
        }
    }
    // A card whose tables are not known keeps today's clock and voltage for a request too.
    let mut unknown = CardRequest::NONE;
    assert_eq!(unknown.update(204, lock(190, 204), 950_000), lock(190, 204));
    assert_eq!(unknown.take_lowered(), None);
    assert_eq!(
        unknown.startup((204, 900_000), lock(0, 0), 650_000),
        (204, 900_000)
    );
}

#[test]
fn a_request_gets_the_rail_of_the_card_or_a_clock_that_it_can_run() {
    let start = |speed: u32, parameter: u16, today_uv: u32| {
        let mut request = self::request(speed);
        let lock = request.update(parameter.into(), GpcClockLock::UNLOCKED, MAX_SAFE_VOLT_UV);
        (
            request.startup((parameter, today_uv), lock, MIN_SAFE_VOLT_UV),
            request.take_lowered(),
        )
    };
    // Never below the line that every card has (`target_volt_uv_for_ndiv`), which wins for the fast die.
    let line = target_volt_uv_for_ndiv;
    let lowered_190 = Some((190, 181));
    assert_eq!(start(1700, 172, 0), ((172, 912_500 + 43_750), None));
    assert_eq!(start(1700, 190, line(190)), ((181, 1_043_750), lowered_190));
    assert_eq!(start(1949, 190, line(190)), ((190, 868_750 + 43_750), None));
    assert_eq!(
        start(2200, 172, 0),
        ((172, line(172).max(725_000 + 43_750)), None)
    );
    assert!(line(160) > 693_750 + 43_750);
    assert_eq!(start(2200, 160, 0), ((160, line(160)), None));
    assert_eq!(start(2200, 204, line(204)), ((204, 900_000 + 43_750), None));
    // The line lowers the clock too: 900 mV at NDIV 204.
    assert_eq!(card(2200).max_ndiv(line(204) + 43_750), 204);
    let mut fast = CardRail::BLANK;
    fast.reach = [u8::MAX; POINTS];
    assert_eq!(fast.max_ndiv(line(204)), 204);
    assert_eq!(fast.max_ndiv(line(204) - 1), 203);
}

/// `nvidia-smi`, NVML and hwmon show the clock of register `0x132a58` (`update_live_telemetry`). After a start with
/// a parameter, and after live requests, that is the clock that runs. A lowered request is reported once.
#[test]
fn the_clock_that_is_read_back_is_the_one_that_runs() {
    use crate::gpu::gv100_p0_boost::{
        boost_gv100_p0, tests::MockGv100, LockedGpcRange, P0BoostStatus,
        AUTO_OPEN_LOOP_MAX_GPC_NDIV,
    };
    const GV100: u32 = 0x1400_00a1;
    let mut gpu = MockGv100::new(GV100);
    let mut request = self::request(1700);
    for (parameter, lgc_mhz, runs_khz, lowered) in [
        (190, None, 1_357_500, Some((190, 181))),
        (190, None, 1_357_500, None),
        (AUTO, None, 1_290_000, None),
        (AUTO, Some(1530), 1_357_500, Some((204, 181))),
        (AUTO, Some(1530), 1_357_500, None),
        (AUTO, Some(1425), 1_357_500, Some((190, 181))),
        (AUTO, None, 1_290_000, None), // -rgc
        (AUTO, Some(1425), 1_357_500, Some((190, 181))),
        (AUTO, Some(1350), 1_350_000, None),
    ] {
        let khz = lgc_mhz.map(|mhz: u32| mhz * 1000);
        let range = LockedGpcRange {
            min_khz: khz,
            max_khz: khz,
        };
        let lock = request.update(parameter, range.to_ndiv_lock(), MAX_SAFE_VOLT_UV);
        let base = match parameter {
            AUTO => AUTO_OPEN_LOOP_MAX_GPC_NDIV,
            explicit => explicit as u16,
        };
        let ndiv = lock.clamp_active_ndiv(base);
        let P0BoostStatus::Boosted { .. } = boost_gv100_p0(&mut gpu, ndiv, |_| {}) else {
            panic!("{parameter} {lgc_mhz:?}");
        };
        let shown = crate::gpu::nafll_clock::decode_nafll_khz(GV100, gpu.regs[&0x13_2a58]);
        assert_eq!(shown, Some(runs_khz), "{parameter} {lgc_mhz:?}");
        // The boot-voltage notice names what was asked for as well, not the lowered target.
        let asked = lgc_mhz.map_or(base, |mhz| (2 * mhz / 15) as u16);
        assert_eq!(request.asked_for(ndiv), asked);
        assert_eq!(request.asked_for(100), 100);
        assert_eq!(request.take_lowered(), lowered, "{parameter} {lgc_mhz:?}");
    }
}
