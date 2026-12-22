// SPDX-License-Identifier: Apache-2.0
//! class: J — judgment, moving to Almide at step 6b of ADR-0006.
//! Name lookup, held to what the run was granted.
//!
//! wasmtime opens lookup for every name or for none. A run granted
//! `api.example.com:443` needs that one name looked up and no other: a lookup
//! is itself a message to the outside, and it can carry what the guest was
//! given no destination for. This stands in front of wasmtime's
//! `wasi:sockets/ip-name-lookup`, 0.2 and 0.3 alike: it refuses a name the
//! request does not let be looked up, records the decision, and of the
//! addresses a name resolves to hands the guest only those a name may lead
//! to (`resolve.rs`); each one left out is recorded. The guest connects by
//! address, and the socket check holds every connection to the grants
//! whatever a lookup said.

use std::collections::HashMap;
use std::net::IpAddr;
use std::sync::{Arc, Mutex};

use serde_json::Value;
use wasmtime::component::{Accessor, HasData, Linker, Resource};
use wasmtime_wasi::sockets::{WasiSockets, WasiSocketsCtxView, WasiSocketsView};

use super::outbound::Audit;
use super::resolve::{self, Reach};
use super::ComponentCtx;

/// Which names a guest may look up: any, or the ones the request lists.
pub(super) struct Lookups {
    any: bool,
    names: Vec<String>,
    reach: Arc<Reach>,
    audit: Option<Arc<Audit>>,
    /// The name each open 0.2 stream of answers was asked for.
    asked: Mutex<HashMap<u32, String>>,
}

impl Lookups {
    pub(super) fn of(request: &Value, reach: Arc<Reach>, audit: Option<Arc<Audit>>) -> Arc<Lookups> {
        let net = &request["net"];
        let any = net["lookup"]["any"].as_bool().unwrap_or(false);
        let names = net["lookup"]["names"].as_array().into_iter().flatten().filter_map(Value::as_str).map(plain).collect();
        Arc::new(Lookups { any, names, reach, audit, asked: Mutex::new(HashMap::new()) })
    }

    /// Decides one lookup and records it. An address written out is not a
    /// lookup — nothing is asked of anyone — and where it may be connected
    /// to is the socket check's to say.
    fn admits(&self, name: &str) -> bool {
        if is_address(name) {
            return true;
        }
        let admitted = self.any || self.names.contains(&plain(name));
        if let Some(audit) = &self.audit {
            audit.lookup(name, admitted);
        }
        admitted
    }

    /// Whether the guest is told that `name` resolves to `ip`; an address
    /// left out is recorded.
    fn passes(&self, name: &str, ip: IpAddr) -> bool {
        if is_address(name) || self.reach.admits(ip, None) {
            return true;
        }
        if let (Some(audit), Some(range)) = (&self.audit, self.reach.refusing(ip)) {
            audit.refused_address(name, ip, range);
        }
        false
    }
}

fn is_address(name: &str) -> bool {
    name.trim_start_matches('[').trim_end_matches(']').parse::<IpAddr>().is_ok()
}

/// A name as it is compared: without case, and without the root's dot.
fn plain(name: &str) -> String {
    name.trim_end_matches('.').to_ascii_lowercase()
}

/// wasmtime's own sockets, with the run's lookups beside them.
pub(super) struct Guarded;

impl HasData for Guarded {
    type Data<'a> = View<'a>;
}

pub(super) struct View<'a> {
    lookups: Arc<Lookups>,
    sockets: WasiSocketsCtxView<'a>,
}

fn view(ctx: &mut ComponentCtx) -> View<'_> {
    View { lookups: ctx.lookups.clone(), sockets: ctx.sockets() }
}

/// Puts the guard in place of the `ip-name-lookup` wasmtime linked.
pub(super) fn guard(linker: &mut Linker<ComponentCtx>, p2: bool, p3: bool) -> wasmtime::Result<()> {
    linker.allow_shadowing(true);
    if p2 {
        wasmtime_wasi::p2::bindings::sockets::ip_name_lookup::add_to_linker::<ComponentCtx, Guarded>(linker, view)?;
    }
    if p3 {
        wasmtime_wasi::p3::bindings::sockets::ip_name_lookup::add_to_linker::<ComponentCtx, Guarded>(linker, view)?;
    }
    linker.allow_shadowing(false);
    Ok(())
}

mod p2 {
    use wasmtime_wasi::p2::bindings::sockets::ip_name_lookup::{self, HostResolveAddressStream, ResolveAddressStream};
    use wasmtime_wasi::p2::bindings::sockets::network::{self, ErrorCode, IpAddress, Network};
    use wasmtime_wasi::p2::{DynPollable, SocketError};

    use super::{resolve, IpAddr, Resource, View};

    fn std_ip(address: IpAddress) -> IpAddr {
        match address {
            IpAddress::Ipv4((a, b, c, d)) => IpAddr::from([a, b, c, d]),
            IpAddress::Ipv6((a, b, c, d, e, f, g, h)) => IpAddr::from([a, b, c, d, e, f, g, h]),
        }
    }

    impl ip_name_lookup::Host for View<'_> {
        fn resolve_addresses(&mut self, network: Resource<Network>, name: String) -> Result<Resource<ResolveAddressStream>, SocketError> {
            if !self.lookups.admits(&name) {
                return Err(ErrorCode::AccessDenied.into());
            }
            // The test hook's answer (resolve.rs) is handed on as the first
            // address it names, written out, which wasmtime answers itself.
            let asked = resolve::hooked(&name).and_then(|answer| answer.first().map(IpAddr::to_string)).unwrap_or_else(|| name.clone());
            let stream = ip_name_lookup::Host::resolve_addresses(&mut self.sockets, network, asked)?;
            if let Ok(mut open) = self.lookups.asked.lock() {
                open.insert(stream.rep(), name);
            }
            Ok(stream)
        }
    }

    impl HostResolveAddressStream for View<'_> {
        /// The next address the name resolves to that the guest may be told.
        fn resolve_next_address(&mut self, stream: Resource<ResolveAddressStream>) -> Result<Option<IpAddress>, SocketError> {
            let name = self.lookups.asked.lock().ok().and_then(|open| open.get(&stream.rep()).cloned()).unwrap_or_default();
            loop {
                let next = HostResolveAddressStream::resolve_next_address(&mut self.sockets, Resource::new_borrow(stream.rep()))?;
                match next {
                    Some(address) if !self.lookups.passes(&name, std_ip(address)) => continue,
                    other => return Ok(other),
                }
            }
        }

        fn subscribe(&mut self, stream: Resource<ResolveAddressStream>) -> wasmtime::Result<Resource<DynPollable>> {
            HostResolveAddressStream::subscribe(&mut self.sockets, stream)
        }

        async fn drop(&mut self, stream: Resource<ResolveAddressStream>) -> wasmtime::Result<()> {
            if let Ok(mut open) = self.lookups.asked.lock() {
                open.remove(&stream.rep());
            }
            HostResolveAddressStream::drop(&mut self.sockets, stream).await
        }
    }

    // The interface is linked together with the `network` it names its
    // errors and its capability by; those are wasmtime's own, passed on.
    impl network::Host for View<'_> {
        fn convert_error_code(&mut self, error: SocketError) -> wasmtime::Result<ErrorCode> {
            network::Host::convert_error_code(&mut self.sockets, error)
        }

        fn network_error_code(&mut self, error: Resource<wasmtime::Error>) -> wasmtime::Result<Option<ErrorCode>> {
            network::Host::network_error_code(&mut self.sockets, error)
        }
    }

    impl network::HostNetwork for View<'_> {
        fn drop(&mut self, network: Resource<Network>) -> wasmtime::Result<()> {
            network::HostNetwork::drop(&mut self.sockets, network)
        }
    }
}

mod p3 {
    use wasmtime_wasi::p3::bindings::sockets::ip_name_lookup::{ErrorCode, Host, HostWithStore};
    use wasmtime_wasi::p3::bindings::sockets::types::IpAddress;

    use super::{resolve, Accessor, ComponentCtx, Guarded, IpAddr, View, WasiSockets, WasiSocketsView};

    impl HostWithStore<ComponentCtx> for Guarded {
        async fn resolve_addresses(store: &Accessor<ComponentCtx, Self>, name: String) -> wasmtime::Result<Result<Vec<IpAddress>, ErrorCode>> {
            let lookups = store.with(|mut access| access.get().lookups.clone());
            if !lookups.admits(&name) {
                return Ok(Err(ErrorCode::AccessDenied));
            }
            let resolved = match resolve::hooked(&name) {
                Some(answer) => answer.into_iter().map(IpAddress::from).collect(),
                None => {
                    let sockets = store.with_getter::<WasiSockets>(<ComponentCtx as WasiSocketsView>::sockets);
                    match <WasiSockets as HostWithStore<ComponentCtx>>::resolve_addresses(&sockets, name.clone()).await? {
                        Ok(resolved) => resolved,
                        Err(error) => return Ok(Err(error)),
                    }
                }
            };
            let passed: Vec<IpAddress> = resolved.iter().copied().filter(|address| lookups.passes(&name, IpAddr::from(*address))).collect();
            // A name that resolves only to addresses the guest may not be
            // told of is refused as a name that was not granted is.
            if passed.is_empty() && !resolved.is_empty() {
                return Ok(Err(ErrorCode::AccessDenied));
            }
            Ok(Ok(passed))
        }
    }

    impl Host for View<'_> {}
}
