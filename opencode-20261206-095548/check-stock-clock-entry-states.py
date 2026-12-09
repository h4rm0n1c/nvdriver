"""Execute stock GM107 clock dispatch, transition, readback and solver in Unicorn."""

import csv
import gzip
import hashlib
from itertools import islice
import json
import os
import sys
from pathlib import Path
import re
import struct

from rmapi_binary_emulator import Emulator


CAPTURED_ROM_SHA256 = "6c9672475620452426d2bc538cc5a05cec39eb0e52b5e28bc0a7dd87d9ee1733"
TRACE_DIR = Path(__file__).resolve().parent.parent / "vfio-clock/trace.bKGTmqPy"
REQUEST_TRACE_DIR = TRACE_DIR.parent / "trace.vhHItWxU"


def read_factory_slots(emulator):
    results = {}
    for selector in range(32):
        slots = {}
        for routine, offsets in (
            ("_nv005865rm", (0x140,)),
            ("_nv005866rm", (0x438, 0x440, 0x490, 0x498, 0x558, 0x560, 0x568, 0x5D0)),
        ):
            table = emulator.allocate(0x1000, fill=0xA5)
            selector_object = emulator.allocate(0x80)
            emulator.wd(selector_object + 0x10, selector)
            emulator.call(routine, table, selector_object)
            for offset in offsets:
                target = emulator.q(table + offset)
                slots[hex(offset)] = emulator.function_at(target)
        results[hex(selector)] = slots
    assert results["0x18"]["0x140"] == "_nv020154rm"
    assert results["0x18"]["0x438"] == "_nv020832rm"
    assert results["0x18"]["0x568"] == "_nv020808rm"
    return results


def trace_writer(emulator):
    gpu = emulator.allocate(0x5000)
    clock = emulator.allocate(0x2000)
    scratch = emulator.allocate(0x200)
    registers = {}
    events = []

    def read(args):
        address = args[2]
        value = registers[address]
        events.append(["read", hex(address), hex(value)])
        return value

    def write(args):
        address, value = args[2:4]
        assert address in registers
        registers[address] = value
        events.append(["write", hex(address), hex(value)])
        return 0

    def get_profile(args):
        assert args[2] == 0xB
        events.append(["profile get", hex(args[2])])
        emulator.wd(args[5], 0)
        return 0

    def set_profile(args):
        assert args[2] == 0xB
        events.append(["profile set", args[4]])
        return 0

    emulator.wq(clock + 0x558, emulator.address_of("_nv021016rm"))
    emulator.wq(clock + 0x560, emulator.address_of("_nv021378rm"))
    emulator.wd(clock + 0x1058, 0x1234)
    emulator.wd(clock + 0x1090, 0x36)
    emulator.wd(clock + 0x10A0, 0)
    emulator.install("_nv029329rm", lambda args: scratch)
    emulator.install("_nv020570rm", lambda args: 1)
    emulator.install("_nv021029rm", read)
    emulator.install("_nv021381rm", write)
    emulator.install("_nv021016rm", get_profile)
    emulator.install("_nv021378rm", set_profile)
    for helper in ("_nv012777rm", "_nv049598rm", "_nv059509rm",
                   "_nv047869rm", "_nv046745rm"):
        emulator.install(helper, lambda args: 0)
    emulator.install("_nv059505rm", lambda args: 0x65)

    traces = {}
    for poll_result, expected_status in ((0x1000000, 0), (0, 0x65)):
        registers.update({0x137004: 0xA5122406, 0x13701C: 0x27, 0x1328A0: poll_result})
        events.clear()
        status = emulator.call("_nv020808rm", gpu, clock, 0, 0, 0)
        assert status == expected_status, (hex(status), events)
        assert [
            event for event in events if event[0] != "read" or event[1] == "0x1328a0"
        ] == [
            ["profile get", "0xb"],
            ["write", "0x13701c", "0x400027"],
            ["profile set", 1],
            ["write", "0x137004", "0xa5123606"],
            ["write", "0x13701c", "0x80400027"],
            ["read", "0x1328a0", hex(poll_result)],
            ["profile set", 0],
            ["write", "0x13701c", "0x400027"],
            ["write", "0x13701c", "0x27"],
        ], events
        traces[hex(poll_result)] = {"status": hex(status), "events": events.copy()}
    return traces


def trace_transition(emulator):
    gpu = emulator.allocate(0x5000)
    clock = emulator.allocate(0x2000)
    scratch = emulator.allocate(0x200)
    selector = emulator.allocate(0x80)
    current = emulator.allocate(0x100)
    request = emulator.allocate(0x100)
    registers = {}
    events = []

    emulator.wd(selector + 0x10, 0x18)
    emulator.call("_nv005865rm", clock, selector)
    emulator.call("_nv005866rm", clock, selector)
    for record in (current, request):
        for offset, value in ((0, 0xB), (4, 0xD), (0x3C, 1), (0x40, 1), (0x44, 1)):
            emulator.wd(record + offset, value)
    emulator.wd(current + 0x6C, 0x12)
    emulator.wd(current + 0x70, 0x1F)
    emulator.wd(clock + 0x7D8, 1)
    emulator.wd(scratch + 0xD8, 1 << 13)
    emulator.wd(clock + 0x10A0, 0x0300)
    emulator.wd(clock + 0x10C4, 0x23)

    def read(args):
        address = args[2]
        value = registers[address]
        events.append(["read", hex(address), hex(value)])
        return value

    def write(args):
        address, value = args[2:4]
        assert address in registers
        registers[address] = value
        events.append(["write", hex(address), hex(value)])
        return 0

    emulator.install("_nv029329rm", lambda args: scratch)
    emulator.install("_nv021029rm", read)
    emulator.install("_nv021381rm", write)
    emulator.install("_nv020519rm", lambda args: 27000)
    for helper in ("_nv049598rm", "_nv059509rm", "_nv047869rm",
                   "_nv046745rm", "_nv046747rm"):
        emulator.install(helper, lambda args: 0)
    emulator.install("_nv059505rm", lambda args: 0x65)

    traces = {}
    for name, target, ready in (
        ("increase_ready", 0x36, True),
        ("decrease_ready", 0x18, True),
        ("increase_expired", 0x36, False),
        ("decrease_expired", 0x18, False),
    ):
        registers.update({
            0x137004: 0xA5122406, 0x13700C: 0xABCD0205, 0x137010: 0x40100114,
            0x137014: 0x01230301, 0x13701C: 0x4100002A, 0x1328A0: 0x1000000 if ready else 0,
        })
        events.clear()
        emulator.wd(clock + 0x1090, target)
        emulator.wd(current + 0xC, 0xDEADBEEF)
        status = emulator.call("_nv020832rm", gpu, clock, scratch, current, request, 0)
        assert status == (0 if ready else 0x65), (name, hex(status), events)
        writes = [event[1:] for event in events if event[0] == "write"]
        assert writes[0] == ["0x13701c", "0x41001f12"], (name, writes)
        adjacent = [
            ["0x137014", "0x1230381"],
            ["0x137010", "0x40100123"],
            ["0x137014", "0x1230301"],
        ]
        observed = writes[1:4] if target > 0x24 else writes[-3:]
        assert observed == adjacent, (name, observed)
        assert registers[0x137004] == (0xA5120006 | target << 8)
        assert registers[0x13701C] == 0x41001F12
        assert emulator.d(current + 0xC) == (27000 if ready else 0xDEADBEEF)
        traces[name] = {"status": hex(status), "events": events.copy()}

    # Reproduce the observed write sequence with captured inputs and a
    # scripted completion read. These inputs do not model target selection.
    registers.update({
        0x137004: 0x12308, 0x13700C: 0x200F9F9, 0x137010: 0x1910,
        0x137014: 0xE6001E00, 0x13701C: 0x41001B12, 0x1328A0: 0x1080F27,
    })
    emulator.wd(clock + 0x1090, 0x27)
    emulator.wd(clock + 0x10A0, 0xFD00)
    emulator.wd(clock + 0x10C4, 0x10)
    events.clear()
    status = emulator.call("_nv020832rm", gpu, clock, scratch, current, request, 0)
    assert status == 0
    with (TRACE_DIR / "clock-tree-events.tsv").open() as trace_file:
        expected = [
            [row["offset"], row["value"]]
            for row in csv.DictReader(trace_file, delimiter="\t")
            if 1503375 <= int(row["trace_line"]) <= 1503397 and row["operation"] == "write"
        ]
    actual = [event[1:] for event in events if event[0] == "write"]
    assert len(expected) == 11 and actual == expected, (expected, actual)
    traces["qemu_increase"] = {"status": hex(status), "events": events.copy()}
    return traces


def trace_first_pll_point(emulator, readback):
    """Compare both MMIO captures and replay stock transition stages."""
    evidence = (
        (TRACE_DIR, 1041257, 1041343, 1041358, 1041380, 1041414, 1041461),
        (REQUEST_TRACE_DIR, 1042094, 1042180, 1042195,
         1042217, 1042251, 1042298),
    )
    writes = []
    initial_states = []
    preparation = []
    for directory, start, snapshot, prep, enable, finish, end in evidence:
        with (directory / "clock-tree-events.tsv").open() as stream:
            rows = {
                int(row["trace_line"]): (row["operation"], int(row["offset"], 16),
                                         int(row["value"], 16))
                for row in csv.DictReader(stream, delimiter="\t")
                if start <= int(row["trace_line"]) <= end and row["offset"]
            }
        initial_states.append({
            offset: value for line, (op, offset, value) in rows.items()
            if snapshot <= line < prep and op == "read"
        })
        writes.append([(offset, value) for op, offset, value in rows.values() if op == "write"])
        preparation.append([(offset, value) for line, (op, offset, value) in rows.items()
                            if prep <= line < enable and op == "write"])
        assert rows[enable][1:] == (0x137000, 0x10001)
        lock = next(line for line, row in rows.items()
                    if row[:2] == ("read", 0x137000) and row[2] & 0x20000)
        select = next(line for line, row in rows.items() if row == ("write", 0x137100, 1))
        complete = next(line for line, row in rows.items()
                        if row == ("read", 0x1328A0, 0x1080F24))
        assert start < enable < lock < select < complete < finish < end
    assert initial_states[0] == initial_states[1]
    assert writes[0] == writes[1] and len(writes[0]) == 30, writes
    assert preparation[0] == preparation[1] and len(preparation[0]) == 11, preparation

    native_path = TRACE_DIR.parent.parent / "native-clock/nvdriver.pjHCMLLt/bar0-snapshot.csv"
    with native_path.open() as stream:
        native_samples = [
            {int(key, 16): int(value, 16) for key, value in row.items() if key != "unix_ms"}
            for row in csv.DictReader(stream)
        ]
    assert native_samples and all(sample == native_samples[0] for sample in native_samples)
    native = native_samples[0]
    assert native[0x137100] == initial_states[0][0x137100] == 0
    differences = {
        hex(offset): [hex(native[offset]), hex(value)]
        for offset, value in initial_states[0].items()
        if offset in native and native[offset] != value
    }
    assert set(differences) == {"0x137004", "0x137010", "0x13701c", "0x1371d0", "0x1328a0"}

    gpu = emulator.allocate(0x5000)
    clock = emulator.allocate(0x2000)
    scratch = emulator.allocate(0x3000)
    coefficients = emulator.allocate(8)
    selector = emulator.allocate(0x80)
    config = emulator.allocate(0x9000)
    config_entry = emulator.allocate(0x28)
    emulator.wd(selector + 0x10, 0x18)
    for factory in ("_nv005865rm", "_nv005866rm", "_nv005867rm"):
        emulator.call(factory, clock, selector)
    emulator.wq(gpu + 0x1EC0, config)
    emulator.wq(gpu + 0x2058, clock)
    emulator.wq(config + 0x8A78, config_entry)
    emulator.wd(clock + 0x7D8, 1)
    emulator.wd(scratch + 0xD8, 1 << 13)
    profile_objects = {0x414: scratch, 0x115: coefficients}
    emulator.install("_nv029329rm", lambda args: profile_objects[args[1]])
    for helper in ("_nv049598rm", "_nv049819rm", "_nv059509rm", "_nv047868rm", "_nv047869rm", "_nv046745rm"):
        emulator.install(helper, lambda args: 0)
    emulator.install("_nv059505rm", lambda args: 0x65)

    registers = native.copy()
    operations = []

    def write(args):
        address, value = args[2:4]
        assert address in registers
        operations.append((address, value))
        if emulate_device and address == 0x137000:
            # Lock is a read-only status bit.
            value &= ~(1 << 17)
        registers[address] = value
        return 0

    emulate_device = False
    pll_locks = coefficients_complete = False
    completion_n = 0x24
    lock_reads = []

    def read_register(address):
        value = registers[address]
        if emulate_device:
            if address == 0x137000 and value & 1:
                value = (value & ~(1 << 17)) | (int(pll_locks) << 17)
                lock_reads.append(value)
            if address == 0x1328A0 and registers[0x13701C] & (1 << 31):
                value = (0x01080F00 | completion_n) if coefficients_complete else 0
        return value

    emulator.install("_nv021029rm", lambda args: read_register(args[2]))
    emulator.install("_nv021381rm", write)
    emulator.install("_nv053907rm", lambda args: read_register(args[3]))

    gpio = emulator.allocate(0x1000)
    emulator.call("_nv006048rm", gpio, selector)
    pwm_read = emulator.q(gpio + 0x198)
    pwm_write = emulator.q(gpio + 0x1A0)
    assert emulator.function_at(pwm_read) == "_nv059252rm"
    assert emulator.function_at(pwm_write) == "_nv059259rm"
    emulator.install("_nv053912rm", lambda args: write((0, 0, *args[3:5])))
    pwm = readback["vbios_voltage_table"]
    target_uv = readback["snapshots"]["low"]["vbios_pwm_voltage_uv"]
    period = pwm["pwm_period"]
    duty = (target_uv - pwm["base_uv"]) * period // pwm["range_uv"]
    assert emulator.call(pwm_write, gpu, gpio, 4, period, duty) == 0
    assert operations == writes[0][:2], operations
    pwm_writes = operations.copy()
    operations.clear()
    pwm_out = emulator.allocate(16)
    assert emulator.call(pwm_read, gpu, gpio, 4, pwm_out, pwm_out + 4, pwm_out + 8) == 0
    assert emulator.d(pwm_out + 8) == 0
    assert emulator.call(pwm_write, gpu, gpio, 4, period + 1, duty + 1) == 0x10005
    # The device clears the pending bit between the captured write and readback.
    registers[0x20344] &= 0x7FFFFFFF
    assert emulator.call(pwm_read, gpu, gpio, 4, pwm_out, pwm_out + 4, pwm_out + 8) == 0
    assert (emulator.d(pwm_out), emulator.d(pwm_out + 4), emulator.d(pwm_out + 8)) == (period, duty, 1)
    assert emulator.call(pwm_write, gpu, gpio, 4, period, duty) == 0
    assert not operations

    rom = read_vbios_shadow()
    load_pll_limits(emulator, gpu, clock, rom)
    load_pll_profile(emulator, gpu, clock, scratch, coefficients, rom)
    calibration = readback["detector_calibration"]
    emulator.wd(scratch + 0xA8, calibration["reference_uv"])
    emulator.wd(scratch + 0xAC, calibration["step_uv"])
    emulator.wd(scratch + 0xB0, calibration["calibration_code"])
    emulator.wd(scratch + 0xB4, 1)
    emulator.install("_nv060683rm", lambda args:
                     pwm["base_uv"] + pwm["range_uv"] * (registers[0x20344] & 0xFFF) // period)

    # Model the enabled GPC detector entry used by the preparation branch.
    policy_list = emulator.allocate(0x200)
    policy = emulator.allocate(0x100)
    policy_lookup = emulator.allocate(0x10, fill=0xC3)
    policy_enabled = emulator.allocate(0x10, fill=0xC3)
    emulator.wq(clock + 0x14B8, policy_list)
    emulator.wq(policy_list + 0x38, policy_lookup)
    emulator.wd(policy_list + 0x170, 1)
    emulator.wd(policy + 0x34, 0xD)
    emulator.wq(policy + 0x78, policy_enabled)
    emulator.install(policy_lookup, lambda args: policy)
    emulator.install(policy_enabled, lambda args: 1)
    emulator.write(clock + 0x7D9, b"\x01")
    emulator.wd(scratch + 0xDC, 1 << 13)

    assert emulator.function_at(emulator.q(clock + 0x460)) == "_nv020843rm"
    assert emulator.call(emulator.q(clock + 0x460), gpu, clock, 0xB, 1, 0) == 0
    expected_enable = [pair for pair in writes[0] if pair[0] == 0x137000]
    assert operations == expected_enable, operations

    assert emulator.function_at(emulator.q(clock + 0x298)) == "_nv020670rm"
    lock_trials = {}
    for name, control, expected_status in (("ready", 0x30025, 0), ("expired", 0x10025, 0x65)):
        registers[0x137000] = control
        operations.clear()
        status = emulator.call(emulator.q(clock + 0x298), gpu, clock, 0xB)
        assert status == expected_status and not operations, (name, hex(status), operations)
        lock_trials[name] = {"control": hex(control), "status": hex(status)}

    mux = emulator.q(clock + 0x4D0)
    assert emulator.function_at(mux) == "_nv021384rm"
    assert emulator.function_at(emulator.q(clock + 0x608)) == "_nv020440rm"
    domain_request = emulator.allocate(0x100)
    emulator.wd(domain_request, 0xD)
    assert emulator.call(mux, gpu, clock, 0, domain_request, 0, 0, stack=(0,)) == 0
    mux_start = writes[0].index((0x137100, 1))
    assert operations == writes[0][mux_start:mux_start + 2], operations
    mux_writes = operations.copy()
    low = readback["snapshots"]["low"]
    solver = low["offline_solver"]
    target = solver["predictions_with_runtime_flags"]["0x12"]
    assert target == solver["prediction"]
    assert solver["matching_vbios_step"]["gpc_khz"] == 2_039_000
    assert low["vbios_pwm_voltage_uv"] == 1_050_000
    emulator.wd(clock + 0x1090, target["n"])
    emulator.wd(clock + 0x10A0, target["sdm"])
    emulator.wd(clock + 0x10C4, target["profile_scale"])
    coeff_start = writes[0].index((0x137004, 0x11408))
    coeff_end = writes[0].index((0x137100, 5))
    expected_coeff = writes[0][coeff_start + 1:coeff_end]
    divider = emulator.q(clock + 0x468)
    assert emulator.function_at(divider) == "_nv021380rm"
    divider_trials = {}
    for source, prior, expected in (
        ("native", native[0x137004], (0x137004, 0x11208)),
        ("guest", initial_states[0][0x137004], writes[0][coeff_start]),
    ):
        operations.clear()
        registers[0x137004] = prior
        assert emulator.call(divider, gpu, clock, 0xB, 1, 0) == 0
        assert operations == [expected], operations
        divider_trials[source] = {"before": hex(prior), "after": hex(expected[1])}

    trials = {}
    reports = []
    emulator.install("_nv046747rm", lambda args: reports.append(tuple(args[:2])) or 0)
    assert emulator.function_at(emulator.q(clock + 0x458)) == "_nv020373rm"
    for name, completion, expected_status in (("ready", 0x1080F24, 0), ("expired", 0, 0x65)):
        # Seed the measured post-mux state at the boundary of the stock writer.
        registers.update({
            0x137100: 1,
            0x137004: writes[0][coeff_start][1],
            0x13700C: initial_states[0][0x13700C],
            0x137010: initial_states[0][0x137010],
            0x137014: initial_states[0][0x137014],
            0x13701C: initial_states[0][0x13701C],
            0x1328A0: completion,
        })
        operations.clear()
        reports.clear()
        # Exercise the direct caller, including its error propagation.
        status = emulator.call(emulator.q(clock + 0x458), gpu, clock, 0, 0, 0)
        assert status == expected_status, (name, hex(status), operations)
        assert operations == expected_coeff, (name, operations, expected_coeff)
        assert reports == ([(0x65, 0x279)] if expected_status else []), reports
        trials[name] = {"status": hex(status), "writes": [[hex(a), hex(v)] for a, v in operations],
                        "caller_reports": [[hex(a), hex(v)] for a, v in reports]}
        if status == 0:
            operations.clear()
            assert emulator.call("_nv021383rm", gpu, clock, 2, domain_request, 0, 0, stack=(0,)) == 0
            assert operations == [writes[0][-1]], operations
            mux_writes.extend(operations)
    outer_trials = {}
    prep_trials = {}
    current_domain = emulator.allocate(0x100)
    current_pll = emulator.allocate(0x100)
    pll_record = emulator.allocate(0x100)
    for name, state, pll_locks, coefficients_complete in (
        ("guest", initial_states[0], True, True),
        ("native", native, True, True),
        ("native_no_lock", native, False, True),
        ("native_no_completion", native, True, False),
        # Further entry states (2026-12-10): which initial PLL values the stock caller accepts.
        ("native_latched_21408", {**native, 0x137004: 0x21408, 0x13701C: 0x41001C14, 0x137010: 0xE19}, True, True),
        ("native_latched_n_only", {**native, 0x137004: 0x21408, 0x13701C: 0x41001C14}, True, True),
        ("native_scale_only", {**native, 0x137010: 0xE19}, True, True),
        ("native_reentry_12408", {**native, 0x137004: 0x12408, 0x13701C: 0x41001F24, 0x137010: 0xE19, 0x13700C: 0x2000808}, True, True),
    ):
        registers.clear()
        registers.update(native)
        registers.update(state)
        operations.clear()
        reports.clear()
        lock_reads.clear()
        emulator.write(domain_request, bytes(0x100))
        emulator.write(pll_record, bytes(0x100))
        # GPC domain 0xd, PLL route 0x12, and graphics domain divisor 2.
        for offset, value in ((0, 0xD), (4, 0x12), (0x14, 2_039_000), (0x20, 2), (0x24, 2)):
            emulator.wd(domain_request + offset, value)
        coeff = state[0x137004]
        limits = state[0x13701C]
        # The first stage carries over the latched N and detector limits.
        for offset, value in (
            (0, 0xB), (4, 5), (8, 2_039_000),
            (0x3C, coeff & 0xFF), (0x40, (coeff >> 8) & 0xFF), (0x44, 1), (0x48, 4),
            (0x6C, limits & 0xFF), (0x70, (limits >> 8) & 0xFF),
            (0x74, target["profile_scale"]),
        ):
            emulator.wd(pll_record + offset, value)

        assert emulator.call(pwm_write, gpu, gpio, 4, period, duty) == 0
        assert operations == pwm_writes, (name, operations)
        registers[0x20344] &= 0x7FFFFFFF

        emulate_device = True
        status = emulator.call("_nv020801rm", gpu, clock, domain_request, pll_record,
                               current_domain, current_pll, stack=(1,))
        expected_status = 0 if coefficients_complete else 0x65
        assert status == expected_status, (name, hex(status), operations, reports)
        assert reports == ([] if coefficients_complete else [(0x65, 0x279), (0x65, 0x3E1)]), reports
        assert not lock_reads, (name, lock_reads)
        assert registers[0x137100] == 1, (name, operations)
        assert [address for address, _ in operations] == [address for address, _ in writes[0][:-1]]
        if name == "guest":
            assert operations == writes[0][:-1], (operations, writes[0][:-1])
        elif name == "native":
            native_writes = operations.copy()
        elif name.startswith("native_no_"):
            assert operations == native_writes, (name, operations, native_writes)
        if name in ("guest", "native"):
            prep = operations[len(pwm_writes):len(pwm_writes) + len(preparation[0])]
            prep_trials[name] = [[hex(a), hex(v)] for a, v in prep]
        outer_trials[name] = {
            "status": hex(status),
            "writes": [[hex(a), hex(v)] for a, v in operations],
            "post_enable_control_reads": [hex(value) for value in lock_reads],
            "caller_reports": [[hex(a), hex(v)] for a, v in reports],
            "final_mux": hex(registers[0x137100]),
        }
    # Try a separate recovery call from the native coefficient-timeout result.
    # The stock transition caller above does not run this sequence itself.
    operations.clear()
    assert emulator.call(mux, gpu, clock, 0, domain_request, current_domain, 1, stack=(0,)) == 0
    assert operations == [(0x137160, native[0x137160]), (0x137100, native[0x137100])], operations
    assert all(registers[address] == native[address] for address in (0x137160, 0x137100, 0x1371D0))
    assert emulator.call(emulator.q(clock + 0x460), gpu, clock, 0xB, 0, 0) == 0
    assert read_register(0x137000) & 0x20025 == 0
    assert registers[0x20344] == duty
    recovery = {
        "writes": [[hex(a), hex(v)] for a, v in operations],
        "final_mux": hex(registers[0x137100]),
        "fallback_source_and_divider": hex(registers[0x1371D0]),
        "final_pll_control": hex(registers[0x137000]),
        "final_pwm_duty": hex(registers[0x20344]),
    }

    # Retune to the board's pre-boost N, fractional divider and low scale
    # fields. First check the writer against the stock fallback trace with
    # the same detector limits, then replay the native trial's retained N.
    completion_n = 0x12
    emulator.wd(clock + 0x1090, completion_n)
    emulator.wd(clock + 0x10A0, 0)
    emulator.wd(clock + 0x10C4, 0x10)
    retune_trials = {}
    for name, coeff, sdm, scale, coefficients_complete in (
        ("stock_complete", 0x12708, 0x0200FDFD, 0x1910, True),
        ("native_complete", 0x12408, 0x02000808, 0x0E19, True),
        ("native_expired", 0x12408, 0x02000808, 0x0E19, False),
    ):
        registers.update({
            0x137000: 0x10025, 0x137004: coeff, 0x13700C: sdm, 0x137010: scale,
            0x137014: 0xE6001E00, 0x13701C: 0x41001F12,
            0x137100: 1, 0x1328A0: 0x01010000 | (coeff >> 8 & 0xFF),
        })
        operations.clear()
        reports.clear()
        status = emulator.call(emulator.q(clock + 0x458), gpu, clock, 0, 0, 0)
        assert status == (0 if coefficients_complete else 0x65), (name, status, operations)
        assert registers[0x13701C] == 0x41001F12 and registers[0x137100] == 1
        assert registers[0x137014] == 0xE6001E00
        assert (0x137004, 0x11208) in operations
        assert registers[0x13700C] == 0x02000000
        assert registers[0x137010] == (scale & ~0x7F) | 0x10
        if name == "stock_complete":
            with (TRACE_DIR / "clock-tree-events.tsv").open() as trace_file:
                expected = [
                    (int(row["offset"], 16), int(row["value"], 16))
                    for row in csv.DictReader(trace_file, delimiter="\t")
                    if 1560357 <= int(row["trace_line"]) <= 1560376
                    and row["operation"] == "write"
                ]
            assert len(expected) == 10 and operations == expected, (expected, operations)
        writer_operations = operations.copy()
        operations.clear()
        if coefficients_complete:
            assert emulator.call(divider, gpu, clock, 0xB, 2, 0) == 0
            assert operations == [(0x137004, 0x21208)], operations
        retune_trials[name] = {
            "status": hex(status),
            "writer_writes": [[hex(a), hex(v)] for a, v in writer_operations],
            "divider_writes": [[hex(a), hex(v)] for a, v in operations],
            "final_coefficient": hex(registers[0x137004]),
            "final_fractional_divider": hex(registers[0x13700C]),
            "final_detector_scale": hex(registers[0x137010]),
            "final_mux": hex(registers[0x137100]),
        }
    return {
        "capture_windows": {directory.name: [start, end]
                            for directory, start, _, _, _, _, end in evidence},
        "native_sample_count": len(native_samples),
        "native_and_guest_pre_enable_differences": differences,
        "matching_capture_writes": [[hex(a), hex(v)] for a, v in writes[0]],
        "offline_pwm_writes": [[hex(a), hex(v)] for a, v in pwm_writes],
        "offline_pwm_trials": {"settled_no_op": "0x0", "pending_period_and_duty_change": "0x10005"},
        "offline_preparation_trials": prep_trials,
        "offline_outer_caller": "_nv020801rm",
        "offline_outer_trials": outer_trials,
        "offline_native_recovery": recovery,
        "offline_fallback_retune": retune_trials,
        "offline_enable_writes": [[hex(a), hex(v)] for a, v in expected_enable],
        "offline_lock_helper_trials": lock_trials,
        "offline_mux_writes": [[hex(a), hex(v)] for a, v in mux_writes],
        "offline_post_mux_divider_trials": divider_trials,
        "offline_coefficient_caller": "_nv020373rm",
        "offline_coefficient_trials": trials,
        "solver": {"request_khz": 2_039_000, "source": solver["input_reference_source"],
                   "flags": "0x12", "result": target},
    }


def trace_readback(emulator):
    runtime_requests = [
        (int(rate), int(source), int(flags, 16))
        for rate, source, flags in re.findall(
            r"^GPC_SOLVE khz=(\d+) source=(\d+) flags=(0x[0-9a-f]+)$",
            (REQUEST_TRACE_DIR / "gdb.log").read_text(), re.MULTILINE)
    ]
    with (TRACE_DIR / "clock-tree-events.tsv").open() as trace_file:
        rows = {
            int(row["trace_line"]): (row["operation"], int(row["offset"], 16),
                                     int(row["value"], 16))
            for row in csv.DictReader(trace_file, delimiter="\t")
            if row["offset"]
        }
    assert rows[1503138] == ("read", 0x20340, 0x60)
    assert rows[1503146] == ("write", 0x20340, 0x60)
    assert rows[1503147] == ("write", 0x20344, 0x80000058)
    assert rows[1503387] == ("write", 0x137004, 0x12708)
    rom = read_vbios_shadow()
    voltage = read_vbios_voltage(rom)
    clock_steps = read_vbios_clock_steps(rom)
    post_pwm = []
    for offset, trace_line in ((0x96A7, 69510), (0x96B4, 69512)):
        opcode, register, mask, data = struct.unpack_from("<BIII", rom, offset)
        assert opcode == 0x6E
        operation, read_register, value = rows[trace_line]
        assert (operation, read_register) == ("read", register)
        expected = (value & mask) | data
        assert rows[trace_line + 1] == ("write", register, expected)
        post_pwm.append({"rom_offset": hex(offset), "register": hex(register),
                         "mask": hex(mask), "data": hex(data), "trace_line": trace_line,
                         "before": hex(value), "after": hex(expected)})
    voltage["post_pwm"] = post_pwm
    captured_period = rows[1503138][2]
    assert captured_period == rows[1503146][2] == rows[69511][2] == 0x60
    assert captured_period == 27_648_000 // voltage["nouveau_frequency_hz"]
    # The seven BAR0 accesses this check needs, excerpted from the stock QEMU trace
    # (the full trace also holds the board ROM and firmware uploads, so it is not
    # distributed).
    with (TRACE_DIR / "qemu-excerpt.tsv").open() as trace_file:
        excerpt = {int(row["trace_line"]): row["event"]
                   for row in csv.DictReader(trace_file, delimiter="\t")}
    parent_lines = {line: excerpt[line] for line in (69435, 69436, 70986)}
    calibration_reads = [excerpt[line] for line in range(329549, 329553)]
    parent_opcode, parent_register, parent_mask, parent_data = struct.unpack_from(
        "<BIII", rom, 0x94A5)
    assert (parent_opcode, parent_register) == (0x6E, 0x13718C)
    parent_before = int(parent_lines[69435].split(" = ")[1], 16)
    parent_after = (parent_before & parent_mask) | parent_data
    assert f":region0+{parent_register:#x}, {parent_after:#x}, 4)" in parent_lines[69436]
    assert f":region0+{parent_register:#x}, 4) = {parent_after:#x}" in parent_lines[70986]
    parent_strap = rows[69565]
    assert parent_strap == ("read", 0x101000, 0x8040009A)
    calibration_pairs = [
        tuple(int(field, 16) for field in re.search(
            r"region0\+0x([0-9a-f]+), 4\) = 0x([0-9a-f]+)$", line
        ).groups()) for line in calibration_reads
    ]
    assert calibration_pairs[0] == calibration_pairs[1]
    assert calibration_pairs[2] == calibration_pairs[3]
    (fuse_offset, fuse_word), (pll_offset, calibration_register) = calibration_pairs[::2]
    assert (fuse_offset, pll_offset) == (0x212AC, 0x137014)

    gpu = emulator.allocate(0x5000)
    clock = emulator.allocate(0x2000)
    selector = emulator.allocate(0x80)
    scratch = emulator.allocate(0x3000)
    coefficients = emulator.allocate(8)
    config = emulator.allocate(0x9000)
    fuse = emulator.allocate(0x300)
    fuse_cache = emulator.allocate(0x200)
    emulator.wd(selector + 0x10, 0x18)
    for factory in ("_nv005865rm", "_nv005866rm", "_nv005867rm"):
        emulator.call(factory, clock, selector)
    assert emulator.function_at(emulator.q(clock + 0x1A8)) == "_nv021022rm"
    assert emulator.function_at(emulator.q(clock + 0x388)) == "_nv020989rm"
    assert emulator.function_at(emulator.q(clock + 0x578)) == "_nv020453rm"
    assert emulator.function_at(emulator.q(clock + 0x5C0)) == "_nv019849rm"
    assert emulator.function_at(emulator.q(clock + 0x5E0)) == "_nv020658rm"
    emulator.call("_nv005974rm", fuse, selector)
    assert emulator.function_at(emulator.q(fuse + 0x118)) == "_nv029001rm"
    assert emulator.function_at(emulator.q(fuse + 0x100)) == "_nv029043rm"
    assert emulator.function_at(emulator.q(fuse + 0x168)) == "_nv029047rm"
    emulator.wq(gpu + 0x1E70, fuse_cache)
    emulator.wq(gpu + 0x1E78, fuse)
    emulator.wq(gpu + 0x1EC0, config)
    emulator.wq(config + 0x8A78, emulator.allocate(0x100))
    emulator.wq(gpu + 0x1F70, emulator.allocate(0x2000))
    emulator.wq(gpu + 0x2058, clock)
    emulator.wd(clock + 0x7D8, 1)
    crystal_hz = 27_000_000
    emulator.wd(clock + 0x1488, crystal_hz)
    emulator.wd(clock + 0x1498, 1 << 13)
    profile_objects = {0x414: scratch, 0x115: coefficients}
    emulator.install("_nv029329rm", lambda args: profile_objects[args[1]])
    emulator.install("_nv047868rm", lambda args: 0)
    emulator.install("_nv047869rm", lambda args: 0)

    limits = load_pll_limits(emulator, gpu, clock, rom)
    profile = load_pll_profile(emulator, gpu, clock, scratch, coefficients, rom)
    registers = {fuse_offset: fuse_word, pll_offset: calibration_register}
    calibration_reads = []

    def read(args):
        calibration_reads.append(args[3])
        return registers[args[3]]

    emulator.install("_nv053907rm", read)
    assert emulator.call("_nv019849rm", gpu, clock) == 0
    assert calibration_reads == [fuse_offset, pll_offset]
    replayed_calibration_offsets = [hex(offset) for offset in calibration_reads]
    reference_uv = emulator.d(scratch + 0xA8)
    step_uv = emulator.d(scratch + 0xAC)
    calibration_code = emulator.d(scratch + 0xB0)
    assert (reference_uv, step_uv, calibration_code) == (957_720, 9_754, 30)
    emulator.wd(scratch + 0xB4, 1)

    gpio = emulator.allocate(0x2000)
    voltage_object = emulator.allocate(0x200)
    voltage_device = emulator.allocate(0x928)
    emulator.call("_nv006048rm", gpio, selector)
    assert emulator.function_at(emulator.q(gpio + 0x198)) == "_nv059252rm"
    emulator.wq(gpu + 0x2078, gpio)
    voltage.update(replay_vbios_pwm_route(emulator, gpu, selector, rom))
    stock_frequency = replay_vbios_pwm_frequency(emulator, gpu, rom, voltage)
    registers[parent_register] = parent_after
    pwm_clock_reads = []

    def read_pwm_clock(args):
        pwm_clock_reads.append(args[2])
        return registers[args[2]]

    read_hook = emulator.install("_nv021029rm", read_pwm_clock)
    parent_rate = emulator.allocate(4)
    pwm_period = emulator.allocate(4)
    saved_domains = emulator.q(clock + 0x1498)
    emulator.wq(clock + 0x1498, saved_domains | (1 << 0x12))
    assert emulator.call("_nv021003rm", gpu, clock, 0x12, parent_rate, 0, 0) == 0
    assert emulator.call("_nv051645rm", gpu, emulator.q(gpu + 0x22E8),
                         voltage["pwm_channel"], stock_frequency, pwm_period) == 0
    emulator.wq(clock + 0x1498, saved_domains)
    emulator.cpu.hook_del(read_hook)
    emulator.handlers.pop("_nv021029rm")
    assert pwm_clock_reads == [parent_register, parent_register]
    assert emulator.d(parent_rate) == 108_000
    period = emulator.d(pwm_period)
    assert period == captured_period
    voltage["pwm_period"] = period
    voltage["stock_frequency_hz"] = stock_frequency
    voltage["stock_pwm_parent"] = {
        "clock_domain": "0x12",
        "rate_khz": emulator.d(parent_rate),
        "crystal_hz": crystal_hz,
        "bar0_offset": hex(parent_register),
        "post_rom_offset": "0x94a5",
        "post_trace_lines": [69435, 69436],
        "read_trace_line": 70986,
        "before": hex(parent_before),
        "after": hex(parent_after),
    }
    emulator.wq(voltage_device + 0x8A8, emulator.address_of("_nv016566rm"))
    emulator.wd(voltage_device + 0x908, voltage["pwm_channel"])
    # Model the positive-range stock table constructor from the captured ROM.
    # The stock reader and its GPIO dispatch run below with these entries.
    duties = range(0, period + 1, voltage["duty_step"])
    entries = []
    for duty in duties:
        uv = voltage["base_uv"] + voltage["range_uv"] * duty // period
        if voltage["min_uv"] <= uv <= voltage["max_uv"]:
            entries.append((duty, uv))
    assert duties[-1] == period and 0 < len(entries) <= 0x100
    emulator.wd(voltage_device + 0x60, len(entries))
    for index, (duty, uv) in enumerate(entries):
        entry = emulator.allocate(8)
        emulator.wd(entry, uv)
        emulator.wd(entry + 4, duty)
        emulator.wq(voltage_device + 0x68 + 8 * index, entry)
    emulator.write(voltage_object + 0x14A, b"\x01")
    get_device = emulator.allocate(0x10, fill=0xC3)
    emulator.install(get_device, lambda args: voltage_device)
    emulator.wq(voltage_object + 0x198, get_device)
    emulator.wq(gpu + 0x20E0, voltage_object)
    registers[0x20344] = 0x80000FFF
    assert emulator.call("_nv060683rm", gpu, voltage_object) == 0
    emulator.install("_nv021029rm", lambda args: registers[args[2]])
    emulator.wq(clock + 0x14B8, emulator.allocate(0x200))
    pll_request = emulator.allocate(0x88)
    actual_rate = emulator.allocate(4)
    results = {}
    for name, start, end, graphics_mhz, expected_step in (
        ("low", 1503006, 1503022, 1019, 9),
        ("high", 1522014, 1522029, 1124, 20),
    ):
        registers.clear()
        registers.update({offset: value for line, (op, offset, value) in rows.items()
                          if start <= line <= end and op == "read"})
        record = clock + 0x1050
        assert emulator.call("_nv020989rm", gpu, clock) == 0
        assert emulator.d(record) == 0xB
        n = emulator.d(record + 0x40)
        sdm = int.from_bytes(emulator.read(record + 0x50, 2), "little", signed=True)
        profile_scale = emulator.d(record + 0x74)
        expected_n = (registers[0x137004] >> 8) & 0xFF
        sdm_byte = registers[0x13700C] & 0xFF
        expected_sdm = (sdm_byte - 0x100 if sdm_byte >= 0x80 else sdm_byte) * 256
        assert (n, sdm, profile_scale) == (expected_n, expected_sdm, registers[0x137010] & 0x7F)
        expected_uv = 1_050_000 if name == "low" else 1_150_000
        pwm_voltage_uv = emulator.call("_nv060683rm", gpu, voltage_object)
        assert pwm_voltage_uv == expected_uv
        detector_step = emulator.d(record + 0x78)
        assert detector_step == expected_step, (name, detector_step)
        gpc_khz = emulator.d(record + 0xC)
        assert gpc_khz == emulator.call("_nv020663rm", gpu, clock, record)
        assert gpc_khz // 2000 == graphics_mhz, (name, gpc_khz)
        emulator.wd(record + 0x78, 0)
        base_khz = emulator.call("_nv020663rm", gpu, clock, record)
        emulator.wd(record + 0x78, detector_step)
        solver_scale = emulator.call("_nv020453rm", gpu, clock, 0, 0, 0)
        assert solver_scale == profile_scale, (name, solver_scale, profile_scale)
        source = emulator.d(record + 4)
        assert source == 5

        def solve(request_khz, flags=0x10):
            emulator.write(pll_request, bytes(0x88))
            emulator.wd(pll_request, 0xB)
            emulator.wd(pll_request + 4, source)
            emulator.wd(pll_request + 8, request_khz)
            emulator.wd(pll_request + 0x20, flags)
            emulator.wd(actual_rate, 0)
            status = emulator.call("_nv019860rm", gpu, clock, pll_request, actual_rate)
            return {
                "status": status,
                "m": emulator.d(pll_request + 0x3C),
                "n": emulator.d(pll_request + 0x40),
                "p": emulator.d(pll_request + 0x44),
                "sdm": int.from_bytes(emulator.read(pll_request + 0x50, 4), "little", signed=True),
                "calculated_khz": emulator.d(actual_rate),
                "profile_scale": emulator.d(pll_request + 0x74),
                "detector_step": emulator.d(pll_request + 0x78),
            }

        expected = {
            "status": 0,
            "m": registers[0x137004] & 0xFF,
            "n": n,
            "p": (registers[0x137004] >> 16) & 0x3F,
            "sdm": sdm,
            "calculated_khz": gpc_khz,
            "profile_scale": profile_scale,
            "detector_step": detector_step,
        }
        # Sweep requests around the observed rate to check whether the
        # captured tuple identifies a unique request.
        sweep_min = graphics_mhz * 2000 - 2000
        sweep_max = sweep_min + 5999
        matching_requests = [
            request_khz for request_khz in range(sweep_min, sweep_max + 1)
            if solve(request_khz) == expected
        ]
        assert matching_requests, name
        first, last = matching_requests[0], matching_requests[-1]
        assert sweep_min < first < last < sweep_max
        assert matching_requests == list(range(first, last + 1))
        matching_steps = [step for step in clock_steps["entries"]
                          if first <= step["gpc_khz"] <= last]
        assert len(matching_steps) == 1, (name, matching_steps)
        step = matching_steps[0]
        assert step["gpc_khz"] == (2_039_000 if name == "low" else 2_248_000)
        predicted = solve(step["gpc_khz"])
        assert predicted == expected, (name, predicted)
        observed_flags = dict.fromkeys(
            flags for rate, selector, flags in runtime_requests
            if rate == step["gpc_khz"] and selector == source
        )
        expected_flags = (0x12, 0xD6) if name == "low" else (0x56,)
        assert tuple(observed_flags) == expected_flags
        runtime_predictions = {hex(flags): solve(step["gpc_khz"], flags)
                               for flags in observed_flags}
        assert runtime_predictions[hex(expected_flags[0])] == expected
        neighbors = []
        for index in (step["index"] - 1, step["index"] + 1):
            other_step = clock_steps["entries"][index]
            other_result = solve(other_step["gpc_khz"])
            assert other_result["status"] == 0 and other_result != expected
            neighbors.append({"vbios_step": other_step, "prediction": other_result})
        results[name] = {
            "qemu_trace_lines": [start, end],
            "registers": {hex(offset): hex(value) for offset, value in registers.items()},
            "nvml_graphics_mhz": graphics_mhz,
            "gpc_khz_at_zero_detector_step": base_khz,
            "detector_step": detector_step,
            "gpc_khz": gpc_khz,
            "cached_n": n,
            "cached_sdm": sdm,
            "cached_profile_scale": profile_scale,
            "vbios_pwm_voltage_uv": pwm_voltage_uv,
            "offline_solver": {
                "scale_from_stock_initializer": solver_scale,
                "input_reference_source": source,
                "swept_request_khz_inclusive": [sweep_min, sweep_max],
                "matching_request_khz_inclusive": [first, last],
                "matching_vbios_step": step,
                "prediction": predicted,
                "predictions_with_runtime_flags": runtime_predictions,
                "neighboring_vbios_steps": neighbors,
            },
        }
    assert results["low"]["vbios_pwm_voltage_uv"] == 1_050_000
    assert results["high"]["vbios_pwm_voltage_uv"] == 1_150_000
    return {
        "vbios_voltage_table": voltage,
        "vbios_pll_limits": limits,
        "vbios_pll_profile": profile,
        "vbios_clock_steps": clock_steps,
        "detector_calibration": {
            "qemu_trace_lines": [329549, 329552],
            "fuse_selector": "0xff000025",
            "fuse_bar0_offset": hex(fuse_offset),
            "fuse_word": hex(fuse_word),
            "replayed_mmio_offsets": replayed_calibration_offsets,
            "calibration_register": hex(calibration_register),
            "calibration_code": calibration_code,
            "reference_uv": reference_uv,
            "step_uv": step_uv,
        },
        "pwm_voltage_readback": {
            "channel": 4,
            "duty_bar0_offset": "0x20344",
            "board_table_entries_seeded_in_fixture": len(entries),
            "unmapped_duty": "0xfff",
            "unmapped_duty_voltage_uv": 0,
        },
        "snapshots": results,
    }


def read_vbios_shadow():
    # Reassemble the board's shadow ROM from the captured little-endian DWORD reads.
    # Keep only the metadata needed here. The raw trace retains the ROM bytes.
    shadow_read = re.compile(
        rb"^vfio_region_read\s+\(0000:0a:00\.0:region0\+0x(3[0-3][0-9a-f]{4}), 4\) = 0x([0-9a-f]+)$"
    )
    # The board ROM is not distributed. Supply your own EVGA GTX 750 Ti (10de:1380,
    # 3842:3751) shadow ROM: NV_GM107_VBIOS=/path/to/rom. The captured board's ROM has
    # the SHA-256 below; a different ROM may give different PLL limits and PWM tables.
    del shadow_read
    rom = Path(os.environ["NV_GM107_VBIOS"]).read_bytes()
    if hashlib.sha256(rom).hexdigest() != CAPTURED_ROM_SHA256:
        print("note: NV_GM107_VBIOS differs from the captured board's ROM", file=sys.stderr)
    assert rom[:2] == b"\x55\xaa"
    assert sum(rom[:rom[2] * 512]) % 256 == 0
    pcir, = struct.unpack_from("<H", rom, 0x18)
    assert struct.unpack_from("<4sHH", rom, pcir) == (b"PCIR", 0x10DE, 0x1380)

    return rom


def vbios_bit_entry(rom, token):
    bit = rom.index(b"\xff\xb8BIT")
    entries = range(bit + 12, bit + 12 + rom[bit + 9] * rom[bit + 10], rom[bit + 9])
    entry = next(entry for entry in entries if rom[entry] == ord(token))
    _, version, size, offset = struct.unpack_from("<BBHH", rom, entry)
    return version, size, offset


def load_pll_limits(emulator, gpu, clock, rom):
    version, size, clock_bit = vbios_bit_entry(rom, "C")
    assert version == 1 and size >= 10
    limits_offset, = struct.unpack_from("<H", rom, clock_bit + 8)
    assert rom[limits_offset] == 0x40
    vbios = emulator.allocate(0x500)
    shadow = emulator.allocate(len(rom))
    emulator.write(shadow, rom)
    emulator.wq(vbios + 0x2E8, shadow)
    emulator.wd(vbios + 0x2F0, len(rom))
    emulator.wd(vbios + 0x36C, limits_offset)
    emulator.wq(gpu + 0x20C8, vbios)

    def read_bios(args):
        assert args[0] == vbios
        emulator.nested("_nv000068rm", (gpu, args[4], args[2], args[1], args[3]),
                        lambda result: result)

    def memset(args):
        emulator.write(args[0], bytes([args[1] & 0xFF]) * args[2])
        return args[0]

    emulator.install("_nv060179rm", read_bios)
    emulator.install("_nv052687rm", lambda args: emulator.allocate(args[0]))
    emulator.install("_nv052701rm", lambda args: 0)
    emulator.install("_nv052705rm", memset)
    emulator.call("_nv020544rm", clock)
    assert emulator.call("_nv000280rm", gpu) == 0
    assert emulator.q(clock + 0x868)
    values = {hex(index): emulator.call("_nv020419rm", clock, 0xB, index)
              for index in range(30)}
    assert [values[hex(i)] for i in (0, 2, 4, 6, 8, 10, 12, 14, 16, 17, 18, 19)] == [
        1_200_000, 2_404_000, 50_000, 110_000, 8, 8, 8, 255, 1, 63, 405_000, 405_000,
    ], values
    return {"table_offset": hex(limits_offset), "domain_0xb": values}


def load_pll_profile(emulator, gpu, clock, scratch, coefficients, rom):
    version, size, clock_bit = vbios_bit_entry(rom, "C")
    assert version == 1 and size >= 16
    profile_offset, = struct.unpack_from("<H", rom, clock_bit + 14)
    vbios = emulator.q(gpu + 0x20C8)
    header = emulator.allocate(0x30)
    assert emulator.call("_nv013085rm", vbios, header, scratch, profile_offset) == 0
    table_version = emulator.d(scratch + 0x14)
    assert table_version == 0x10 and emulator.read(scratch, 1) == b"\x01"
    # _nv000300rm sets bit 13 from header byte 4 on the legacy profile path.
    emulator.wd(scratch + 0xD8, 1 << 13)

    # Model a stock module load without registry overrides.
    registry_queries = []

    def missing_registry_value(args):
        name = emulator.read(args[1], 48).split(b"\0", 1)[0].decode("ascii")
        registry_queries.append(name)
        return 0x56

    emulator.install("_nv049786rm", missing_registry_value)
    assert emulator.call("_nv020658rm", gpu, clock) == 0
    assert emulator.read(scratch + 0xD4, 1) == b"\0"
    slope, intercept = struct.unpack("<ii", emulator.read(coefficients, 8))
    assert (slope, intercept) == (-946_000, 1_250_000)
    return {
        "table_offset": hex(profile_offset),
        "table_version": hex(table_version),
        "stock_slope": slope,
        "stock_intercept": intercept,
        "registry_queries_assumed_absent": registry_queries,
    }


def read_vbios_clock_steps(rom):
    # Nouveau's v0x10 CSTEP layout under the BIT P directory.
    version, size, power = vbios_bit_entry(rom, "P")
    assert version == 2 and size >= 0x38
    offset, = struct.unpack_from("<I", rom, power + 0x34)
    version, header, entry_size, count, step_size, step_count = rom[offset:offset + 6]
    assert version == 0x10 and header >= 6 and step_size >= 5
    step_base = offset + header + entry_size * count
    entries = []
    for index in range(step_count):
        entry = step_base + index * step_size
        frequency_mhz, _, _, voltage_index = struct.unpack_from("<HBBB", rom, entry)
        entries.append({"index": index, "rom_offset": hex(entry), "gpc_khz": frequency_mhz * 1000,
                        "voltage_index": voltage_index})
    return {"table_offset": hex(offset), "entries": entries}


def read_vbios_voltage(rom):
    version, size, power = vbios_bit_entry(rom, "P")
    assert version == 2 and size >= 0x10
    volt, = struct.unpack_from("<I", rom, power + 0x0C)
    assert rom[volt] == 0x50 and rom[volt + 1] >= 0x1A and rom[volt + 4] & 0xF == 3
    nouveau_frequency, = struct.unpack_from("<I", rom, volt + 0x05)
    min_uv, max_uv = (word & 0x1FFFFF for word in struct.unpack_from("<II", rom, volt + 0x0A))
    base, pwm_range = struct.unpack_from("<II", rom, volt + 0x12)
    assert base & 0x800000 == 0 and pwm_range & 0xFF800000 == 0
    return {
        "shadow_bytes": len(rom),
        "shadow_sha256": hashlib.sha256(rom).hexdigest(),
        "table_offset": hex(volt),
        "base_uv": base & 0xFFFFFF,
        "range_uv": pwm_range,
        "min_uv": min_uv,
        "max_uv": max_uv,
        "duty_step": (base >> 24) or 1,
        "nouveau_frequency_hz": nouveau_frequency // 1000,
    }


def replay_vbios_pwm_frequency(emulator, gpu, rom, voltage):
    table = int(voltage["table_offset"], 16)
    assert rom[table + 1] >= 0x1D
    shadow = emulator.allocate(len(rom))
    image = emulator.allocate(0x140)
    descriptor = emulator.allocate(0x10)
    fields = emulator.allocate(0x34)
    consumed = emulator.allocate(4)
    emulator.write(shadow, rom)
    emulator.wq(image + 0x130, shadow)
    emulator.wd(image + 0x138, len(rom))
    emulator.wq(gpu + 0x20D0, image)
    emulator.write(descriptor, b"6b5d1b1w\0")
    assert emulator.call("_nv000068rm", gpu, descriptor, table, fields, consumed) == 0
    assert emulator.d(consumed) == 0x1D
    assert emulator.d(fields + 4 * 4) & 0xF == 3
    frequency = emulator.d(fields + 4 * 6) & 0xFFFFFF
    assert frequency == 1_125_000
    assert emulator.d(fields + 4 * 7) & 0x1FFFFF == voltage["min_uv"]
    assert emulator.d(fields + 4 * 8) & 0x1FFFFF == voltage["max_uv"]
    assert emulator.d(fields + 4 * 9) & 0xFFFFFF == voltage["base_uv"]
    assert emulator.d(fields + 4 * 10) & 0xFFFFFF == voltage["range_uv"]
    return frequency


def replay_vbios_pwm_route(emulator, gpu, selector, rom):
    dcb, = struct.unpack_from("<H", rom, 0x36)
    assert rom[dcb] == 0x40 and rom[dcb + 6:dcb + 10] == b"\xcb\xbd\xdc\x4e"
    table, = struct.unpack_from("<H", rom, dcb + 10)
    version, header, count, stride = rom[table:table + 4]
    assert version == 0x41 and header >= 6 and stride >= 5
    records = [rom[offset:offset + stride]
               for offset in range(table + header, table + header + count * stride, stride)]
    record, = (record for record in records if record[1] == 0x81)
    pin, mode = record[0] & 0x3F, record[2]
    assert record[0] & 0x40 == 0 and record[3] & 0x80

    # Supply the initialized board-object boundaries for the stock DCB tag lookup.
    fixture = {"_nv049086rm": 0, "_nv005245rm": 0, "_nv000060rm": 1}
    hooks = [emulator.install(name, lambda args, value=value: value)
             for name, value in fixture.items()]
    try:
        tag = emulator.call("_nv059995rm", 0, 0, record[1])
    finally:
        for name, hook in zip(fixture, hooks):
            emulator.cpu.hook_del(hook)
            emulator.handlers.pop(name)
    assert tag == 0x78

    # Register the ROM pin and mode on an initialized primary GPIO controller.
    bios = emulator.allocate(0x4000)
    board_gpio = emulator.allocate(0x1000)
    emulator.wq(gpu + 0x20D8, bios)
    emulator.wq(gpu + 0x22E8, board_gpio)
    emulator.wd(bios + 0x330, 1)
    emulator.wd(bios + 0x25DC, count)
    emulator.write(bios + 0x399C, b"\x01")
    assert emulator.call("_nv030006rm", bios, 0, tag, pin, (record[4] >> 4) & 1,
                         (record[4] >> 5) & 1,
                         stack=((record[4] >> 6) & 1, (record[4] >> 7) & 1, 1)) == 0
    assert emulator.call("_nv029906rm", bios, pin, mode, record[3]) == 0
    emulator.call("_nv006028rm", board_gpio, selector)
    channel = emulator.call("_nv051580rm", gpu, board_gpio, tag)
    assert channel == 4
    return {
        "gpio_table_offset": hex(table),
        "gpio_vbios_tag": hex(record[1]),
        "gpio_internal_tag": hex(tag),
        "gpio_pin": pin,
        "gpio_mode": hex(mode),
        "gpio_route_callback": emulator.function_at(emulator.q(board_gpio + 0x1C8)),
        "pwm_channel": channel,
    }


if __name__ == "__main__":
    output = Path(__file__).resolve().parent
    emulator = Emulator()
    readback = trace_readback(Emulator())
    result = trace_first_pll_point(Emulator(), readback)
    (output / "stock-first-pll-point-entry-states.json").write_text(json.dumps(result, indent=2) + "\n")
