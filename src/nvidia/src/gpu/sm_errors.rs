//! Errors of the shader processors (SM) of a GV100 or a GP10x, on their way from the interrupt that
//! clears the registers to the recovery that stops the context.
use super::{bar0_poll::is_pri_fault_word as bad, registers::RegisterIo};
use core::array::from_fn;
use core::sync::atomic::{AtomicBool, AtomicU32, Ordering};

/// `NV83DE_SM_ERROR_STATE_REGISTERS`, 48 bytes: global ESR, warp ESR, PC, the report masks of both
/// ESRs, 0, address (2 words), PC (2 words), and the two CGA words, which are 0 on these chips.
pub type SmErrorWords = [u32; 12];

/// More than the 84 SMs of a full GV100.
const SLOTS: usize = 96;
/// Owner of a slot that one side works on. No instance block has this page number.
const BUSY: u32 = u32::MAX;

/// Adds a later capture of the same SM as stock does (`_nv056697rm`): the global ESR collects its
/// bits, the report masks are the last ones, and the first warp error stays.
pub fn merge(kept: &mut SmErrorWords, new: &SmErrorWords) {
    let global = kept[0] | new[0];
    if kept[1] & 0xffff == 0 {
        *kept = *new;
    }
    (kept[0], kept[3], kept[4]) = (global, new[3], new[4]);
}

/// Reads the registers of one SM as stock does: `_nv032533rm` for SM `sm` of a GV100 TPC and
/// `_nv032531rm` for the one SM of a GP10x TPC. `None` when the SM number or both ESRs cannot be
/// read, before or after the other registers: the bus then gives all ones or a fault word
/// (`0xbad.....`), and a GPU that is lost in between must leave no words of ones.
/// Another word that a fault made unreadable stays as it was read, as in stock.
pub(super) fn read(
    io: &mut impl RegisterIo,
    tpc: u32,
    sm: Option<u32>,
) -> Option<(u32, SmErrorWords)> {
    let mut reg = |at: u32| io.read32(tpc + at).unwrap_or(u32::MAX);
    let id_at = if sm.is_some() { 0x608 } else { 0x698 };
    let id = reg(id_at);
    if bad(id) {
        return None;
    }
    let id = id & 0xffff;
    // Offsets of the global and warp ESR, their report masks, the address and the PC.
    let (index, at) = match sm {
        Some(sm) => (
            id * 2 + sm,
            [0x734, 0x730, 0x72c, 0x728, 0x720, 0x724, 0x738, 0x73c].map(|at| at + sm * 0x80),
        ),
        None => (id, [0x650, 0x648, 0x64c, 0x644, 0x63c, 0x640, 0x654, 0]),
    };
    let [global, mut warp] =
        [at[0], at[1]].map(|at| Some(reg(at)).filter(|&v| !bad(v)).unwrap_or(0));
    if (global, warp) == (0, 0) {
        return None;
    }
    let mut words = [0; 12];
    (words[0], words[3], words[4]) = (global, reg(at[2]), reg(at[3]));
    // On a GP10x bit 24 says that the address is valid (`_nv032701rm`, `_nv032658rm`).
    let valid = warp & 1 << 24 != 0;
    if sm.is_none() && valid {
        warp &= !(7 << 25);
    }
    if sm.is_some() || valid {
        (words[6], words[7]) = (reg(at[4]), reg(at[5]));
    }
    let pc = reg(at[6]);
    (words[1], words[2], words[8]) = (warp, pc, pc);
    if sm.is_some() {
        words[9] = reg(at[7]);
    }
    if bad(reg(id_at)) {
        return None;
    }
    Some((index, words))
}

struct Slot {
    /// `NV_PGRAPH_PRI_FECS_CURRENT_CTX` bits 27:0 (instance block >> 12) of the context; 0 = free.
    owner: AtomicU32,
    sm: AtomicU32,
    words: [AtomicU32; 12],
}

/// The SM errors of one GPU whose context is not stopped yet. The interrupt thread adds, the
/// recovery takes. Neither side waits: an error that finds no free slot is dropped.
pub struct SmErrors {
    slots: [Slot; SLOTS],
    /// An error was dropped since the last `clear`.
    dropped: AtomicBool,
}

impl SmErrors {
    pub const fn new() -> Self {
        Self {
            slots: [const {
                Slot {
                    owner: AtomicU32::new(0),
                    sm: AtomicU32::new(0),
                    words: [const { AtomicU32::new(0) }; 12],
                }
            }; SLOTS],
            dropped: AtomicBool::new(false),
        }
    }

    /// True when this error is the first since `clear` that finds no free slot: for one log line.
    #[must_use]
    pub fn add(&self, instance: u64, sm: u32, words: &SmErrorWords) -> bool {
        let owner = (instance >> 12) as u32;
        let claim = |slot: &&Slot, from: u32| {
            slot.owner
                .compare_exchange(from, BUSY, Ordering::Acquire, Ordering::Relaxed)
                .is_ok()
        };
        // Relaxed: only this GPU's interrupt service adds, so its own earlier error is in view.
        let same = |slot: &&Slot| {
            slot.owner.load(Ordering::Relaxed) == owner && slot.sm.load(Ordering::Relaxed) == sm
        };
        let slots = || self.slots.iter();
        let mut kept = *words;
        let slot = if let Some(slot) = slots().find(|slot| same(slot) && claim(slot, owner)) {
            kept = from_fn(|i| slot.words[i].load(Ordering::Relaxed));
            merge(&mut kept, words);
            slot
        } else if let Some(slot) = slots().find(|slot| claim(slot, 0)) {
            slot
        } else {
            return !self.dropped.swap(true, Ordering::Relaxed);
        };
        slot.sm.store(sm, Ordering::Relaxed);
        for (to, word) in slot.words.iter().zip(kept) {
            to.store(word, Ordering::Relaxed);
        }
        slot.owner.store(owner, Ordering::Release);
        false
    }

    /// Hands out the errors of the context with this instance block and frees their slots.
    pub fn take(&self, instance: u64, each: &mut dyn FnMut(u32, SmErrorWords)) {
        let owner = (instance >> 12) as u32;
        for slot in &self.slots {
            if owner == 0
                || slot
                    .owner
                    .compare_exchange(owner, BUSY, Ordering::Acquire, Ordering::Relaxed)
                    .is_err()
            {
                continue;
            }
            let sm = slot.sm.load(Ordering::Relaxed);
            let words = from_fn(|i| slot.words[i].load(Ordering::Relaxed));
            slot.owner.store(0, Ordering::Release);
            each(sm, words);
        }
    }

    /// Forgets all errors. The interrupt must be off.
    pub fn clear(&self) {
        for slot in &self.slots {
            slot.owner.store(0, Ordering::Release);
        }
        self.dropped.store(false, Ordering::Relaxed);
    }
}

impl Default for SmErrors {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    extern crate std;
    use super::*;
    use crate::gpu::gv100_irq_service::clear_pgraph_exceptions;
    use nv_rs_abi::NvStatus;
    use std::{collections::BTreeMap, vec::Vec};

    /// A broadcast write clears the SM registers of all TPCs.
    struct Gpu(BTreeMap<u32, u32>, SmErrors);
    impl RegisterIo for Gpu {
        fn read32(&mut self, at: u32) -> Result<u32, NvStatus> {
            Ok(self.0.get(&at).copied().unwrap_or(0))
        }
        fn write32(&mut self, at: u32, _: u32) -> Result<(), NvStatus> {
            if (0x41_9e00..0x41_a000).contains(&at) {
                self.0.retain(|at, _| *at < 0x50_0000);
            }
            Ok(())
        }
        fn sm_error(&mut self, instance: u64, sm: u32, words: &SmErrorWords) {
            assert!(!self.1.add(instance, sm, words));
        }
    }

    const A: u64 = 0x12_3000;
    const B: u64 = 0x45_6000;
    const GV100: u32 = 0x1400_00a1;
    const GP102: u32 = 0x1320_00a1;

    impl Gpu {
        /// The interrupt for an exception of the context `instance` in TPC `tpc` of GPC 1, whose
        /// registers are `regs` ("offset=value", hexadecimal).
        fn fault(&mut self, boot: u32, instance: u64, tpc: u32, regs: &str) {
            let base = 0x50_c000 + tpc * 0x800;
            let context = 1 << 31 | (instance >> 12) as u32;
            self.0 = [
                (0, boot),
                (0x40_0108, 1 << 24),
                (0x40_0118, 2),
                (0x40_9b00, context),
            ]
            .into();
            self.0.insert(base + 0x508, 2);
            for reg in regs.split_whitespace() {
                let (at, value) = reg.split_once('=').unwrap();
                let [at, value] = [at, value].map(|hex| u32::from_str_radix(hex, 16).unwrap());
                self.0.insert(base + at, value);
            }
            clear_pgraph_exceptions(self, false).unwrap();
        }
        fn errors(&self, instance: u64) -> Vec<(u32, SmErrorWords)> {
            let mut errors = Vec::new();
            self.1
                .take(instance, &mut |sm, words| errors.push((sm, words)));
            errors
        }
    }

    // Registers and words of an offline run of stock 580.178.04: its capture code (`_nv032533rm`,
    // `_nv032531rm`) read these registers, and its reply code (`_nv056696rm`) gave these words.
    #[test]
    fn the_interrupt_keeps_the_sm_errors_as_stock_does() {
        let mut gpu = Gpu(BTreeMap::new(), SmErrors::new());
        let sm6 = "608=3 730=e 734=4 728=11 72c=22 738=1000 73c=1 720=dead0000 724=7f ";
        let sm7 = "7b0=100000f 7b4=10 7a8=33 7ac=44 7b8=2008 7bc=2 7a0=12345679 7a4=5";
        gpu.fault(GV100, A, 2, &[sm6, sm7].concat());
        // A second error of SM 6 before the recovery: the first warp error stays.
        gpu.fault(
            GV100,
            A,
            2,
            "608=3 730=10 734=1 728=55 72c=22 738=9999 73c=1 720=1 724=7f",
        );
        let sm6 = [
            5,
            0xe,
            0x1000,
            0x22,
            0x55,
            0,
            0xdead_0000,
            0x7f,
            0x1000,
            1,
            0,
            0,
        ];
        let sm7 = [
            0x10,
            0x0100_000f,
            0x2008,
            0x44,
            0x33,
            0,
            0x1234_5679,
            5,
            0x2008,
            2,
            0,
            0,
        ];
        assert_eq!(gpu.errors(A), [(6, sm6), (7, sm7)]);
        assert_eq!(gpu.errors(A), []);

        let sm7 = "698=7 648=f00000e 650=4 644=11 64c=22 654=1000 63c=dead0000 640=7f";
        gpu.fault(GP102, A, 2, sm7);
        // Another context, and no valid address (bit 24).
        let sm8 = "698=8 648=e00000f 650=10 644=33 64c=44 654=2008 63c=12345679 640=5";
        gpu.fault(GP102, B, 3, sm8);
        let sm8 = [
            0x10,
            0x0e00_000f,
            0x2008,
            0x44,
            0x33,
            0,
            0,
            0,
            0x2008,
            0,
            0,
            0,
        ];
        assert_eq!(gpu.errors(B), [(8, sm8)]);
        let sm7 = [
            4,
            0x0100_000e,
            0x1000,
            0x22,
            0x11,
            0,
            0xdead_0000,
            0x7f,
            0x1000,
            0,
            0,
            0,
        ];
        assert_eq!(gpu.errors(A), [(7, sm7)]);

        // Failed reads, an SM without a fatal error, a GP100 and a GM107.
        for (boot, regs) in [
            (GP102, "698=badf1300 648=100000e 650=4"),
            (GP102, "698=7 648=badf1300 650=badf1300"),
            (GV100, "608=badf1300 730=e 734=4"),
            (GV100, "608=3 730=badf1300 734=ffffffff"),
            (GV100, "608=3 734=10"),
            (0x1300_00a1, "608=3 698=3 730=e 734=4 648=e 650=4"),
            (0x1170_00a2, "608=3 698=3 730=e 734=4 648=e 650=4"),
        ] {
            gpu.fault(boot, A, 2, regs);
            assert_eq!(gpu.errors(A), [], "{boot:#x} {regs}");
        }
        // More errors than slots: the first ones stay, and only the first loss is told. `clear`
        // forgets the errors and tells the next loss again.
        let overflow = |gpu: &Gpu| -> Vec<u32> {
            let all = 0..SLOTS as u32 + 4;
            all.filter(|&sm| gpu.1.add(A, sm, &[1; 12])).collect()
        };
        assert_eq!(overflow(&gpu), [SLOTS as u32]);
        assert_eq!(gpu.errors(A).len(), SLOTS);
        assert_eq!(overflow(&gpu), []);
        gpu.1.clear();
        assert_eq!(gpu.errors(A), []);
        assert_eq!(overflow(&gpu), [SLOTS as u32]);
    }
    /// The GPU stops to answer after `left` more reads.
    struct Lost(Gpu, u32);
    impl RegisterIo for Lost {
        fn read32(&mut self, at: u32) -> Result<u32, NvStatus> {
            self.1 = self.1.saturating_sub(1);
            if self.1 == 0 {
                return Ok(u32::MAX);
            }
            self.0.read32(at)
        }
        fn write32(&mut self, _: u32, _: u32) -> Result<(), NvStatus> {
            Ok(())
        }
    }

    #[test]
    fn a_gpu_that_is_lost_leaves_no_sm_error() {
        let sm = [(0x608, 3), (0x730, 0xe), (0x734, 4), (0x738, 0x1000)];
        // SM number, eight words, SM number again.
        for left in 1..=12 {
            let mut io = Lost(Gpu(sm.into(), SmErrors::new()), left);
            assert_eq!(read(&mut io, 0, Some(0)).is_some(), left > 10, "{left}");
        }
    }
}
