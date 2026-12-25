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
int main(void) { nv_rs_p0_gpc_volt_limit_log(0x8100, 1530000, 1290000, 1492500, 1043750); }
"""


class Gv100ClockLoweredLine(unittest.TestCase):
    def test_text(self):
        owner = (ROOT / "kernel-open/nvidia/gpu_owner.c").read_text(encoding="utf-8")
        function = re.search(r"(?m)^void nv_rs_p0_gpc_volt_limit_log\([^{]*\{[\s\S]*?\n\}", owner).group()
        with tempfile.TemporaryDirectory() as tmp:
            build = ["cc", "-Wall", "-Wextra", "-Werror", "-x", "c", "-", "-o", f"{tmp}/line"]
            subprocess.run(build, input=MAIN % function, text=True, check=True)
            out = subprocess.run([f"{tmp}/line"], check=True, timeout=5, capture_output=True, text=True).stdout
        self.assertEqual(out, "nvidia_rs: GV100 GPC clock lowered gpu=0x00008100: 1530.0 MHz asked for, 1290.0 MHz used; "
                              "this card needs more than the limit of 1043.75 mV for the clock asked for, the highest "
                              "clock within the limit is 1492.5 MHz\n")

    def test_caller_passes_the_values_in_this_order(self):
        rust = " ".join((ROOT / "src/nvidia/kernel/pmu_bringup.rs").read_text(encoding="utf-8").split())
        for code in ("fn nv_rs_p0_gpc_volt_limit_log( gpu_id: u32, asked_khz: u32, used_khz: u32, highest_khz: u32, "
                     "limit_uv: u32, );",
                     "let [asked, used, highest] = [asked, used, highest].map(ndiv_to_khz);",
                     "nv_rs_p0_gpc_volt_limit_log(nv_rs_pci_gpu_id(pci), asked, used, highest, limit_uv)",
                     "log_card_lowered(regs.pci_token(), parts_ptr, st.cur_gpc_ndiv, vmax);"):
            self.assertIn(code, rust)

    def test_idle_clock_above_555_mhz_keeps_the_rail_of_the_card(self):
        rust = " ".join((ROOT / "src/nvidia/kernel/pmu_bringup.rs").read_text(encoding="utf-8").split())
        floor = rust.split("let p0_idle_v = ")[0].rsplit("let base_floor = ", 1)[1]
        self.assertIn(".max(card_volt_uv(parts_ptr, capped_ndiv)) .min(vbios_vmax);", floor)


if __name__ == "__main__":
    unittest.main()
