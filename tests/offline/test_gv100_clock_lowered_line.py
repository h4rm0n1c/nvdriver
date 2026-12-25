"""Host check of the line for a GPC clock that a GV100 can't have: its text and the order of the values."""

from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
MAIN = """
#include <stdio.h>
typedef unsigned int u32;
#define pr_info printf
%s
int main(void)
{
    nv_rs_p0_gpc_lowered_log(0x8100, 0, 1600000, 1600000, 1290000, 1530000, 1043750, 1492500);
    nv_rs_p0_gpc_lowered_log(0x8100, 0, 750000, 1530000, 1237500, 1290000, 900000, 1237500);
    nv_rs_p0_gpc_lowered_log(0x8100, 1, 1425000, 1425000, 1290000, 1425000, 1050000, 1530000);
    nv_rs_p0_gpc_lowered_log(0x8100, 2, 1425000, 1530000, 1290000, 1530000, 1050000, 1492500);
}
"""


class Gv100ClockLoweredLine(unittest.TestCase):
    def test_text(self):
        owner = (ROOT / "kernel-open/nvidia/gpu_owner.c").read_text(encoding="utf-8")
        function = re.search(r"(?m)^void nv_rs_p0_gpc_lowered_log\([^{]*\{[\s\S]*?\n\}", owner).group()
        with tempfile.TemporaryDirectory() as tmp:
            build = ["cc", "-Wall", "-Wextra", "-Werror", "-x", "c", "-", "-o", f"{tmp}/line"]
            subprocess.run(build, input=MAIN % function, text=True, check=True)
            out = subprocess.run([f"{tmp}/line"], check=True, timeout=5, capture_output=True, text=True).stdout
        line = "nvidia_rs: GV100 GPC clock lowered gpu=0x00008100: "
        self.assertEqual(out.splitlines(), [
            line + "1600.0 MHz asked for, 1290.0 MHz used; this card needs more than the limit of 1043.75 mV for "
                   "1530.0 MHz, the highest clock within the limit is 1492.5 MHz",
            line + "750.0-1530.0 MHz asked for, 1237.5 MHz used; this card needs more than the limit of 900.00 mV for "
                   "1290.0 MHz, the highest clock within the limit is 1237.5 MHz",
            line + "1425.0 MHz asked for, 1290.0 MHz used; the driver can't raise the voltage, because the voltage "
                   "control of the PMU is not loaded or has failed",
            line + "1425.0-1530.0 MHz asked for, 1290.0 MHz used; the PMU has not confirmed a higher voltage"])


class CardRailWiring(unittest.TestCase):
    """The rules are in `CardRequest`, which has tests that run. test_pmu_volt_rail_status.py runs the governor tick with
    some of them. This checks that each step of the kernel code asks them."""

    RUST = " ".join((ROOT / "src/nvidia/kernel/pmu_bringup.rs").read_text(encoding="utf-8").split())

    def test_each_step_asks_the_card(self):
        for step, code in {
            "start": "let (req_gpc, startup_volt_uv) = field!(io, card_rail).startup( gpc_parameter, base_gpc, today, "
                     "vbios_vf_volt_bounds(vbios_vf), );",
            "start, rail that was reached": "rail_supports_ndiv(volt_raised, live_volt_uv, req_gpc, "
                                            "card_volt_uv(io.parts, req_gpc));",
            "tick": "let CardTick { lock: gpc_lock, ndiv: raw_new_req_gpc, raise } = card_rail_tick( regs.pci_token(), "
                    "parts_ptr, gpc_range, vbios_vf, (tick_aux.applied_gpc_ndiv, tick_aux.live_volt_uv), );",
            "tick, one read": "card.update(parameter, base, range, vmax, applied)",
            "same clock": "if raise && (is_1hz_tick || lock_changed) && volt_raised && p0_state.pmu_volt_loaded { // "
                          "The retune of this tick raises the rail, also for the same clock. In a tick // without one the "
                          "power limit would only write the running clock again. p0_state.boost_dirty = true; }",
            "same clock, pace of the PMU requests": "tick.raise &= pacing.due(crate::clock::LinuxClock.monotonic_ns());",
            "retune": "card.retune_sets_rail( ndiv, (tick_aux.applied_gpc_ndiv, tick_aux.live_volt_uv), ) }) "
                      "{ let ok = runtime_pmu_volt_ensure_for_ndiv(",
            "idle rail drop that is tried again": "ndiv <= permitted_ndiv && card_volt_uv(parts_ptr, ndiv) <= idle_v",
            "power limit, up without an answer": "if !volt_up_ok && !p0_state.boost_dirty && "
                                                 "!transport_has_failed(parts_ptr) { // The clock that runs stays",
            "retune, PMU that takes no voltage": "if p0_state.pmu_volt_loaded { 0 } else { card_volt_uv(parts_ptr, "
                                                 "immediate_req_gpc) },",
            "raise": "let floor = base_floor.max(card_volt_uv(parts_ptr, target_ndiv));",
            "wake": "wake_ndiv, card_volt_uv(parts_ptr, wake_ndiv), )",
            "idle above 555 MHz": "let card_uv = card_volt_uv(parts_ptr, capped_ndiv);",
            "idle above 555 MHz, floor": ".max(card_uv) .min(vbios_vmax);",
            "thermal guard": "volt_raised, tick_aux.live_volt_uv, card_volt_uv(parts_ptr, eff_max),",
            "power limit, up": "eff_pl_gpc, card_volt_uv(parts_ptr, eff_pl_gpc), )",
            "power limit, down": "card.step_uv(eff_pl_gpc, base_uv, vbios_vmax)",
            "late drop": "card.may_drop_to(drop_v, live_gpc, base_volt_floor) }); if !may_drop ||",
            "curve of the card, read before the start": "read_card_rail(io, pwr_gpu_id);",
            "curve of the card, from its VBIOS": "let request = field!(io, card_rail); let card = field!(io, pmu_vbios)"
                                                 ".as_ref().and_then(|cap| { request.read_card(&cap.tables()?, "
                                                 "|register| { io.registers.read32(register).ok() }) });",
            "fixed voltage, no automatic one, or no known tables": "if !auto_volt_enabled || override_uv != 0 || "
                "vbios_vf.is_none() { field!(io, card_rail).forget_card(); } let (req_gpc, startup_volt_uv) =",
            "tick, limit of the VBIOS": "let vmax = vbios_vf_volt_bounds(vbios_vf).1; let mut tick = with_card_rail(",
            "report, only of a clock that runs, after every step": "if clock_active && raw_new_req_gpc != 0 && "
                "!p0_state.boost_dirty && let Some(st) = &p0_state.restore { let vmax = "
                "vbios_vf_volt_bounds(vbios_vf).1; let control = (p0_state.pmu_volt_loaded, volt_raised); "
                "let limited = reasons != 0 && !rail_holds; let ndiv = st.cur_gpc_ndiv; "
                "log_card_lowered(regs.pci_token(), parts_ptr, ndiv, control, limited, vmax); } "
                "#[cfg(not(nv_rs_edu_guest))] set_parts_budget(parts_ptr, None); // SAFETY: `regs` retains the live "
                "PCI handle. Parked ticks",
            "report, power and thermal limit": "let reasons = if clock_active { tick_aux.power_cap_gov "
                                               ".clock_reasons(new_gpc, power_cap, thermal_cap) } else { 0 };",
            "report, state of the voltage control": "volt_pacing.has_failed() }; let rail = "
                "RailControl::new(control.0, control.1, failed);",
            "report, line of the start": "if gpc_step.report_clamp { field!(io, card_rail).boot_cap_was_reported(); "
                                         "log_p0_gpc_clamp(",
            "report, line of the boot-voltage cap": "if !(volt_raised && p0_state.pmu_volt_loaded) { "
                "with_card_rail(parts_ptr, CardRequest::boot_cap_was_reported); } log_p0_gpc_clamp(",
            "report, order of the values": "nv_rs_p0_gpc_lowered_log(gpu_id, lowered.reason as u32, asked_min, "
                                           "asked_max, used, needed, limit_uv, highest)",
            "report, declaration": "fn nv_rs_p0_gpc_lowered_log( gpu_id: u32, reason: u32, asked_min_khz: u32, "
                                   "asked_max_khz: u32, used_khz: u32, needed_khz: u32, limit_uv: u32, "
                                   "highest_khz: u32, );",
        }.items():
            with self.subTest(step):
                self.assertEqual(self.RUST.count(code), 1)

    def test_the_parameter_is_read_once_at_the_start_and_once_in_a_tick(self):
        self.assertEqual(self.RUST.count("= requested_v100_p0_gpc_ndiv("), 2)
        self.assertEqual(self.RUST.count("requested_v100_p0_gpc_ndiv("), 3)


if __name__ == "__main__":
    unittest.main()
