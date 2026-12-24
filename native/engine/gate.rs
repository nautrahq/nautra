// SPDX-License-Identifier: Apache-2.0
//! class: C — network, TLS and HTTP plumbing. Judgment still here: the Host check, the refusals and their wording, the certificate's name, the request handed to Outbound (step 6b).
use std::collections::HashMap;
use std::convert::Infallible;
use std::sync::{Arc, Mutex};

use http::header::{HeaderName, HeaderValue};
use http_body_util::BodyExt;
use hyper::body::{Bytes, Incoming};
use rcgen::{BasicConstraints, CertificateParams, DnType, ExtendedKeyUsagePurpose, IsCa, KeyPair, KeyUsagePurpose};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite};
use wasmtime_wasi_http::{Error, WasiBody, WasiHttpHooks};

use super::outbound::Outbound;

const MAX_CONNECTIONS: usize = 256;

struct Gate {
    outbound: Mutex<Outbound>,
    authority: Arc<Authority>,
    scrubs: bool,
}

pub(super) struct Kept {
    gate: Arc<Gate>,
}

impl Kept {
    pub(super) fn of(outbound: Outbound, scrubs: bool) -> Result<Kept, String> {
        Ok(Kept { gate: Arc::new(Gate { outbound: Mutex::new(outbound), authority: Arc::new(Authority::new()?), scrubs }) })
    }

    pub(super) fn pem(&self) -> &str {
        &self.gate.authority.pem
    }

    pub(super) fn opens(&self, name: &str, port: u16) -> bool {
        self.gate.outbound.lock().is_ok_and(|outbound| outbound.opens(name, port))
    }

    pub(super) fn serve(&self, name: String, port: u16, near: tokio::io::DuplexStream) {
        tokio::spawn(serve_stream(self.gate.clone(), name, port, near));
    }
}

async fn serve_stream(gate: Arc<Gate>, name: String, port: u16, near: tokio::io::DuplexStream) {
    let (mut from, to) = tokio::io::split(near);
    let mut first = [0u8; 1];
    let Ok(1) = from.read(&mut first).await else { return };
    let secure = first[0] == 0x16;
    let stream = tokio::io::join(std::io::Cursor::new(vec![first[0]]).chain(from), to);
    if !secure {
        return converse(gate, stream, name, port, false).await;
    }
    let Ok(config) = gate.authority.server(&name) else { return };
    let Ok(stream) = tokio_rustls::TlsAcceptor::from(config).accept(stream).await else { return };
    if stream.get_ref().1.server_name().is_none_or(|asked| same_name(asked, &name)) {
        converse(gate, stream, name, port, true).await;
    }
}


async fn converse(gate: Arc<Gate>, stream: impl AsyncRead + AsyncWrite + Unpin + Send + 'static, name: String, port: u16, secure: bool) {
    let name = Arc::new(name);
    let service = hyper::service::service_fn(move |request| answer(gate.clone(), name.clone(), port, secure, request));
    let _ = hyper::server::conn::http1::Builder::new().serve_connection(hyper_util::rt::TokioIo::new(stream), service).await;
}

fn same_name(a: &str, b: &str) -> bool {
    a.trim_end_matches('.').eq_ignore_ascii_case(b.trim_end_matches('.'))
}

const HOP_BY_HOP: [&str; 8] = ["connection", "keep-alive", "proxy-authorization", "proxy-connection", "te", "trailer", "transfer-encoding", "upgrade"];

async fn answer(gate: Arc<Gate>, name: Arc<String>, port: u16, secure: bool, request: hyper::Request<Incoming>) -> Result<http::Response<WasiBody>, Infallible> {
    let (mut parts, body) = request.into_parts();
    let asked = parts.headers.get(http::header::HOST).and_then(|host| host.to_str().ok()).unwrap_or("");
    let asked = asked.strip_suffix(&format!(":{port}")).unwrap_or(asked);
    if !same_name(asked, &name) {
        return Ok(said(421, "the request names another host than its connection"));
    }
    let authority = if port == if secure { 443 } else { 80 } { name.to_string() } else { format!("{name}:{port}") };
    let target = parts.uri.path_and_query().map_or("/", |target| target.as_str()).to_owned();
    let uri = http::Uri::builder().scheme(if secure { "https" } else { "http" }).authority(authority.as_str()).path_and_query(target).build();
    let (Ok(uri), Ok(host)) = (uri, HeaderValue::from_str(&authority)) else { return Ok(said(400, "the request's target is not one")) };
    parts.uri = uri;
    parts.version = http::Version::HTTP_11;
    for header in HOP_BY_HOP {
        parts.headers.remove(header);
    }
    parts.headers.insert(http::header::HOST, host);
    let empty = parts.headers.get(http::header::CONTENT_LENGTH).is_some_and(|length| length.as_bytes() == b"0");
    parts.headers.remove(http::header::CONTENT_LENGTH);
    if empty {
        parts.headers.insert(http::header::CONTENT_LENGTH, HeaderValue::from_static("0"));
    }
    let head_only = parts.method == http::Method::HEAD;
    let body = body.map_err(Error::from).boxed_unsync();
    let sending = match gate.outbound.lock() {
        Ok(mut outbound) => outbound.send_request(http::Request::from_parts(parts, body), None, Box::new(async { Ok(()) })),
        Err(_) => return Ok(said(500, "nautra failed on another request")),
    };
    match Box::into_pin(sending).await {
        Ok((mut response, io)) => {
            tokio::spawn(async move {
                let _ = Box::into_pin(io).await;
            });
            for header in HOP_BY_HOP {
                response.headers_mut().remove(header);
            }
            if gate.scrubs && !head_only {
                response.headers_mut().remove(http::header::CONTENT_LENGTH);
            }
            Ok(response)
        }
        Err(Error::HttpRequestDenied) => Ok(said(403, "this run's grants do not let the request go out; --audit says why")),
        Err(error) => Ok(said(502, &format!("the request failed: {error}"))),
    }
}

fn said(status: u16, why: &str) -> http::Response<WasiBody> {
    let body = http_body_util::Full::new(Bytes::from(format!("nautra: {why}\n"))).map_err(|never| match never {}).boxed_unsync();
    let mut response = http::Response::new(body);
    *response.status_mut() = http::StatusCode::from_u16(status).unwrap_or(http::StatusCode::BAD_GATEWAY);
    response.headers_mut().insert(HeaderName::from_static("content-type"), HeaderValue::from_static("text/plain"));
    response
}

struct Authority {
    pem: String,
    certificate: rcgen::Certificate,
    key: KeyPair,
    made: Mutex<HashMap<String, Arc<rustls::ServerConfig>>>,
}

impl Authority {
    fn new() -> Result<Authority, String> {
        let wrong = |error: rcgen::Error| format!("cannot make this run's certificate: {error}");
        let key = KeyPair::generate_for(&rcgen::PKCS_ECDSA_P256_SHA256).map_err(wrong)?;
        let mut params = CertificateParams::default();
        params.is_ca = IsCa::Ca(BasicConstraints::Constrained(0));
        params.key_usages = vec![KeyUsagePurpose::KeyCertSign];
        params.distinguished_name.push(DnType::CommonName, "nautra, this run only");
        let certificate = params.self_signed(&key).map_err(wrong)?;
        Ok(Authority { pem: certificate.pem(), certificate, key, made: Mutex::default() })
    }

    fn server(&self, name: &str) -> Result<Arc<rustls::ServerConfig>, String> {
        let name = name.trim_end_matches('.').to_ascii_lowercase();
        let mut made = self.made.lock().map_err(|error| error.to_string())?;
        if let Some(config) = made.get(&name) {
            return Ok(config.clone());
        }
        let key = KeyPair::generate_for(&rcgen::PKCS_ECDSA_P256_SHA256).map_err(|error| error.to_string())?;
        let mut params = CertificateParams::new(vec![name.clone()]).map_err(|error| error.to_string())?;
        params.distinguished_name.push(DnType::CommonName, "nautra");
        params.key_usages = vec![KeyUsagePurpose::DigitalSignature];
        params.extended_key_usages = vec![ExtendedKeyUsagePurpose::ServerAuth];
        params.use_authority_key_identifier_extension = true;
        let leaf = params.signed_by(&key, &self.certificate, &self.key).map_err(|error| error.to_string())?;
        let private = rustls::pki_types::PrivatePkcs8KeyDer::from(key.serialize_der());
        let mut config = rustls::ServerConfig::builder_with_provider(Arc::new(rustls::crypto::ring::default_provider()))
            .with_safe_default_protocol_versions()
            .map_err(|error| error.to_string())?
            .with_no_client_auth()
            .with_single_cert(vec![leaf.der().clone()], private.into())
            .map_err(|error| error.to_string())?;
        config.alpn_protocols = vec![b"http/1.1".to_vec()];
        let config = Arc::new(config);
        if made.len() >= MAX_CONNECTIONS {
            made.clear();
        }
        made.insert(name, config.clone());
        Ok(config)
    }
}
