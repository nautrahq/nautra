// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest. Judgment still here: whether a name may be opened, the audit of what was refused and its reasons (step 6b).
//! The connections nautra's own kernel opens for its programs (ADR-0013 §5).
//! Each is one stream, read here as HTTP, and as HTTPS behind a certificate
//! made for this run, exactly as a connection of ADR-0010's guest is.

use std::collections::{HashMap, VecDeque};
use std::future::poll_fn;
use std::net::{IpAddr, SocketAddr};
use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll};
use std::time::Duration;

use serde_json::Value;
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, ReadBuf};
use tokio::net::{TcpListener, TcpStream};
use wasmtime::{Caller, Error, Linker};

use super::gate::Kept;
use super::kernel_input::Input;
use super::outbound::Audit;
use super::translated::{block, memory};
use super::ModuleCtx;

const MAX_OPEN: usize = 1024;
const WINDOW: usize = 64 << 10;
const WAITING: usize = 128;
const OUTSIDE: i64 = 0x0a00_0001;

struct Conn {
    to: Box<dyn AsyncWrite + Send + Unpin>,
    from: Box<dyn AsyncRead + Send + Unpin>,
    kept: Vec<u8>,
    out: Vec<u8>,
    ended: bool,
    broken: bool,
    closing: bool,
    peer: Option<SocketAddr>,
}

impl Conn {
    fn of(to: impl AsyncWrite + Send + Unpin + 'static, from: impl AsyncRead + Send + Unpin + 'static, peer: Option<SocketAddr>) -> Conn {
        Conn { to: Box::new(to), from: Box::new(from), kept: Vec::new(), out: Vec::new(), ended: false, broken: false, closing: false, peer }
    }

    fn poll_changed(&mut self, cx: &mut Context<'_>) -> bool {
        let mut changed = false;
        if !self.ended && self.kept.is_empty() {
            let mut space = vec![0; WINDOW];
            let mut buffer = ReadBuf::new(&mut space);
            match Pin::new(&mut self.from).poll_read(cx, &mut buffer) {
                Poll::Ready(Ok(())) if !buffer.filled().is_empty() => {
                    self.kept.extend_from_slice(buffer.filled());
                    changed = true;
                }
                Poll::Ready(_) => {
                    self.ended = true;
                    changed = true;
                }
                Poll::Pending => {}
            }
        }
        while !self.out.is_empty() {
            match Pin::new(&mut self.to).poll_write(cx, &self.out) {
                Poll::Ready(Ok(n)) if n > 0 => {
                    self.out.drain(..n);
                    changed = true;
                }
                Poll::Ready(_) => {
                    self.out.clear();
                    self.broken = true;
                    changed = true;
                }
                Poll::Pending => break,
            }
        }
        if self.closing && self.out.is_empty() && Pin::new(&mut self.to).poll_shutdown(cx).is_ready() {
            self.closing = false;
        }
        changed
    }

    async fn fill(&mut self) {
        if self.ended || !self.kept.is_empty() {
            return;
        }
        let mut buffer = vec![0; WINDOW];
        if let Ok(read) = tokio::time::timeout(Duration::ZERO, self.from.read(&mut buffer)).await {
            match read {
                Ok(0) | Err(_) => self.ended = true,
                Ok(n) => self.kept.extend_from_slice(&buffer[..n]),
            }
        }
    }

    async fn flush(&mut self) {
        while !self.out.is_empty() {
            match tokio::time::timeout(Duration::ZERO, self.to.write(&self.out)).await {
                Ok(Ok(n)) if n > 0 => {
                    self.out.drain(..n);
                }
                Ok(Ok(_)) | Ok(Err(_)) => {
                    self.out.clear();
                    self.broken = true;
                }
                Err(_) => break,
            }
        }
        if self.closing && self.out.is_empty() {
            self.closing = tokio::time::timeout(Duration::ZERO, self.to.shutdown()).await.is_err();
        }
    }

    fn room(&self) -> usize {
        WINDOW.saturating_sub(self.out.len())
    }

    async fn take(&mut self, most: usize) -> Vec<u8> {
        if self.kept.is_empty() && !self.ended {
            let mut buffer = vec![0; most.min(WINDOW)];
            match self.from.read(&mut buffer).await {
                Ok(0) | Err(_) => self.ended = true,
                Ok(n) => self.kept.extend_from_slice(&buffer[..n]),
            }
        }
        let n = most.min(self.kept.len());
        self.kept.drain(..n).collect()
    }
}

enum Listener {
    Bound(std::net::TcpListener),
    Heard(TcpListener),
}

struct Port {
    guest: u16,
    at: Listener,
    door: i64,
    waiting: VecDeque<(TcpStream, SocketAddr)>,
}

impl Port {
    fn poll_arrived(&mut self, cx: &mut Context<'_>) -> bool {
        let mut arrived = false;
        if self.door == 0 {
            return false;
        }
        if let Listener::Heard(listener) = &self.at {
            while self.waiting.len() < WAITING {
                match listener.poll_accept(cx) {
                    Poll::Ready(Ok(found)) => {
                        self.waiting.push_back(found);
                        arrived = true;
                    }
                    Poll::Ready(Err(_)) | Poll::Pending => break,
                }
            }
        }
        arrived
    }
}

pub(super) struct KernelNet {
    kept: Option<Kept>,
    audit: Option<Arc<Audit>>,
    input: Input,
    asked: bool,
    open: HashMap<i64, Conn>,
    ports: Vec<Port>,
    next: i64,
}

impl KernelNet {
    pub(super) fn of(kept: Option<Kept>, audit: Option<Arc<Audit>>, input: Input, request: &Value) -> Result<KernelNet, String> {
        let mut ports = Vec::new();
        for entry in request["net"]["published"].as_array().into_iter().flatten() {
            let host = entry["host"].as_str().unwrap_or_default();
            let Some(guest) = entry["guest"].as_u64().and_then(|port| u16::try_from(port).ok()) else { continue };
            let listener = std::net::TcpListener::bind(host).and_then(|listener| listener.set_nonblocking(true).map(|()| listener)).map_err(|error| format!("-p {host}:{guest}: {error}"))?;
            ports.push(Port { guest, at: Listener::Bound(listener), door: 0, waiting: VecDeque::new() });
        }
        Ok(KernelNet { kept, audit, input, asked: false, open: HashMap::new(), ports, next: 1 })
    }

    fn fresh(&mut self) -> i64 {
        let id = self.next;
        self.next += 1;
        id
    }

    fn poll_changed(&mut self, cx: &mut Context<'_>) -> bool {
        let mut changed = self.asked && self.input.poll_changed(cx);
        for conn in self.open.values_mut() {
            changed |= conn.poll_changed(cx);
        }
        for port in &mut self.ports {
            changed |= port.poll_arrived(cx);
        }
        changed
    }
}

fn net<'a>(caller: &'a mut Caller<'_, ModuleCtx>) -> Option<&'a mut KernelNet> {
    caller.data_mut().net.as_mut()
}

/// Waits this long and no longer than a tenth of a millisecond or so past it.
/// Tokio counts in whole milliseconds and rounds up, so that a guest's sleep
/// ended one or two late: the last of it is a sleep of the system's own, on a
/// thread that may block.
async fn rested(time: Duration) {
    const LAST: Duration = Duration::from_micros(2500);
    let end = std::time::Instant::now() + time;
    if time > LAST {
        tokio::time::sleep(time - LAST).await;
    }
    let left = end.saturating_duration_since(std::time::Instant::now());
    if !left.is_zero() && tokio::task::spawn_blocking(move || std::thread::sleep(left)).await.is_err() {
        tokio::time::sleep(left).await;
    }
}

pub(super) fn add_to_linker(linker: &mut Linker<ModuleCtx>) -> Result<(), Error> {
    linker.func_wrap("nautra_kernel", "net_open", |mut caller: Caller<'_, ModuleCtx>, name: i32, port: i64| -> Result<i64, Error> {
        let memory = memory(&mut caller)?;
        let name = {
            let data = memory.data(&caller);
            let Some((base, len)) = block(data, name) else { return Ok(-14) };
            String::from_utf8_lossy(&data[base..base + len]).into_owned()
        };
        let Ok(port) = u16::try_from(port) else { return Ok(-22) };
        let Some(net) = net(&mut caller) else { return Ok(-101) };
        if !net.kept.as_ref().is_some_and(|kept| kept.opens(&name, port)) {
            let reason = if net.kept.is_some() { "the destination is not granted" } else { "the run has no network grant" };
            if let Some(audit) = &net.audit {
                audit.refused_name(&name, port, reason);
            }
            return Ok(-111);
        }
        if net.open.len() >= MAX_OPEN {
            return Ok(-24);
        }
        let (near, far) = tokio::io::duplex(WINDOW);
        if let Some(kept) = net.kept.as_mut() {
            kept.serve(name, port, near);
        }
        let (from, to) = tokio::io::split(far);
        let id = net.fresh();
        net.open.insert(id, Conn::of(to, from, None));
        Ok(id)
    })?;
    // What the kernel refused without asking: a name no grant answers, or an
    // address no granted name stands for (kernel/src/net.almd). The kernel is
    // nautra's own, so what it reports is what its program tried.
    linker.func_wrap("nautra_kernel", "net_refused", |mut caller: Caller<'_, ModuleCtx>, what: i64, text: i32, port: i64| -> Result<i64, Error> {
        let memory = memory(&mut caller)?;
        let text = {
            let data = memory.data(&caller);
            let Some((base, len)) = block(data, text) else { return Ok(-14) };
            String::from_utf8_lossy(&data[base..base + len]).into_owned()
        };
        let Some(audit) = net(&mut caller).and_then(|net| net.audit.clone()) else { return Ok(0) };
        let port = u16::try_from(port).unwrap_or(0);
        let reason = "no granted name stands for this address".to_string();
        match (what, text.parse::<IpAddr>()) {
            (1, _) => audit.lookup(&text, false),
            (2, Ok(ip)) => audit.socket(&SocketAddr::new(ip, port), "TcpConnect", false, Some(reason)),
            (3, Ok(ip)) => audit.socket(&SocketAddr::new(ip, port), "UdpSend", false, Some(reason)),
            (2 | 3, Err(_)) => audit.refused_name(&text, port, &reason),
            _ => {}
        }
        Ok(0)
    })?;
    linker.func_wrap("nautra_kernel", "net_listen", |mut caller: Caller<'_, ModuleCtx>, port: i64| -> i64 {
        let Some(net) = net(&mut caller) else { return 0 };
        let door = net.next;
        let Some(port) = net.ports.iter_mut().find(|held| i64::from(held.guest) == port && held.door == 0) else { return 0 };
        if let Listener::Bound(listener) = &port.at {
            let Ok(listener) = listener.try_clone().and_then(TcpListener::from_std) else { return -98 };
            port.at = Listener::Heard(listener);
        }
        port.door = door;
        net.next += 1;
        door
    })?;
    linker.func_wrap_async("nautra_kernel", "net_accept", |mut caller: Caller<'_, ModuleCtx>, (door,): (i64,)| {
        Box::new(async move {
            let Some(net) = net(&mut caller) else { return -11i64 };
            if net.open.len() >= MAX_OPEN {
                return -11;
            }
            let found = poll_fn(|cx| {
                Poll::Ready(net.ports.iter_mut().find(|port| port.door == door).and_then(|port| {
                    port.poll_arrived(cx);
                    port.waiting.pop_front()
                }))
            })
            .await;
            let Some((stream, peer)) = found else { return -11 };
            let _ = stream.set_nodelay(true);
            let (from, to) = stream.into_split();
            let id = net.fresh();
            net.open.insert(id, Conn::of(to, from, Some(peer)));
            id
        })
    })?;
    linker.func_wrap("nautra_kernel", "net_peer", |mut caller: Caller<'_, ModuleCtx>, id: i64| -> i64 {
        let Some(peer) = net(&mut caller).and_then(|net| net.open.get(&id)).and_then(|conn| conn.peer) else { return 0 };
        let ip = match peer.ip().to_canonical() {
            IpAddr::V4(ip) if !ip.is_loopback() => i64::from(u32::from(ip)),
            _ => OUTSIDE,
        };
        ip << 16 | i64::from(peer.port())
    })?;
    linker.func_wrap_async("nautra_kernel", "net_shut", |mut caller: Caller<'_, ModuleCtx>, (id,): (i64,)| {
        Box::new(async move {
            let Some(conn) = net(&mut caller).and_then(|net| net.open.get_mut(&id)) else { return -9i64 };
            conn.closing = true;
            conn.flush().await;
            0
        })
    })?;
    linker.func_wrap_async("nautra_kernel", "net_send", |mut caller: Caller<'_, ModuleCtx>, (id, m, at, count): (i64, i32, i64, i64)| {
        Box::new(async move {
            let room = {
                let Some(conn) = net(&mut caller).and_then(|net| net.open.get_mut(&id)) else { return Ok(-9i64) };
                conn.flush().await;
                if conn.broken {
                    return Ok(-32);
                }
                if conn.room() == 0 {
                    tokio::task::yield_now().await;
                    let Some(conn) = net(&mut caller).and_then(|net| net.open.get_mut(&id)) else { return Ok(-9i64) };
                    conn.flush().await;
                    conn.room()
                } else {
                    conn.room()
                }
            };
            let (Ok(at), Ok(count)) = (usize::try_from(at), usize::try_from(count)) else { return Ok(-14) };
            if count == 0 {
                return Ok(0);
            }
            if room == 0 {
                return Ok(-11);
            }
            let memory = memory(&mut caller)?;
            let sent = {
                let data = memory.data(&caller);
                let Some((base, len)) = block(data, m) else { return Ok(-14) };
                if at + count > len {
                    return Ok(-14);
                }
                data[base + at..base + at + count.min(room)].to_vec()
            };
            let Some(conn) = net(&mut caller).and_then(|net| net.open.get_mut(&id)) else { return Ok(-9) };
            conn.out.extend_from_slice(&sent);
            conn.flush().await;
            tokio::task::yield_now().await;
            if let Some(conn) = net(&mut caller).and_then(|net| net.open.get_mut(&id)) {
                conn.flush().await;
            }
            Ok(sent.len() as i64)
        })
    })?;
    linker.func_wrap_async("nautra_kernel", "net_recv", |mut caller: Caller<'_, ModuleCtx>, (id, m, at, count, wait): (i64, i32, i64, i64, i64)| {
        Box::new(async move {
            let (Ok(at), Ok(count)) = (usize::try_from(at), usize::try_from(count)) else { return Ok(-14i64) };
            let got = {
                let Some(conn) = net(&mut caller).and_then(|net| net.open.get_mut(&id)) else { return Ok(-9) };
                if wait == 0 {
                    conn.fill().await;
                    if conn.kept.is_empty() && !conn.ended {
                        tokio::task::yield_now().await;
                        let Some(conn) = net(&mut caller).and_then(|net| net.open.get_mut(&id)) else { return Ok(-9) };
                        conn.flush().await;
                        conn.fill().await;
                        if conn.kept.is_empty() && !conn.ended {
                            return Ok(-11);
                        }
                    }
                }
                let Some(conn) = net(&mut caller).and_then(|net| net.open.get_mut(&id)) else { return Ok(-9) };
                conn.take(count).await
            };
            let memory = memory(&mut caller)?;
            let data = memory.data_mut(&mut caller);
            let Some((base, len)) = block(data, m) else { return Ok(-14) };
            if at + got.len() > len {
                return Ok(-14);
            }
            data[base + at..base + at + got.len()].copy_from_slice(&got);
            Ok(got.len() as i64)
        })
    })?;
    linker.func_wrap_async("nautra_kernel", "net_ready", |mut caller: Caller<'_, ModuleCtx>, (id,): (i64,)| {
        Box::new(async move {
            let Some(conn) = net(&mut caller).and_then(|net| net.open.get_mut(&id)) else { return Ok(8i64) };
            conn.fill().await;
            conn.flush().await;
            let readable = if conn.kept.is_empty() && !conn.ended { 0 } else { 1 };
            let writable = if conn.room() > 0 || conn.broken { 4 } else { 0 };
            Ok(readable | writable | if conn.ended { 16 } else { 0 } | if conn.broken { 8 } else { 0 })
        })
    })?;
    linker.func_wrap_async("nautra_kernel", "net_wait_us", |mut caller: Caller<'_, ModuleCtx>, (us,): (i64,)| {
        Box::new(async move {
            let Some(net) = net(&mut caller) else {
                if us > 0 {
                    rested(Duration::from_micros(us as u64)).await;
                }
                return 0i64;
            };
            let wake = super::kernel_signals::heard();
            if super::kernel_signals::waiting() {
                return 1;
            }
            let changed = poll_fn(|cx| if net.poll_changed(cx) { Poll::Ready(()) } else { Poll::Pending });
            let woken = async {
                tokio::select! {
                    () = changed => {}
                    () = wake.notified() => {}
                }
            };
            if us < 0 {
                woken.await;
                return 1;
            }
            if us == 0 {
                return match tokio::time::timeout(Duration::ZERO, woken).await {
                    Ok(()) => 1,
                    Err(_) => 0,
                };
            }
            tokio::select! {
                biased;
                () = woken => 1,
                () = rested(Duration::from_micros(us as u64)) => 0,
            }
        })
    })?;
    linker.func_wrap("nautra_kernel", "net_close", |mut caller: Caller<'_, ModuleCtx>, id: i64| -> i64 {
        let Some(net) = net(&mut caller) else { return 0 };
        if let Some(port) = net.ports.iter_mut().find(|port| port.door == id) {
            port.door = 0;
            port.waiting.clear();
            return 1;
        }
        match net.open.remove(&id) {
            Some(mut conn) => {
                if !conn.out.is_empty() && !conn.broken {
                    tokio::spawn(async move {
                        let _ = conn.to.write_all(&conn.out).await;
                        let _ = conn.to.shutdown().await;
                    });
                }
                1
            }
            None => 0,
        }
    })?;
    linker.func_wrap_async("nautra_kernel", "input", |mut caller: Caller<'_, ModuleCtx>, (m, at, count): (i32, i64, i64)| {
        Box::new(async move {
            let (Ok(at), Ok(count)) = (usize::try_from(at), usize::try_from(count)) else { return Ok(-14i64) };
            let Some(net) = net(&mut caller) else { return Ok(0) };
            poll_fn(|cx| Poll::Ready(net.input.poll_changed(cx))).await;
            if !net.input.ready() {
                net.asked = true;
                return Ok(-11);
            }
            net.asked = false;
            let got = net.input.take(count);
            let memory = memory(&mut caller)?;
            let data = memory.data_mut(&mut caller);
            let Some((base, len)) = block(data, m) else { return Ok(-14) };
            if at + got.len() > len {
                return Ok(-14);
            }
            data[base + at..base + at + got.len()].copy_from_slice(&got);
            Ok(got.len() as i64)
        })
    })?;
    linker.func_wrap_async("nautra_kernel", "input_ready", |mut caller: Caller<'_, ModuleCtx>, (): ()| {
        Box::new(async move {
            let Some(net) = net(&mut caller) else { return 1i64 };
            poll_fn(|cx| Poll::Ready(net.input.poll_changed(cx))).await;
            net.asked = !net.input.ready();
            i64::from(net.input.ready())
        })
    })?;
    linker.func_wrap_async("nautra_kernel", "signalled", |_caller: Caller<'_, ModuleCtx>, (): ()| {
        Box::new(async move {
            super::kernel_signals::heard();
            super::kernel_signals::taken()
        })
    })?;
    linker.func_wrap("nautra_kernel", "exit", |_caller: Caller<'_, ModuleCtx>, code: i64| -> Result<i64, Error> {
        Err(Error::new(wasmtime_wasi::I32Exit(code as i32)))
    })?;
    linker.func_wrap("nautra_kernel", "net_trust", |mut caller: Caller<'_, ModuleCtx>, buffer: i32| -> Result<i64, Error> {
        let Some(pem) = net(&mut caller).and_then(|net| net.kept.as_ref()).map(|kept| kept.pem().as_bytes().to_vec()) else { return Ok(0) };
        let memory = memory(&mut caller)?;
        let data = memory.data_mut(&mut caller);
        if let Some((base, len)) = block(data, buffer) {
            if len >= pem.len() {
                data[base..base + pem.len()].copy_from_slice(&pem);
            }
        }
        Ok(pem.len() as i64)
    })?;
    Ok(())
}
