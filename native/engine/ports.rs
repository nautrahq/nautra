// SPDX-License-Identifier: Apache-2.0
//! class: A — wasmtime/WASI host plumbing. Removed at step 6b, replaced by wasmhost's BindAt.
//! A published port, placed where the run line says (ADR-0007, ADR-0008).
//!
//! `-p 16379:6379` is port 16379 of this machine, on this machine only, and
//! port 6379 of the workload. A container has a world of its own to bind
//! 6379 in, on any address, and its engine joins that to the machine's port.
//! A Wasm workload binds sockets of the machine itself, so this stands in
//! front of wasmtime's `wasi:sockets/tcp` (0.2) and does the joining at the
//! bind: a bind to the workload's port, on whatever address the workload
//! chose, is made at the address and port of this machine the line names,
//! and the workload is told the address it asked for whenever it asks where
//! its socket is. The socket check then holds the bind to the grants as it
//! holds every other.
//!
//! A bind to a port the line does not publish is passed on as it was asked,
//! and is refused by the check. WASI 0.3's sockets are passed on unchanged.

use std::collections::HashMap;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr};
use std::sync::{Arc, Mutex};

use serde_json::Value;
use wasmtime::component::{HasData, Linker, Resource};
use wasmtime_wasi::sockets::{WasiSockets, WasiSocketsCtxView, WasiSocketsView};

use super::ComponentCtx;

/// The run's published ports: for each port of the workload, the address of
/// this machine it is placed at.
pub(super) struct Ports {
    placed: HashMap<u16, SocketAddr>,
    /// The address each bound socket was asked for, by its resource's
    /// number, so that it is the one the workload is told.
    asked: Mutex<HashMap<u32, SocketAddr>>,
}

impl Ports {
    pub(super) fn of(request: &Value) -> Arc<Ports> {
        let placed = request["net"]["published"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|entry| {
                let host = entry["host"].as_str()?.parse::<SocketAddr>().ok()?;
                let guest = u16::try_from(entry["guest"].as_u64()?).ok()?;
                Some((guest, host))
            })
            .collect();
        Arc::new(Ports { placed, asked: Mutex::new(HashMap::new()) })
    }

    /// Where a bind the workload asked for is made: at the address of this
    /// machine its port is published at, in the family of the socket, or
    /// where it asked when its port is not published.
    fn place(&self, asked: SocketAddr) -> SocketAddr {
        match self.placed.get(&asked.port()) {
            Some(host) => SocketAddr::new(in_family(host.ip(), asked.is_ipv6()), host.port()),
            None => asked,
        }
    }
}

/// An address of this machine in the family a socket was made for: this
/// machine's own address or every address, as the line wrote it, said in
/// the other family when the socket is of that one. An address that has no
/// counterpart is left as it is, and a bind of the wrong family fails as it
/// would.
fn in_family(ip: IpAddr, v6: bool) -> IpAddr {
    match (ip, v6) {
        (IpAddr::V4(v4), true) if v4.is_loopback() => IpAddr::V6(Ipv6Addr::LOCALHOST),
        (IpAddr::V4(v4), true) if v4.is_unspecified() => IpAddr::V6(Ipv6Addr::UNSPECIFIED),
        (IpAddr::V6(v6), false) if v6.is_loopback() => IpAddr::V4(Ipv4Addr::LOCALHOST),
        (IpAddr::V6(v6), false) if v6.is_unspecified() => IpAddr::V4(Ipv4Addr::UNSPECIFIED),
        (other, _) => other,
    }
}

/// wasmtime's own TCP sockets, with the run's published ports beside them.
pub(super) struct Placed;

impl HasData for Placed {
    type Data<'a> = View<'a>;
}

pub(super) struct View<'a> {
    ports: Arc<Ports>,
    sockets: WasiSocketsCtxView<'a>,
}

fn view(ctx: &mut ComponentCtx) -> View<'_> {
    View { ports: ctx.ports.clone(), sockets: ctx.sockets() }
}

/// Puts the stand-in in place of the 0.2 `tcp` wasmtime linked.
pub(super) fn place(linker: &mut Linker<ComponentCtx>) -> wasmtime::Result<()> {
    linker.allow_shadowing(true);
    wasmtime_wasi::p2::bindings::sockets::tcp::add_to_linker::<ComponentCtx, Placed>(linker, view)?;
    linker.allow_shadowing(false);
    Ok(())
}

mod p2 {
    use wasmtime_wasi::p2::bindings::sockets::network::{self, ErrorCode, IpAddressFamily, IpSocketAddress, Network};
    use wasmtime_wasi::p2::bindings::io::error::Error as IoError;
    use wasmtime_wasi::p2::bindings::sockets::tcp::{self, HostTcpSocket, ShutdownType, TcpSocket};
    use wasmtime_wasi::p2::{DynInputStream, DynOutputStream, DynPollable, SocketError};

    use super::{Resource, SocketAddr, View};

    type Result<T> = std::result::Result<T, SocketError>;

    impl tcp::Host for View<'_> {}

    // The bindings of `tcp` ask for `network`'s errors to be converted by
    // the same view; that is wasmtime's to do, as it always was.
    impl network::Host for View<'_> {
        fn convert_error_code(&mut self, error: SocketError) -> wasmtime::Result<ErrorCode> {
            network::Host::convert_error_code(&mut self.sockets, error)
        }
        fn network_error_code(&mut self, err: Resource<IoError>) -> wasmtime::Result<Option<ErrorCode>> {
            network::Host::network_error_code(&mut self.sockets, err)
        }
    }

    impl network::HostNetwork for View<'_> {
        fn drop(&mut self, this: Resource<Network>) -> wasmtime::Result<()> {
            network::HostNetwork::drop(&mut self.sockets, this)
        }
    }

    impl HostTcpSocket for View<'_> {
        async fn start_bind(&mut self, this: Resource<TcpSocket>, network: Resource<Network>, local_address: IpSocketAddress) -> Result<()> {
            let asked = SocketAddr::from(local_address);
            let placed = self.ports.place(asked);
            let rep = this.rep();
            self.sockets.start_bind(this, network, placed.into()).await?;
            if placed != asked {
                self.ports.asked.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).insert(rep, asked);
            }
            Ok(())
        }
        fn finish_bind(&mut self, this: Resource<TcpSocket>) -> Result<()> {
            self.sockets.finish_bind(this)
        }
        fn start_connect(&mut self, this: Resource<TcpSocket>, network: Resource<Network>, remote_address: IpSocketAddress) -> Result<()> {
            self.sockets.start_connect(this, network, remote_address)
        }
        fn finish_connect(&mut self, this: Resource<TcpSocket>) -> Result<(Resource<DynInputStream>, Resource<DynOutputStream>)> {
            self.sockets.finish_connect(this)
        }
        async fn start_listen(&mut self, this: Resource<TcpSocket>) -> Result<()> {
            self.sockets.start_listen(this).await
        }
        fn finish_listen(&mut self, this: Resource<TcpSocket>) -> Result<()> {
            self.sockets.finish_listen(this)
        }
        fn accept(&mut self, this: Resource<TcpSocket>) -> Result<(Resource<TcpSocket>, Resource<DynInputStream>, Resource<DynOutputStream>)> {
            self.sockets.accept(this)
        }
        fn local_address(&mut self, this: Resource<TcpSocket>) -> Result<IpSocketAddress> {
            let asked = self.ports.asked.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).get(&this.rep()).copied();
            match asked {
                // Checked first, so that a socket that is not bound says so.
                Some(asked) => self.sockets.local_address(this).map(|_| asked.into()),
                None => self.sockets.local_address(this),
            }
        }
        fn remote_address(&mut self, this: Resource<TcpSocket>) -> Result<IpSocketAddress> {
            self.sockets.remote_address(this)
        }
        fn is_listening(&mut self, this: Resource<TcpSocket>) -> wasmtime::Result<bool> {
            self.sockets.is_listening(this)
        }
        fn address_family(&mut self, this: Resource<TcpSocket>) -> wasmtime::Result<IpAddressFamily> {
            self.sockets.address_family(this)
        }
        fn set_listen_backlog_size(&mut self, this: Resource<TcpSocket>, value: u64) -> Result<()> {
            self.sockets.set_listen_backlog_size(this, value)
        }
        fn keep_alive_enabled(&mut self, this: Resource<TcpSocket>) -> Result<bool> {
            self.sockets.keep_alive_enabled(this)
        }
        fn set_keep_alive_enabled(&mut self, this: Resource<TcpSocket>, value: bool) -> Result<()> {
            self.sockets.set_keep_alive_enabled(this, value)
        }
        fn keep_alive_idle_time(&mut self, this: Resource<TcpSocket>) -> Result<u64> {
            self.sockets.keep_alive_idle_time(this)
        }
        fn set_keep_alive_idle_time(&mut self, this: Resource<TcpSocket>, value: u64) -> Result<()> {
            self.sockets.set_keep_alive_idle_time(this, value)
        }
        fn keep_alive_interval(&mut self, this: Resource<TcpSocket>) -> Result<u64> {
            self.sockets.keep_alive_interval(this)
        }
        fn set_keep_alive_interval(&mut self, this: Resource<TcpSocket>, value: u64) -> Result<()> {
            self.sockets.set_keep_alive_interval(this, value)
        }
        fn keep_alive_count(&mut self, this: Resource<TcpSocket>) -> Result<u32> {
            self.sockets.keep_alive_count(this)
        }
        fn set_keep_alive_count(&mut self, this: Resource<TcpSocket>, value: u32) -> Result<()> {
            self.sockets.set_keep_alive_count(this, value)
        }
        fn hop_limit(&mut self, this: Resource<TcpSocket>) -> Result<u8> {
            self.sockets.hop_limit(this)
        }
        fn set_hop_limit(&mut self, this: Resource<TcpSocket>, value: u8) -> Result<()> {
            self.sockets.set_hop_limit(this, value)
        }
        fn receive_buffer_size(&mut self, this: Resource<TcpSocket>) -> Result<u64> {
            self.sockets.receive_buffer_size(this)
        }
        fn set_receive_buffer_size(&mut self, this: Resource<TcpSocket>, value: u64) -> Result<()> {
            self.sockets.set_receive_buffer_size(this, value)
        }
        fn send_buffer_size(&mut self, this: Resource<TcpSocket>) -> Result<u64> {
            self.sockets.send_buffer_size(this)
        }
        fn set_send_buffer_size(&mut self, this: Resource<TcpSocket>, value: u64) -> Result<()> {
            self.sockets.set_send_buffer_size(this, value)
        }
        fn subscribe(&mut self, this: Resource<TcpSocket>) -> wasmtime::Result<Resource<DynPollable>> {
            self.sockets.subscribe(this)
        }
        fn shutdown(&mut self, this: Resource<TcpSocket>, shutdown_type: ShutdownType) -> Result<()> {
            self.sockets.shutdown(this, shutdown_type)
        }
        fn drop(&mut self, this: Resource<TcpSocket>) -> wasmtime::Result<()> {
            self.ports.asked.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).remove(&this.rep());
            HostTcpSocket::drop(&mut self.sockets, this)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ports(entries: &[(&str, u16)]) -> Ports {
        let request = serde_json::json!({"net": {"published": entries.iter().map(|(host, guest)| serde_json::json!({"host": host, "guest": guest})).collect::<Vec<_>>()}});
        Arc::try_unwrap(Ports::of(&request)).ok().unwrap()
    }

    #[test]
    fn a_bind_to_a_published_port_is_made_where_the_line_says() {
        let p = ports(&[("127.0.0.1:16379", 6379)]);
        assert_eq!(p.place("0.0.0.0:6379".parse().unwrap()), "127.0.0.1:16379".parse().unwrap());
        assert_eq!(p.place("127.0.0.1:6379".parse().unwrap()), "127.0.0.1:16379".parse().unwrap());
        assert_eq!(p.place("[::]:6379".parse().unwrap()), "[::1]:16379".parse().unwrap());
        assert_eq!(p.place("0.0.0.0:8080".parse().unwrap()), "0.0.0.0:8080".parse().unwrap());
        let every = ports(&[("0.0.0.0:6379", 6379)]);
        assert_eq!(every.place("[::]:6379".parse().unwrap()), "[::]:6379".parse().unwrap());
    }
}
