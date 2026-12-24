// SPDX-License-Identifier: Apache-2.0
//! class: J — judgment, moving to Almide at step 6b of ADR-0006.
//! Where a granted name leads, and the connection made to it.
//!
//! A destination granted by name is reached at whatever the name resolves
//! to, and that answer is somebody else's: a name can point at this machine,
//! at the network around it, or at the link-local address where a cloud
//! keeps its instance credentials. So every address a name resolves to is
//! checked against the ranges the request refuses (`net.refused`, which is
//! `grants.NOT_PUBLIC`, decided in Almide) before anything is connected to
//! it, and what is connected to is that checked address: the name is never
//! handed to code that would look it up again, so a second answer
//! (DNS rebinding) reaches nothing that was not checked. An address in a
//! refused range is reached only when the run grants it as itself: the
//! address, or a range written out that holds it (`0.0.0.0/0` and `::/0`
//! among them). `public`, and `*`, which is `public`, reach any address
//! outside the refused ranges, by name or as written, and none inside.
//!
//! For tests only, `NAUTRA_TEST_RESOLVE` answers for names instead of the
//! system's resolver (see `hooked`). It is read from nautra's own
//! environment, which a workload never sets, and what it answers is checked
//! like any other answer, so it can open nothing a real answer could not.

use std::collections::HashMap;
use std::future::Future;
use std::io;
use std::net::{IpAddr, SocketAddr, ToSocketAddrs};
use std::pin::Pin;
use std::sync::{Arc, LazyLock, Mutex};
use std::task::{ready, Context, Poll};
use std::time::Duration;

use hyper::body::{Body, Bytes, Frame, SizeHint};
use serde_json::Value;
use wasmtime_wasi_http::{Error, RequestOptions};

use super::{address_rule, rule_port, NetRule, Range};

/// What the addresses a destination leads to are held to.
pub(super) struct Reach {
    /// Ranges a name, `public` and `*` may not lead into.
    refused: Vec<Range>,
    /// The grants written as addresses (an address, a range): what may be
    /// reached inside `refused` all the same.
    explicit: Vec<NetRule>,
    /// The ports `public` is granted on (`None`: every port).
    public: Vec<Option<u16>>,
}

impl Reach {
    /// From the request's `net`. An entry that cannot be read opens nothing;
    /// the run was already refused for it when its sockets were set up.
    pub(super) fn of(net: &Value) -> Arc<Reach> {
        Arc::new(Reach::read(net))
    }

    fn read(net: &Value) -> Reach {
        let listed = net["mode"].as_str() == Some("list");
        let explicit = if listed {
            net["allow"].as_array().into_iter().flatten().filter_map(|entry| address_rule(entry).ok().flatten()).collect()
        } else {
            Vec::new()
        };
        let public = if listed {
            net["ranges"].as_array().into_iter().flatten().filter_map(|entry| rule_port(entry).ok()).collect()
        } else {
            Vec::new()
        };
        let refused = net["refused"].as_array().into_iter().flatten().filter_map(|range| Range::of(range.as_str()?).ok()).collect();
        Reach { refused, explicit, public }
    }

    /// As `of`, for outbound HTTP, with the hosts HTTP is opened to besides
    /// (a host a secret is bound to, a host named to authenticate to). One of
    /// them that is written as an address is that address granted as itself,
    /// on its port, as `--allow-net` would grant it; one that is a name is a
    /// name, and leads where a name may.
    pub(super) fn with_hosts<'a>(net: &Value, hosts: impl Iterator<Item = (&'a str, u16)>) -> Arc<Reach> {
        let mut reach = Reach::read(net);
        reach.explicit.extend(hosts.filter_map(|(host, port)| {
            let ip = host.parse::<IpAddr>().ok()?;
            Some(NetRule { to: Some(Range::single(ip)), port: Some(port), except: Vec::new() })
        }));
        Arc::new(reach)
    }

    /// The refused range `ip` is in, if it is in one.
    pub(super) fn refusing(&self, ip: IpAddr) -> Option<&Range> {
        let ip = ip.to_canonical();
        self.refused.iter().find(|range| range.holds(ip))
    }

    /// Whether a name may lead to `ip` on `port` (`None`: on some port): it is
    /// outside every refused range, or a grant names it as an address.
    pub(super) fn admits(&self, ip: IpAddr, port: Option<u16>) -> bool {
        self.refusing(ip).is_none() || self.explicit.iter().any(|rule| rule.covers(ip, port))
    }

    /// Whether `public` is granted on `port`.
    pub(super) fn public_on(&self, port: u16) -> bool {
        self.public.iter().any(|granted| granted.is_none_or(|granted| granted == port))
    }

    /// Whether a request to a host no grant names may go out on `port`, to be
    /// held by the addresses it leads to: `public` is granted there, or a
    /// range of every address (`0.0.0.0/0`, `::/0`) is.
    pub(super) fn opens_any_host(&self, port: u16) -> bool {
        self.public_on(port) || self.explicit.iter().any(|rule| rule.to.as_ref().is_some_and(|range| range.bits == 0) && rule.port.is_none_or(|granted| granted == port))
    }

    /// Whether a destination reached on `port` may lead to `ip`. `named`:
    /// the destination was granted by its name, which leads where `public`
    /// would. Otherwise `ip` itself has to be granted: by `public`, outside
    /// the refused ranges, or by an address or a range that holds it.
    pub(super) fn reaches(&self, ip: IpAddr, port: u16, named: bool) -> bool {
        self.explicit.iter().any(|rule| rule.covers(ip, Some(port))) || (self.refusing(ip).is_none() && (named || self.public_on(port)))
    }
}

/// How to reach `ip` on `port` when it is in `range`, refused to a name and to
/// `public`: the grants that would open it, as they are written on `run`.
pub(super) fn how_to_reach(ip: IpAddr, port: Option<u16>, range: &Range) -> String {
    let ip = ip.to_canonical();
    let address = if ip.is_ipv6() { format!("[{ip}]") } else { ip.to_string() };
    let port = port.map_or("PORT".to_owned(), |port| port.to_string());
    format!("grant the address itself, --allow-net {address}:{port}, or a range that holds it, such as --allow-net {range}:{port}")
}

/// Says once, on stderr, that `*` or `public` left `ip:port` out and how to
/// reach it. A run that relied on `*` reaching this machine or a private
/// network is told what changed, not only that it was refused: the guest
/// sees a refusal with no words of the host's in it.
pub(super) fn tell_inward(ip: IpAddr, port: u16, range: &Range) {
    static TOLD: LazyLock<Mutex<std::collections::HashSet<SocketAddr>>> = LazyLock::new(Default::default);
    let addr = SocketAddr::new(ip.to_canonical(), port);
    let mut told = TOLD.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    if told.insert(addr) {
        eprintln!("nautra: {addr} is in {range}, not on the public internet, and * and public reach only the public internet: to reach it, {}", how_to_reach(ip, Some(port), range));
    }
}

/// A name as it is compared: without case, and without the root's dot.
fn plain(name: &str) -> String {
    name.trim_end_matches('.').to_ascii_lowercase()
}

/// Test hook. `NAUTRA_TEST_RESOLVE=NAME=ANSWER[|ANSWER…][;NAME=…]`, each
/// ANSWER a comma-separated list of addresses, answers for NAME in place of
/// the system's resolver: the first lookup of NAME in this process gets the
/// first ANSWER, the next the next, and the last repeats. It exists so that
/// the integration suite can make a name resolve to loopback, a private
/// address, cloud metadata or a changing answer without any DNS; it is not a
/// setting, and nothing but a test sets it.
static ANSWERS: LazyLock<HashMap<String, Vec<Vec<IpAddr>>>> = LazyLock::new(|| {
    let mut answers = HashMap::new();
    for entry in std::env::var("NAUTRA_TEST_RESOLVE").unwrap_or_default().split(';') {
        let Some((name, written)) = entry.split_once('=') else { continue };
        let sequence: Option<Vec<Vec<IpAddr>>> =
            written.split('|').map(|answer| answer.split(',').map(|ip| ip.trim().parse().ok()).collect()).collect();
        if let Some(sequence) = sequence.filter(|sequence| !sequence.is_empty()) {
            answers.insert(plain(name), sequence);
        }
    }
    answers
});

static ASKED: LazyLock<Mutex<HashMap<String, usize>>> = LazyLock::new(|| Mutex::new(HashMap::new()));

/// The test hook's answer for `name`, when it has one.
pub(super) fn hooked(name: &str) -> Option<Vec<IpAddr>> {
    let name = plain(name);
    let sequence = ANSWERS.get(&name)?;
    let mut asked = ASKED.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    let count = asked.entry(name).or_insert(0);
    let answer = sequence[(*count).min(sequence.len() - 1)].clone();
    *count += 1;
    Some(answer)
}

fn literal(host: &str) -> Option<IpAddr> {
    host.trim_start_matches('[').trim_end_matches(']').parse().ok()
}

/// Every address `host` resolves to, now, on this thread.
pub(super) fn resolve_now(host: &str) -> io::Result<Vec<IpAddr>> {
    if let Some(ip) = literal(host).map(|ip| vec![ip]).or_else(|| hooked(host)) {
        return Ok(ip);
    }
    Ok((host, 0).to_socket_addrs()?.map(|addr| addr.ip()).collect())
}

/// Every address `host` resolves to.
pub(super) async fn resolve(host: &str) -> io::Result<Vec<IpAddr>> {
    if let Some(ip) = literal(host).map(|ip| vec![ip]).or_else(|| hooked(host)) {
        return Ok(ip);
    }
    Ok(tokio::net::lookup_host((host, 0)).await?.map(|addr| addr.ip()).collect())
}

type Sent = (http::Response<Incoming>, Box<dyn Future<Output = Result<(), Error>> + Send>);

/// Sends `request` over a connection to one of `addresses`, tried in order,
/// and never to the name in its URL, which is used only for TLS: the server
/// name asked for and the certificate checked. Returns the response, the
/// future that drives the connection, and the address it was made to.
///
/// Adapted from wasmtime-wasi-http's `default_send_request` (Apache-2.0 WITH
/// LLVM-exception), which connects by name; the timeouts mean the same.
pub(super) async fn send(
    mut request: http::Request<wasmtime_wasi_http::WasiBody>,
    options: Option<RequestOptions>,
    addresses: &[IpAddr],
    port: u16,
) -> Result<(Sent, SocketAddr), Error> {
    use tokio::net::TcpStream;
    let connect_timeout = options.and_then(|o| o.connect_timeout).unwrap_or(Duration::from_secs(600));
    let first_byte_timeout = options.and_then(|o| o.first_byte_timeout).unwrap_or(Duration::from_secs(600));
    let between_bytes_timeout = options.and_then(|o| o.between_bytes_timeout).unwrap_or(Duration::from_secs(600)).max(Duration::new(0, 1));
    let use_tls = request.uri().scheme() == Some(&http::uri::Scheme::HTTPS);
    let host = request.uri().host().unwrap_or("").to_owned();

    let mut connected = None;
    let mut last = Error::DestinationNotFound;
    for ip in addresses {
        let addr = SocketAddr::new(*ip, port);
        match tokio::time::timeout(connect_timeout, TcpStream::connect(addr)).await {
            Ok(Ok(stream)) => {
                connected = Some((stream, addr));
                break;
            }
            Ok(Err(error)) => last = Error::Connect(error),
            Err(_) => last = Error::ConnectionTimeout,
        }
    }
    let Some((stream, addr)) = connected else { return Err(last) };
    let stream = Unvectored(stream);

    let stream: Box<dyn Stream> = if use_tls {
        let name = match literal(&host) {
            Some(ip) => rustls::pki_types::ServerName::from(ip),
            None => rustls::pki_types::ServerName::try_from(host.clone()).map_err(|_| Error::HttpRequestUriInvalid)?,
        };
        let provider = Arc::new(rustls::crypto::ring::default_provider());
        let config = rustls::ClientConfig::builder_with_provider(provider)
            .with_safe_default_protocol_versions()
            .map_err(|error| Error::Tls(io::Error::other(error)))?
            .with_root_certificates(roots())
            .with_no_client_auth();
        let connector = tokio_rustls::TlsConnector::from(Arc::new(config));
        Box::new(connector.connect(name, stream).await.map_err(Error::Tls)?)
    } else {
        Box::new(stream)
    };
    let (mut sender, conn) = tokio::time::timeout(
        connect_timeout,
        hyper::client::conn::http1::Builder::new().handshake(wasmtime_wasi_http::io::TokioIo::new(stream)),
    )
    .await
    .map_err(|_| Error::ConnectionTimeout)??;

    // The request line carries the path only; the scheme and the authority
    // are for a proxy.
    *request.uri_mut() = http::Uri::builder()
        .path_and_query(request.uri().path_and_query().map(|p| p.as_str()).unwrap_or("/"))
        .build()
        .map_err(|_| Error::HttpRequestUriInvalid)?;

    let send = async move {
        let response = tokio::time::timeout(first_byte_timeout, sender.send_request(request))
            .await
            .map_err(|_| Error::ConnectionReadTimeout)?
            .map_err(Error::from)?;
        let mut timeout = tokio::time::interval(between_bytes_timeout);
        timeout.reset();
        Ok::<_, Error>(response.map(|incoming| Incoming { incoming, timeout }))
    };
    let mut send = std::pin::pin!(send);
    let mut conn = Some(conn);
    // Waits for the response while driving the connection's I/O.
    let response = std::future::poll_fn(|cx| match send.as_mut().poll(cx) {
        Poll::Ready(result) => Poll::Ready(result),
        Poll::Pending => {
            let Some(fut) = conn.as_mut() else { return Poll::Pending };
            let done = ready!(Pin::new(fut).poll(cx));
            conn = None;
            match done {
                Ok(()) => send.as_mut().poll(cx),
                Err(error) => Poll::Ready(Err(Error::from(error))),
            }
        }
    })
    .await?;
    let io = async move {
        let Some(conn) = conn.take() else { return Ok(()) };
        conn.await.map_err(|error| if error.is_timeout() { Error::HttpResponseTimeout } else { error.into() })
    };
    Ok(((response, Box::new(io)), addr))
}

/// The authorities a destination's certificate is checked against.
/// `NAUTRA_TEST_ROOT`, a PEM file, adds one so that the integration suite can
/// serve HTTPS itself; like `NAUTRA_TEST_RESOLVE`, it is not a setting.
fn roots() -> rustls::RootCertStore {
    use rustls::pki_types::pem::PemObject;
    let mut roots = rustls::RootCertStore { roots: webpki_roots::TLS_SERVER_ROOTS.into() };
    if let Some(added) = std::env::var_os("NAUTRA_TEST_ROOT").and_then(|path| rustls::pki_types::CertificateDer::from_pem_file(path).ok()) {
        let _ = roots.add(added);
    }
    roots
}

struct Unvectored(tokio::net::TcpStream);

impl tokio::io::AsyncRead for Unvectored {
    fn poll_read(mut self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &mut tokio::io::ReadBuf<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.0).poll_read(cx, buf)
    }
}

impl tokio::io::AsyncWrite for Unvectored {
    fn poll_write(mut self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &[u8]) -> Poll<io::Result<usize>> {
        Pin::new(&mut self.0).poll_write(cx, buf)
    }

    fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.0).poll_flush(cx)
    }

    fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.0).poll_shutdown(cx)
    }
}

trait Stream: tokio::io::AsyncRead + tokio::io::AsyncWrite + Send + Sync + Unpin + 'static {}
impl<T> Stream for T where T: tokio::io::AsyncRead + tokio::io::AsyncWrite + Send + Sync + Unpin + 'static {}

/// A response body that fails when nothing arrives for the time between
/// bytes the request allows.
pub(super) struct Incoming {
    incoming: hyper::body::Incoming,
    timeout: tokio::time::Interval,
}

impl Body for Incoming {
    type Data = Bytes;
    type Error = Error;

    fn poll_frame(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Result<Frame<Bytes>, Error>>> {
        match Pin::new(&mut self.incoming).poll_frame(cx) {
            Poll::Ready(None) => Poll::Ready(None),
            Poll::Ready(Some(Err(error))) => Poll::Ready(Some(Err(if error.is_timeout() { Error::HttpResponseTimeout } else { Error::from(error) }))),
            Poll::Ready(Some(Ok(frame))) => {
                self.timeout.reset();
                Poll::Ready(Some(Ok(frame)))
            }
            Poll::Pending => {
                ready!(self.timeout.poll_tick(cx));
                Poll::Ready(Some(Err(Error::ConnectionReadTimeout)))
            }
        }
    }

    fn is_end_stream(&self) -> bool {
        self.incoming.is_end_stream()
    }

    fn size_hint(&self) -> SizeHint {
        self.incoming.size_hint()
    }
}
