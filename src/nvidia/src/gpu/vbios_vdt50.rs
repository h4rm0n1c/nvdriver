//! Voltage Descriptor Table 5.0 (BIT `'P'` + 0x0c, version `0x50`) of the Kepler and Maxwell VBIOS:
//! the regulator of the core rail and its levels. Stock reads the table in `_nv000251rm`
//! (`6b5d1b1w`). The levels of the GPIO modes are as the R470 reader `_nv000210rm` takes them
//! (modes 0 and 1) and as envytools takes them (mode 2).

use core::ops::RangeInclusive;

use crate::gpu::gv100_pmu_tables::sign_extend_volt_22;
use crate::gpu::vbios_image::{Shape, Table, Token, VbiosError, VbiosImage};
use crate::gpu::vbios_voltage_map_eval::round_up_to_level;
use crate::rmapi::nvml_ctrl::VbiosVoltPwmV50;

const BIT_P_SLOT: u32 = 0x0c;
/// Clock of the PWM unit.
const PWM_CLOCK_HZ: u32 = 108_000_000;
/// The period register of the PWM has 12 bits (`_nv059252rm`).
const PWM_MAX_PERIOD: u32 = 0x0fff;

/// The table. Its rows are the VID entries of mode 0.
pub fn vdt50(
    image: &mut VbiosImage<impl FnMut(u32) -> Option<u32>>,
    perf: &Token,
) -> Result<Table, VbiosError> {
    let at = image.pointer(perf, BIT_P_SLOT)?;
    image.header(at, Shape::Plain, |v| (v == 0x50).then_some((26, 0)))
}

/// Byte 4, bits 3:0: the kind of regulator.
pub fn vdt50_mode(
    image: &mut VbiosImage<impl FnMut(u32) -> Option<u32>>,
    table: Table,
) -> Result<u8, VbiosError> {
    Ok(image.u8(table.at + 4)? & 0x0f)
}

/// The voltage fields of a PWM regulator (mode 3).
pub fn vdt50_pwm(
    image: &mut VbiosImage<impl FnMut(u32) -> Option<u32>>,
    table: Table,
) -> Result<VbiosVoltPwmV50, VbiosError> {
    let min_uv = image.u32(table.at + 10)? & 0x001f_ffff;
    let max_uv = image.u32(table.at + 14)? & 0x001f_ffff;
    let base_uv = sign_extend_volt_22(image.u32(table.at + 18)?);
    let offset_scale_uv = sign_extend_volt_22(image.u32(table.at + 22)?);
    if min_uv < 400_000 || max_uv > 1_600_000 || min_uv > max_uv || offset_scale_uv == 0 {
        return Err(VbiosError::Bounds);
    }
    Ok(VbiosVoltPwmV50 {
        min_uv,
        max_uv,
        base_uv,
        offset_scale_uv,
    })
}

/// Levels `base + vid * step / period`, those inside `range`.
struct Levels {
    vids: RangeInclusive<u32>,
    base: i64,
    step: i64,
    period: i64,
    range: RangeInclusive<i64>,
}

/// The levels of modes 1 to 3. It refuses a PWM that stock would take (stock divergence SD-5199).
#[inline(never)]
fn linear_levels(
    image: &mut VbiosImage<impl FnMut(u32) -> Option<u32>>,
    table: Table,
    mode: u8,
) -> Result<Levels, VbiosError> {
    let at = table.at;
    Ok(match mode {
        // The VIDs of the header limits, on both sides not limited again.
        1 => {
            let base = i64::from(sign_extend_volt_22(image.u32(at + 18)?));
            let step = i64::from(sign_extend_volt_22(image.u32(at + 22)?));
            let min = i64::from(image.u32(at + 10)? & 0x001f_ffff);
            let max = i64::from(image.u32(at + 14)? & 0x001f_ffff);
            if step == 0 {
                return Err(VbiosError::Bounds);
            }
            let [low, high] = [min, max].map(|uv| ((uv - base) / step) as u32 & 0xff);
            Levels {
                vids: low.min(high)..=low.max(high),
                base,
                step,
                period: 1,
                range: i64::MIN..=i64::MAX,
            }
        }
        // One VID for each pattern of the GPIOs in the mask byte.
        2 => {
            let mask = image.u8(at + 6)?;
            let step = i64::from(image.u16(at + 22)? as i16);
            if step == 0 {
                return Err(VbiosError::Bounds);
            }
            Levels {
                vids: 0..=(1 << mask.count_ones()) - 1,
                base: i64::from(image.u32(at + 18)? & 0x00ff_ffff),
                step,
                period: 1,
                range: i64::from(image.u32(at + 10)?)..=i64::from(image.u32(at + 14)?),
            }
        }
        3 => {
            let pwm = vdt50_pwm(image, table)?;
            let hz = image.u32(at + 6)? & 0x00ff_ffff;
            let period = PWM_CLOCK_HZ
                .checked_div(hz)
                .filter(|period| (1..=PWM_MAX_PERIOD).contains(period))
                .ok_or(VbiosError::Bounds)?;
            if pwm.offset_scale_uv < 0 {
                return Err(VbiosError::Version);
            }
            Levels {
                vids: 0..=period,
                base: i64::from(pwm.base_uv),
                step: i64::from(pwm.offset_scale_uv),
                period: i64::from(period),
                range: i64::from(pwm.min_uv)..=i64::from(pwm.max_uv),
            }
        }
        _ => return Err(VbiosError::Version),
    })
}

/// [`round_up_to_level`], but a regulator without a level is an error.
fn to_level(uv: u32, levels: impl Iterator<Item = u32>) -> Result<u32, VbiosError> {
    let mut any = false;
    let level = round_up_to_level(uv, levels.inspect(|_| any = true), true);
    any.then_some(level).ok_or(VbiosError::Absent)
}

/// `uv` rounded up to a level of the regulator (`_nv060793rm`).
#[inline(never)]
pub fn vdt50_round_up(
    image: &mut VbiosImage<impl FnMut(u32) -> Option<u32>>,
    table: Table,
    uv: u32,
) -> Result<u32, VbiosError> {
    let mode = vdt50_mode(image, table)?;
    if mode != 0 {
        let levels = linear_levels(image, table, mode)?;
        let all = levels
            .vids
            .map(|vid| levels.base + i64::from(vid) * levels.step / levels.period)
            .filter(|level| levels.range.contains(level))
            .filter_map(|level| u32::try_from(level).ok());
        return to_level(uv, all);
    }
    // Mode 0: one entry for each VID. Bit 31 marks a used one, bits 20:0 are its voltage.
    if table.entry_size < 4 {
        return Err(VbiosError::Version);
    }
    let table = table.whole()?;
    let mut read = Ok(());
    let used = table.entries().filter_map(|at| match image.u32(at) {
        Ok(word) => Some(word).filter(|word| word >> 31 != 0 && word & 0x001f_ffff != 0),
        Err(error) => {
            read = Err(error);
            None
        }
    });
    let level = to_level(uv, used.map(|word| word & 0x001f_ffff));
    read?;
    level
}
