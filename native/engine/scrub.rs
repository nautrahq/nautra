// SPDX-License-Identifier: Apache-2.0
//! class: J — judgment, moving to Almide at step 6b of ADR-0006.
//! A secret's value does not come back to the guest in an answer.
//!
//! The guest holds a placeholder, and nautra puts the real value on a
//! request to a host the secret is bound to. A host that echoes what it was
//! sent — a debugging endpoint, an error that quotes the request, a proxy
//! that reflects headers — would hand the value straight back to the guest,
//! and from there to anywhere the guest may write. So every answer is read
//! on its way in, and each secret's value in it, in a header or anywhere in
//! the body, is put back as its placeholder. The guest, and a record of the
//! run, see what the guest sent and never more.

use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll};

use hyper::body::{Body, Bytes, Frame};

/// Each secret's value, and the placeholder it is put back as.
#[derive(Clone, Default)]
pub(super) struct Values(Arc<Vec<(Vec<u8>, Vec<u8>)>>);

impl Values {
    pub(super) fn of(pairs: impl IntoIterator<Item = (String, String)>) -> Values {
        Values(Arc::new(pairs.into_iter().filter(|(value, _)| !value.is_empty()).map(|(value, placeholder)| (value.into_bytes(), placeholder.into_bytes())).collect()))
    }

    pub(super) fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    /// The longest value: as much of a body as is held back between two
    /// pieces of it, less one, so that a value cut in two is still found.
    fn longest(&self) -> usize {
        self.0.iter().map(|(value, _)| value.len()).max().unwrap_or(0)
    }

    /// `text` with every value put back as its placeholder, or `None` when
    /// it holds none.
    pub(super) fn scrubbed(&self, text: &[u8]) -> Option<Vec<u8>> {
        let mut out: Option<Vec<u8>> = None;
        for (value, placeholder) in self.0.iter() {
            let current = out.as_deref().unwrap_or(text);
            if let Some(replaced) = replace(current, value, placeholder) {
                out = Some(replaced);
            }
        }
        out
    }
}

fn replace(haystack: &[u8], needle: &[u8], with: &[u8]) -> Option<Vec<u8>> {
    if needle.is_empty() || haystack.len() < needle.len() {
        return None;
    }
    let mut out = Vec::with_capacity(haystack.len());
    let mut at = 0;
    let mut found = false;
    while at < haystack.len() {
        if haystack[at..].starts_with(needle) {
            out.extend_from_slice(with);
            at += needle.len();
            found = true;
        } else {
            out.push(haystack[at]);
            at += 1;
        }
    }
    found.then_some(out)
}

/// The headers of an answer, each value scrubbed.
pub(super) fn headers(values: &Values, headers: &mut http::HeaderMap) {
    if values.is_empty() {
        return;
    }
    for value in headers.values_mut() {
        if let Some(scrubbed) = values.scrubbed(value.as_bytes()) {
            if let Ok(clean) = http::HeaderValue::from_bytes(&scrubbed) {
                *value = clean;
            }
        }
    }
}

/// An answer's body, scrubbed as it streams. What could be the start of a
/// value cut off at the end of one piece is held back until the next.
pub(super) struct Scrubbed<B> {
    inner: B,
    values: Values,
    held: Vec<u8>,
    trailers: Option<Frame<Bytes>>,
    ended: bool,
}

impl<B> Scrubbed<B> {
    pub(super) fn new(inner: B, values: Values) -> Scrubbed<B> {
        Scrubbed { inner, values, held: Vec::new(), trailers: None, ended: false }
    }

    /// The held bytes scrubbed, all of them, or all but the tail a value
    /// could still be completed from.
    fn release(&mut self, all: bool) -> Bytes {
        let text = std::mem::take(&mut self.held);
        let text = self.values.scrubbed(&text).unwrap_or(text);
        let keep = if all { 0 } else { self.values.longest().saturating_sub(1).min(text.len()) };
        let (out, tail) = text.split_at(text.len() - keep);
        self.held = tail.to_vec();
        Bytes::copy_from_slice(out)
    }
}

impl<B> Body for Scrubbed<B>
where
    B: Body<Data = Bytes> + Unpin,
{
    type Data = Bytes;
    type Error = B::Error;

    fn poll_frame(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Result<Frame<Bytes>, B::Error>>> {
        let this = self.get_mut();
        loop {
            if this.ended {
                if !this.held.is_empty() {
                    return Poll::Ready(Some(Ok(Frame::data(this.release(true)))));
                }
                return Poll::Ready(this.trailers.take().map(Ok));
            }
            match Pin::new(&mut this.inner).poll_frame(cx) {
                Poll::Pending => return Poll::Pending,
                Poll::Ready(None) => this.ended = true,
                Poll::Ready(Some(Err(error))) => return Poll::Ready(Some(Err(error))),
                Poll::Ready(Some(Ok(frame))) => match frame.into_data() {
                    Ok(data) => {
                        this.held.extend_from_slice(&data);
                        let out = this.release(false);
                        if !out.is_empty() {
                            return Poll::Ready(Some(Ok(Frame::data(out))));
                        }
                    }
                    // Trailers end the body: what is held goes first.
                    Err(trailers) => {
                        this.trailers = Some(trailers);
                        this.ended = true;
                    }
                },
            }
        }
    }

    fn is_end_stream(&self) -> bool {
        self.ended && self.held.is_empty() && self.trailers.is_none()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_value_is_put_back_as_its_placeholder() {
        let v = Values::of([("s3cr3t".to_string(), "nautra-secret-1".to_string())]);
        assert_eq!(v.scrubbed(b"Authorization: Bearer s3cr3t, again s3cr3t").unwrap(), b"Authorization: Bearer nautra-secret-1, again nautra-secret-1");
        assert!(v.scrubbed(b"nothing here").is_none());
    }
}
