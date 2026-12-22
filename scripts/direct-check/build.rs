// SPDX-License-Identifier: Apache-2.0
// Compiles oracle.c with the LFI verifier and its decoder from the checkout LFI_VERIFIER
// names (https://github.com/lfi-project/lfi-verifier, built once with meson so that the
// decoder's tables exist under build/).

fn main() {
    println!("cargo:rerun-if-changed=oracle.c");
    println!("cargo:rerun-if-env-changed=LFI_VERIFIER");
    let at = std::env::var("LFI_VERIFIER").expect("LFI_VERIFIER: a built checkout of lfi-verifier");
    let disarm = format!("{at}/subprojects/disarm");
    // The prototype's C, where NAUTRA_PROBE names the folder it is in: only the
    // comparisons with it need it.
    println!("cargo:rerun-if-changed=rewrite_c.c");
    println!("cargo:rerun-if-changed=translate_c.c");
    println!("cargo:rerun-if-env-changed=NAUTRA_PROBE");
    println!("cargo:rustc-check-cfg=cfg(probe)");
    let probe = std::env::var("NAUTRA_PROBE").ok();
    let mut build = cc::Build::new();
    if let Some(probe) = &probe {
        println!("cargo:rustc-cfg=probe");
        println!("cargo:rerun-if-changed={probe}/core.c");
        println!("cargo:rerun-if-changed={probe}/rewrite.c");
        build.file("rewrite_c.c").file("translate_c.c").include(probe);
    }
    build
        .file("oracle.c")
        .files(["classify.c", "decode.c", "encode.c", "format.c"].map(|file| format!("{disarm}/{file}")))
        .include(format!("{at}/src/arm64"))
        .include(format!("{at}/src/include"))
        .include(&disarm)
        .include(format!("{at}/build/subprojects/disarm"))
        .define("CTXREG_TP_OFFSET", "16")
        .define("NDEBUG", None)
        .flag_if_supported("-std=gnu11")
        .opt_level(3)
        .warnings(false)
        .compile("oracle");
}
