// SPDX-License-Identifier: Apache-2.0
//! class: J — judgment, moving to Almide at step 6b of ADR-0006.
//! A placeholder inside `Authorization: Basic`, where base64 hides it.

use std::sync::Mutex;

use base64::engine::general_purpose::{STANDARD, STANDARD_NO_PAD};
use base64::Engine as _;

/// The user and password of a Basic credential, decoded.
pub(super) fn read(header: &[u8]) -> Option<Vec<u8>> {
    let text = std::str::from_utf8(header).ok()?.trim();
    let (scheme, token) = text.split_once([' ', '\t'])?;
    if !scheme.eq_ignore_ascii_case("basic") {
        return None;
    }
    STANDARD_NO_PAD.decode(token.trim().trim_end_matches('=')).ok()
}

pub(super) fn write(pair: &[u8]) -> Vec<u8> {
    format!("Basic {}", STANDARD.encode(pair)).into_bytes()
}

const MAX_SENT: usize = 256;

/// The credentials a run has sent, encoded, each with the one its workload
/// wrote: what an answer that quotes one is put back as.
#[derive(Default)]
pub(super) struct Sent(Mutex<Vec<(String, String)>>);

impl Sent {
    /// `Err` when the run has sent so many different ones that another could
    /// not be remembered.
    pub(super) fn keep(&self, real: &[u8], written: &[u8]) -> Result<(), String> {
        let Ok(mut sent) = self.0.lock() else { return Err("the credentials already sent are lost".into()) };
        let pair = (STANDARD_NO_PAD.encode(real), STANDARD_NO_PAD.encode(written));
        if sent.contains(&pair) {
            return Ok(());
        }
        if sent.len() >= MAX_SENT {
            return Err(format!("this run has sent {MAX_SENT} different Basic credentials, and no more can be kept out of its answers"));
        }
        sent.push(pair);
        Ok(())
    }

    pub(super) fn pairs(&self) -> Vec<(String, String)> {
        self.0.lock().map(|sent| sent.clone()).unwrap_or_default()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_credential_is_read_however_its_scheme_is_spelled() {
        for header in ["Basic dTpw", "basic dTpw", "BASIC   dTpw ", "Basic dTpw=="] {
            assert_eq!(read(header.as_bytes()).as_deref(), Some(&b"u:p"[..]), "{header}");
        }
        assert_eq!(read(b"Basic dXNlcjpw").as_deref(), Some(&b"user:p"[..]));
        assert_eq!(read(&write(b"user:key")).as_deref(), Some(&b"user:key"[..]));
        for header in ["Bearer dTpw", "Basic", "Basic !!", "dTpw"] {
            assert_eq!(read(header.as_bytes()), None, "{header}");
        }
    }

    #[test]
    fn what_was_sent_is_kept_without_its_padding() {
        let sent = Sent::default();
        sent.keep(b"u:real", b"u:held").unwrap();
        sent.keep(b"u:real", b"u:held").unwrap();
        assert_eq!(sent.pairs(), [("dTpyZWFs".to_owned(), "dTpoZWxk".to_owned())]);
        for at in 1..MAX_SENT {
            sent.keep(format!("{at}:real").as_bytes(), b"x").unwrap();
        }
        assert!(sent.keep(b"one:more", b"x").is_err());
        assert!(sent.keep(b"u:real", b"u:held").is_ok());
    }
}
