use super::GpuSlotKey;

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
