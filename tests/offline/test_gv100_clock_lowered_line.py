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
    nv_rs_p0_gpc_volt_limit_log(0x8100, 1600000, 1600000, 1290000, 1530000, 1043750, 1492500);
    nv_rs_p0_gpc_volt_limit_log(0x8100, 750000, 1530000, 1237500, 1290000, 900000, 1237500);
}
"""


class Gv100ClockLoweredLine(unittest.TestCase):
    def test_text(self):
        owner = (ROOT / "kernel-open/nvidia/gpu_owner.c").read_text(encoding="utf-8")
        function = re.search(r"(?m)^void nv_rs_p0_gpc_volt_limit_log\([^{]*\{[\s\S]*?\n\}", owner).group()
        with tempfile.TemporaryDirectory() as tmp:
            build = ["cc", "-Wall", "-Wextra", "-Werror", "-x", "c", "-", "-o", f"{tmp}/line"]
            subprocess.run(build, input=MAIN % function, text=True, check=True)
            out = subprocess.run([f"{tmp}/line"], check=True, timeout=5, capture_output=True, text=True).stdout
        line = "nvidia_rs: GV100 GPC clock lowered gpu=0x00008100: "
        self.assertEqual(out.splitlines(), [
            line + "1600.0 MHz asked for, 1290.0 MHz used; this card needs more than the limit of 1043.75 mV for "
                   "1530.0 MHz, the highest clock within the limit is 1492.5 MHz",
            line + "750.0-1530.0 MHz asked for, 1237.5 MHz used; this card needs more than the limit of 900.00 mV for "
                   "1290.0 MHz, the highest clock within the limit is 1237.5 MHz"])


class CardRailWiring(unittest.TestCase):
    """The rules are in `CardRequest`, which has tests that run. The governor tick can't run on a host, so this checks
    that the kernel code asks them."""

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
            "same clock": "if raise && volt_raised && p0_state.pmu_volt_loaded { // The next retune raises the rail, also "
                          "for the same clock. p0_state.boost_dirty = true; }",
            "same clock, pace of the PMU requests": "tick.raise &= applied.1.is_some() || pacing.due(",
            "retune": "card.retune_sets_rail( ndiv, (tick_aux.applied_gpc_ndiv, tick_aux.live_volt_uv), "
                      "p0_state.restore.map(|st| st.cur_gpc_ndiv), ) }) { let ok = runtime_pmu_volt_ensure_for_ndiv(",
            "wake that had no answer": "if pmu_volt::rail_may_go_first( tick_aux.live_volt_uv, full_ndiv, "
                                       "running, ) && runtime_pmu_volt_ensure_for_ndiv(",
            "idle above 555 MHz, clock first": ".is_none_or(|cur_v| p0_idle_v.max(card_uv) > cur_v) && "
                                               "pmu_volt::rail_may_go_first( tick_aux.live_volt_uv, capped_ndiv, "
                                               "idle_state_copy.map_or(0, |st| st.cur_gpc_ndiv), ) { idle_volt_up_ok =",
            "wake, clock first": "&& pmu_volt::rail_may_go_first( tick_aux.live_volt_uv, wake_ndiv, "
                                 "idle_state_copy.map_or(0, |st| st.cur_gpc_ndiv), ) { wake_volt_ok =",
            "retune, PMU that takes no voltage": "if p0_state.pmu_volt_loaded { 0 } else { card_volt_uv(parts_ptr, "
                                                 "immediate_req_gpc) },",
            "raise": "let floor = base_floor.max(card_volt_uv(parts_ptr, target_ndiv));",
            "wake": "wake_ndiv, card_volt_uv(parts_ptr, wake_ndiv), )",
            "idle above 555 MHz": "let card_uv = card_volt_uv(parts_ptr, capped_ndiv);",
            "idle above 555 MHz, floor": ".max(card_uv) .min(vbios_vmax);",
            "thermal guard": "card.thermal_ndiv(eff_max, st.cur_gpc_ndiv, tick_aux.live_volt_uv)",
            "power limit, up": "eff_pl_gpc, card_volt_uv(parts_ptr, eff_pl_gpc), )",
            "power limit, down": "card.step_uv(eff_pl_gpc, base_uv, vbios_vmax)",
            "late drop": "card.may_drop_to(drop_v, live_gpc, base_volt_floor) }); if !may_drop ||",
            "report": "log_card_lowered(regs.pci_token(), parts_ptr, st.cur_gpc_ndiv, vmax); } // SAFETY: `regs` retains "
                      "the live PCI handle. Parked ticks",
            "report, order of the values": "nv_rs_p0_gpc_volt_limit_log(gpu_id, asked_min, asked_max, used, needed, "
                                           "limit_uv, highest)",
            "report, declaration": "fn nv_rs_p0_gpc_volt_limit_log( gpu_id: u32, asked_min_khz: u32, asked_max_khz: u32, "
                                   "used_khz: u32, needed_khz: u32, limit_uv: u32, highest_khz: u32, );",
        }.items():
            with self.subTest(step):
                self.assertEqual(self.RUST.count(code), 1)

    def test_the_parameter_is_read_once_at_the_start_and_once_in_a_tick(self):
        self.assertEqual(self.RUST.count("= requested_v100_p0_gpc_ndiv("), 2)
        self.assertEqual(self.RUST.count("requested_v100_p0_gpc_ndiv("), 3)


if __name__ == "__main__":
    unittest.main()
