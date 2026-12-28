// SPDX-License-Identifier: Apache-2.0
//! class: A — wasmtime/WASI host plumbing. Judgment still here: the run request read into network rules and ranges, the listen and UDP notices, refusal and ending wording (steps 5 to 7).
//! The engine: one WebAssembly workload run under exactly the grants it was
//! given. Everything that decides *what* a run may do lives in Almide; this
//! file applies a finished request to wasmtime and reports how the run ended.
//!
//! A request is one JSON document (see `src/engine.almd`). A guest starts with
//! no arguments beyond its own, an empty environment, a closed stdin, no
//! directory and no network; each field of the request opens one thing.

use std::collections::HashMap;
use std::future::Future;
use std::net::{IpAddr, SocketAddr};
use std::sync::{Arc, LazyLock, Mutex};
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use wasmtime::component::{Component, Linker as ComponentLinker, ResourceTable};
use wasmtime::{Config, Engine, Error, Linker, Module, Store, StoreLimitsBuilder, Trap, UpdateDeadline};
use wasmtime_wasi::p1::WasiP1Ctx;
use wasmtime_wasi::p2::pipe::{MemoryInputPipe, MemoryOutputPipe};
use wasmtime_wasi::sockets::SocketAddrUse;
use wasmtime_wasi::{FsPerms, I32Exit, WasiCtx, WasiCtxBuilder, WasiCtxView, WasiView};
use wasmtime_wasi_http::{WasiHttpCtx, WasiHttpCtxView, WasiHttpView};

use journal::Journal;
use lookup::Lookups;
use outbound::{Audit, Outbound};
use tools::Tools;

#[path = "engine/auth.rs"]
mod auth;
#[path = "engine/init.rs"]
mod init;
#[path = "engine/invoke.rs"]
mod invoke;
#[path = "engine/compiled.rs"]
mod compiled;
#[path = "engine/files.rs"]
mod files;
#[path = "engine/scrub.rs"]
mod scrub;
#[path = "engine/basic.rs"]
mod basic;
#[path = "engine/journal.rs"]
mod journal;
#[path = "engine/gate.rs"]
mod gate;
#[path = "engine/lookup.rs"]
mod lookup;
#[path = "engine/native.rs"]
mod native;
#[path = "engine/pipes.rs"]
mod pipes;
#[path = "engine/ports.rs"]
mod ports;
#[path = "engine/only.rs"]
mod only;
#[path = "engine/outbound.rs"]
mod outbound;
#[path = "engine/resolve.rs"]
mod resolve;
#[path = "engine/sealed.rs"]
mod sealed;
#[path = "engine/serve.rs"]
mod serve;
#[path = "engine/site.rs"]
mod site;
#[path = "engine/hints.rs"]
mod hints;
#[path = "engine/tools.rs"]
mod tools;
#[path = "engine/trees.rs"]
mod trees;
#[path = "engine/pack.rs"]
mod pack;
#[path = "engine/translated.rs"]
mod translated;
#[path = "engine/kernel_input.rs"]
mod kernel_input;
#[path = "engine/kernel_signals.rs"]
mod kernel_signals;
#[path = "engine/beneath.rs"]
mod beneath;
#[path = "engine/in_place.rs"]
mod in_place;
#[path = "engine/kernel_files.rs"]
mod kernel_files;
#[path = "engine/kernel_layers.rs"]
mod kernel_layers;
#[path = "engine/kernel_memory.rs"]
mod kernel_memory;
#[path = "engine/kernel_net.rs"]
mod kernel_net;

mod usage;

pub use init::nt_init;
pub use serve::nt_serve;

/// A statically linked build (the Linux releases, against musl) allocates
/// with mimalloc. Compiling a guest is many small allocations from several
/// threads at once, and with musl's own allocator a run of a 51 KB guest
/// took 48 ms where it takes 27 ms with this one and 23 ms linked against
/// glibc.
#[cfg(target_env = "musl")]
#[global_allocator]
static ALLOCATOR: mimalloc::MiMalloc = mimalloc::MiMalloc;

/// Where the kernel backs memory with transparent huge pages unasked (THP
/// `always`, the default of Debian and others), each thread's first small
/// allocations from mimalloc fault in a whole 2 MiB page, so a nautra that
/// only waits held 45 to 65 MiB of its own memory. With huge pages off for
/// the process it holds about 7 MiB, and starts and computes as fast. This
/// runs before `main`, before anything allocates. `MIMALLOC_ALLOW_THP`, when
/// set, still decides, as mimalloc itself reads it. The setting is inherited
/// by the native commands nautra starts.
#[cfg(target_env = "musl")]
#[used]
#[unsafe(link_section = ".init_array")]
static NO_HUGE_PAGES: extern "C" fn() = {
    extern "C" fn small_pages_only() {
        const PR_SET_THP_DISABLE: std::ffi::c_int = 41;
        unsafe extern "C" {
            fn prctl(option: std::ffi::c_int, ...) -> std::ffi::c_int;
            fn getenv(name: *const std::ffi::c_char) -> *mut std::ffi::c_char;
        }
        unsafe {
            if getenv(c"MIMALLOC_ALLOW_THP".as_ptr()).is_null() {
                prctl(PR_SET_THP_DISABLE, 1 as std::ffi::c_ulong, 0 as std::ffi::c_ulong, 0 as std::ffi::c_ulong, 0 as std::ffi::c_ulong);
            }
        }
    }
    small_pages_only
};

/// Exit codes for runs that did not end by the guest's own choice, after the
/// conventions container users already know: 124 for a deadline, 125 for a
/// run the engine refused or could not start, 137 for a resource ceiling.
const EXIT_TIMEOUT: i64 = 124;
const EXIT_REFUSED: i64 = 125;
/// The guest ended well, and a finish check did not accept its work.
const EXIT_NOT_ACCEPTED: i64 = 4;
/// A replayed or resumed run that did not follow its record.
const EXIT_LEFT_RECORD: i64 = 3;
const EXIT_TRAPPED: i64 = 134;
const EXIT_CEILING: i64 = 137;

/// Runs one workload to completion with this process's stdout and stderr.
/// Returns `{"exit_code": N}`, with `"error"` beside it when the run ended
/// for a reason the guest did not choose.
pub fn nt_run(request_json: &str) -> String {
    let outcome = match serde_json::from_str::<Value>(request_json) {
        Ok(request) => run(&request),
        Err(error) => refused(format!("malformed run request: {error}")),
    };
    outcome.to_string()
}

/// Copies, lists, compares or changes a directory (`trees.rs`).
pub fn nt_tree(request_json: &str) -> String {
    let request = serde_json::from_str(request_json).unwrap_or_default();
    trees::answer(&request).to_string()
}

pub fn nt_bundle(request: &str) -> String {
    let words: Vec<&str> = request.split('\n').collect();
    let (Some(dir), Some(fuel), Some(epoch)) = (words.first(), words.get(1), words.get(2)) else { return "usage".into() };
    unsafe {
        libc::nice(10);
    }
    match Engine::new(&config_for(*fuel == "1", *epoch == "1", true)) {
        Ok(engine) => {
            for dir in translated::kept_at(std::path::Path::new(dir)) {
                translated::build_bundles(&dir, &engine);
            }
            String::new()
        }
        Err(error) => error.to_string(),
    }
}

/// Writes what was translated under one directory to one file (`pack.rs`).
pub fn nt_pack(request: &str) -> String {
    let Some((from, to)) = request.split_once('\n') else { return "usage".into() };
    match pack::write(from.as_ref(), to.as_ref(), &translated::own_dirs(KERNEL, KERNEL_WIDE), translated::unit_of) {
        Ok(()) => String::new(),
        Err(error) => error.to_string(),
    }
}

/// Reads such a file into a directory: `found`, `none` when it has nothing for
/// this program's kernels, or why it cannot be read.
pub fn nt_unpack(request: &str) -> String {
    let Some((from, to)) = request.split_once('\n') else { return "usage".into() };
    match pack::read(from.as_ref(), to.as_ref(), &translated::own_dirs(KERNEL, KERNEL_WIDE), translated::unit_of) {
        Ok(true) => "found".into(),
        Ok(false) => "none".into(),
        Err(why) => why,
    }
}

/// Compiles the kernel for runs of one kind and keeps it in a directory, so that
/// the first of them does not.
pub fn nt_compile_kernel(request: &str) -> String {
    let words: Vec<&str> = request.split('\n').collect();
    let (Some(dir), Some(fuel), Some(epoch)) = (words.first(), words.get(1), words.get(2)) else { return "usage".into() };
    let made = Engine::new(&config_for(*fuel == "1", *epoch == "1", true)).and_then(|engine| compiled::code::<Module>(Some(dir.as_ref()), &engine, KERNEL));
    made.map_or_else(|error| error.to_string(), |_| String::new())
}

pub fn nt_seed(request: &str) -> String {
    let words: Vec<&str> = request.split('\n').collect();
    let (Some(from), Some(to), Some(mark)) = (words.first(), words.get(1), words.get(2)) else { return "usage".into() };
    translated::seed_later(from.into(), to.into(), mark.into());
    String::new()
}

static KERNEL: &[u8] = include_bytes!("engine/kernel.wasm");
/// The same kernel with its guests' frames in a memory of their own, for a guest
/// that may have more than the other can hold (2 GiB). It is a few percent
/// slower, and is compiled on the machine when it is first asked for.
static KERNEL_WIDE: &[u8] = include_bytes!("engine/kernel-wide.wasm");
static KERNEL_CODE: &[u8] = include_bytes!("engine/kernel.cwasm");
/// The kernel compiled for runs with a deadline, which is other code. Compiling
/// it takes nearly 2 GB, more than many a container has.
static KERNEL_DEADLINE_CODE: &[u8] = include_bytes!("engine/kernel-deadline.cwasm");

fn kernel_code(engine: &Engine, bytes: &[u8]) -> Option<Module> {
    if bytes != KERNEL {
        return None;
    }
    let own = ring::digest::digest(&ring::digest::SHA256, KERNEL);
    // wasmtime takes only what was compiled for this engine's settings.
    [KERNEL_CODE, KERNEL_DEADLINE_CODE].into_iter().find_map(|made| {
        let (digest, code) = (made.get(..32)?, made.get(32..)?);
        if code.is_empty() || digest != own.as_ref() {
            return None;
        }
        unsafe { Module::deserialize(engine, code) }.ok()
    })
}

pub fn nt_kernel_code(request: &str) -> String {
    let (out, deadline) = request.split_once('\n').map_or((request, false), |(out, kind)| (out, kind == "deadline"));
    let mut config = config_for(false, deadline, true);
    if !cfg!(target_os = "macos") {
        let abi = if cfg!(target_env = "musl") { "musl" } else { "gnu" };
        if let Err(error) = config.target(&format!("{}-unknown-linux-{abi}", std::env::consts::ARCH)) {
            return error.to_string();
        }
        let features: &[&str] = if cfg!(target_arch = "x86_64") {
            &["has_sse3", "has_ssse3", "has_sse41", "has_sse42", "has_popcnt", "has_avx", "has_avx2", "has_fma", "has_bmi1", "has_bmi2", "has_lzcnt"]
        } else {
            &["has_lse"]
        };
        for feature in features {
            unsafe {
                config.cranelift_flag_enable(feature);
            }
        }
    }
    let made = Engine::new(&config).and_then(|engine| engine.precompile_module(KERNEL));
    match made {
        Ok(code) => {
            let mut data = ring::digest::digest(&ring::digest::SHA256, KERNEL).as_ref().to_vec();
            data.extend_from_slice(&code);
            match std::fs::write(out, data) {
                Ok(()) => String::new(),
                Err(error) => error.to_string(),
            }
        }
        Err(error) => error.to_string(),
    }
}

/// What `nautra web` puts in a site beside the image: the page, and the kernel it runs.
pub fn nt_site(dir: &str) -> String {
    match site::write(dir, KERNEL) {
        Ok(()) => String::new(),
        Err(error) => error.to_string(),
    }
}

pub fn nt_kernel(dir: &str) -> String {
    kept_kernel(dir, KERNEL)
}

pub fn nt_kernel_wide(dir: &str) -> String {
    kept_kernel(dir, KERNEL_WIDE)
}

/// Where a kernel this program carries is kept as a file, written there now if
/// it is not. The empty string when it cannot be.
fn kept_kernel(dir: &str, kernel: &[u8]) -> String {
    let digest: String = ring::digest::digest(&ring::digest::SHA256, kernel).as_ref()[..8].iter().map(|byte| format!("{byte:02x}")).collect();
    let made = std::path::Path::new(dir).join(format!("kernel-{digest}.wasm"));
    if made.is_file() {
        return made.to_string_lossy().into_owned();
    }
    let scratch = std::path::Path::new(dir).join(format!("kernel-{digest}.wasm.tmp-{}", std::process::id()));
    let written = std::fs::create_dir_all(dir).and_then(|_| std::fs::write(&scratch, kernel)).and_then(|_| std::fs::rename(&scratch, &made));
    match written {
        Ok(()) => made.to_string_lossy().into_owned(),
        Err(_) => {
            let _ = std::fs::remove_file(&scratch);
            String::new()
        }
    }
}

pub fn nt_machine(_: &str) -> String {
    format!("{}-{}", std::env::consts::OS, std::env::consts::ARCH)
}

/// Makes a file a program of the user's alone. The empty string when it is
/// one, else what went wrong.
pub fn nt_make_program(path: &str) -> String {
    #[cfg(unix)]
    let permissions = std::os::unix::fs::PermissionsExt::from_mode(0o700);
    #[cfg(unix)]
    return std::fs::set_permissions(path, permissions).err().map_or_else(String::new, |error| error.to_string());
    #[cfg(not(unix))]
    format!("{path} cannot be made a program on this system")
}

/// A component is a core module with one more layer; the header tells them
/// apart. After the magic come a 16-bit version (0x000d for components) and a
/// 16-bit layer (1 = component).
fn is_component(bytes: &[u8]) -> bool {
    bytes.len() >= 8 && bytes[..4] == *b" asm" && bytes[4..8] == [0x0d, 0x00, 0x01, 0x00]
}

fn refused(reason: String) -> Value {
    json!({ "exit_code": EXIT_REFUSED, "error": reason })
}

/// Addresses a guest may connect to: one address, a range of them, or (`to`
/// `None`) any; `except` are ranges taken back out of it.
#[derive(Clone)]
struct NetRule {
    to: Option<Range>,
    port: Option<u16>,
    except: Vec<Range>,
}

impl NetRule {
    fn admits(&self, addr: &SocketAddr) -> bool {
        self.covers(addr.ip(), Some(addr.port()))
    }

    /// Whether `ip` is among the rule's addresses, on `port` (`None`: on any
    /// port the rule opens). An IPv4 address written as IPv6
    /// (`::ffff:10.0.0.1`) is judged as the address it reaches.
    fn covers(&self, ip: IpAddr, port: Option<u16>) -> bool {
        let reached = ip.to_canonical();
        self.to.as_ref().is_none_or(|range| range.holds(reached))
            && port.is_none_or(|port| self.port.is_none_or(|granted| granted == port))
            && !self.except.iter().any(|range| range.holds(reached))
    }
}

/// A range of addresses as a request writes it: `10.0.0.0/8`, `fc00::/7`.
#[derive(Clone)]
struct Range {
    base: IpAddr,
    bits: u32,
}

impl Range {
    fn of(text: &str) -> Result<Range, String> {
        let malformed = || format!("'{text}' is not an address range");
        let (base, bits) = text.split_once('/').ok_or_else(malformed)?;
        let base: IpAddr = base.parse().map_err(|_| malformed())?;
        let bits: u32 = bits.parse().map_err(|_| malformed())?;
        if bits > if base.is_ipv4() { 32 } else { 128 } {
            return Err(malformed());
        }
        Ok(Range { base, bits })
    }

    /// One address, as a range that holds it alone.
    fn single(ip: IpAddr) -> Range {
        let ip = ip.to_canonical();
        Range { base: ip, bits: if ip.is_ipv4() { 32 } else { 128 } }
    }

    fn holds(&self, ip: IpAddr) -> bool {
        match (self.base, ip) {
            (IpAddr::V4(base), IpAddr::V4(ip)) => self.bits == 0 || (u32::from(base) ^ u32::from(ip)) >> (32 - self.bits) == 0,
            (IpAddr::V6(base), IpAddr::V6(ip)) => self.bits == 0 || (u128::from(base) ^ u128::from(ip)) >> (128 - self.bits) == 0,
            _ => false,
        }
    }
}

impl std::fmt::Display for Range {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}/{}", self.base, self.bits)
    }
}

struct Limits {
    memory_bytes: usize,
    fuel: u64,
    timeout_ms: u64,
    usage: Arc<usage::Usage>,
}

impl Limits {
    fn of(request: &Value) -> Limits {
        Limits {
            memory_bytes: request["memory_bytes"].as_u64().unwrap_or(0) as usize,
            fuel: request["fuel"].as_u64().unwrap_or(0),
            timeout_ms: request["timeout_ms"].as_u64().unwrap_or(0),
            usage: usage::Usage::new(),
        }
    }
}

struct ComponentCtx {
    wasi: WasiCtx,
    table: ResourceTable,
    limits: usage::Measured,
    http: WasiHttpCtx,
    outbound: Outbound,
    lookups: Arc<Lookups>,
    ports: Arc<ports::Ports>,
}

impl ComponentCtx {
    fn new(mut wasi: WasiCtxBuilder, request: &Value, limits: &Limits, audit: Option<Arc<Audit>>, tools: Option<Arc<Tools>>, journal: Option<Arc<Journal>>) -> ComponentCtx {
        ComponentCtx {
            wasi: wasi.build(),
            table: ResourceTable::new(),
            limits: store_limits(limits),
            http: WasiHttpCtx::new(),
            lookups: Lookups::of(request, resolve::Reach::of(&request["net"]), audit.clone()),
            ports: ports::Ports::of(request),
            outbound: Outbound::of(request, audit, tools, journal),
        }
    }
}

impl WasiView for ComponentCtx {
    fn ctx(&mut self) -> WasiCtxView<'_> {
        WasiCtxView { ctx: &mut self.wasi, table: &mut self.table }
    }
}

impl WasiHttpView for ComponentCtx {
    fn http(&mut self) -> WasiHttpCtxView<'_> {
        WasiHttpCtxView { ctx: &mut self.http, table: &mut self.table, hooks: &mut self.outbound }
    }
}

struct ModuleCtx {
    wasi: WasiP1Ctx,
    limits: usage::Measured,
    translated: translated::Translated,
    net: Option<kernel_net::KernelNet>,
    layers: kernel_layers::Layers,
    files: kernel_files::Files,
}

/// A run whose standard streams are memory instead of this process's: what
/// it reads as stdin, and what it wrote.
struct Capture {
    stdin: Vec<u8>,
    out: MemoryOutputPipe,
    err: MemoryOutputPipe,
}

/// How a captured run ended and what it wrote.
struct Captured {
    exit_code: i64,
    error: String,
    stdout: String,
    stderr: String,
}

fn run(request: &Value) -> Value {
    run_with(request, None)
}

/// Runs a workload with `stdin` as its input and returns what it wrote. This
/// is how a tool or a check is called, whether it is a Wasm image or a native
/// command handed to Porta.
fn run_captured(request: &Value, stdin: Vec<u8>) -> Captured {
    if native::is_native(request) {
        return native::run_native(request, stdin);
    }
    let capture = Capture { stdin, out: MemoryOutputPipe::new(tools::MAX_BYTES), err: MemoryOutputPipe::new(tools::MAX_BYTES) };
    let report = run_with(request, Some(&capture));
    captured(&report, &capture)
}

/// A run's report and what it wrote, as a tool's caller sees them.
fn captured(report: &Value, capture: &Capture) -> Captured {
    Captured {
        exit_code: report["exit_code"].as_i64().unwrap_or(EXIT_REFUSED),
        error: report["error"].as_str().unwrap_or("").to_owned(),
        stdout: String::from_utf8_lossy(&capture.out.contents()).into_owned(),
        stderr: String::from_utf8_lossy(&capture.err.contents()).into_owned(),
    }
}

fn run_with(request: &Value, capture: Option<&Capture>) -> Value {
    let Some(path) = request["path"].as_str() else { return refused("run request has no path".into()) };
    let bytes = match std::fs::read(path) {
        Ok(bytes) => bytes,
        Err(error) => return refused(format!("cannot read {path}: {error}")),
    };
    let limits = Limits::of(request);
    // Set by src/linux.almd on every request it makes for the kernel.
    let kernel = request["kernel"] == json!(true);
    let engine = match shared_engine(&limits, kernel) {
        Ok(engine) => engine,
        Err(reason) => return refused(reason),
    };
    let prepared = Audit::of(request).and_then(|audit| {
        let journal = Journal::of(request)?;
        let tools = Tools::of(request, audit.clone(), journal.clone())?;
        let wasi = wasi_builder(request, audit.clone(), capture)?;
        Ok((audit, journal, tools, wasi))
    });
    let (audit, journal, tools, wasi) = match prepared {
        Ok(prepared) => prepared,
        Err(reason) => return refused(reason),
    };
    let component = is_component(&bytes);
    if tools.is_some() && !component && !(kernel && request["kernel_net"] == json!(true)) {
        return refused("tools are reached over wasi:http, which a core module does not have: build the workload as a component".into());
    }
    let deadline = Deadline::arm(limits.timeout_ms);
    let kept = request["compiled"].as_str().filter(|dir| !dir.is_empty()).map(std::path::Path::new);
    if request["bundle_in_place"] == json!(true) {
        translated::BUNDLE_IN_PLACE.store(true, std::sync::atomic::Ordering::Relaxed);
    }
    let ended = if component {
        run_component(&engine, &bytes, kept, ComponentCtx::new(wasi, request, &limits, audit, tools.clone(), journal.clone()), &limits, &deadline)
    } else {
        let net = if kernel {
            let gate = if request["kernel_net"] == json!(true) {
                let outbound = outbound::Outbound::of(request, audit.clone(), tools.clone(), journal.clone());
                let scrubs = request["secrets"].as_array().is_some_and(|secrets| !secrets.is_empty());
                match gate::Kept::of(outbound, scrubs) {
                    Ok(kept) => Some(kept),
                    Err(reason) => return refused(reason),
                }
            } else {
                None
            };
            let input = kernel_input::Input::of(request, capture.map(|capture| capture.stdin.as_slice()));
            match kernel_net::KernelNet::of(gate, audit.clone(), input, request) {
                Ok(net) => Some(net),
                Err(reason) => return refused(reason),
            }
        } else {
            None
        };
        let held = if kernel { (kernel_layers::Layers::of(request), kernel_files::Files::of(request)) } else { Default::default() };
        run_module(&engine, &bytes, kept, wasi, &limits, &deadline, net, held)
    };
    let mut report = match ended {
        Ok(result) => exit_report(result, &limits),
        Err(reason) => return refused(reason),
    };
    // Read here, on the thread that ran the guest, before any check runs.
    let used = limits.usage.report(report["exit_code"] == json!(EXIT_TIMEOUT) && report.get("error").is_some());
    if let Some(journal) = &journal {
        report["replayed"] = json!(journal.replayed());
        if let Err(reason) = journal.finish(report["exit_code"].as_i64().unwrap_or(EXIT_REFUSED)) {
            return json!({ "exit_code": EXIT_LEFT_RECORD, "error": format!("the run left its record: {reason}"), "usage": used });
        }
    }
    let mut report = accepted(report, tools);
    report["usage"] = used;
    report
}

/// A guest saying it is done is a claim; the finish checks are what accept
/// it.
fn accepted(report: Value, tools: Option<Arc<Tools>>) -> Value {
    if let Some(tools) = tools.filter(|tools| report["exit_code"] == json!(0) && tools.has_finish_checks()) {
        if let Err(objection) = tools.accept_finish() {
            return json!({ "exit_code": EXIT_NOT_ACCEPTED, "error": format!("the run ended, but its work is not accepted: {objection}") });
        }
    }
    report
}

/// Fuel and epoch checks cost time in every loop, so each is compiled in only
/// when the run asked for that ceiling. The component model's async ABI is
/// always on: a core module or a WASI 0.2 component ignores it, and a WASI 0.3
/// component cannot load without it.
fn engine_config(limits: &Limits) -> Config {
    config_for(limits.fuel > 0, limits.timeout_ms > 0, false)
}

fn config_for(fuel: bool, epoch: bool, inline: bool) -> Config {
    let mut config = Config::new();
    config.consume_fuel(fuel);
    config.epoch_interruption(epoch);
    config.wasm_tail_call(true);
    if std::env::var("NAUTRA_REGALLOC").as_deref() == Ok("single") {
        config.cranelift_regalloc_algorithm(wasmtime::RegallocAlgorithm::SinglePass);
    }
    if inline && std::env::var_os("NAUTRA_WINCH").is_some() {
        config.strategy(wasmtime::Strategy::Winch);
    }
    if std::env::var("NAUTRA_OPT").as_deref() == Ok("none") {
        config.cranelift_opt_level(wasmtime::OptLevel::None);
    }
    if inline {
        config.wasm_branch_hinting(true);
        config.generate_address_map(false);
        config.native_unwind_info(false);
    }
    if inline && std::env::var_os("NAUTRA_NO_INLINE").is_none() {
        config.compiler_inlining(wasmtime::Inlining::Yes);
    }
    if std::env::var_os("NAUTRA_SERIAL_COMPILE").is_some() {
        config.parallel_compilation(false);
    }
    if std::env::var_os("NAUTRA_PERFMAP").is_some() {
        config.profiler(wasmtime::ProfilingStrategy::PerfMap);
    }
    config.wasm_component_model(true);
    config.wasm_component_model_async(true);
    config.wasm_component_model_more_async_builtins(true);
    config.concurrency_support(true);
    config
}

/// How often the epoch of an engine whose runs have deadlines advances. A
/// computing guest is stopped at most this much after its deadline.
const TICK: Duration = Duration::from_millis(10);

/// Engines live as long as the process, one for each setting of the two
/// ceilings that change what is compiled. The runs of one process — a
/// published workload's requests, a composition's tool calls — share that
/// engine, and a guest compiled once is kept (`compiled`). A run still starts
/// from nothing: its store, its instance and everything the guest is given
/// are its own. An engine whose runs have deadlines gets one thread that
/// advances its epoch every `TICK`; each run decides for itself, in its
/// store, whether its own time is up (`prepare`).
fn shared_engine(limits: &Limits, kernel: bool) -> Result<Engine, String> {
    static ENGINES: LazyLock<Mutex<HashMap<(bool, bool, bool), Engine>>> = LazyLock::new(Default::default);
    let key = (limits.fuel > 0, limits.timeout_ms > 0, kernel);
    let mut engines = ENGINES.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    if let Some(engine) = engines.get(&key) {
        return Ok(engine.clone());
    }
    let engine = Engine::new(&config_for(key.0, key.1, kernel)).map_err(|error| format!("engine setup failed: {error}"))?;
    if key.1 {
        tick(&engine);
    }
    engines.insert(key, engine.clone());
    Ok(engine)
}

/// One thread that advances the engine's epoch every `TICK` for as long as
/// the engine lives.
fn tick(engine: &Engine) {
    let ticking = engine.weak();
    std::thread::spawn(move || loop {
        std::thread::sleep(TICK);
        match ticking.upgrade() {
            Some(engine) => engine.increment_epoch(),
            None => return,
        }
    });
}

/// A guest compiled once for an engine, found again by the SHA-256 of its
/// bytes: the bytes read for this run, so a file that changed is compiled
/// anew. A few kinds of guest at most are run by one process; the cache is
/// emptied before it holds more than `KEPT`.
const KEPT: usize = 32;

fn compiled<C: Clone>(cache: &Mutex<HashMap<(bool, bool, [u8; 32]), C>>, limits: &Limits, bytes: &[u8], compile: impl FnOnce() -> Result<C, String>) -> Result<C, String> {
    let key = (limits.fuel > 0, limits.timeout_ms > 0, Sha256::digest(bytes).into());
    if let Some(code) = cache.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).get(&key) {
        return Ok(code.clone());
    }
    // Compiled outside the lock: two runs that start together may both
    // compile, and the second keeps its own.
    let code = compile()?;
    let mut cache = cache.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    if cache.len() >= KEPT {
        cache.clear();
    }
    cache.insert(key, code.clone());
    Ok(code)
}

/// The deadline of a run, kept two ways. A guest that is computing is stopped
/// at its next loop or call once the engine's epoch has advanced past the due
/// time (`prepare`). A guest that is waiting — on a connection that is never
/// answered, on a response that never comes — runs no code for a trap to
/// reach, so `hold` ends the wait itself by dropping the run.
struct Deadline {
    due: Option<Instant>,
}

impl Deadline {
    fn arm(timeout_ms: u64) -> Deadline {
        Deadline { due: (timeout_ms > 0).then(|| Instant::now() + Duration::from_millis(timeout_ms)) }
    }

    /// Awaits a run until the deadline. Past it the run is dropped where it
    /// waits, and ends as the same interrupt the epoch raises.
    async fn hold<T>(&self, run: impl Future<Output = Result<T, Error>>) -> Result<T, Error> {
        let Some(due) = self.due else { return run.await };
        match tokio::time::timeout_at(due.into(), run).await {
            Ok(ended) => ended,
            Err(_) => Err(Error::new(Trap::Interrupt)),
        }
    }
}

/// The guest's whole view of the host, built from the request and nothing
/// else. Anything the request does not name stays closed.
fn wasi_builder(request: &Value, audit: Option<Arc<Audit>>, capture: Option<&Capture>) -> Result<WasiCtxBuilder, String> {
    let mut wasi = WasiCtxBuilder::new();
    let args: Vec<String> = strings(&request["args"]);
    wasi.args(&args);
    for pair in request["env"].as_array().into_iter().flatten() {
        if let (Some(name), Some(value)) = (pair[0].as_str(), pair[1].as_str()) {
            wasi.env(name, value);
        }
    }
    // `-w`, decided and checked against the mounts in Almide: what a
    // component is told by `wasi:cli/environment.initial-cwd`.
    if let Some(dir) = request["workdir"].as_str().filter(|dir| !dir.is_empty()) {
        wasi.initial_cwd(dir);
    }
    match capture {
        Some(capture) => {
            wasi.stdin(MemoryInputPipe::new(capture.stdin.clone()));
            wasi.stdout(capture.out.clone());
            wasi.stderr(capture.err.clone());
        }
        None => {
            if request["stdin"].as_bool().unwrap_or(false) {
                wasi.inherit_stdin();
            }
            wasi.inherit_stdout().inherit_stderr();
        }
    }
    for mount in request["mounts"].as_array().into_iter().flatten() {
        let (Some(host), Some(guest)) = (mount["host"].as_str(), mount["guest"].as_str()) else {
            return Err("a mount needs a host and a guest path".into());
        };
        let perms = if mount["readonly"].as_bool().unwrap_or(false) { FsPerms::ReadOnly } else { FsPerms::ReadWrite };
        wasi.preopened_dir(host, guest, perms).map_err(|error| format!("cannot mount {host}: {error}"))?;
    }
    open_network(&mut wasi, &request["net"], audit)?;
    Ok(wasi)
}

fn strings(value: &Value) -> Vec<String> {
    value.as_array().into_iter().flatten().filter_map(|item| item.as_str().map(str::to_owned)).collect()
}

/// `"none"` (the default) leaves sockets and name lookup closed. A list opens
/// exactly the listed destinations; a host name in it is resolved once, here,
/// before the guest runs, so the guest cannot steer where a granted name
/// points afterwards, and an address it resolves to in a range the request
/// refuses (`refused`, see `resolve.rs`) is left out: only an address or a
/// range granted as itself reaches those. Its `ranges` (`public`, and `*`,
/// which is `public`) open every address but the ones each takes out,
/// checked at each connection against the address itself; a connection one
/// of them leaves out is recorded with the grant that would reach it. Which
/// names may be looked up is held by `lookup.rs`. Listening is never opened
/// by a network grant.
///
/// It is opened by `bind`, the addresses the run lets the guest listen on
/// itself over TCP (ADR-0007). A socket is bound and listened on at one of
/// those and nowhere else, and only a run that has one accepts a connection.
/// Each bind, listen and accept is recorded like any other socket. Nothing
/// here lets the guest go anywhere: a connection it accepts is one somebody
/// made to it.
///
/// With no grant but an audit file, sockets are opened with no rule at all,
/// so each attempt reaches the check, is refused there and is recorded: a run
/// that was given nothing still says what it tried. Name lookup stays closed.
fn open_network(wasi: &mut WasiCtxBuilder, net: &Value, audit: Option<Arc<Audit>>) -> Result<(), String> {
    let mode = net["mode"].as_str().unwrap_or("none");
    let reach = resolve::Reach::of(net);
    let binds = net["bind"]
        .as_array()
        .into_iter()
        .flatten()
        .map(|entry| {
            let written = entry.as_str().unwrap_or("");
            written.parse::<SocketAddr>().map_err(|_| format!("'{written}' is not an address and a port to listen on"))
        })
        .collect::<Result<Vec<SocketAddr>, String>>()?;
    let rules: Vec<NetRule> = match mode {
        "none" if audit.is_none() && binds.is_empty() => return Ok(()),
        "none" => Vec::new(),
        "list" => {
            let mut rules = Vec::new();
            for entry in net["allow"].as_array().into_iter().flatten() {
                rules.extend(net_rules(entry, &reach, audit.as_deref())?);
            }
            for entry in net["ranges"].as_array().into_iter().flatten() {
                rules.push(range_rule(entry)?);
            }
            rules
        }
        other => return Err(format!("unknown network mode '{other}'")),
    };
    wasi.allow_tcp(true).allow_udp(true).allow_ip_name_lookup(mode != "none");
    wasi.socket_addr_check(move |addr, usage| {
        let outbound = matches!(usage, SocketAddrUse::TcpConnect | SocketAddrUse::UdpSend | SocketAddrUse::UdpReceive);
        // The implicit bind before a connect arrives as a bind to the
        // wildcard address on port 0; without it no connection can be made.
        let implicit_bind = matches!(usage, SocketAddrUse::TcpBind | SocketAddrUse::UdpBind)
            && addr.ip().is_unspecified()
            && addr.port() == 0;
        // Listening: a bind and a listen at an address the run named, and
        // then whoever connects there. An accept names the one connecting,
        // and no socket listens that was not granted, so any is admitted.
        let placing = matches!(usage, SocketAddrUse::TcpBind | SocketAddrUse::TcpListen) && !implicit_bind;
        let taken = match usage {
            SocketAddrUse::TcpBind | SocketAddrUse::TcpListen => binds.iter().any(|granted| listens_at(granted, &addr)),
            SocketAddrUse::TcpAccept => !binds.is_empty(),
            _ => false,
        };
        let admitted = implicit_bind || taken || (outbound && rules.iter().any(|rule| rule.admits(&addr)));
        if placing && !admitted {
            tell_listen(&addr, &binds);
        }
        if matches!(usage, SocketAddrUse::UdpBind) && !implicit_bind {
            tell_udp(&addr);
        }
        // An address `public` would reach on this port but for the ranges it
        // leaves out: the run is told how to reach it.
        let inward = if outbound && !admitted && reach.public_on(addr.port()) { reach.refusing(addr.ip()) } else { None };
        if let Some(range) = inward {
            resolve::tell_inward(addr.ip(), addr.port(), range);
        }
        if let (Some(audit), false) = (&audit, implicit_bind) {
            let reason = inward.map(|range| {
                format!("{} is in {range}, which * and public do not reach: {}", addr.ip().to_canonical(), resolve::how_to_reach(addr.ip(), Some(addr.port()), range))
            });
            audit.socket(&addr, &format!("{usage:?}"), admitted, reason);
        }
        Box::pin(async move { admitted })
    });
    Ok(())
}

/// Whether a socket at `addr` is at the address `granted` to listen on: that
/// address and port, or that port on any address of the same family when the
/// grant is of every one (`0.0.0.0`, `[::]`).
fn listens_at(granted: &SocketAddr, addr: &SocketAddr) -> bool {
    let (granted_ip, ip) = (granted.ip().to_canonical(), addr.ip().to_canonical());
    granted.port() == addr.port() && (granted_ip == ip || (granted_ip.is_unspecified() && granted_ip.is_ipv4() == ip.is_ipv4()))
}

/// Says once, on stderr, that the guest asked to listen where the run does
/// not let it, and what would: the guest sees a refusal with no words of the
/// host's in it, and a server that binds every address by habit is refused
/// under a grant of this machine alone.
fn tell_listen(addr: &SocketAddr, binds: &[SocketAddr]) {
    static TOLD: LazyLock<Mutex<std::collections::HashSet<SocketAddr>>> = LazyLock::new(Default::default);
    let mut told = TOLD.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    if !told.insert(*addr) {
        return;
    }
    // The option that would let it, as it is written on a `run` line: the
    // address is left out where it is this machine's own, which is what a
    // port alone means there.
    let port = addr.port();
    let option = if *addr == SocketAddr::from(([127, 0, 0, 1], port)) { format!("-p {port}:{port}") } else { format!("-p {addr}:{port}") };
    match binds.iter().find(|granted| granted.port() == port) {
        Some(granted) => eprintln!("nautra: the workload asked to listen on {addr}, and this run publishes the port on {granted}: have it bind {}, or publish it with {option}", granted.ip()),
        None => eprintln!("nautra: the workload asked to listen on {addr}, which this run does not let it: publish the port with {option}"),
    }
}

/// Says once, on stderr, that a UDP socket cannot be placed at an address: no
/// grant gives that yet (ADR-0007), and the guest is only told it was refused.
fn tell_udp(addr: &SocketAddr) {
    static TOLD: LazyLock<Mutex<std::collections::HashSet<SocketAddr>>> = LazyLock::new(Default::default);
    if TOLD.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).insert(*addr) {
        eprintln!("nautra: the workload asked for a UDP socket at {addr}, and no run can give it one yet: a port is published over TCP only");
    }
}

/// The addresses one `allow` entry opens. A name is resolved, and each address
/// it resolves to that `reach` refuses is left out and recorded.
fn net_rules(entry: &Value, reach: &resolve::Reach, audit: Option<&Audit>) -> Result<Vec<NetRule>, String> {
    if let Some(rule) = address_rule(entry)? {
        return Ok(vec![rule]);
    }
    let host = entry["host"].as_str().unwrap_or("");
    let port = rule_port(entry)?;
    let resolved = resolve::resolve_now(host).map_err(|error| format!("cannot resolve {host}: {error}"))?;
    let mut rules = Vec::new();
    for ip in resolved {
        match reach.refusing(ip) {
            Some(range) => {
                if let Some(audit) = audit {
                    audit.refused_address(host, ip, range);
                }
            }
            None => rules.push(NetRule { to: Some(Range::single(ip)), port, except: Vec::new() }),
        }
    }
    Ok(rules)
}

/// An `allow` entry that is written as addresses — one address, or a range
/// such as `10.0.0.0/8` or `0.0.0.0/0` — as its rule; `None` for a name.
fn address_rule(entry: &Value) -> Result<Option<NetRule>, String> {
    let host = entry["host"].as_str().unwrap_or("");
    let port = rule_port(entry)?;
    let to = if let Ok(ip) = host.parse::<IpAddr>() {
        Range::single(ip)
    } else if host.contains('/') {
        Range::of(host)?
    } else {
        return Ok(None);
    };
    Ok(Some(NetRule { to: Some(to), port, except: Vec::new() }))
}

fn rule_port(entry: &Value) -> Result<Option<u16>, String> {
    match entry["port"].as_u64() {
        Some(0) | None => Ok(None),
        Some(port) => Ok(Some(u16::try_from(port).map_err(|_| format!("port {port} is out of range"))?)),
    }
}

/// Every address on `port` (0 is any) outside the ranges `except` lists.
fn range_rule(entry: &Value) -> Result<NetRule, String> {
    let port = rule_port(entry)?;
    let mut except = Vec::new();
    for range in entry["except"].as_array().into_iter().flatten() {
        except.push(Range::of(range.as_str().unwrap_or(""))?);
    }
    Ok(NetRule { to: None, port, except })
}

fn store_limits(limits: &Limits) -> usage::Measured {
    let builder = StoreLimitsBuilder::new().instances(1 << 20);
    let inner = if limits.memory_bytes > 0 { builder.memory_size(limits.memory_bytes).build() } else { builder.build() };
    usage::Measured { inner, usage: limits.usage.clone(), ceiling: limits.memory_bytes }
}

/// How a run that reached its entry point ended.
type Ended = Result<Result<(), Error>, String>;

/// Fuel, and the deadline as this store sees it: the engine's epoch advances
/// every `TICK` for every run on it, and at each advance this run alone is
/// stopped if its own time is up. A run that shares its thread with others
/// (`yields`) gives the thread back to them at each advance.
fn prepare<T: 'static>(store: &mut Store<T>, limits: &Limits, deadline: &Deadline, yields: bool) {
    limits.usage.guest_starts();
    if limits.fuel > 0 {
        let _ = store.set_fuel(limits.fuel);
    }
    if let Some(due) = deadline.due {
        store.set_epoch_deadline(1);
        store.epoch_deadline_callback(move |_| {
            Ok(match (Instant::now() >= due, yields) {
                (true, _) => UpdateDeadline::Interrupt,
                (false, true) => UpdateDeadline::Yield(1),
                (false, false) => UpdateDeadline::Continue(1),
            })
        });
    }
}

/// A core module: WASI preview 1, entered at `_start`.
fn run_module(engine: &Engine, bytes: &[u8], kept: Option<&std::path::Path>, mut wasi: WasiCtxBuilder, limits: &Limits, deadline: &Deadline, net: Option<kernel_net::KernelNet>, (layers, files): (kernel_layers::Layers, kernel_files::Files)) -> Ended {
    static MODULES: LazyLock<Mutex<HashMap<(bool, bool, [u8; 32]), Module>>> = LazyLock::new(Default::default);
    let module = compiled(&MODULES, limits, bytes, || compiled::code::<Module>(kept, engine, bytes).map_err(|error| format!("not a runnable module: {error}")))?;
    let of_a_kernel = module.imports().any(|import| import.module() == "nautra_kernel");
    let mut store = Store::new(engine, ModuleCtx { wasi: wasi.build_p1(), limits: store_limits(limits), translated: translated::Translated::kept_in(kept.filter(|_| of_a_kernel), (limits.fuel > 0, limits.timeout_ms > 0), translated::Keeps::of(&module), bytes), net, layers, files });
    store.limiter(|ctx| &mut ctx.limits);
    prepare(&mut store, limits, deadline, false);
    let linker = module_linker(engine)?;
    wasmtime_wasi::runtime::in_tokio(async {
        let instance = linker.instantiate_async(&mut store, &module).await.map_err(|error| format!("cannot instantiate: {error}"))?;
        if of_a_kernel {
            huge_pages(&instance, &mut store);
            translated::give_back();
        }
        let start = instance
            .get_typed_func::<(), ()>(&mut store, "_start")
            .map_err(|_| "the module exports no `_start`; nautra runs WASI commands".to_string())?;
        Ok(deadline.hold(start.call_async(&mut store, ())).await)
    })
}

#[cfg(target_os = "linux")]
fn huge_pages(instance: &wasmtime::Instance, store: &mut Store<ModuleCtx>) {
    if std::env::var_os("NAUTRA_NO_HUGE_PAGES").is_some() {
        return;
    }
    if let Some(memory) = instance.get_memory(&mut *store, "memory") {
        let base = memory.data_ptr(&*store);
        unsafe { libc::madvise(base.cast(), 4 << 30, libc::MADV_HUGEPAGE) };
    }
}

#[cfg(not(target_os = "linux"))]
fn huge_pages(_instance: &wasmtime::Instance, _store: &mut Store<ModuleCtx>) {}

/// WASI preview 1, for a core module.
fn module_linker(engine: &Engine) -> Result<Linker<ModuleCtx>, String> {
    let mut linker: Linker<ModuleCtx> = Linker::new(engine);
    wasmtime_wasi::p1::add_to_linker_async(&mut linker, |ctx| &mut ctx.wasi).map_err(|error| format!("linker setup failed: {error}"))?;
    translated::add_to_linker(&mut linker).map_err(|error| format!("linker setup failed: {error}"))?;
    kernel_memory::add_to_linker(&mut linker).map_err(|error| format!("linker setup failed: {error}"))?;
    kernel_net::add_to_linker(&mut linker).map_err(|error| format!("linker setup failed: {error}"))?;
    kernel_layers::add_to_linker(&mut linker).map_err(|error| format!("linker setup failed: {error}"))?;
    kernel_files::add_to_linker(&mut linker).map_err(|error| format!("linker setup failed: {error}"))?;
    Ok(linker)
}

/// Whether a component imports the WASI 0.3 interfaces (else the 0.2 ones).
fn imports_p3(engine: &Engine, component: &Component) -> bool {
    component.component_type().imports(engine).any(|(name, _)| name.starts_with("wasi:") && name.contains("@0.3"))
}

/// WASI and `wasi:http` for a component, 0.3 or 0.2, with the name lookups
/// guarded as every run's are.
fn component_linker(engine: &Engine, p3: bool) -> Result<ComponentLinker<ComponentCtx>, String> {
    let setup = |error: Error| format!("linker setup failed: {error}");
    let mut linker: ComponentLinker<ComponentCtx> = ComponentLinker::new(engine);
    if p3 {
        wasmtime_wasi::p3::add_to_linker(&mut linker).map_err(setup)?;
        wasmtime_wasi_http::p3::add_to_linker(&mut linker).map_err(setup)?;
        lookup::guard(&mut linker, false, true).map_err(setup)?;
    } else {
        wasmtime_wasi::p2::add_to_linker_async(&mut linker).map_err(setup)?;
        wasmtime_wasi_http::p2::add_only_http_to_linker_async(&mut linker).map_err(setup)?;
        lookup::guard(&mut linker, true, false).map_err(setup)?;
        ports::place(&mut linker).map_err(setup)?;
    }
    Ok(linker)
}

/// A component: `wasi:cli/run`, through the WASI 0.3 interfaces when it
/// imports them and the 0.2 ones otherwise.
fn run_component(engine: &Engine, bytes: &[u8], kept: Option<&std::path::Path>, ctx: ComponentCtx, limits: &Limits, deadline: &Deadline) -> Ended {
    static COMPONENTS: LazyLock<Mutex<HashMap<(bool, bool, [u8; 32]), Component>>> = LazyLock::new(Default::default);
    let component = compiled(&COMPONENTS, limits, bytes, || compiled::code::<Component>(kept, engine, bytes).map_err(|error| format!("not a runnable component: {error}")))?;
    let p3 = imports_p3(engine, &component);
    let mut store = Store::new(engine, ctx);
    store.limiter(|ctx| &mut ctx.limits);
    prepare(&mut store, limits, deadline, false);
    let linker = component_linker(engine, p3)?;
    let ran: Result<Result<Result<(), ()>, Error>, String> = if p3 {
        use wasmtime_wasi::p3::bindings::Command;
        wasmtime_wasi::runtime::in_tokio(async {
            let command = Command::instantiate_async(&mut store, &component, &linker).await.map_err(|error| not_a_command(&error))?;
            let run = async {
                match store.run_concurrent(async |accessor| command.wasi_cli_run().call_run(accessor).await).await {
                    Ok(inner) => inner,
                    Err(error) => Err(error),
                }
            };
            Ok(deadline.hold(run).await)
        })
    } else {
        use wasmtime_wasi::p2::bindings::Command;
        wasmtime_wasi::runtime::in_tokio(async {
            let command = Command::instantiate_async(&mut store, &component, &linker).await.map_err(|error| not_a_command(&error))?;
            Ok(deadline.hold(command.wasi_cli_run().call_run(&mut store)).await)
        })
    };
    // `run` returning its own error is the component's exit 1, not a trap.
    Ok(match ran? {
        Ok(Ok(())) => Ok(()),
        Ok(Err(())) => Err(Error::new(I32Exit(1))),
        Err(error) => Err(error),
    })
}

fn not_a_command(error: &Error) -> String {
    format!("cannot instantiate: {error:#}")
}

fn exit_report(result: Result<(), Error>, limits: &Limits) -> Value {
    let Err(error) = result else { return json!({ "exit_code": 0 }) };
    // proc_exit arrives as an error but is an ordinary exit with its own code.
    if let Some(exit) = error.downcast_ref::<I32Exit>() {
        return json!({ "exit_code": exit.0 });
    }
    match error.downcast_ref::<Trap>() {
        Some(Trap::Interrupt) => json!({
            "exit_code": EXIT_TIMEOUT,
            "error": format!("stopped: the run passed its {} ms deadline", limits.timeout_ms),
        }),
        Some(Trap::OutOfFuel) => json!({
            "exit_code": EXIT_CEILING,
            "error": format!("stopped: the run used up its fuel ({})", limits.fuel),
        }),
        _ => json!({ "exit_code": EXIT_TRAPPED, "error": format!("trapped: {error:#}") }),
    }
}
