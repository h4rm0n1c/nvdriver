//! Manual corpus printer: NV_RS_MEMCLK_DIR, _STRAP, _MHZ and _CHIP=arch,impl.
use nv_rs_core::gpu::vbios_image::VbiosImage;
use nv_rs_core::gpu::vbios_memclk::plan;
use nv_rs_core::hardware::ChipTuple;
use std::process::Command;

#[test]
#[ignore = "manual VBIOS corpus; set NV_RS_MEMCLK_DIR, _STRAP, _MHZ and _CHIP=arch,impl"]
fn print_memory_clock_words() {
    let dir = std::env::var("NV_RS_MEMCLK_DIR").expect("NV_RS_MEMCLK_DIR");
    let strap: u32 = std::env::var("NV_RS_MEMCLK_STRAP")
        .expect("NV_RS_MEMCLK_STRAP")
        .parse()
        .unwrap();
    let mhz: u32 = std::env::var("NV_RS_MEMCLK_MHZ")
        .expect("NV_RS_MEMCLK_MHZ")
        .parse()
        .unwrap();
    let chip = std::env::var("NV_RS_MEMCLK_CHIP").expect("NV_RS_MEMCLK_CHIP=arch,impl");
    let (arch, imp) = chip.split_once(',').expect("arch,impl");
    let chip = ChipTuple {
        architecture: u32::from_str_radix(arch, 0).unwrap(),
        implementation: u32::from_str_radix(imp, 0).unwrap(),
        soc: 0,
    };
    for entry in std::fs::read_dir(dir).expect("read corpus directory") {
        let path = entry.unwrap().path();
        if !path.is_file() {
            continue;
        }
        let bytes = std::fs::read(&path).expect("read VBIOS");
        let digest = Command::new("sha256sum")
            .arg(&path)
            .output()
            .expect("sha256sum");
        let hash = String::from_utf8(digest.stdout).unwrap();
        let prefix = &hash[..16];
        let mut image = VbiosImage::open(
            |off| {
                let at = off as usize;
                bytes
                    .get(at..at.saturating_add(4))
                    .map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
            },
            false,
        )
        .and_then(VbiosImage::complete);
        print!("{prefix} {strap} {mhz}");
        match image
            .as_mut()
            .map_err(|e| format!("{e:?}"))
            .and_then(|i| plan(i, strap, mhz, chip).map_err(|e| format!("{e:?}")))
        {
            Ok(p) => {
                for r in &p.words[..usize::from(p.len)] {
                    print!(" {:x}:{:08x}:{:08x}", r.address, r.mask, r.value);
                }
            }
            Err(name) => print!(" refused {name}"),
        }
        println!();
    }
}
