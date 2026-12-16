//! Lock-free validity for live telemetry shared between the runtime worker and RM readers.

use core::sync::atomic::{AtomicU32, AtomicU8, Ordering};

const GPU_SLOT_EMPTY: u32 = u32::MAX;
const GPU_SLOT_COUNT: usize = 32;

/// One atomically claimed GPU ID shared by independent telemetry slots.
pub struct GpuSlotKey(AtomicU32);

impl GpuSlotKey {
    pub const fn empty() -> Self {
        Self(AtomicU32::new(GPU_SLOT_EMPTY))
    }

    pub fn load(&self) -> u32 {
        self.0.load(Ordering::Acquire)
    }
}

/// Finds the slot for `gpu_id` or claims the first empty slot. Sharing this keying rule keeps
/// independently published per-GPU facts on the same Release/Acquire identity protocol.
pub fn find_or_claim_gpu_slot(keys: &[GpuSlotKey], gpu_id: u32) -> Option<usize> {
    if gpu_id == GPU_SLOT_EMPTY {
        return None;
    }
    if let Some(index) = keys.iter().position(|key| key.load() == gpu_id) {
        return Some(index);
    }
    for (index, key) in keys.iter().enumerate() {
        match key
            .0
            .compare_exchange(GPU_SLOT_EMPTY, gpu_id, Ordering::AcqRel, Ordering::Acquire)
        {
            Ok(_) => return Some(index),
            Err(existing) if existing == gpu_id => return Some(index),
            Err(_) => {}
        }
    }
    None
}

/// Finds a previously claimed slot for `gpu_id`.
pub fn find_gpu_slot(keys: &[GpuSlotKey], gpu_id: u32) -> Option<usize> {
    if gpu_id == GPU_SLOT_EMPTY {
        return None;
    }
    keys.iter().position(|key| key.load() == gpu_id)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
pub enum State {
    Unread = 0,
    Valid = 1,
    Failed = 2,
}

impl State {
    const fn from_raw(raw: u8) -> Self {
        match raw {
            1 => Self::Valid,
            2 => Self::Failed,
            _ => Self::Unread,
        }
    }
}

static MCLK_GPU_IDS: [GpuSlotKey; GPU_SLOT_COUNT] = [const { GpuSlotKey::empty() }; GPU_SLOT_COUNT];
static MCLK_STATES: [AtomicU8; GPU_SLOT_COUNT] =
    [const { AtomicU8::new(State::Unread as u8) }; GPU_SLOT_COUNT];

/// Publishes whether the runtime worker has a usable memory-clock sample for this GPU.
pub fn set_mclk_state(gpu_id: u32, state: State) {
    // Keep the key helper shared with the live P-state telemetry without maintaining a second
    // copy of its compare/exchange claim loop.
    let Some(index) = find_or_claim_gpu_slot(&MCLK_GPU_IDS, gpu_id) else {
        return;
    };
    MCLK_STATES[index].store(state as u8, Ordering::Release);
}

/// Returns the last published memory-clock state. A missing slot is still `Unread`.
pub fn mclk_state(gpu_id: u32) -> State {
    find_gpu_slot(&MCLK_GPU_IDS, gpu_id)
        .map(|index| State::from_raw(MCLK_STATES[index].load(Ordering::Acquire)))
        .unwrap_or(State::Unread)
}

/// Suppresses a memory-clock reply only after a supported live read failed.
/// Unread preserves the existing RM reply, including its architecture default.
pub fn reported_mclk_khz(gpu_id: u32, khz: u32) -> Option<u32> {
    (mclk_state(gpu_id) != State::Failed && khz != 0).then_some(khz)
}

#[cfg(test)]
#[path = "telemetry_validity_tests.rs"]
mod tests;
