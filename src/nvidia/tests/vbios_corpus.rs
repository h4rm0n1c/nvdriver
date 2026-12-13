//! Parser side of `tools/vbios_corpus_check.py`.
//!
//! The two corpus tests are `#[ignore]`d: they need VBIOS images that the repository does not
//! contain. The tool writes a list of image views (one `KEY PATH` pair per line), sets
//! `NV_RS_VBIOS_CORPUS_LIST` and `NV_RS_VBIOS_CORPUS_OUT`, and runs them with `--ignored`.
//! Each view is read at PROM offset 0, as the hardware window shows it. This file prints what
//! the parsers return; the comparison with independent references is in the tool.
use nv_rs_core::gpu::display_outputs::{
    read_prom_dcb_board_info_checked_into, BoardDisplayInfo, BoardOutputs,
};
use nv_rs_core::gpu::rom_bit::{
    find_bit_token, locate_validated, parse_bit_header, parse_bit_perf_ptrs, read_bit_token,
    BitTokenId,
};
use std::fmt::Write as _;
use std::panic::{catch_unwind, AssertUnwindSafe};

fn reader(img: &[u8]) -> impl FnMut(u32) -> Result<u32, ()> + '_ {
    move |off| {
        let o = off as usize;
        img.get(o..o.saturating_add(4))
            .map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
            .ok_or(())
    }
}

fn dcb_pointer(img: &[u8]) -> Option<u32> {
    if img.get(0..2) != Some(&[0x55, 0xaa]) {
        return None;
    }
    img.get(0x36..0x38)
        .map(|b| u32::from(u16::from_le_bytes([b[0], b[1]])))
}

fn dump_dcb(info: &BoardDisplayInfo, s: &mut String) {
    let n = info.outputs.output_count();
    let _ = write!(
        s,
        "\"count\":{},\"conns\":{},\"ccb_present\":{},\"supported_mask\":{},\"ddc_mask\":{},\"boot_mask\":{},\"outputs\":[",
        n,
        info.outputs.connector_count(),
        info.ccb_present,
        info.supported_display_mask(),
        info.ddc_display_mask(),
        info.boot_display_mask()
    );
    for i in 0..n {
        let Some(o) = info.outputs.get(i) else { break };
        let e = o.entry;
        let (ct, cl, hp) = match o.connector {
            Some(c) => (
                i32::from(c.connector_type),
                i32::from(c.location),
                i32::from(c.hotplug_mask),
            ),
            None => (-1, -1, -1),
        };
        let pm = info.pmgr_i2c_port_for_output(i).map_or(-1, i32::from);
        let ax = info.aux_port_for_output(i).map_or(-1, i32::from);
        let _ = write!(
            s,
            "{}{{\"type\":{},\"i2c\":{},\"heads\":{},\"conn\":{},\"bus\":{},\"loc\":{},\"or\":{},\"links\":{},\"ctype\":{},\"cloc\":{},\"chp\":{},\"pmgr\":{},\"aux\":{}}}",
            if i == 0 { "" } else { "," },
            e.dev_type, e.i2c_port, e.head_mask, e.connector_index, e.bus, e.location,
            e.or_mask, e.sor_link_mask, ct, cl, hp, pm, ax
        );
    }
    s.push_str("],\"ccb\":[");
    let mut first = true;
    for (i, p) in info.i2c_ports.iter().enumerate() {
        if let Some(p) = p {
            let _ = write!(
                s,
                "{}{{\"idx\":{},\"raw\":{},\"pmgr\":{},\"aux\":{},\"khz\":{}}}",
                if first { "" } else { "," },
                i,
                p.raw,
                p.pmgr_i2c_port().map_or(-1, i32::from),
                p.aux_port().map_or(-1, i32::from),
                p.speed_khz
            );
            first = false;
        }
    }
    s.push(']');
}

fn dump_bit(img: &[u8], s: &mut String) {
    let Some(off) = locate_validated(img) else {
        s.push_str("\"offset\":null");
        return;
    };
    let _ = write!(s, "\"offset\":{off},\"tokens\":[");
    let off = off as u32;
    if let Ok(hdr) = parse_bit_header(img, off) {
        for i in 0..usize::from(hdr.token_entries) {
            let Ok(t) = read_bit_token(img, off, &hdr, i) else {
                break;
            };
            let _ = write!(
                s,
                "{}[{},{},{},{}]",
                if i == 0 { "" } else { "," },
                t.id,
                t.data_version,
                t.data_size,
                t.data_ptr
            );
        }
    }
    s.push(']');
    if let Ok(Some(tok)) = find_bit_token(img, off, BitTokenId::Perf) {
        match parse_bit_perf_ptrs(img, &tok) {
            Ok(p) => {
                let _ = write!(
                    s,
                    ",\"perf\":{{\"perf\":{},\"memory_clock\":{},\"voltage\":{},\"thermal\":{},\"power_sensors\":{},\"power_capping\":{}}}",
                    p.perf_table_ptr, p.memory_clock_table_ptr, p.voltage_table_ptr,
                    p.thermal_table_ptr, p.power_sensors_ptr, p.power_capping_ptr
                );
            }
            Err(e) => {
                let _ = write!(s, ",\"perf\":{{\"err\":{}}}", e.0);
            }
        }
    }
}

/// One JSON object (without the key) describing what the parsers return for `img`.
fn describe(img: &[u8]) -> String {
    let mut s = String::from("\"dcb\":{");
    let mut info = Box::new(BoardDisplayInfo::empty());
    match catch_unwind(AssertUnwindSafe(|| {
        read_prom_dcb_board_info_checked_into(&mut info, reader(img))
    })) {
        Ok(ok) => {
            let _ = write!(s, "\"ok\":{ok},");
            dump_dcb(&info, &mut s);
        }
        Err(_) => s.push_str("\"ok\":\"PANIC\""),
    }
    s.push_str("},\"enum\":");
    match dcb_pointer(img) {
        None => s.push_str("null"),
        Some(dcb) => match catch_unwind(AssertUnwindSafe(|| BoardOutputs::enumerate(img, dcb))) {
            Ok(Ok(b)) => {
                let same = b.output_count() == info.outputs.output_count()
                    && (0..b.output_count()).all(|i| {
                        let (x, y) = (info.outputs.get(i), b.get(i));
                        x.map(|o| o.entry) == y.map(|o| o.entry)
                            && x.map(|o| o.connector) == y.map(|o| o.connector)
                    });
                let _ = write!(s, "{{\"count\":{},\"same\":{same}}}", b.output_count());
            }
            Ok(Err(e)) => {
                let _ = write!(s, "{{\"err\":{}}}", e.0);
            }
            Err(_) => s.push_str("\"PANIC\""),
        },
    }
    s.push_str(",\"bit\":{");
    let mut b = String::new();
    match catch_unwind(AssertUnwindSafe(|| dump_bit(img, &mut b))) {
        Ok(()) => s.push_str(&b),
        Err(_) => s.push_str("\"offset\":\"PANIC\""),
    }
    s.push('}');
    s
}

/// Calls every parser and accessor on `img` and discards the results.
fn exercise(img: &[u8]) {
    let mut info = Box::new(BoardDisplayInfo::empty());
    if read_prom_dcb_board_info_checked_into(&mut info, reader(img)) {
        let _ = (
            info.ddc_display_mask(),
            info.supported_display_mask(),
            info.aux_port_mask(),
            info.boot_display_mask(),
        );
        for i in 0..info.outputs.output_count() {
            let _ = (
                info.or_protocol_for_output(i),
                info.pad_link_for_output(i),
                info.hpd_gpio_for_output(i),
                info.pmgr_i2c_port_for_output(i),
                info.aux_port_for_output(i),
                info.dpy_mask_for_aux_port(i as u8),
            );
        }
    }
    if let Some(dcb) = dcb_pointer(img) {
        let _ = BoardOutputs::enumerate(img, dcb);
    }
    let mut sink = String::new();
    dump_bit(img, &mut sink);
}

fn env_u64(name: &str, default: u64) -> u64 {
    std::env::var(name).ok().map_or(default, |v| {
        let v = v.trim();
        match v.strip_prefix("0x") {
            Some(h) => u64::from_str_radix(h, 16).expect("hex value"),
            None => v.parse().expect("decimal value"),
        }
    })
}

fn corpus_views() -> Option<Vec<(String, String)>> {
    let list = std::env::var("NV_RS_VBIOS_CORPUS_LIST").ok()?;
    let text = std::fs::read_to_string(list).expect("read NV_RS_VBIOS_CORPUS_LIST");
    Some(
        text.lines()
            .filter_map(|l| l.split_once(' '))
            .map(|(k, p)| (k.to_owned(), p.to_owned()))
            .collect(),
    )
}

#[test]
#[ignore = "needs NV_RS_VBIOS_CORPUS_LIST (run through tools/vbios_corpus_check.py)"]
fn vbios_corpus() {
    let views = corpus_views().expect("NV_RS_VBIOS_CORPUS_LIST not set");
    let out = std::env::var("NV_RS_VBIOS_CORPUS_OUT").expect("NV_RS_VBIOS_CORPUS_OUT not set");
    let mut text = String::new();
    for (key, path) in views {
        let img = std::fs::read(&path).expect("read view");
        let _ = writeln!(text, "{{\"key\":\"{key}\",{}}}", describe(&img));
    }
    std::fs::write(out, text).expect("write NV_RS_VBIOS_CORPUS_OUT");
}

/// Byte changes and truncations after the DCB pointer (the scheme of the #1426 corpus check)
/// and in the BIT directory. xorshift64 with `NV_RS_VBIOS_CORPUS_SEED`, so a run repeats.
#[test]
#[ignore = "needs NV_RS_VBIOS_CORPUS_LIST (run through tools/vbios_corpus_check.py)"]
fn vbios_corpus_mutations() {
    let views = corpus_views().expect("NV_RS_VBIOS_CORPUS_LIST not set");
    let out =
        std::env::var("NV_RS_VBIOS_CORPUS_FUZZ_OUT").expect("NV_RS_VBIOS_CORPUS_FUZZ_OUT not set");
    let mut seed = env_u64("NV_RS_VBIOS_CORPUS_SEED", 0x1426);
    let per_image = env_u64("NV_RS_VBIOS_CORPUS_MUTATIONS", 3000);
    let mut rnd = move || {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        seed
    };
    let (mut runs, mut panics) = ([0u64; 2], String::new());
    for (key, path) in views {
        let img = std::fs::read(&path).expect("read view");
        let regions = [
            dcb_pointer(&img).map(|d| d as usize),
            locate_validated(&img),
        ];
        for (r, base) in regions.into_iter().enumerate() {
            let Some(base) = base else { continue };
            for n in 0..per_image {
                let mut m = img.clone();
                if n % 10 == 0 {
                    let cut = base + (rnd() as usize % 0x400);
                    m.truncate(cut.min(m.len()));
                } else {
                    for _ in 0..1 + rnd() as usize % 4 {
                        let o = base + (rnd() as usize % 0x300);
                        if o < m.len() {
                            m[o] = rnd() as u8;
                        }
                    }
                }
                runs[r] += 1;
                if catch_unwind(AssertUnwindSafe(|| exercise(&m))).is_err() {
                    let _ = write!(
                        panics,
                        "{}\"{key} {} {n}\"",
                        if panics.is_empty() { "" } else { "," },
                        ["dcb", "bit"][r]
                    );
                }
            }
        }
    }
    std::fs::write(
        out,
        format!(
            "{{\"runs\":[{},{}],\"panics\":[{panics}]}}\n",
            runs[0], runs[1]
        ),
    )
    .expect("write NV_RS_VBIOS_CORPUS_FUZZ_OUT");
}

/// The harness itself on inputs that need no corpus: nothing, a header without tables, and
/// an image whose DCB and BIT pointers lead outside it.
#[test]
fn harness_describes_synthetic_inputs() {
    let empty = describe(&[]);
    assert!(empty.contains("\"enum\":null"), "{empty}");
    assert!(empty.contains("\"offset\":null"), "{empty}");
    let mut img = vec![0u8; 0x200];
    img[0] = 0x55;
    img[1] = 0xaa;
    img[0x36..0x38].copy_from_slice(&0x1f0u16.to_le_bytes());
    let bit = [0xff, 0xb8, b'B', b'I', b'T', 0, 0, 1, 12, 6, 1, 0];
    img[0x100..0x10c].copy_from_slice(&bit);
    let sum = bit.iter().fold(0u8, |a, &b| a.wrapping_add(b));
    img[0x10b] = 0u8.wrapping_sub(sum);
    img[0x10c..0x112].copy_from_slice(&[b'P', 2, 0x68, 0, 0xf0, 0x01]);
    let d = describe(&img);
    assert!(
        d.contains("\"offset\":256,\"tokens\":[[80,2,104,496]]"),
        "{d}"
    );
    assert!(d.contains("\"perf\":{\"err\":55}"), "{d}");
    exercise(&img);
    img.truncate(0x1f4);
    exercise(&img);
}
