//! The LOGIC rail voltage that a GV100's own VBIOS asks for at a GPC clock.
//!
//! Stock gets a clock's voltage from the VBIOS V/F curve: a chain of VFE equations (PERF table `0x20`) that
//! the GPC program of the Clock Programming table names. The curve depends on the voltage, the temperature
//! and a speed fuse of the die. The PMU evaluates it in stock; here the CPU does, with integers, for a clock
//! that somebody asked for (stock divergence SD-176).
//!
//! [O] An equation is clamped to its own range, then its `next` equation is added. These rules
//! reproduce 14 curve points that stock reported on two Tesla V100 PCIe (#534), with one fitted fuse value for each
//! card. Anything else in the tables gives `None`.

use super::{fuse, parse_clk_prog_master_ratio, vfe, Vbios, Vfe};
use crate::gpu::bar0_poll::is_pri_fault_word;
use crate::gpu::gv100_p0_boost::{
    GpcClockLock, AUTO_VBIOS_GPC_NDIV, MAX_SAFE_GPC_NDIV, MIN_SAFE_GPC_NDIV, TEMP_HOT_ENTER_C,
};
use crate::gpu::pmu_clk_groups::ClkTables;
use crate::gpu::pmu_volt::{
    target_volt_uv_for_ndiv, MAX_SAFE_VOLT_UV, MIN_SAFE_VOLT_UV, VOLT_STEP_UV,
};

/// Added to the curve. Stock lowers a clock in hardware when the rail droops; a clock of this driver is fixed
/// (`SW_OVERRIDE_NDIV`). `target_volt_uv_for_ndiv` has this much above stock's voltage of the same Tesla V100
/// SXM2 at 1425 MHz (837.5 against 793.75 mV), the point that ran on four of them.
pub const FIXED_CLOCK_MARGIN_UV: u32 = 43_750;

const POINTS: usize = ((MAX_SAFE_VOLT_UV - MIN_SAFE_VOLT_UV) / VOLT_STEP_UV) as usize + 1;
const MAX_DEPTH: u32 = 8;
/// Equations and variables that one point of the curve may use. The images of nine cards need 42.
const MAX_WORK: u32 = 256;

/// Values are signed with 16 fraction bits, limited to this. An unlimited range of the VBIOS is `f32::MAX`.
const ONE: i64 = 1 << 16;
const LIMIT: i64 = 1 << 50;

/// The clock that one card's curve reaches at each voltage step, for its worst temperature.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct CardRail {
    /// GPC NDIV at `MIN_SAFE_VOLT_UV + index * VOLT_STEP_UV`.
    reach: [u8; POINTS],
    /// The speed fuse as the curve uses it, rounded down.
    pub speed: u16,
}

impl CardRail {
    pub const BLANK: Self = Self {
        reach: [0; POINTS],
        speed: 0,
    };

    /// Reads the curve of one card. `read` reads a BAR0 register. `None`: do not use `self`. In place, because
    /// the kernel object can't copy more than 64 bytes without `memcpy`.
    #[inline(never)]
    pub fn read(&mut self, vb: &Vbios<'_>, read: impl FnMut(u32) -> Option<u32>) -> Option<()> {
        let (bit, base, expansion) = (vb.directory.offset as u32, vb.base, vb.expansion);
        let program = ClkTables::parse(vb.rom, bit, base, expansion)?.gpc_program();
        let program = parse_clk_prog_master_ratio(vb.rom, bit, base, expansion, program)?;
        let root = usize::from(program.vf_equation?);
        let mut curve = Curve {
            vb,
            vfe: vfe(vb)?,
            read,
            speed: None,
            temp_c: 0,
            uv: 0,
            work: 0,
        };
        if curve.vfe.var_sz < 25 {
            return None;
        }
        for (step, ndiv) in self.reach.iter_mut().enumerate() {
            curve.uv = i64::from(MIN_SAFE_VOLT_UV) + step as i64 * i64::from(VOLT_STEP_UV);
            let mut mhz = i64::MAX;
            // Above this the thermal guard allows 1200 MHz at most, where the cold end needs the higher voltage.
            for temp_c in 0..=TEMP_HOT_ENTER_C {
                curve.temp_c = i64::from(temp_c);
                curve.work = MAX_WORK;
                mhz = mhz.min(curve.equation(root, 0)? / ONE);
            }
            // The highest NDIV whose clock (7.5 MHz each, in whole MHz) the curve reaches.
            *ndiv = ((2 * mhz.max(0) + 1) / 15).min(255) as u8;
        }
        self.speed = (curve.speed?.1 / ONE) as u16;
        Some(())
    }

    /// The curve's voltage for `ndiv`: the first step that reaches it, as stock takes it.
    pub fn curve_uv(&self, ndiv: u16) -> Option<u32> {
        let reached = |&reach: &u8| u16::from(reach) >= ndiv;
        let step = self.reach.iter().position(reached)?;
        Some(MIN_SAFE_VOLT_UV + step as u32 * VOLT_STEP_UV)
    }

    /// The rail for `ndiv` with the margin, `u32::MAX` if no step reaches it. 0 for the boot clock and below,
    /// which need no more than today.
    fn volt_uv(&self, ndiv: u16) -> u32 {
        if ndiv <= MIN_SAFE_GPC_NDIV {
            return 0;
        }
        self.curve_uv(ndiv)
            .map_or(u32::MAX, |uv| uv + FIXED_CLOCK_MARGIN_UV)
    }

    /// The highest GPC NDIV that this card may run with a rail of at most `max_uv`, by its curve and by the line
    /// that every card has.
    fn max_ndiv(&self, max_uv: u32) -> u16 {
        (MIN_SAFE_GPC_NDIV..=MAX_SAFE_GPC_NDIV)
            .rev()
            .find(|&ndiv| self.volt_uv(ndiv).max(target_volt_uv_for_ndiv(ndiv)) <= max_uv)
            .unwrap_or(MIN_SAFE_GPC_NDIV)
    }
}

/// Whether [`CardRail`] applies to one GPU now. Until somebody asks for a clock it changes nothing.
#[derive(Clone, Copy, Debug)]
pub struct CardRequest {
    card: Option<CardRail>,
    /// The NDIV that somebody asked for, 0 for none.
    asked: u16,
    /// The highest NDIV that the card can run for a request, set by [`Self::update`].
    highest: u16,
    /// The last `asked` that [`Self::take_lowered`] returned.
    reported: u16,
}

impl CardRequest {
    pub const NONE: Self = Self {
        card: None,
        asked: 0,
        highest: 0,
        reported: 0,
    };

    /// Reads the card's curve as [`CardRail::read`] does. `None` if this driver can't use it.
    pub fn read_card(
        &mut self,
        vb: &Vbios<'_>,
        read: impl FnMut(u32) -> Option<u32>,
    ) -> Option<&CardRail> {
        if self.card.insert(CardRail::BLANK).read(vb, read).is_none() {
            self.card = None;
        }
        self.card.as_ref()
    }

    /// Takes the present request: `parameter` is `v100_p0_gpc_ndiv` or its map entry, `lock` is
    /// `nvidia-smi -lgc`. Returns `lock` with the clocks that this card can run at `max_uv` or less.
    ///
    /// The automatic parameter with a minimum of `lock` at or below the boot clock asks for nothing.
    pub fn update(&mut self, parameter: u32, lock: GpcClockLock, max_uv: u32) -> GpcClockLock {
        let asked = if parameter == u32::from(AUTO_VBIOS_GPC_NDIV) {
            lock.min_ndiv
        } else if parameter <= u32::from(MAX_SAFE_GPC_NDIV) {
            lock.clamp_active_ndiv(parameter as u16)
        } else {
            0 // refused as a whole
        };
        self.asked = if asked > MIN_SAFE_GPC_NDIV { asked } else { 0 };
        let cap = match &self.card {
            Some(card) if self.asked != 0 => card.max_ndiv(max_uv),
            _ => MAX_SAFE_GPC_NDIV,
        };
        self.highest = cap;
        if self.asked <= cap {
            self.reported = 0;
        }
        if cap >= MAX_SAFE_GPC_NDIV {
            return lock;
        }
        GpcClockLock {
            min_ndiv: lock.min_ndiv.min(cap),
            max_ndiv: if lock.max_ndiv == 0 {
                cap
            } else {
                lock.max_ndiv.min(cap)
            },
        }
    }

    /// The NDIV that was asked for and the highest that the card can run, if that is lower. Once per request.
    pub fn take_lowered(&mut self) -> Option<(u16, u16)> {
        if self.asked <= self.highest || self.asked == self.reported {
            return None;
        }
        self.reported = self.asked;
        Some((self.asked, self.highest))
    }

    /// What was asked for, if `target` is the clock that replaces it, else `target`.
    pub fn asked_for(&self, target: u16) -> u16 {
        if target == self.highest {
            target.max(self.asked)
        } else {
            target
        }
    }

    /// The rail that the card's own curve needs for a clock that was asked for, else 0.
    pub fn volt_uv(&self, ndiv: u16) -> u32 {
        match &self.card {
            Some(card) if self.asked != 0 => card.volt_uv(ndiv),
            _ => 0,
        }
    }

    /// The start-up clock and rail (0: leave the boot rail): `today`, limited to `lock` and with the rail raised
    /// to the need of the card.
    pub fn startup(&self, today: (u16, u32), lock: GpcClockLock, min_uv: u32) -> (u16, u32) {
        let ndiv = lock.clamp_active_ndiv(today.0);
        match self.volt_uv(ndiv) {
            0 => today,
            card => (
                ndiv,
                card.max(today.1)
                    .max(target_volt_uv_for_ndiv(ndiv))
                    .max(min_uv),
            ),
        }
    }
}

/// `f32 * value / 2^shift`, rounded down. `value` is below `2^101`, so the product fits.
fn scale(float: u32, value: i128, shift: i32) -> i64 {
    let exponent = ((float >> 23) & 0xff) as i32;
    let mantissa = i128::from(float & 0x7f_ffff) | (i128::from(exponent != 0) << 23);
    let product = if float >> 31 != 0 {
        -mantissa
    } else {
        mantissa
    } * value;
    let left = exponent.max(1) - 150 - shift;
    let result = if left <= 0 {
        product >> (-left).min(127)
    } else if product.unsigned_abs().leading_zeros() as i32 > left + 1 {
        product << left
    } else {
        product.signum() << 100
    };
    result.clamp(-i128::from(LIMIT), i128::from(LIMIT)) as i64
}

/// One evaluation point of the VFE tables.
struct Curve<'v, 'a, F> {
    vb: &'v Vbios<'a>,
    vfe: Vfe,
    read: F,
    /// The fuse variable that the curve uses, and its value.
    speed: Option<(usize, i64)>,
    temp_c: i64,
    uv: i64,
    /// Equations and variables that this point may still use.
    work: u32,
}

impl<F: FnMut(u32) -> Option<u32>> Curve<'_, '_, F> {
    fn float(&self, at: usize) -> Option<i64> {
        Some(scale(self.vb.u32(at)?, i128::from(ONE), 0))
    }

    /// The range that the two `f32` at `at` give. One that is upside down is refused (`clamp` panics on it), by
    /// the size in the bits: two limits above [`LIMIT`] give the same value.
    fn range(&self, at: usize) -> Option<(i64, i64)> {
        let order = |float: u32| {
            let size = (float & 0x7fff_ffff) as i32;
            if float >> 31 != 0 {
                -size
            } else {
                size
            }
        };
        (order(self.vb.u32(at)?) <= order(self.vb.u32(at + 4)?))
            .then_some((self.float(at)?, self.float(at + 4)?))
    }

    /// Limits `value` to the range at `at`.
    fn within(&self, at: usize, value: i64) -> Option<i64> {
        let (low, high) = self.range(at)?;
        Some(value.clamp(low, high))
    }

    /// Counts one equation or variable.
    fn count(&mut self) -> Option<()> {
        self.work = self.work.checked_sub(1)?;
        Some(())
    }

    fn fuse_field(&mut self, id: u8) -> Option<u32> {
        let (bits, register) = fuse(id)?;
        let (high, low) = (bits >> 8, bits & 0xff);
        let word = (self.read)(register).filter(|&word| !is_pri_fault_word(word))?;
        Some((word >> low) & (u32::MAX >> (31 - (high - low))))
    }

    /// The die's speed fuse. The VBIOS default, which is the slow end of the range, replaces it when the fuse
    /// version is another one or the fuse can't be read or is blank.
    fn fuse_value(&mut self, index: usize, at: usize) -> Option<i64> {
        if let Some((known, value)) = self.speed {
            return (known == index).then_some(value);
        }
        // Signed or inverted fields and an offset are not used by any known GV100 image.
        if self.vb.b(at + 12)? != 0 || self.vb.u32(at + 21)? != 0 {
            return None;
        }
        let version = self.fuse_field(self.vb.b(at + 10)?);
        let fused = self
            .fuse_field(self.vb.b(at + 9)?)
            .filter(|&raw| raw != 0 && raw != 0xfff);
        let raw = match fused {
            Some(raw) if version == Some(u32::from(self.vb.b(at + 11)?)) => raw,
            _ => self.vb.u32(at + 13)?,
        };
        // The scale has 12 fraction bits.
        let value = (i64::from(raw & 0xffff) * i64::from(self.vb.u32(at + 17)? & 0xff_ffff)) << 4;
        let value = self.within(at + 1, value)?;
        self.speed = Some((index, value));
        Some(value)
    }

    fn variable(&mut self, index: u8, depth: u32) -> Option<i64> {
        self.count()?;
        let index = usize::from(index);
        if index >= self.vfe.var_n || depth > MAX_DEPTH {
            return None;
        }
        let at = self.vfe.var(index);
        let (low, high) = self.range(at + 1)?;
        // Equal limits fix the value.
        if low == high {
            return Some(low);
        }
        let value = match self.vb.b(at)? {
            2 => self.uv * ONE,
            3 => self.temp_c * ONE,
            4 => return self.fuse_value(index, at),
            kind @ (5 | 6) => {
                let a = self.variable(self.vb.b(at + 9)?, depth + 1)?;
                let b = self.variable(self.vb.b(at + 10)?, depth + 1)?;
                if kind == 5 {
                    ((i128::from(a) * i128::from(b)) >> 16)
                        .clamp(-i128::from(LIMIT), i128::from(LIMIT)) as i64
                } else {
                    a + b
                }
            }
            _ => return None,
        };
        Some(value.clamp(low, high))
    }

    /// Equation `index` in whole MHz * [`ONE`], with the equations that its `next` byte adds.
    fn equation(&mut self, index: usize, depth: u32) -> Option<i64> {
        let mut sum = 0i64;
        let mut next = index;
        loop {
            self.count()?;
            if next >= self.vfe.ne || depth > MAX_DEPTH {
                return None;
            }
            let at = self.vfe.equ(next);
            let value = match self.vb.b(at)? {
                1 => {
                    let x = i128::from(self.variable(self.vb.b(at + 1)?, depth + 1)?);
                    self.float(at + 11)?
                        + scale(self.vb.u32(at + 15)?, x, 0)
                        + scale(self.vb.u32(at + 19)?, x * x, 16)
                }
                2 => {
                    let a = self.equation(usize::from(self.vb.b(at + 11)?), depth + 1)?;
                    let b = self.equation(usize::from(self.vb.b(at + 12)?), depth + 1)?;
                    if self.vb.b(at + 13)? & 1 != 0 {
                        a.max(b)
                    } else {
                        a.min(b)
                    }
                }
                3 => {
                    let x = self.variable(self.vb.b(at + 1)?, depth + 1)?;
                    let limit = self.float(at + 11)?;
                    let holds = match self.vb.b(at + 17)? {
                        0 => x == limit,
                        1 => x >= limit,
                        2 => x > limit,
                        _ => return None,
                    };
                    self.equation(
                        usize::from(self.vb.b(at + if holds { 15 } else { 16 })?),
                        depth + 1,
                    )?
                }
                _ => return None,
            };
            sum = (sum + self.within(at + 3, value)?).clamp(-LIMIT, LIMIT);
            match self.vb.b(at + 2)? {
                0xff => return Some(sum),
                chained => next = usize::from(chained),
            }
        }
    }
}

#[cfg(test)]
#[path = "gv100_card_rail_tests.rs"]
mod tests;
