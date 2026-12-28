// SPDX-License-Identifier: Apache-2.0
//! class: A — wasmtime/WASI host plumbing. Judgment still here: a tool's run, the finish checks, refusal wording (step 4).
//! `[invoke]`: the same run for every request, so what does not change from
//! one request to the next is done once, when the service starts. The guest,
//! a core module (WASI 0.1) or a command component (WASI 0.2 or 0.3), is
//! read, compiled and linked then; a request makes only its own store and
//! instance from that, with its own view of the host built from the request
//! as in any run (its grants, its tools, its outbound `wasi:http`), and
//! nothing of one request is seen by the next.
//!
//! The instances come from wasmtime's pooling allocator: their memories,
//! tables and stacks are slots reserved once and reset after each run, rather
//! than mapped and unmapped for every request. The first MiB of a slot's
//! memory stays resident and is reset in place, so the next run does not
//! fault its pages in again. A run with a deadline runs on the service's own
//! threads; one with no deadline on one of a set of threads kept for such
//! runs.
//!
//! Whatever this cannot take is run the way every other run is
//! (`run_captured`): a Linux image, a run with a record, a core module with tools (which it
//! cannot reach, and is told so there), a guest the pool cannot hold, a file
//! that changed since the service started, or a request that arrives when
//! every slot is in use.

use std::collections::{HashMap, VecDeque};
use std::os::unix::fs::MetadataExt;
use std::sync::mpsc::{channel, Sender};
use std::sync::{Arc, LazyLock, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use wasmtime::component::Component;
use wasmtime::{Enabled, Engine, Error, InstanceAllocationStrategy, InstancePre, Module, PoolConcurrencyLimitError, PoolingAllocationConfig, Store};
use wasmtime_wasi::I32Exit;
use wasmtime_wasi::p2::pipe::MemoryOutputPipe;

use super::outbound::Audit;
use super::tools::Tools;
use super::{
    captured, component_linker, exit_report, imports_p3, is_component, module_linker, native, not_a_command, prepare, refused, store_limits, tick, tools,
    wasi_builder, Capture, Captured, ComponentCtx, Deadline, Limits, ModuleCtx, EXIT_NOT_ACCEPTED,
};

/// A guest ready to be instantiated once per request.
pub(super) struct Prepared {
    pre: Pre,
    engine: Engine,
    limits: Limits,
    path: String,
    stamp: Stamp,
}

enum Pre {
    /// A core module, WASI 0.1, entered at `_start`.
    Module(InstancePre<ModuleCtx>),
    /// A command component, `wasi:cli/run` over WASI 0.2.
    P2(wasmtime_wasi::p2::bindings::CommandPre<ComponentCtx>),
    /// A command component, `wasi:cli/run` over WASI 0.3.
    P3(wasmtime_wasi::p3::bindings::CommandPre<ComponentCtx>),
}

/// What says the file on disk is still the one that was compiled. A run
/// reads its guest anew each time, so a request after the file changed runs
/// the new one.
#[derive(PartialEq)]
struct Stamp {
    dev: u64,
    ino: u64,
    len: u64,
    modified: (i64, i64),
    changed: (i64, i64),
}

impl Stamp {
    fn of(path: &str) -> Option<Stamp> {
        let meta = std::fs::metadata(path).ok()?;
        Some(Stamp {
            dev: meta.dev(),
            ino: meta.ino(),
            len: meta.len(),
            modified: (meta.mtime(), meta.mtime_nsec()),
            changed: (meta.ctime(), meta.ctime_nsec()),
        })
    }
}

/// Prepares the run `request` describes, or `None` when it is one this path
/// does not take.
pub(super) fn prepare_invoke(request: &Value) -> Option<Prepared> {
    let named = |field: &str| request[field].as_array().is_some_and(|items| !items.is_empty());
    if native::is_native(request) || request["kernel"] == json!(true) || request["journal"]["path"].as_str().is_some_and(|path| !path.is_empty()) {
        return None;
    }
    let path = request["path"].as_str()?.to_owned();
    let stamp = Stamp::of(&path)?;
    let bytes = std::fs::read(&path).ok()?;
    let component = is_component(&bytes);
    // Whether every memory of the guest fits a slot is decided on the Almide
    // side when the service starts (src/engine.almd), from the bytes of the
    // same length that are read here.
    let fits = request["fits_the_pool"].as_bool().unwrap_or(false) && request["wasm_size"].as_u64() == Some(bytes.len() as u64);
    if (!component && (named("tools") || named("checks"))) || !fits {
        return None;
    }
    let limits = Limits::of(request);
    let engine = pooled_engine(&limits)?;
    // A guest the pool cannot hold (more memories or a larger table than a
    // slot has, more instances than a component may have) is refused here,
    // and runs the ordinary way.
    let pre = if component {
        let compiled = Component::from_binary(&engine, &bytes).ok()?;
        let p3 = imports_p3(&engine, &compiled);
        let linked = component_linker(&engine, p3).ok()?.instantiate_pre(&compiled).ok()?;
        if p3 {
            Pre::P3(wasmtime_wasi::p3::bindings::CommandPre::new(linked).ok()?)
        } else {
            Pre::P2(wasmtime_wasi::p2::bindings::CommandPre::new(linked).ok()?)
        }
    } else {
        let module = Module::from_binary(&engine, &bytes).ok()?;
        Pre::Module(module_linker(&engine).ok()?.instantiate_pre(&module).ok()?)
    };
    // Read once more: a file written while it was being compiled is not
    // taken for the one that was.
    (Stamp::of(&path)? == stamp).then_some(Prepared { pre, engine, limits, path, stamp })
}

/// How much of a slot's linear memory (and of its table) stays resident
/// between runs. Below this, the pages a run touched are found with the
/// `PAGEMAP_SCAN` ioctl (Linux 6.7 and later; elsewhere the whole span) and
/// set back with `memset`; above it, they are handed back to the kernel with
/// `madvise`, as wasmtime does by default for all of it. Handing them back
/// costs a page fault for each page the next run touches, and a TLB
/// shootdown on every core the process runs on: on GCE, the SHA-256 of a
/// 64 KiB body took about 96 faults a request, and the shootdowns' IPIs were
/// most of the kernel's time. A slot that has been used holds up to this
/// much while it waits for the next run.
const KEEP_RESIDENT: usize = 1 << 20;

/// One pooled engine per setting of the two ceilings that change what is
/// compiled, as `shared_engine` keeps; `None` where the pool's address space
/// cannot be reserved (a low `ulimit -v`, for one). The pool is wasmtime's
/// default, up to 1000 instances at once, each memory in a 4 GiB slot of
/// address space that is reserved, not used; except that `KEEP_RESIDENT` of
/// each memory and table stays resident between runs.
fn pooled_engine(limits: &Limits) -> Option<Engine> {
    static ENGINES: LazyLock<Mutex<HashMap<(bool, bool), Option<Engine>>>> = LazyLock::new(Default::default);
    let key = (limits.fuel > 0, limits.timeout_ms > 0);
    let mut engines = ENGINES.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    engines
        .entry(key)
        .or_insert_with(|| {
            let mut config = super::engine_config(limits);
            let mut pool = PoolingAllocationConfig::default();
            pool.linear_memory_keep_resident(KEEP_RESIDENT);
            pool.table_keep_resident(KEEP_RESIDENT);
            pool.pagemap_scan(Enabled::Auto);
            config.allocation_strategy(InstanceAllocationStrategy::Pooling(pool));
            let engine = Engine::new(&config).ok()?;
            if key.1 {
                tick(&engine);
            }
            Some(engine)
        })
        .clone()
}

/// One request: a fresh instance of the prepared module given `stdin`, or
/// the ordinary run when this one cannot be taken here. A run with a deadline
/// yields its thread at each tick of the epoch, so it runs on the service's
/// own threads beside the others. One with no deadline has no epoch checks
/// compiled into it (they cost the SHA-256 guest a quarter of its speed or
/// more) and so cannot yield: it is given one of the threads kept for such
/// runs (`Runners`), and holds up no other request.
///
/// `env` is added to the guest's environment: what the request says about
/// itself, when the service passes that on (`[invoke] cgi`).
pub(super) async fn invoke(prepared: Arc<Prepared>, request: Arc<Value>, stdin: Vec<u8>, env: Arc<Vec<(String, String)>>) -> Captured {
    let ran = if prepared.limits.timeout_ms > 0 {
        run(&prepared, &request, stdin, &env).await
    } else {
        let (prepared, request, env) = (prepared.clone(), request.clone(), env.clone());
        let (answer, ran) = tokio::sync::oneshot::channel();
        Runners::give(Box::new(move |runtime: &tokio::runtime::Runtime| {
            let ran = runtime.block_on(run(&prepared, &request, stdin, &env));
            Box::new(move || {
                let _ = answer.send(ran);
            }) as Box<dyn FnOnce() + Send>
        }));
        match ran.await {
            Ok(ran) => ran,
            Err(_) => Ran::Captured(Captured { exit_code: 125, error: "the run was lost".into(), stdout: String::new(), stderr: String::new() }),
        }
    };
    match ran {
        Ran::Captured(outcome) => outcome,
        Ran::Elsewhere(stdin) => tools::run_tool(with_env(&request, &env), stdin).await,
    }
}

/// The request with `env` added to the environment it grants.
pub(super) fn with_env(request: &Value, env: &[(String, String)]) -> Value {
    let mut request = request.clone();
    if !env.is_empty() {
        let mut all = request["env"].as_array().cloned().unwrap_or_default();
        all.extend(env.iter().map(|(name, value)| json!([name, value])));
        request["env"] = Value::Array(all);
    }
    request
}

/// A run with no deadline, given to a runner thread. It returns what is left
/// to do once the thread is ready for the next one: send the answer.
type Job = Box<dyn FnOnce(&tokio::runtime::Runtime) -> Box<dyn FnOnce() + Send> + Send>;

/// The threads that take runs with no deadline: one for each core, each with
/// a runtime of its own. A run goes to the thread that became idle last (its
/// caches are the warmest), else to a new thread while there are fewer than
/// cores, else it waits its turn. As many threads as cores keep the cores
/// busy without more threads than cores competing for them; tokio's blocking
/// pool, used before, starts a thread for every run that finds none idle,
/// and at 32 requests at a time left more than a core idle (GCE t2a and n2).
///
/// A run with no deadline may run for as long as it likes, and every thread
/// may be taken by one. So when runs are waiting and none has started or
/// ended for `STALL`, one more thread is started; it leaves once it finds
/// nothing waiting. A request is held up by at most about two `STALL`s, not
/// by the runs before it.
struct Runners {
    idle: Vec<Sender<Job>>,
    waiting: VecDeque<Job>,
    threads: usize,
    moved: Instant,
}

const STALL: Duration = Duration::from_millis(10);

impl Runners {
    fn state() -> MutexGuard<'static, Runners> {
        static RUNNERS: LazyLock<Mutex<Runners>> = LazyLock::new(|| {
            std::thread::spawn(Runners::watch);
            Mutex::new(Runners { idle: Vec::new(), waiting: VecDeque::new(), threads: 0, moved: Instant::now() })
        });
        RUNNERS.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    fn cores() -> usize {
        static CORES: LazyLock<usize> = LazyLock::new(|| std::thread::available_parallelism().map(|n| n.get()).unwrap_or(4));
        *CORES
    }

    fn give(job: Job) {
        let mut runners = Runners::state();
        let job = match runners.idle.pop() {
            Some(runner) => {
                drop(runners);
                match runner.send(job) {
                    Ok(()) => return,
                    Err(lost) => {
                        runners = Runners::state();
                        lost.0
                    }
                }
            }
            None => job,
        };
        if runners.threads < Runners::cores() {
            runners.threads += 1;
            drop(runners);
            Runners::start(job);
        } else {
            runners.waiting.push_back(job);
        }
    }

    /// Starts a thread for whatever has waited `STALL` with nothing moving.
    fn watch() {
        loop {
            std::thread::sleep(STALL);
            let mut runners = Runners::state();
            if runners.moved.elapsed() >= STALL {
                if let Some(job) = runners.waiting.pop_front() {
                    runners.threads += 1;
                    runners.moved = Instant::now();
                    drop(runners);
                    Runners::start(job);
                }
            }
        }
    }

    fn start(first: Job) {
        let started = std::thread::Builder::new().name("nautra-run".into()).spawn(move || {
            let Ok(runtime) = tokio::runtime::Builder::new_current_thread().enable_all().build() else {
                Runners::state().threads -= 1;
                return;
            };
            let (me, jobs) = channel::<Job>();
            let mut next = Some(first);
            loop {
                let job = match next.take() {
                    Some(job) => job,
                    None => match jobs.recv() {
                        Ok(job) => job,
                        Err(_) => return,
                    },
                };
                Runners::state().moved = Instant::now();
                let answer = job(&runtime);
                let mut runners = Runners::state();
                runners.moved = Instant::now();
                let leave = match runners.waiting.pop_front() {
                    Some(job) => {
                        next = Some(job);
                        false
                    }
                    None if runners.threads > Runners::cores() => {
                        runners.threads -= 1;
                        true
                    }
                    None => {
                        runners.idle.push(me.clone());
                        false
                    }
                };
                drop(runners);
                answer();
                if leave {
                    return;
                }
            }
        });
        if started.is_err() {
            Runners::state().threads -= 1;
        }
    }
}

enum Ran {
    Captured(Captured),
    /// Not run: the ordinary way is to run it, with the input given back.
    Elsewhere(Vec<u8>),
}

/// The same steps as `run_with`, in the same order and with the same
/// reports, from the prepared guest.
async fn run(prepared: &Prepared, request: &Value, stdin: Vec<u8>, env: &[(String, String)]) -> Ran {
    if Stamp::of(&prepared.path).as_ref() != Some(&prepared.stamp) {
        return Ran::Elsewhere(stdin);
    }
    let capture = Capture { stdin, out: MemoryOutputPipe::new(tools::MAX_BYTES), err: MemoryOutputPipe::new(tools::MAX_BYTES) };
    let report = match &prepared.pre {
        Pre::Module(pre) => run_module(prepared, pre, request, &capture, env).await,
        Pre::P2(_) | Pre::P3(_) => run_component(prepared, request, &capture, env).await,
    };
    match report {
        Some(report) => Ran::Captured(captured(&report, &capture)),
        None => Ran::Elsewhere(capture.stdin),
    }
}

/// `None` when every slot of the pool is in use: nothing of the guest has run.
async fn run_module(prepared: &Prepared, pre: &InstancePre<ModuleCtx>, request: &Value, capture: &Capture, env: &[(String, String)]) -> Option<Value> {
    let limits = &prepared.limits;
    let prepared_view = Audit::of(request).and_then(|audit| wasi_builder(request, audit, Some(capture)));
    let mut wasi = match prepared_view {
        Ok(wasi) => wasi,
        Err(reason) => return Some(refused(reason)),
    };
    for (name, value) in env {
        wasi.env(name, value);
    }
    let deadline = Deadline::arm(limits.timeout_ms);
    let mut store = Store::new(&prepared.engine, ModuleCtx { wasi: wasi.build_p1(), limits: store_limits(limits), translated: Default::default(), net: None, layers: Default::default(), files: Default::default() });
    store.limiter(|ctx| &mut ctx.limits);
    prepare(&mut store, limits, &deadline, true);
    let instance = match pre.instantiate_async(&mut store).await {
        Ok(instance) => instance,
        Err(error) if error.downcast_ref::<PoolConcurrencyLimitError>().is_some() => return None,
        Err(error) => return Some(refused(format!("cannot instantiate: {error}"))),
    };
    let Ok(start) = instance.get_typed_func::<(), ()>(&mut store, "_start") else {
        return Some(refused("the module exports no `_start`; nautra runs WASI commands".into()));
    };
    let ended = deadline.hold(start.call_async(&mut store, ())).await;
    Some(exit_report(ended, limits))
}

/// A command component, as `run_component` runs one, with the tools and the
/// outbound `wasi:http` the request grants, and its finish checks after.
/// `None` when every slot of the pool is in use.
async fn run_component(prepared: &Prepared, request: &Value, capture: &Capture, env: &[(String, String)]) -> Option<Value> {
    let limits = &prepared.limits;
    let built = Audit::of(request).and_then(|audit| {
        let tools = Tools::of(request, audit.clone(), None)?;
        let wasi = wasi_builder(request, audit.clone(), Some(capture))?;
        Ok((audit, tools, wasi))
    });
    let (audit, tools, mut wasi) = match built {
        Ok(built) => built,
        Err(reason) => return Some(refused(reason)),
    };
    for (name, value) in env {
        wasi.env(name, value);
    }
    let deadline = Deadline::arm(limits.timeout_ms);
    let mut store = Store::new(&prepared.engine, ComponentCtx::new(wasi, request, limits, audit, tools.clone(), None));
    store.limiter(|ctx| &mut ctx.limits);
    prepare(&mut store, limits, &deadline, true);
    let busy = |error: &Error| error.downcast_ref::<PoolConcurrencyLimitError>().is_some();
    let ran = match &prepared.pre {
        Pre::P3(pre) => {
            let command = match pre.instantiate_async(&mut store).await {
                Ok(command) => command,
                Err(error) if busy(&error) => return None,
                Err(error) => return Some(refused(not_a_command(&error))),
            };
            let run = async {
                match store.run_concurrent(async |accessor| command.wasi_cli_run().call_run(accessor).await).await {
                    Ok(inner) => inner,
                    Err(error) => Err(error),
                }
            };
            deadline.hold(run).await
        }
        Pre::P2(pre) => {
            let command = match pre.instantiate_async(&mut store).await {
                Ok(command) => command,
                Err(error) if busy(&error) => return None,
                Err(error) => return Some(refused(not_a_command(&error))),
            };
            deadline.hold(command.wasi_cli_run().call_run(&mut store)).await
        }
        Pre::Module(_) => return None,
    };
    // `run` returning its own error is the component's exit 1, not a trap.
    let ended = match ran {
        Ok(Ok(())) => Ok(()),
        Ok(Err(())) => Err(Error::new(I32Exit(1))),
        Err(error) => Err(error),
    };
    let report = exit_report(ended, limits);
    // A guest saying it is done is a claim; the finish checks are what
    // accept it. They run other workloads, each the ordinary way, so on a
    // thread of their own.
    if let Some(tools) = tools.filter(|tools| report["exit_code"] == json!(0) && tools.has_finish_checks()) {
        let (verdict, accepted) = tokio::sync::oneshot::channel();
        std::thread::spawn(move || {
            let _ = verdict.send(tools.accept_finish());
        });
        if let Err(objection) = accepted.await.unwrap_or_else(|_| Err("the checks were lost".into())) {
            return Some(json!({ "exit_code": EXIT_NOT_ACCEPTED, "error": format!("the run ended, but its work is not accepted: {objection}") }));
        }
    }
    Some(report)
}
