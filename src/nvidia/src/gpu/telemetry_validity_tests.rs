use super::{mclk_state, reported_mclk_khz, set_mclk_state, GpuSlotKey, State};

#[test]
fn memory_clock_state_controls_reporting_and_transitions() {
    const GPU_ID: u32 = u32::MAX - 1;

    assert_eq!(mclk_state(GPU_ID), State::Unread);
    assert_eq!(reported_mclk_khz(GPU_ID, 1_752_000), Some(1_752_000));
    assert_eq!(reported_mclk_khz(GPU_ID, 0), None);

    set_mclk_state(GPU_ID, State::Valid);
    assert_eq!(mclk_state(GPU_ID), State::Valid);
    assert_eq!(reported_mclk_khz(GPU_ID, 1_752_000), Some(1_752_000));

    set_mclk_state(GPU_ID, State::Failed);
    assert_eq!(mclk_state(GPU_ID), State::Failed);
    assert_eq!(reported_mclk_khz(GPU_ID, 1_752_000), None);

    set_mclk_state(GPU_ID, State::Unread);
    assert_eq!(mclk_state(GPU_ID), State::Unread);
    assert_eq!(reported_mclk_khz(GPU_ID, 1_752_000), Some(1_752_000));
}

#[test]
fn gpu_slot_keys_are_reused_for_the_same_id_and_reject_the_empty_id() {
    let keys = [GpuSlotKey::empty(), GpuSlotKey::empty()];
    assert_eq!(super::find_gpu_slot(&keys, u32::MAX), None);
    assert_eq!(super::find_or_claim_gpu_slot(&keys, u32::MAX), None);
    assert_eq!(super::find_or_claim_gpu_slot(&keys, 41), Some(0));
    assert_eq!(super::find_or_claim_gpu_slot(&keys, 42), Some(1));
    assert_eq!(super::find_or_claim_gpu_slot(&keys, 41), Some(0));
    assert_eq!(super::find_gpu_slot(&keys, 42), Some(1));
}
