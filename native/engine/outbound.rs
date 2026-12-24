// SPDX-License-Identifier: Apache-2.0
//! class: J — judgment, moving to Almide at step 6b of ADR-0006.
//! What leaves a guest over `wasi:http`: which destinations it may reach,
//! which secrets are put on which requests, which requests are authenticated
//! as the host, and the record of all three.
//!
//! `wasi:http` hands the host a whole request rather than a socket, so this is
//! the one place every outbound HTTP request passes through, before any
//! connection exists.

use std::fs::File;
use std::future::Future;
use std::io::Write;
use std::net::{IpAddr, SocketAddr};
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

use http::HeaderValue;
use hyper::body::Bytes;
use serde_json::{json, Value};
use wasmtime_wasi_http::{Error, RequestOptions, WasiBody, WasiHttpHooks};

use super::journal::Journal;
use super::only::{same_host, Only};
use super::{auth, basic};
use super::resolve::{self, Reach};
use super::Range;
use super::tools::{self, Tools};

/// The record of what a run did at its boundary: one JSON object per line,
/// appended. A line that cannot be written is dropped rather than failing
/// the run it describes. Each line is given the fields the request's
/// `audit_fields` holds (the format's version, src/audit.almd).
pub(super) struct Audit(Mutex<File>, serde_json::Map<String, Value>);

impl Audit {
    /// Opens the file the request names, or `None` when it names none.
    pub(super) fn of(request: &Value) -> Result<Option<Arc<Audit>>, String> {
        let Some(path) = request["audit"].as_str().filter(|path| !path.is_empty()) else { return Ok(None) };
        let file = super::files::append(path, false).map_err(|error| format!("cannot open {path}: {error}"))?;
        let fields = request["audit_fields"].as_object().cloned().unwrap_or_default();
        Ok(Some(Arc::new(Audit(Mutex::new(file), fields))))
    }

    pub(super) fn record(&self, mut record: Value) {
        for (name, value) in &self.1 {
            record[name] = value.clone();
        }
        record["time"] = json!(now_utc());
        if let Ok(mut file) = self.0.lock() {
            let _ = writeln!(file, "{record}");
        }
    }

    /// One socket use the guest attempted and how it was decided; `reason`,
    /// for a refusal that a grant written out would turn around.
    pub(super) fn socket(&self, addr: &SocketAddr, usage: &str, admitted: bool, reason: Option<String>) {
        let mut record = json!({
            "kind": "socket",
            "decision": if admitted { "allow" } else { "deny" },
            "use": usage,
            "address": addr.ip().to_string(),
            "port": addr.port(),
        });
        if let Some(reason) = reason {
            record["reason"] = json!(reason);
        }
        self.record(record);
    }

    /// A connection to a name refused before it was made: under `--linux`
    /// the guest's kernel connects by name, so the name is what there is.
    pub(super) fn refused_name(&self, name: &str, port: u16, reason: &str) {
        self.record(json!({
            "kind": "socket",
            "decision": "deny",
            "use": "TcpConnect",
            "name": name.chars().take(255).collect::<String>(),
            "port": port,
            "reason": reason,
        }));
    }

    /// One name the guest asked to have looked up and how it was decided.
    /// The name is the guest's text, so only so much of it is kept.
    pub(super) fn lookup(&self, name: &str, admitted: bool) {
        self.record(json!({
            "kind": "lookup",
            "decision": if admitted { "allow" } else { "deny" },
            "name": name.chars().take(255).collect::<String>(),
        }));
    }

    /// An address `name` resolved to, left out because it is in a range the
    /// run reaches only by granting the address itself.
    pub(super) fn refused_address(&self, name: &str, ip: IpAddr, range: &Range) {
        self.record(json!({
            "kind": "lookup",
            "decision": "deny",
            "name": name.chars().take(255).collect::<String>(),
            "address": ip.to_string(),
            "reason": format!("{name} resolves to {ip}, in {range}, which a name, * and public do not reach: {}", resolve::how_to_reach(ip, None, range)),
        }));
    }
}

/// The current time as `YYYY-MM-DDTHH:MM:SSZ`.
fn now_utc() -> String {
    let seconds = SystemTime::now().duration_since(UNIX_EPOCH).map(|elapsed| elapsed.as_secs()).unwrap_or(0) as i64;
    let (days, rest) = (seconds.div_euclid(86_400), seconds.rem_euclid(86_400));
    // Days since 1970-01-01 to a civil date (Howard Hinnant's algorithm).
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let day_of_era = z.rem_euclid(146_097);
    let year_of_era = (day_of_era - day_of_era / 1_460 + day_of_era / 36_524 - day_of_era / 146_096) / 365;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let month_index = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * month_index + 2) / 5 + 1;
    let month = if month_index < 10 { month_index + 3 } else { month_index - 9 };
    let year = year_of_era + era * 400 + i64::from(month <= 2);
    format!("{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}Z", rest / 3600, rest % 3600 / 60, rest % 60)
}

/// A secret the guest may use without ever holding it. The guest is given
/// `placeholder` in place of the value; the value is put on a request only
/// when the request goes to one of `hosts`.
struct Secret {
    name: String,
    placeholder: String,
    value: String,
    hosts: Vec<(String, u16)>,
}

impl Secret {
    fn of(entry: &Value) -> Option<Secret> {
        let hosts = entry["hosts"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|host| Some((host["host"].as_str()?.to_owned(), u16::try_from(host["port"].as_u64()?).ok()?)))
            .collect();
        Some(Secret {
            name: entry["name"].as_str()?.to_owned(),
            placeholder: entry["placeholder"].as_str().filter(|text| !text.is_empty())?.to_owned(),
            value: entry["value"].as_str()?.to_owned(),
            hosts,
        })
    }

    fn bound_to(&self, host: &str, port: u16) -> bool {
        self.hosts.iter().any(|(bound, bound_port)| same_host(bound, host) && *bound_port == port)
    }
}

/// A destination whose requests are authenticated on the way out, as the
/// host (ADR-0004). The guest holds nothing and writes nothing for it.
///
/// How is not known here. `scheme` and `params` are handed back, as they
/// came, to nautra's answering copy, which knows the scheme; `body` is the
/// one thing this side is told about it: whether each request's body is to
/// be read whole and hashed. `answering` is the executable the copy is
/// started from, found in Almide when the run was prepared.
#[derive(Clone)]
struct AuthGrant {
    scheme: String,
    params: Value,
    host: String,
    port: u16,
    body: bool,
    answering: String,
}

impl AuthGrant {
    fn of(entry: &Value, answering: &str) -> Option<AuthGrant> {
        Some(AuthGrant {
            scheme: entry["scheme"].as_str()?.to_owned(),
            params: entry["params"].clone(),
            host: entry["host"].as_str()?.to_owned(),
            port: u16::try_from(entry["port"].as_u64()?).ok()?,
            body: entry["body"].as_bool().unwrap_or(false),
            answering: answering.to_owned(),
        })
    }

    fn bound_to(&self, host: &str, port: u16) -> bool {
        same_host(&self.host, host) && self.port == port
    }
}

/// The largest body read whole for a scheme that asks for its hash.
const MAX_HASHED_BODY: usize = 32 << 20;

/// Authenticates `request` as `grant` says: describes it to nautra's
/// answering copy, drops the headers the copy names — the scheme's own, so
/// that a guest cannot bring credentials made elsewhere through a host
/// nautra answers for — and puts on the ones it gives. `Err` is why not.
async fn authenticate(request: http::Request<WasiBody>, grant: &AuthGrant) -> Result<http::Request<WasiBody>, String> {
    use http_body_util::BodyExt;
    use sha2::Digest;
    let (mut parts, body) = request.into_parts();
    let (body, digest) = if grant.body {
        let read = http_body_util::Limited::new(body, MAX_HASHED_BODY)
            .collect()
            .await
            .map_err(|_| format!("{} covers the whole body, and this one could not be read, or is over {} MiB", grant.scheme, MAX_HASHED_BODY >> 20))?
            .to_bytes();
        let digest: String = sha2::Sha256::digest(&read).iter().map(|byte| format!("{byte:02x}")).collect();
        (whole(read), digest)
    } else {
        (body, String::new())
    };
    let host = match parts.headers.get(http::header::HOST).and_then(|value| value.to_str().ok()) {
        Some(host) => host.to_owned(),
        None => parts.uri.authority().map(|authority| authority.as_str().to_owned()).unwrap_or_default(),
    };
    // Every header the guest wrote, for the scheme to pick from.
    let headers: Vec<Value> = parts.headers.iter().filter_map(|(name, value)| Some(json!([name.as_str(), value.to_str().ok()?]))).collect();
    let question = json!({
        "scheme": grant.scheme,
        "params": grant.params,
        "method": parts.method.as_str(),
        "host": host,
        "path": parts.uri.path(),
        "query": parts.uri.query().unwrap_or(""),
        "headers": headers,
        "body_sha256": digest,
    });
    let answering = grant.answering.clone();
    let answer = tokio::task::spawn_blocking(move || auth::ask(&answering, &question)).await.map_err(|error| error.to_string())??;
    for name in &answer.remove {
        parts.headers.remove(name.as_str());
    }
    for (name, value) in answer.set {
        let name = http::HeaderName::from_bytes(name.as_bytes()).map_err(|_| "the answer names a header that is not one".to_owned())?;
        let mut value = HeaderValue::from_str(&value).map_err(|_| "the answer has a value no header can carry".to_owned())?;
        value.set_sensitive(true);
        parts.headers.insert(name, value);
    }
    Ok(http::Request::from_parts(parts, body))
}

/// The outbound policy of one guest.
pub(super) struct Outbound {
    rules: Vec<(String, Option<u16>)>,
    reach: Arc<Reach>,
    secrets: Vec<Secret>,
    auths: Vec<AuthGrant>,
    only: Only,
    basic: basic::Sent,
    audit: Option<Arc<Audit>>,
    tools: Option<Arc<Tools>>,
    journal: Option<Arc<Journal>>,
}

/// What was decided about one request before it was sent.
struct Verdict {
    refusal: Option<String>,
    secrets: Vec<String>,
    /// How the request is to be authenticated before it is sent, when it is.
    auth: Option<AuthGrant>,
}

impl Outbound {
    pub(super) fn of(request: &Value, audit: Option<Arc<Audit>>, tools: Option<Arc<Tools>>, journal: Option<Arc<Journal>>) -> Outbound {
        let net = &request["net"];
        // The hosts granted by name or as addresses. The request's `ranges`
        // (`public`, and `*`) are read by `Reach`: they let a request to any
        // host go out, held by the addresses it leads to.
        let rules = match net["mode"].as_str().unwrap_or("none") {
            "list" => net["allow"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|entry| {
                    let port = entry["port"].as_u64().filter(|port| *port != 0).and_then(|port| u16::try_from(port).ok());
                    Some((entry["host"].as_str()?.to_owned(), port))
                })
                .collect(),
            _ => Vec::new(),
        };
        let secrets: Vec<Secret> = request["secrets"].as_array().into_iter().flatten().filter_map(Secret::of).collect();
        // Binding a secret to a host is also the grant to send HTTP there:
        // a credential for a place the guest cannot reach would be no use.
        // It opens HTTP only; raw sockets to that host stay closed.
        let mut rules = rules;
        for secret in &secrets {
            rules.extend(secret.hosts.iter().map(|(host, port)| (host.clone(), Some(*port))));
        }
        // Naming a host to authenticate to is the same grant, for the same
        // reason.
        let answering = request["answering"].as_str().unwrap_or_default();
        let auths: Vec<AuthGrant> = request["auth"].as_array().into_iter().flatten().filter_map(|entry| AuthGrant::of(entry, answering)).collect();
        rules.extend(auths.iter().map(|grant| (grant.host.clone(), Some(grant.port))));
        // Where those hosts may lead is held to the same ranges as any other
        // grant, whether or not `--allow-net` was given beside them.
        let bound = secrets.iter().flat_map(|secret| secret.hosts.iter().map(|(host, port)| (host.as_str(), *port)));
        let reach = Reach::with_hosts(net, bound.chain(auths.iter().map(|grant| (grant.host.as_str(), grant.port))));
        Outbound { rules, reach, secrets, auths, only: Only::of(request), basic: basic::Sent::default(), audit, tools, journal }
    }

    /// Whether the request's host is granted by its own name, or, for a host
    /// written as an address, by that address or a range that holds it.
    fn names(&self, host: &str, port: u16) -> bool {
        let address = host.parse::<IpAddr>().ok();
        self.rules.iter().any(|(granted, granted_port)| {
            let named = same_host(granted, host)
                || address.is_some_and(|ip| granted.contains('/') && Range::of(granted).is_ok_and(|range| range.holds(ip.to_canonical())));
            named && granted_port.is_none_or(|granted| granted == port)
        })
    }

    /// Whether the request may go out to be resolved: its host is granted
    /// (`names`), or a grant reaches hosts it does not name on this port —
    /// `public`, `*`, or every address written out. Where it then leads is
    /// decided when it is resolved, in `send_live`.
    fn admits(&self, host: &str, port: u16) -> bool {
        self.names(host, port) || self.reach.opens_any_host(port)
    }

    pub(super) fn opens(&self, host: &str, port: u16) -> bool {
        host.eq_ignore_ascii_case(tools::HOST) || self.admits(host, port)
    }

    /// Decides one request and, where a secret's placeholder travels to a
    /// destination the secret is bound to, puts the real value in its place.
    /// A placeholder going anywhere else — another host, an unencrypted
    /// connection, the URL itself — refuses the request: the guest is trying
    /// to send a secret somewhere it was not bound to go.
    fn decide(&self, request: &mut http::Request<WasiBody>, host: &str, port: u16, secure: bool) -> Verdict {
        let mut verdict = Verdict { refusal: None, secrets: Vec::new(), auth: None };
        if !self.admits(host, port) {
            verdict.refusal = Some("the destination is not granted".into());
            return verdict;
        }
        let covered = match self.only.admits(request, host, port) {
            Ok(covered) => covered,
            Err(reason) => {
                verdict.refusal = Some(reason);
                return verdict;
            }
        };
        let target = request.uri().to_string();
        let written: Vec<Option<Vec<u8>>> = request.headers().values().map(|value| basic::read(value.as_bytes())).collect();
        for secret in &self.secrets {
            let placeholder = secret.placeholder.as_bytes();
            let carried = request.headers().values().any(|value| contains(value.as_bytes(), placeholder) || basic::read(value.as_bytes()).is_some_and(|pair| contains(&pair, placeholder)));
            if target.contains(&secret.placeholder) {
                verdict.refusal = Some(format!("secret {} may travel only in a header", secret.name));
            } else if carried && !secret.bound_to(host, port) {
                verdict.refusal = Some(format!("secret {} is not bound to this destination", secret.name));
            } else if carried && !secure && !is_loopback(host) {
                verdict.refusal = Some(format!("secret {} is not sent over an unencrypted connection", secret.name));
            } else if carried {
                for value in request.headers_mut().values_mut() {
                    let plain = substitute(value.as_bytes(), placeholder, secret.value.as_bytes());
                    let real = plain.or_else(|| Some(basic::write(&substitute(&basic::read(value.as_bytes())?, placeholder, secret.value.as_bytes())?)));
                    if let Some(real) = real {
                        if let Ok(mut replaced) = HeaderValue::from_bytes(&real) {
                            replaced.set_sensitive(true);
                            *value = replaced;
                        }
                    }
                }
                verdict.secrets.push(secret.name.clone());
            }
            if verdict.refusal.is_some() {
                return verdict;
            }
        }
        if !verdict.secrets.is_empty() {
            for (value, written) in request.headers().values().zip(&written) {
                let (Some(real), Some(written)) = (basic::read(value.as_bytes()), written) else { continue };
                if real != *written {
                    if let Err(reason) = self.basic.keep(&real, written) {
                        verdict.refusal = Some(reason);
                        return verdict;
                    }
                }
            }
        }
        // An answer is scrubbed as text (scrub.rs), so one that may quote a
        // secret back is asked for uncompressed.
        if !verdict.secrets.is_empty() {
            request.headers_mut().insert(http::header::ACCEPT_ENCODING, HeaderValue::from_static("identity"));
        }
        if let Some(grant) = self.auths.iter().find(|grant| grant.bound_to(host, port)) {
            if !secure && !is_loopback(host) {
                verdict.refusal = Some("requests to this destination are authenticated as the host, and not sent over an unencrypted connection".into());
            } else {
                verdict.auth = Some(grant.clone());
            }
        }
        if let (None, Some(rules)) = (&verdict.refusal, covered) {
            verdict.refusal = self.only.spend(&rules).err();
        }
        verdict
    }
}

fn is_loopback(host: &str) -> bool {
    host.eq_ignore_ascii_case("localhost") || host.parse::<std::net::IpAddr>().is_ok_and(|ip| ip.is_loopback())
}

fn contains(haystack: &[u8], needle: &[u8]) -> bool {
    !needle.is_empty() && haystack.windows(needle.len()).any(|window| window == needle)
}

/// `haystack` with every `needle` replaced, or `None` when it holds none.
fn substitute(haystack: &[u8], needle: &[u8], with: &[u8]) -> Option<Vec<u8>> {
    if !contains(haystack, needle) {
        return None;
    }
    let mut out = Vec::with_capacity(haystack.len());
    let mut rest = haystack;
    while let Some(at) = rest.windows(needle.len()).position(|window| window == needle) {
        out.extend_from_slice(&rest[..at]);
        out.extend_from_slice(with);
        rest = &rest[at + needle.len()..];
    }
    out.extend_from_slice(rest);
    Some(out)
}

/// A request to the tools endpoint: answered here, never sent anywhere. A
/// guest that was given no tools is refused, as for any ungranted host.
async fn answer_locally(tools: Option<Arc<Tools>>, request: http::Request<WasiBody>) -> Sent {
    use http_body_util::BodyExt;
    let Some(tools) = tools else { return Err(Error::HttpRequestDenied) };
    let body = request.into_body().collect().await?.to_bytes();
    if body.len() > tools::MAX_BYTES {
        return Err(Error::HttpRequestDenied);
    }
    let answer = tools.answer(&body).await;
    let mut response = http::Response::new(whole(Bytes::from(answer.body)));
    *response.status_mut() = http::StatusCode::from_u16(answer.status).unwrap_or(http::StatusCode::OK);
    response.headers_mut().insert(http::header::CONTENT_TYPE, HeaderValue::from_static("application/json"));
    Ok((response, Box::new(async { Ok(()) }) as Box<dyn Future<Output = _> + Send>))
}

type Sent = Result<(http::Response<WasiBody>, Box<dyn Future<Output = Result<(), Error>> + Send>), Error>;

fn whole(bytes: Bytes) -> WasiBody {
    use http_body_util::BodyExt;
    http_body_util::Full::new(bytes).map_err(|never| match never {}).boxed_unsync()
}

/// A request sent as it is, its response streamed back: an ordinary run.
async fn send_live(request: http::Request<WasiBody>, options: Option<RequestOptions>, mut verdict: Verdict, mut record: Value, out: Destination) -> Sent {
    use http_body_util::BodyExt;
    let Destination { reach, audit, host, port, named, values } = out;
    // The host is resolved once, here, and every address it resolves to is
    // checked; the connection is made to a checked address, never to the
    // name again (resolve.rs).
    let mut addresses = Vec::new();
    if verdict.refusal.is_none() {
        match resolve::resolve(&host).await {
            Err(error) => {
                record["error"] = json!(format!("cannot resolve {host}: {error}"));
                if let Some(audit) = &audit {
                    audit.record(record);
                }
                return Err(Error::DnsError { rcode: None, info_code: None });
            }
            Ok(resolved) => {
                let (admitted, refused): (Vec<IpAddr>, Vec<IpAddr>) = resolved.into_iter().partition(|ip| reach.reaches(*ip, port, named));
                // `addresses` are the ones refused, or the checked ones the
                // connection may be made to.
                let listed = |ips: &[IpAddr]| ips.iter().map(IpAddr::to_string).collect::<Vec<_>>();
                if admitted.is_empty() {
                    record["addresses"] = json!(listed(&refused));
                    verdict.refusal = Some(refusal(&host, &refused, port, named, &reach));
                } else {
                    record["addresses"] = json!(listed(&admitted));
                }
                addresses = admitted;
            }
        }
    }
    // Authenticated last, here, so that a replay — which sends nothing —
    // asks for nothing. A request that cannot be authenticated is not sent.
    let mut request = Some(request);
    if let (None, Some(grant)) = (&verdict.refusal, verdict.auth.take()) {
        match authenticate(request.take().expect("the request is still here"), &grant).await {
            Ok(authenticated) => request = Some(authenticated),
            Err(reason) => verdict.refusal = Some(format!("the request could not be authenticated: {reason}")),
        }
    }
    if let Some(reason) = verdict.refusal {
        record["decision"] = json!("deny");
        record["reason"] = json!(reason);
        if let Some(audit) = &audit {
            audit.record(record);
        }
        return Err(Error::HttpRequestDenied);
    }
    let Some(request) = request else { return Err(Error::HttpRequestDenied) };
    let sent = resolve::send(request, options, &addresses, port).await;
    match &sent {
        Ok(((response, _), addr)) => {
            record["address"] = json!(addr.ip().to_string());
            record["status"] = json!(response.status().as_u16());
        }
        Err(error) => record["error"] = json!(error.to_string()),
    }
    if let Some(audit) = &audit {
        audit.record(record);
    }
    let ((response, io), _) = sent?;
    // What comes back holds no secret's value, whatever the host echoed
    // (scrub.rs).
    let (mut parts, body) = response.into_parts();
    super::scrub::headers(&values, &mut parts.headers);
    let body = ahead(super::scrub::Scrubbed::new(body, values)).boxed_unsync();
    Ok((http::Response::from_parts(parts, body), io))
}

const MOST_AHEAD: usize = 16 << 20;

static AHEAD: std::sync::LazyLock<Arc<tokio::sync::Semaphore>> = std::sync::LazyLock::new(|| Arc::new(tokio::sync::Semaphore::new(MOST_AHEAD)));

type Read<E> = Result<(hyper::body::Frame<Bytes>, Option<tokio::sync::OwnedSemaphorePermit>), E>;

struct Ahead<E> {
    rx: tokio::sync::mpsc::UnboundedReceiver<Read<E>>,
}

fn ahead<B>(mut body: B) -> Ahead<B::Error>
where
    B: hyper::body::Body<Data = Bytes> + Send + Unpin + 'static,
    B::Error: Send + 'static,
{
    use http_body_util::BodyExt;
    let (tx, rx) = tokio::sync::mpsc::unbounded_channel();
    tokio::spawn(async move {
        while let Some(next) = body.frame().await {
            let item = match next {
                Ok(frame) => {
                    let size = frame.data_ref().map_or(0, Bytes::len).min(MOST_AHEAD);
                    let permit = Arc::clone(&AHEAD).acquire_many_owned(u32::try_from(size).unwrap_or(u32::MAX)).await.ok();
                    Ok((frame, permit))
                }
                Err(error) => Err(error),
            };
            let failed = item.is_err();
            if tx.send(item).is_err() || failed {
                break;
            }
        }
    });
    Ahead { rx }
}

impl<E> hyper::body::Body for Ahead<E> {
    type Data = Bytes;
    type Error = E;

    fn poll_frame(mut self: std::pin::Pin<&mut Self>, cx: &mut std::task::Context<'_>) -> std::task::Poll<Option<Result<hyper::body::Frame<Bytes>, E>>> {
        self.rx.poll_recv(cx).map(|next| next.map(|read| read.map(|(frame, _)| frame)))
    }
}

/// Where a request goes and what holds it there. `named`: the host is
/// granted by its name, which may lead anywhere `public` reaches.
struct Destination {
    reach: Arc<Reach>,
    audit: Option<Arc<Audit>>,
    host: String,
    port: u16,
    named: bool,
    /// Every secret's value, put back as its placeholder in the answer.
    values: super::scrub::Values,
}

/// Why a request to `host` was not sent when none of the addresses it leads
/// to may be reached, and, for an address only a grant written out reaches,
/// that grant.
fn refusal(host: &str, refused: &[IpAddr], port: u16, named: bool, reach: &Reach) -> String {
    let Some(&ip) = refused.first() else { return format!("{host} resolves to no address") };
    let listed = refused.iter().map(IpAddr::to_string).collect::<Vec<_>>().join(", ");
    let at = if host.parse::<IpAddr>().is_ok() { listed } else { format!("{host} resolves to {listed}") };
    let by = if named { "a name" } else if reach.public_on(port) { "* and public" } else { "" };
    match reach.refusing(ip) {
        Some(range) if !by.is_empty() => {
            if !named {
                resolve::tell_inward(ip, port, range);
            }
            format!("{at}, in {range}, which {by} cannot reach: {}", resolve::how_to_reach(ip, Some(port), range))
        }
        _ => format!("{at}, which no grant of this run reaches on port {port}"),
    }
}

/// A request under a record. The request and the response are read whole —
/// the request to say exactly what was asked, the response to keep it — so a
/// streamed response arrives at the guest all at once. What was asked is the
/// method, the URL and a digest of the body; headers are not part of it, so
/// no secret is.
async fn send_recorded(journal: Arc<Journal>, request: http::Request<WasiBody>, options: Option<RequestOptions>, verdict: Verdict, record: Value, out: Destination) -> Sent {
    use base64::Engine as _;
    use http_body_util::BodyExt;
    use sha2::Digest;
    let (parts, body) = request.into_parts();
    let body = body.collect().await?.to_bytes();
    let digest: String = sha2::Sha256::digest(&body).iter().map(|byte| format!("{byte:02x}")).collect();
    let begin = json!({ "kind": "http", "method": parts.method.as_str(), "url": parts.uri.to_string(), "body_sha256": digest });
    let live = async {
        let request = http::Request::from_parts(parts, whole(body));
        match send_live(request, options, verdict, record, out).await {
            Err(Error::HttpRequestDenied) => json!({ "denied": true }),
            Err(error) => json!({ "error": error.to_string() }),
            Ok((response, io)) => {
                let (parts, body) = response.into_parts();
                // The connection is driven by `io`, which an ordinary run
                // hands to the guest's side to poll. Here the body is read
                // whole before the guest sees any of it, so it is driven
                // here: left alone, the body arrives only as far as the
                // first read happened to bring it.
                let mut io = Box::into_pin(io);
                let mut io_ended = false;
                let collected = body.collect();
                tokio::pin!(collected);
                let read = loop {
                    tokio::select! {
                        read = &mut collected => break read,
                        _ = &mut io, if !io_ended => io_ended = true,
                    }
                };
                match read {
                    Err(error) => json!({ "error": error.to_string() }),
                    Ok(body) => json!({
                        "status": parts.status.as_u16(),
                        "headers": parts.headers.iter().filter_map(|(name, value)| Some(json!([name.as_str(), value.to_str().ok()?]))).collect::<Vec<_>>(),
                        "body": base64::engine::general_purpose::STANDARD.encode(body.to_bytes()),
                    }),
                }
            }
        }
    };
    let end = journal.exchange(begin, live).await;
    if end["denied"] == json!(true) || !end["fault"].is_null() {
        return Err(Error::HttpRequestDenied);
    }
    if let Some(error) = end["error"].as_str() {
        return Err(Error::InternalError(Some(error.to_owned())));
    }
    let body = base64::engine::general_purpose::STANDARD.decode(end["body"].as_str().unwrap_or("")).unwrap_or_default();
    let mut response = http::Response::new(whole(Bytes::from(body)));
    *response.status_mut() = http::StatusCode::from_u16(end["status"].as_u64().unwrap_or(200) as u16).unwrap_or(http::StatusCode::OK);
    for pair in end["headers"].as_array().into_iter().flatten() {
        if let (Some(name), Some(value)) = (pair[0].as_str(), pair[1].as_str()) {
            if let (Ok(name), Ok(value)) = (http::HeaderName::from_bytes(name.as_bytes()), HeaderValue::from_str(value)) {
                response.headers_mut().append(name, value);
            }
        }
    }
    Ok((response, Box::new(async { Ok(()) }) as Box<dyn Future<Output = _> + Send>))
}

impl WasiHttpHooks for Outbound {
    fn send_request(
        &mut self,
        mut request: http::Request<WasiBody>,
        options: Option<RequestOptions>,
        _fut: Box<dyn Future<Output = Result<(), Error>> + Send>,
    ) -> Box<dyn Future<Output = Sent> + Send> {
        let secure = request.uri().scheme_str() == Some("https");
        let port = request.uri().port_u16().unwrap_or(if secure { 443 } else { 80 });
        let host = request.uri().host().unwrap_or("").trim_start_matches('[').trim_end_matches(']').to_owned();
        if host.eq_ignore_ascii_case(tools::HOST) {
            return Box::new(answer_locally(self.tools.clone(), request));
        }
        let verdict = self.decide(&mut request, &host, port, secure);
        // The audit names where a request went and what it carried, never
        // the query string or a header value.
        let mut record = json!({
            "kind": "http",
            "decision": if verdict.refusal.is_none() { "allow" } else { "deny" },
            "method": request.method().as_str(),
            "scheme": if secure { "https" } else { "http" },
            "host": host,
            "port": port,
            "path": request.uri().path(),
            "secrets": verdict.secrets,
        });
        if let Some(grant) = &verdict.auth {
            record["auth"] = json!(grant.scheme);
        }
        let named = self.names(&host, port);
        let values = super::scrub::Values::of(self.secrets.iter().map(|secret| (secret.value.clone(), secret.placeholder.clone())).chain(self.basic.pairs()));
        let out = Destination { reach: self.reach.clone(), audit: self.audit.clone(), host, port, named, values };
        match self.journal.clone() {
            Some(journal) => Box::new(send_recorded(journal, request, options, verdict, record, out)),
            None => Box::new(send_live(request, options, verdict, record, out)),
        }
    }
}
