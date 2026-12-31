//! Pure VBIOS-derived memory-clock register words for Maxwell and Pascal GDDR5/5X.
use super::vbios_image::{Shape, VbiosError, VbiosImage};
use crate::gpu::rom_bit::BitTokenId;
use crate::hardware::ChipTuple;

const ALL: u32 = u32::MAX;
const TIMING: [(u32, usize); 11] = [
    (0x290, 0),
    (0x294, 1),
    (0x298, 2),
    (0x29c, 3),
    (0x2a0, 4),
    (0x2a4, 5),
    (0x2a8, 6),
    (0x2ac, 7),
    (0x2cc, 8),
    (0x2e8, 9),
    (0x248, 10),
];
const MAX_WORDS: usize = 21;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Refusal {
    Image(VbiosError),
    UnsupportedChip,
    StrapRange,
    ClockRange,
    MemoryToken,
    StrapTranslation,
    MemoryInfo,
    UnsupportedMemory,
    MemoryTables,
    TableShape,
    NoClockRow,
    NoTiming,
    BadTimingIndex,
    PllToken,
    PllTable,
    PllEntry(u8),
    NoReference(u8),
    IntegerOnly,
    BetweenPllRanges,
    NoPllSetting,
    NegativePllField,
    PllDivider,
    Overflow,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Register {
    pub address: u32,
    pub mask: u32,
    pub value: u32,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Plan {
    pub words: [Register; MAX_WORDS],
    pub len: u8,
    pub clock_khz: u32,
    pub strap_register: u32,
}
impl Plan {
    fn push(&mut self, address: u32, mask: u32, value: u32) -> Result<(), Refusal> {
        let i = usize::from(self.len);
        if i >= self.words.len() {
            return Err(Refusal::Overflow);
        }
        self.words[i] = Register {
            address,
            mask,
            value: value & mask,
        };
        self.len += 1;
        Ok(())
    }
}

#[derive(Clone, Copy)]
struct Limits {
    vmin: u64,
    vmax: u64,
    imin: u64,
    imax: u64,
    mmin: u64,
    mmax: u64,
    nmin: u64,
    nmax: u64,
    pmin: u64,
    pmax: u64,
    reference: u64,
}
fn supported(c: ChipTuple) -> bool {
    match c.architecture {
        0x11 => matches!(c.implementation, 7 | 8),
        0x12 => matches!(c.implementation, 0 | 4 | 6),
        0x13 => matches!(c.implementation, 2 | 4 | 6 | 7 | 8),
        _ => false,
    }
}
fn table_sizes(v: u8) -> Option<(u8, u8)> {
    match v {
        0x10..=0x11 => Some((6, 19)),
        _ => None,
    }
}
fn tweak_sizes(v: u8) -> Option<(u8, u8)> {
    if v == 0x20 {
        Some((6, 0x33))
    } else {
        None
    }
}
fn info_sizes(v: u8) -> Option<(u8, u8)> {
    if v == 0x10 {
        Some((5, 4))
    } else {
        None
    }
}
fn word<R: FnMut(u32) -> Option<u32>>(i: &mut VbiosImage<R>, at: u32) -> Result<u32, Refusal> {
    i.u32(at).map_err(Refusal::Image)
}
fn byte<R: FnMut(u32) -> Option<u32>>(i: &mut VbiosImage<R>, at: u32) -> Result<u8, Refusal> {
    i.u8(at).map_err(Refusal::Image)
}
fn at(base: u32, off: u32) -> Result<u32, Refusal> {
    base.checked_add(off).ok_or(Refusal::Overflow)
}
fn rd16<R: FnMut(u32) -> Option<u32>>(i: &mut VbiosImage<R>, a: u32) -> Result<u16, Refusal> {
    i.u16(a).map_err(Refusal::Image)
}

fn pll_sizes(v: u8) -> Option<(u8, u8)> {
    (v == 0x40).then_some((5, 11))
}

fn find_limits<R: FnMut(u32) -> Option<u32>>(
    i: &mut VbiosImage<R>,
    table: u32,
    id: u8,
) -> Result<Limits, Refusal> {
    let rows = i
        .header(table, Shape::Plain, pll_sizes)
        .map_err(|_| Refusal::PllTable)?;
    rows.whole().map_err(|_| Refusal::PllTable)?;
    let size = byte(i, table + 4)?;
    if !matches!(size, 14 | 16) {
        return Err(Refusal::PllTable);
    }
    let mut found = None;
    for k in 0..rows.count {
        let e = rows.entry(k).ok_or(Refusal::PllTable)?;
        if byte(i, e)? != id {
            continue;
        }
        let raw = u32::from(rd16(i, at(e, 1)?)?);
        let rp = i.relocate(raw).map_err(Refusal::Image)?;
        let rmin = u64::from(rd16(i, at(e, 9)?)?);
        if rmin == 0 {
            return Err(Refusal::NoReference(id));
        }
        let need = u32::from(size);
        if rp.checked_add(need).is_none_or(|x| x > 0x10_0000) {
            return Err(Refusal::PllTable);
        }
        let lim = Limits {
            vmin: u64::from(rd16(i, rp)?) * 1000,
            vmax: u64::from(rd16(i, rp + 2)?) * 1000,
            imin: u64::from(rd16(i, rp + 4)?) * 1000,
            imax: u64::from(rd16(i, rp + 6)?) * 1000,
            mmin: u64::from(byte(i, rp + 8)?),
            mmax: u64::from(byte(i, rp + 9)?),
            nmin: u64::from(byte(i, rp + 10)?),
            nmax: u64::from(byte(i, rp + 11)?),
            pmin: u64::from(byte(i, rp + 12)?),
            pmax: u64::from(byte(i, rp + 13)?),
            reference: rmin * 1000,
        };
        if lim.vmin > lim.vmax
            || lim.imin > lim.imax
            || lim.mmin > lim.mmax
            || lim.nmin > lim.nmax
            || lim.pmin > lim.pmax
        {
            return Err(Refusal::PllTable);
        }
        found = Some(lim);
        break;
    }
    found.ok_or(Refusal::PllEntry(id))
}
fn absdiff(a: u64, b: u64) -> u64 {
    a.abs_diff(b)
}
// Stock _nv019852rm. At most 256^4 * 3 = 12,884,901,888 iterations, including the two or three target-near DRAM divisors.
fn joint(t: u64, r: Limits, d: Limits) -> Result<((u64, u64, u64), (u64, u64)), Refusal> {
    let top = d.vmax.max(t + t / 50);
    let mut best = None;
    let mut result = None;
    for p in (r.pmin.max(1)..=r.pmax).rev() {
        for m in r.mmin.max(1)..=r.mmax {
            let input = r.reference / m;
            if input < r.imin {
                break;
            }
            if input > r.imax {
                continue;
            }
            for n in r.nmin..=r.nmax {
                let vco = r.reference * n / m;
                let feed = vco / p;
                if feed > 600_000 {
                    break;
                }
                if vco < r.vmin || vco > r.vmax {
                    continue;
                }
                for md in d.mmin.max(1)..=d.mmax {
                    if feed == 0 {
                        return Err(Refusal::NoPllSetting);
                    }
                    let di = feed / md;
                    if di < d.imin {
                        break;
                    }
                    if di > d.imax {
                        continue;
                    }
                    let product = t.checked_mul(md).ok_or(Refusal::Overflow)?;
                    let first = product / feed;
                    let last = product.div_ceil(feed).saturating_add(1);
                    for nd in first..=last {
                        let f = nd * feed / md;
                        if nd < d.nmin || nd > d.nmax || f < d.vmin || f > top {
                            continue;
                        }
                        let err = absdiff(f, t);
                        if best.is_none_or(|x| err < x) {
                            best = Some(err);
                            result = Some(((m, n, p), (md, nd)));
                        }
                        if err == 0 {
                            return result.ok_or(Refusal::NoPllSetting);
                        }
                    }
                }
            }
        }
    }
    result.ok_or(Refusal::NoPllSetting)
}
// Stock _nv019859rm. At most 256 * 256 = 65,536 candidates (byte-sized P and M ranges).
fn fractional(t: u64, r: Limits, first: bool) -> Result<(u64, u64, u64, i64), Refusal> {
    if t == 0 || r.reference == 0 || r.pmin > r.pmax || r.mmin > r.mmax {
        return Err(Refusal::NoPllSetting);
    }
    let tp = t + t / 50;
    let top = r.vmax.max(tp).max(2 * r.vmin);
    let clamp = |x: u64| x.clamp(r.pmin, r.pmax);
    let p0 = clamp(top.div_ceil(tp));
    let p1 = clamp(r.vmin / tp).max(1);
    let mut best = None;
    let mut out = None;
    for p in (p1..=p0).rev() {
        for m in r.mmin.max(1)..=r.mmax {
            let input = r.reference / m;
            if input < r.imin {
                break;
            }
            if input > r.imax {
                continue;
            }
            let prod = t
                .checked_mul(p)
                .and_then(|x| x.checked_mul(m))
                .ok_or(Refusal::Overflow)?;
            let n = (i128::from(prod) - i128::from(r.reference / 2))
                .div_euclid(i128::from(r.reference));
            if n < 0 || (n as u128) < u128::from(r.nmin) || (n as u128) > u128::from(r.nmax) {
                continue;
            }
            let sdm = (i128::from(prod) * 8192 + i128::from(r.reference / 2))
                .div_euclid(i128::from(r.reference))
                - (n << 13)
                - 0x1000;
            let sdm = i64::try_from(sdm).map_err(|_| Refusal::Overflow)?;
            let fnum = (n << 13) + i128::from(sdm) + 0x1000;
            if fnum < 0 {
                continue;
            }
            let f = (fnum as u64 * r.reference) / (m << 13);
            if f < r.vmin || f > top {
                continue;
            }
            let rounded = (f + p / 2) / p;
            let err = absdiff(rounded, t);
            if best.is_none_or(|x| err < x) {
                best = Some(err);
                out = Some((m, n as u64, p, sdm));
            }
            if err == 0 || (first && err > 0 && t / err > 218) {
                return out.ok_or(Refusal::NoPllSetting);
            }
        }
    }
    out.ok_or(Refusal::NoPllSetting)
}
fn spread(
    m: u64,
    n: u64,
    sdm: i64,
    amount: u64,
    down: bool,
    reference: u64,
) -> Result<(u32, u32), Refusal> {
    if reference == 0 {
        return Err(Refusal::NoPllSetting);
    }
    let dev = ((i128::from(n) << 13) + 0x1000 + i128::from(sdm)) * i128::from(amount) / 10000;
    let hi = if down {
        i128::from(sdm)
    } else {
        i128::from(sdm) + dev
    };
    let lo = i128::from(sdm) - dev;
    let x = (hi - lo) * i128::from(m);
    let k = x * 66;
    let (low, step) = if x == 0 {
        (1, 0)
    } else if i128::from(reference) >= k {
        (1, (k / 2 + i128::from(reference)) / k - 1)
    } else {
        let q = (i128::from(reference / 2) + x * 132) / i128::from(reference);
        if q & 1 == 1 {
            (q, 1)
        } else {
            (q / 2, 0)
        }
    };
    Ok((
        ((step as u32) << 12 & 0xf000) | (low as u32 & 0xfff),
        ((lo as u32 & 0xffff) << 16) | (hi as u32 & 0xffff),
    ))
}

/// Derives register words from the shared image view. `strap` is the board's strap value, not a register read.
pub fn plan<R: FnMut(u32) -> Option<u32>>(
    image: &mut VbiosImage<R>,
    strap: u32,
    mhz: u32,
    chip: ChipTuple,
) -> Result<Plan, Refusal> {
    if !supported(chip) {
        return Err(Refusal::UnsupportedChip);
    }
    let pascal = chip.architecture == 0x13;
    let strap_max = if pascal { 31 } else { 15 };
    if strap > strap_max {
        return Err(Refusal::StrapRange);
    }
    if mhz == 0 {
        return Err(Refusal::ClockRange);
    }
    let base = if pascal { 0x9a0000 } else { 0x10f000 };
    let mt = image
        .token(BitTokenId::Memory, 1..=2, 4)
        .map_err(|_| Refusal::MemoryToken)?;
    let (strap_count, raw_xlat, raw_info) = if mt.version == 1 {
        if mt.size < 4 {
            return Err(Refusal::MemoryToken);
        }
        if mt.size >= 5 {
            (
                byte(image, mt.at + 2)?,
                u32::from(rd16(image, mt.at + 3)?),
                0,
            )
        } else {
            (u8::MAX, 0, 0)
        }
    } else {
        if mt.size < 13 {
            return Err(Refusal::MemoryToken);
        }
        (
            byte(image, mt.at)?,
            u32::from(rd16(image, mt.at + 1)?),
            u32::from(rd16(image, mt.at + 3)?),
        )
    };
    let mut index = strap;
    let mut info3 = None;
    let mut limit = None;
    let mut x5 = false;
    if raw_info != 0 {
        let info = image.relocate(raw_info).map_err(|_| Refusal::MemoryInfo)?;
        let it = image
            .header(info, Shape::Plain, info_sizes)
            .map_err(|_| Refusal::MemoryInfo)?;
        it.whole().map_err(|_| Refusal::MemoryInfo)?;
        if it.count == 0 || !matches!(it.entry_size, 4 | 5 | 7..=12 | 14) && it.entry_size < 22 {
            return Err(Refusal::MemoryInfo);
        }
        let mode = byte(image, info + 4)? & 7;
        if mode != 0 {
            return Err(Refusal::MemoryInfo);
        }
        let mut selected: Option<(u8, u8, u8)> = None;
        let mut selected_entry = 0u8;
        for k in 0..it.count {
            let e = it.entry(k).ok_or(Refusal::MemoryInfo)?;
            let kind_strap = byte(image, e)?;
            let type_id = kind_strap & 15;
            let b1 = byte(image, e + 1)?;
            let b4 = if it.entry_size >= 5 {
                byte(image, e + 4)?
            } else {
                0
            };
            let stock_strap = u32::from(kind_strap >> 4) | u32::from((b4 >> 4) & 1) << 4;
            if type_id == 15 || stock_strap != strap {
                continue;
            }
            let group = (b1 & 15) | ((b4 >> 6 & 1) << 4);
            let slot = b4 & 15;
            if type_id != 3 && type_id != 8 {
                return Err(Refusal::UnsupportedMemory);
            }
            if selected.is_none_or(|(old_slot, old_entry, _)| {
                slot < old_slot || (slot == old_slot && k < old_entry)
            }) {
                selected = Some((slot, k, group));
                selected_entry = k;
            } else if selected
                .is_some_and(|(old_slot, _, old_group)| slot == old_slot && old_group != group)
            {
                return Err(Refusal::MemoryInfo);
            }
            x5 |= type_id == 8;
        }
        let selected = selected.ok_or(Refusal::MemoryInfo)?;
        index = u32::from(selected.2);
        for k in 0..it.count {
            let e = it.entry(k).ok_or(Refusal::MemoryInfo)?;
            let b0 = byte(image, e)?;
            let b4 = if it.entry_size >= 5 {
                byte(image, e + 4)?
            } else {
                0
            };
            let slot = b4 & 15;
            let stock_strap = u32::from(b0 >> 4) | u32::from((b4 >> 4) & 1) << 4;
            if b0 & 15 != 15
                && stock_strap == strap
                && slot == selected.0
                && (byte(image, e + 1)? & 15 | (b4 >> 6 & 1) << 4) != selected.2
            {
                return Err(Refusal::MemoryInfo);
            }
        }
        let e = it.entry(selected_entry).ok_or(Refusal::MemoryInfo)?;
        info3 = Some(byte(image, e + 3)?);
        if it.entry_size >= 7 {
            limit = Some(u32::from(rd16(image, e + 5)?) & 0x1fff);
        }
    } else if raw_xlat != 0 {
        let xlat = image
            .relocate(raw_xlat)
            .map_err(|_| Refusal::StrapTranslation)?;
        if strap >= 16 {
            return Err(Refusal::StrapRange);
        }
        index = u32::from(byte(image, xlat + strap)?);
    }
    if index > u32::from(strap_count) {
        return Err(Refusal::StrapTranslation);
    }
    let pt = image
        .token(BitTokenId::Perf, 2..=2, 12)
        .map_err(|_| Refusal::MemoryTables)?;
    let clkptr = image.pointer(&pt, 4).map_err(|_| Refusal::MemoryTables)?;
    let tweakptr = image.pointer(&pt, 8).map_err(|_| Refusal::MemoryTables)?;
    let clock = image
        .header(clkptr, Shape::CountLast, table_sizes)
        .map_err(|_| Refusal::TableShape)?;
    let tweak = image
        .header(tweakptr, Shape::CountLast, tweak_sizes)
        .map_err(|_| Refusal::TableShape)?;
    clock.whole().map_err(|_| Refusal::TableShape)?;
    tweak.whole().map_err(|_| Refusal::TableShape)?;
    if clock.version != 0x11
        || !matches!(clock.header_size, 0x10 | 0x15 | 0x1a | 0x1b) && clock.header_size < 0x1c
        || !matches!(clock.entry_size, 0x11 | 0x13) && clock.entry_size < 0x14
        || tweak.version != 0x20
        || !matches!(tweak.entry_size, 0x33 | 0x40 | 0x44) && tweak.entry_size < 0x45
        || index >= u32::from(clock.sub_count)
        || clock.entry_size < 19
        || clock.sub_size < 9
        || (tweak.sub_count > 0 && tweak.sub_size < 12)
    {
        return Err(Refusal::TableShape);
    }
    let mut chosen: Option<(u8, u32)> = None;
    let mut last: Option<(u8, u32)> = None;
    for e in 0..clock.count {
        let row = clock.entry(e).ok_or(Refusal::TableShape)?;
        let max = u32::from(rd16(image, row + 2)? & 0x3fff);
        if max == 0 {
            continue;
        }
        if last.is_none_or(|(old_e, old_max)| max > old_max || (max == old_max && e > old_e)) {
            last = Some((e, max));
        }
        if max >= mhz
            && chosen.is_none_or(|(old_e, old_max)| max < old_max || (max == old_max && e < old_e))
        {
            chosen = Some((e, max));
        }
    }
    let (entry, _top) = chosen.or(last).ok_or(Refusal::NoClockRow)?;
    let row = clock.entry(entry).ok_or(Refusal::TableShape)?;
    let straprow = clock
        .sub(row, u8::try_from(index).map_err(|_| Refusal::TableShape)?)
        .map_err(|_| Refusal::TableShape)?;
    let ti = byte(image, straprow)?;
    if ti == 0xff {
        return Err(Refusal::NoTiming);
    }
    if ti >= tweak.count {
        return Err(Refusal::BadTimingIndex);
    }
    let tr = tweak.entry(ti).ok_or(Refusal::BadTimingIndex)?;
    let mut timing = [0u32; 11];
    for (o, n) in TIMING.iter().enumerate() {
        timing[o] = word(image, tr + n.1 as u32 * 4)?;
    }
    let mut plan = Plan {
        words: [Register {
            address: 0,
            mask: 0,
            value: 0,
        }; MAX_WORDS],
        len: 0,
        clock_khz: 0,
        strap_register: if pascal { 0x10ebb0 } else { 0x101000 },
    };
    for (n, (off, idx)) in TIMING.iter().enumerate() {
        if x5 && *idx == 4 {
            plan.push(base + *off, ALL & !(1 << 28), timing[n])?
        } else {
            plan.push(base + *off, ALL, timing[n])?
        }
    }
    // Stock `_nv000298rm` derives the mode-register rows from these timing and strap bytes.
    let cl = (timing[1] & 0x7f) as i64;
    let wl = ((timing[1] >> 7) & 0x7f) as i64;
    let wr = ((timing[2] >> 16) & 0x7f) as i64;
    if !x5 {
        plan.push(
            base + 0x300,
            0xfff,
            ((wl as u32) & 7) | (((cl - 5) as u32) << 3 & 0x78) | (((wr - 4) as u32) << 8 & 0xf00),
        )?
    }
    plan.push(
        base + 0x354,
        3,
        u32::from(cl > 20) | u32::from(wr > 19) << 1,
    )?;
    let straprow6 = byte(image, straprow + 6)?;
    plan.push(base + 0x344, 0xff0, u32::from(straprow6) << 4)?;
    plan.push(
        base + 0xd40,
        0x20,
        u32::from((byte(image, straprow + 8)? >> 6) & 1) << 5,
    )?;
    if usize::from(tweak.entry_size) > 47 {
        let b46 = byte(image, tr + 46)?;
        let b47 = byte(image, tr + 47)?;
        let (mask, hi) = match info3 {
            Some(info) => (
                0x3f,
                if info & 7 == 2 {
                    b46 >> 6
                } else {
                    (b46 >> 4) & 3
                },
            ),
            None => (0x0f, 0),
        };
        plan.push(
            base + 0x330,
            mask,
            u32::from(hi) << 4 | u32::from((b46 & 3) << 2 | b47 & 3),
        )?;
    }
    if let Some(l) = limit {
        plan.push(
            base + 0x338,
            0xc00,
            if l > 0 && l < mhz { 0xc00 } else { 0 },
        )?
    }
    // `_nv019852rm` / `_nv019859rm` select the DRAM and fractional reference PLL words.
    let c = image
        .token(BitTokenId::Clock, 1..=1, 10)
        .map_err(|_| Refusal::PllToken)?;
    let raw = u32::from(rd16(image, c.at + 8)?);
    let pll = image.relocate(raw).map_err(|_| Refusal::PllToken)?;
    let r = find_limits(image, pll, 0x0c)?;
    let d = find_limits(image, pll, 0x04)?;
    let map_flags = byte(image, row + 17)?;
    if map_flags & (1 << 6) == 0 {
        return Err(Refusal::IntegerOnly);
    }
    let t = u64::from(mhz) * 1000;
    let dram = t > r.vmax;
    let (md, nd, feed) = if dram {
        if t < d.vmin {
            return Err(Refusal::BetweenPllRanges);
        }
        let ((mr, nr, pr), (md, nd)) = joint(t, r, d)?;
        plan.push(
            0x132004,
            0x103fffff,
            0x10000 | ((nd as u32) << 8) | md as u32,
        )?;
        let feed = r.reference.checked_mul(nr).ok_or(Refusal::Overflow)? / (mr * pr);
        (md, nd, feed)
    } else {
        (1, 1, t)
    };
    let (m, n, p, sdm) = fractional(feed, r, dram)?;
    if sdm < 0 {
        return Err(Refusal::NegativePllField);
    }
    if p > 63 {
        return Err(Refusal::PllDivider);
    }
    let (low, ends) = if map_flags & 1 != 0 {
        spread(
            m,
            n,
            sdm,
            u64::from(byte(image, row + 18)?),
            map_flags & 2 != 0,
            r.reference,
        )?
    } else {
        (0, 0)
    };
    plan.push(0x132024, ALL, (p as u32) << 16 | (n as u32) << 8 | m as u32)?;
    plan.push(0x132030, ALL, (sdm as u32) << 16 | low)?;
    plan.push(0x132034, ALL, ends)?;
    let out = r.reference * ((n << 13) + sdm as u64 + 0x1000) / ((m * p) << 13);
    plan.clock_khz = if dram {
        u32::try_from(out * nd / md).map_err(|_| Refusal::Overflow)?
    } else {
        u32::try_from(out).map_err(|_| Refusal::Overflow)?
    };
    Ok(plan)
}

#[cfg(test)]
mod tests {
    extern crate std;
    use super::*;

    // Register values are copied from ref/memprog-captures.json. These are observed script writes, not full plans.
    struct Capture {
        board: &'static str,
        script: &'static str,
        source: &'static str,
        strap: u32,
        mhz: u32,
        words: &'static [(u32, u32)],
    }
    const CAPTURES: &[Capture] = &[
        Capture {
            board: "P40",
            script: "UP",
            source: "nvdriver #530, public stock trace, PMU scripts",
            strap: 0,
            mhz: 3615,
            words: &[
                (0x132024, 0x00053301),
                (0x132030, 0x00000004),
                (0x132034, 0xf9690000),
                (0x9a0248, 0x982644a6),
                (0x9a0290, 0x1b72d154),
                (0x9a0294, 0x29274298),
                (0x9a0298, 0x881b0a00),
                (0x9a029c, 0x230040ec),
                (0x9a02a0, 0xd5840032),
                (0x9a02a8, 0x0200860f),
                (0x9a02cc, 0x16133900),
                (0x9a0300, 0x0000071d),
                (0x9a0330, 0x00100024),
                (0x9a0344, 0x00600228),
                (0x9a0354, 0x00800003),
                (0x9a0d40, 0x0001e020),
                (0x9a0338, 0x00300103),
            ],
        },
        Capture {
            board: "P40",
            script: "DOWN",
            source: "nvdriver #530, public stock trace, PMU scripts",
            strap: 0,
            mhz: 405,
            words: &[
                (0x132024, 0x00043b01),
                (0x132030, 0x10000006),
                (0x132034, 0x06671000),
                (0x9a0248, 0x041455a6),
                (0x9a0290, 0x0410190c),
                (0x9a0294, 0x24310289),
                (0x9a0298, 0x88050411),
                (0x9a029c, 0x220018ec),
                (0x9a02a0, 0xd3618032),
                (0x9a02a8, 0x0200860b),
                (0x9a02cc, 0x0a033900),
                (0x9a0300, 0x00000125),
                (0x9a0330, 0x00100030),
                (0x9a0344, 0x00600008),
                (0x9a0354, 0x00800000),
                (0x9a0d40, 0x0001e000),
                (0x9a0338, 0x00300023),
            ],
        },
        Capture {
            board: "GTX 750 Ti",
            script: "script 1",
            source: "stock 580.178.04 trace of our own board; image of the same VBIOS version",
            strap: 6,
            mhz: 2700,
            words: &[
                (0x10f248, 0x0c1c44af),
                (0x10f290, 0x11547c3b),
                (0x10f294, 0x20d50294),
                (0x10f298, 0x8c140800),
                (0x10f29c, 0x230031cc),
                (0x10f2a0, 0x43630033),
                (0x10f2a4, 0xa6f270f2),
                (0x10f2a8, 0x0000860f),
                (0x10f2cc, 0x110e3400),
                (0x10f2e8, 0x00000007),
                (0x10f300, 0x0000007d),
                (0x10f330, 0x00100014),
                (0x10f344, 0x00600dd8),
                (0x10f354, 0x00800002),
                (0x132004, 0x00011901),
                (0x132024, 0x000e3701),
                (0x132034, 0x08d51000),
                (0x10f338, 0x00300100),
            ],
        },
        Capture {
            board: "GTX 750 Ti",
            script: "script 2",
            source: "stock 580.178.04 trace of our own board; image of the same VBIOS version",
            strap: 6,
            mhz: 405,
            words: &[
                (0x10f248, 0x0d0844d4),
                (0x10f290, 0x040e1409),
                (0x10f294, 0x2431028b),
                (0x10f298, 0x77040311),
                (0x10f29c, 0x2300134a),
                (0x10f2a0, 0x43610033),
                (0x10f2a4, 0xa6b270c2),
                (0x10f2a8, 0x0000860b),
                (0x10f2cc, 0x0f073900),
                (0x10f2e8, 0x00000006),
                (0x10f300, 0x00000035),
                (0x10f330, 0x00100010),
                (0x10f344, 0x00600008),
                (0x10f354, 0x00800000),
                (0x132024, 0x00032c01),
                (0x132034, 0x08cd1000),
                (0x10f338, 0x00300120),
            ],
        },
        Capture {
            board: "GTX 1070 Ti",
            script: "SEQ_P8_TO_P0",
            source: "nvdriver #554 at abae3075, gp104_mclk.rs",
            strap: 0,
            mhz: 4004,
            words: &[
                (0x132004, 0x00010e01),
                (0x132024, 0x00053401),
                (0x132030, 0x10000004),
                (0x132034, 0x09381000),
                (0x9a0248, 0x992844a7),
                (0x9a0290, 0x1c78dc58),
                (0x9a0294, 0x29278299),
                (0x9a0298, 0x881c0a00),
                (0x9a029c, 0x230040ec),
                (0x9a02a0, 0xd5840032),
                (0x9a02a8, 0x0200860f),
                (0x9a02cc, 0x17143900),
                (0x9a0300, 0x00000825),
                (0x9a0330, 0x00100014),
                (0x9a0344, 0x00600118),
                (0x9a0354, 0x00800003),
                (0x9a0d40, 0x0001e020),
                (0x9a0338, 0x00300103),
            ],
        },
        Capture {
            board: "GTX 1070 Ti",
            script: "SEQ_P2_TO_P5_A",
            source: "nvdriver #554 at abae3075, gp104_mclk.rs",
            strap: 0,
            mhz: 810,
            words: &[
                (0x132024, 0x00023b01),
                (0x132030, 0x10000006),
                (0x132034, 0x06671000),
                (0x9a0248, 0x061455a8),
                (0x9a0290, 0x071c2d15),
                (0x9a0294, 0x2431c28c),
                (0x9a0298, 0x88070611),
                (0x9a029c, 0x220018ac),
                (0x9a02a0, 0xd3618032),
                (0x9a02a8, 0x0100860b),
                (0x9a02cc, 0x08053900),
                (0x9a0300, 0x0000033d),
                (0x9a0330, 0x00100030),
                (0x9a0344, 0x00600008),
                (0x9a0354, 0x00800000),
                (0x9a0d40, 0x0001e000),
                (0x9a0338, 0x00300123),
            ],
        },
        Capture {
            board: "GTX 1070 Ti",
            script: "SEQ_P5_TO_P8",
            source: "nvdriver #554 at abae3075, gp104_mclk.rs",
            strap: 0,
            mhz: 405,
            words: &[
                (0x132024, 0x00043b01),
                (0x9a0248, 0x041455a6),
                (0x9a0290, 0x0410190c),
                (0x9a0294, 0x24310289),
                (0x9a0298, 0x88050411),
                (0x9a029c, 0x220018ec),
                (0x9a02a8, 0x0200860b),
                (0x9a02cc, 0x0a023900),
                (0x9a0300, 0x00000125),
                (0x9a0338, 0x00300023),
            ],
        },
        Capture {
            board: "GTX 1070 Ti",
            script: "SEQ_COLD_P8_TO_P0",
            source: "nvdriver #554 at abae3075, gp104_mclk.rs",
            strap: 0,
            mhz: 4004,
            words: &[
                (0x132004, 0x00010e01),
                (0x132024, 0x00053401),
                (0x132030, 0x10000004),
                (0x132034, 0x09381000),
                (0x9a0248, 0x992844a7),
                (0x9a0290, 0x1c78dc58),
                (0x9a0294, 0x29278299),
                (0x9a0298, 0x881c0a00),
                (0x9a029c, 0x230040ec),
                (0x9a02a0, 0xd5840032),
                (0x9a02a8, 0x0200860f),
                (0x9a02cc, 0x17143900),
                (0x9a0300, 0x00000825),
                (0x9a0330, 0x00100014),
                (0x9a0344, 0x00600118),
                (0x9a0354, 0x00800003),
                (0x9a0d40, 0x0001e020),
                (0x9a0338, 0x00300103),
            ],
        },
        Capture {
            board: "GTX 1070",
            script: "SEQ_1070_P8_TO_P0",
            source: "GTX 1070 branch of nvdriver #1483 at e3a6d9df, gp104_mclk.rs",
            strap: 1,
            mhz: 4004,
            words: &[
                (0x132004, 0x00010e01),
                (0x132024, 0x00053401),
                (0x132030, 0x10000004),
                (0x132034, 0x09381000),
                (0x9a0248, 0x14144444),
                (0x9a0290, 0x1e64dc50),
                (0x9a0294, 0x29878297),
                (0x9a0298, 0x88200b00),
                (0x9a029c, 0x230040aa),
                (0x9a02a0, 0xd5840032),
                (0x9a02a8, 0x0100860f),
                (0x9a02cc, 0x0a083900),
                (0x9a0300, 0x00000c15),
                (0x9a0330, 0x00100014),
                (0x9a0354, 0x00800003),
                (0x9a0d40, 0x0001e020),
                (0x9a0338, 0x00300d03),
            ],
        },
        Capture {
            board: "GTX 1070",
            script: "SEQ_1070_P0_TO_P8",
            source: "GTX 1070 branch of nvdriver #1483 at e3a6d9df, gp104_mclk.rs",
            strap: 1,
            mhz: 405,
            words: &[
                (0x132024, 0x00043b01),
                (0x132030, 0x10000006),
                (0x132034, 0x06671000),
                (0x9a0248, 0x041455a6),
                (0x9a0290, 0x0410190c),
                (0x9a0294, 0x24310289),
                (0x9a0298, 0x88050411),
                (0x9a029c, 0x220018ec),
                (0x9a02a0, 0xd3618032),
                (0x9a02a8, 0x0200860b),
                (0x9a02cc, 0x0a023900),
                (0x9a0300, 0x00000125),
                (0x9a0330, 0x00100030),
                (0x9a0354, 0x00800000),
                (0x9a0d40, 0x0001e000),
                (0x9a0338, 0x00300023),
            ],
        },
        Capture {
            board: "GTX 1080 Ti",
            script: "build_seq2_p8_to_p0",
            source: "nvdriver #554 at abae3075, gp10x_mclk_p0.rs",
            strap: 2,
            mhz: 5505,
            words: &[
                (0x132004, 0x00011401),
                (0x132024, 0x00053201),
                (0x132030, 0x10000001),
                (0x132034, 0x0e5f1000),
                (0x9a0248, 0x1c144444),
                (0x9a0290, 0x15469838),
                (0x9a0294, 0x3115c393),
                (0x9a0298, 0x55160800),
                (0x9a029c, 0x2200314a),
                (0x9a02a0, 0x6d830032),
                (0x9a02a4, 0x747270b2),
                (0x9a02a8, 0x51000608),
                (0x9a02cc, 0x0a063400),
                (0x9a02e8, 0x00000007),
                (0x9a0330, 0x00100094),
                (0x9a0354, 0x00800622),
                (0x9a0d40, 0x0001e020),
                (0x9a0338, 0x00300103),
            ],
        },
        Capture {
            board: "GTX 1080 Ti",
            script: "build_seq3_p0_to_p5",
            source: "nvdriver #554 at abae3075, gp10x_mclk_p0.rs",
            strap: 2,
            mhz: 810,
            words: &[
                (0x132024, 0x00023b01),
                (0x132030, 0x10000006),
                (0x132034, 0x06671000),
                (0x9a0248, 0x09144444),
                (0x9a0290, 0x07162d12),
                (0x9a0294, 0x2411c289),
                (0x9a0298, 0xaa070411),
                (0x9a029c, 0x2200194a),
                (0x9a02a0, 0xd3618032),
                (0x9a02a4, 0xa6b270a2),
                (0x9a02a8, 0x0100860b),
                (0x9a02cc, 0x0a023900),
                (0x9a02e8, 0x00000006),
                (0x9a0330, 0x00100030),
                (0x9a0354, 0x00800400),
                (0x9a0d40, 0x0001e000),
                (0x9a0338, 0x00300123),
            ],
        },
        Capture {
            board: "GTX 1080 Ti",
            script: "build_seq4_p5_to_p8",
            source: "nvdriver #554 at abae3075, gp10x_mclk_p0.rs",
            strap: 2,
            mhz: 405,
            words: &[
                (0x132024, 0x00043b01),
                (0x9a0248, 0x05144444),
                (0x9a0290, 0x040c170a),
                (0x9a0294, 0x24110289),
                (0x9a0298, 0xaa040311),
                (0x9a02cc, 0x0a013900),
                (0x9a0338, 0x00300023),
            ],
        },
    ];

    fn recorded(capture: &Capture, address: u32) -> Option<u32> {
        capture
            .words
            .iter()
            .find(|(at, _)| *at == address)
            .map(|(_, value)| *value)
    }

    #[test]
    fn all_thirteen_captured_scripts_and_sources_are_present() {
        assert_eq!(CAPTURES.len(), 13);
        assert!(CAPTURES
            .iter()
            .all(|c| !c.source.is_empty() && !c.script.is_empty() && !c.words.is_empty()));
        assert!(CAPTURES.iter().all(|c| c.strap <= 31));
        assert!(CAPTURES
            .iter()
            .any(|c| c.board == "GTX 1080 Ti" && c.mhz == 5505));
    }

    fn test_image() -> std::vec::Vec<u8> {
        let mut bytes = std::vec![0u8; 0x1000];
        bytes[0x100..0x106].copy_from_slice(b"\xff\xb8BIT\0");
        bytes[0x108] = 12;
        bytes[0x109] = 8;
        bytes[0x10a] = 1;
        bytes[0x10c] = b'P';
        bytes[0x10d] = 2;
        bytes[0x10e] = 8;
        bytes[0x110] = 0;
        bytes[0x111] = 3;
        bytes[0x10b] = 0u8.wrapping_sub(
            bytes[0x100..0x10b]
                .iter()
                .fold(0u8, |sum, byte| sum.wrapping_add(*byte)),
        );
        bytes
    }

    fn view(bytes: &[u8]) -> VbiosImage<impl FnMut(u32) -> Option<u32> + '_> {
        VbiosImage::open(
            |at| {
                let at = at as usize;
                bytes.get(at..at.saturating_add(4)).map(|word| {
                    u32::from(word[0])
                        | u32::from(word[1]) << 8
                        | u32::from(word[2]) << 16
                        | u32::from(word[3]) << 24
                })
            },
            false,
        )
        .unwrap()
    }

    fn synthetic_pll_table(bytes: &mut [u8]) {
        // Bounds are synthetic because the captures do not contain PLL-info rows.
        bytes[0x500..0x505].copy_from_slice(&[0x40, 5, 11, 1, 16]);
        bytes[0x505] = 0x0c;
        bytes[0x506] = 0x00;
        bytes[0x507] = 0x06;
        bytes[0x50e] = 27;
        bytes[0x600] = 144;
        bytes[0x601] = 1; // 400 MHz
        bytes[0x602] = 84;
        bytes[0x603] = 6; // 1620 MHz
        bytes[0x604] = 1;
        bytes[0x606] = 100; // input 1..100 MHz
        bytes[0x608] = 1;
        bytes[0x609] = 1;
        bytes[0x60a] = 1;
        bytes[0x60b] = 255;
        bytes[0x60c] = 1;
        bytes[0x60d] = 63;
    }

    #[test]
    fn fractional_pll_matches_p40_down_words_with_named_synthetic_bounds() {
        let mut bytes = test_image();
        synthetic_pll_table(&mut bytes);
        let mut image = view(&bytes);
        let lim = find_limits(&mut image, 0x500, 0x0c).unwrap();
        let (m, n, p, sdm) = fractional(405_000, lim, false).unwrap();
        assert_eq!(
            (p as u32) << 16 | (n as u32) << 8 | m as u32,
            recorded(&CAPTURES[1], 0x132024).unwrap()
        );
        assert_eq!(
            (sdm as u32) << 16,
            recorded(&CAPTURES[1], 0x132030).unwrap() & 0xffff_0000
        );
        // 50 and 27 MHz are test fixture values; the recording has no spread limits or amount.
        assert_eq!(
            spread(m, n, sdm, 50, true, 27_000).unwrap().1,
            recorded(&CAPTURES[1], 0x132034).unwrap()
        );
    }

    #[test]
    fn unsupported_strap_and_range_fail_before_table_access() {
        let bytes = test_image();
        let chip = ChipTuple {
            architecture: 0x11,
            implementation: 7,
            soc: 0,
        };
        assert_eq!(
            plan(&mut view(&bytes), 16, 405, chip),
            Err(Refusal::StrapRange)
        );
        assert_eq!(
            plan(&mut view(&bytes), 0, 0, chip),
            Err(Refusal::ClockRange)
        );
        assert_eq!(
            plan(
                &mut view(&bytes),
                0,
                405,
                ChipTuple {
                    architecture: 0x13,
                    implementation: 0,
                    soc: 0
                }
            ),
            Err(Refusal::UnsupportedChip)
        );
    }

    #[test]
    fn changed_and_truncated_pll_tables_refuse_without_panicking() {
        let mut changed = test_image();
        synthetic_pll_table(&mut changed);
        changed[0x500] = 0x41;
        assert!(matches!(
            find_limits(&mut view(&changed), 0x500, 0x0c),
            Err(Refusal::PllTable)
        ));
        let mut truncated = test_image();
        synthetic_pll_table(&mut truncated);
        let short = &truncated[..0x60d];
        assert!(matches!(
            find_limits(&mut view(short), 0x500, 0x0c),
            Err(Refusal::Image(VbiosError::Unread))
        ));
    }

    #[test]
    fn invalid_ranges_and_zero_divisors_refuse() {
        let lim = Limits {
            vmin: 1,
            vmax: 2,
            imin: 1,
            imax: 2,
            mmin: 1,
            mmax: 1,
            nmin: 1,
            nmax: 1,
            pmin: 1,
            pmax: 1,
            reference: 0,
        };
        assert_eq!(fractional(1000, lim, false), Err(Refusal::NoPllSetting));
        assert_eq!(spread(1, 1, 0, 1, false, 0), Err(Refusal::NoPllSetting));
    }
}
