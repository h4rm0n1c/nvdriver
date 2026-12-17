use super::{GpuSlotKey, State};

#[test]
fn below_floor_sample_preserves_mclk_state() {
    assert_eq!(
        super::sampled_state(State::Valid, 399_999, State::Unread),
        State::Valid
    );
    assert_eq!(
        super::sampled_state(State::Failed, 399_999, State::Unread),
        State::Failed
    );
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
