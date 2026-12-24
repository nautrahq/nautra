// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest.

use std::io::Read;
use std::task::{Context, Poll};

use serde_json::Value;
use tokio::sync::mpsc;

pub(super) struct Input {
    kept: Vec<u8>,
    ended: bool,
    from: Option<mpsc::Receiver<Vec<u8>>>,
}

impl Input {
    pub(super) fn of(request: &Value, given: Option<&[u8]>) -> Input {
        let open = given.is_none() && request["stdin"].as_bool().unwrap_or(false);
        Input { kept: given.unwrap_or_default().to_vec(), ended: !open, from: None }
    }

    fn opened(&mut self) -> &mut mpsc::Receiver<Vec<u8>> {
        self.from.get_or_insert_with(|| {
            let (to, from) = mpsc::channel(4);
            std::thread::spawn(move || {
                let mut buffer = vec![0; 64 << 10];
                loop {
                    match std::io::stdin().lock().read(&mut buffer) {
                        Ok(0) => return,
                        Ok(n) => {
                            if to.blocking_send(buffer[..n].to_vec()).is_err() {
                                return;
                            }
                        }
                        Err(error) if error.kind() == std::io::ErrorKind::Interrupted => {}
                        Err(_) => return,
                    }
                }
            });
            from
        })
    }

    pub(super) fn poll_changed(&mut self, cx: &mut Context<'_>) -> bool {
        if self.ended || !self.kept.is_empty() {
            return false;
        }
        match self.opened().poll_recv(cx) {
            Poll::Ready(Some(more)) => self.kept = more,
            Poll::Ready(None) => self.ended = true,
            Poll::Pending => return false,
        }
        true
    }

    pub(super) fn ready(&self) -> bool {
        self.ended || !self.kept.is_empty()
    }

    pub(super) fn take(&mut self, most: usize) -> Vec<u8> {
        let n = most.min(self.kept.len());
        self.kept.drain(..n).collect()
    }
}
