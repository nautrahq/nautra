// SPDX-License-Identifier: Apache-2.0
// Builds c/ for Linux on arm64 and nothing elsewhere: the translator (ncpu.c, which
// takes in core.c and rewrite.c), the way into translated code and out of it
// (jit_tramp.S), the LFI verifier and the decoder it reads instructions with.

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed=c");
    let os = std::env::var("CARGO_CFG_TARGET_OS").unwrap_or_default();
    let arch = std::env::var("CARGO_CFG_TARGET_ARCH").unwrap_or_default();
    if os != "linux" || arch != "aarch64" {
        return;
    }
    cc::Build::new()
        .files(["c/ncpu.c", "c/jit_tramp.S", "c/lfi-verifier/verify.c"])
        .files(["classify.c", "decode.c", "encode.c", "format.c"].map(|file| format!("c/disarm/{file}")))
        .include("c")
        .include("c/lfi-verifier")
        .include("c/disarm")
        .define("ARCH_ARM64", None)
        .define("CTXREG_TP_OFFSET", "16")
        .flag_if_supported("-std=gnu11")
        .opt_level(2)
        .warnings(false)
        .compile("nautra_ncpu");
}
